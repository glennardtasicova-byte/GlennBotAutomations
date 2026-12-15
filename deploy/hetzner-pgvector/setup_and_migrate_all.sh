#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# GlennBot: 1-Command Hetzner Internal PostgreSQL 16 + pgvector Setup & Migration
# ==============================================================================
# Runs safely on your Hetzner VPS (e.g. root@2.29.196.54) — zero manual password
# editing required:
#   1. Generates a strong 48-char random Postgres password (saved chmod 600)
#   2. Boots pgvector/pgvector:pg16 bound strictly to localhost (127.0.0.1:5432)
#   3. Reads your current Supabase DATABASE_URL from GlennBot's .env and dumps
#      all glennbot_* + apscheduler_jobs tables into Hetzner PostgreSQL
#   4. Enables pgvector extension & prints verified row counts for every table
#   5. Backs up .env and switches DATABASE_URL to your new Hetzner PostgreSQL
# ==============================================================================

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
PG_ENV_FILE="${SCRIPT_DIR}/.env.postgres"
APP_ENV_FILE="${APP_ENV_FILE:-${REPO_ROOT}/.env}"

if ! command -v docker >/dev/null 2>&1; then
  echo "ERROR: Docker is not installed on this server. Install Docker first: curl -fsSL https://get.docker.com | sh"
  exit 1
fi

# 1. Create or reuse local .env.postgres with a strong random password
if [[ ! -f "$PG_ENV_FILE" ]]; then
  echo "[1/6] Generating strong PostgreSQL credentials -> ${PG_ENV_FILE} (chmod 600)..."
  if command -v openssl >/dev/null 2>&1; then
    GEN_PASS="$(openssl rand -hex 24)"
  else
    GEN_PASS="$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')"
  fi
  umask 077
  cat <<EOF > "$PG_ENV_FILE"
POSTGRES_DB=glennbot
POSTGRES_USER=glennbot
POSTGRES_PASSWORD=${GEN_PASS}
POSTGRES_PORT=5432
EOF
  chmod 600 "$PG_ENV_FILE"
else
  echo "[1/6] Reusing existing ${PG_ENV_FILE}..."
fi

# shellcheck disable=SC1090
set -a
source "$PG_ENV_FILE"
set +a

POSTGRES_DB="${POSTGRES_DB:-glennbot}"
POSTGRES_USER="${POSTGRES_USER:-glennbot}"
POSTGRES_PORT="${POSTGRES_PORT:-5432}"
HETZNER_DB_URL="postgresql://${POSTGRES_USER}:${POSTGRES_PASSWORD}@127.0.0.1:${POSTGRES_PORT}/${POSTGRES_DB}"

# 2. Start PostgreSQL 16 + pgvector container
echo "[2/6] Starting pgvector/pgvector:pg16 container..."
docker compose -f "${SCRIPT_DIR}/docker-compose.yml" --env-file "$PG_ENV_FILE" up -d

echo "[3/6] Waiting for PostgreSQL 16 + pgvector to become healthy..."
READY=0
for _ in $(seq 1 30); do
  if docker exec glennbot-postgres pg_isready -U "$POSTGRES_USER" -d "$POSTGRES_DB" >/dev/null 2>&1; then
    READY=1
    break
  fi
  sleep 1
done
if [[ "$READY" -ne 1 ]]; then
  echo "ERROR: glennbot-postgres did not become ready within 30s. Check: docker logs glennbot-postgres"
  exit 1
fi

# Ensure pgvector extension is enabled immediately
docker exec -i glennbot-postgres psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 -c "CREATE EXTENSION IF NOT EXISTS vector;" >/dev/null

# 4. Read current Supabase DATABASE_URL from .env (or SUPABASE_DATABASE_URL env var)
RAW_SOURCE_URL="${SUPABASE_DATABASE_URL:-}"
if [[ -z "$RAW_SOURCE_URL" && -f "$APP_ENV_FILE" ]]; then
  RAW_SOURCE_URL="$(grep -E '^DATABASE_URL=' "$APP_ENV_FILE" | tail -n 1 | cut -d'=' -f2- | tr -d '\r' | sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//")"
fi

# Normalize SQLAlchemy driver prefix (postgresql+psycopg:// -> postgresql://) for pg_dump
NORM_SOURCE_URL="${RAW_SOURCE_URL/postgresql+psycopg:\/\//postgresql:\/\/}"
NORM_SOURCE_URL="${NORM_SOURCE_URL/postgresql+psycopg2:\/\//postgresql:\/\/}"
NORM_SOURCE_URL="${NORM_SOURCE_URL/postgres:\/\//postgresql:\/\/}"

if [[ -z "$NORM_SOURCE_URL" ]]; then
  echo "[4/6] No existing remote DATABASE_URL found in ${APP_ENV_FILE}."
  echo "      Skipping Supabase dump (fresh Hetzner PostgreSQL + pgvector is ready)."
elif [[ "$NORM_SOURCE_URL" == *"@127.0.0.1"* || "$NORM_SOURCE_URL" == *"@localhost"* || "$NORM_SOURCE_URL" == *"@glennbot-postgres"* ]]; then
  echo "[4/6] DATABASE_URL already points to local Hetzner PostgreSQL — skipping Supabase dump to stay idempotent."
else
  echo "[4/6] Dumping all GlennBot tables from Supabase and restoring into Hetzner PostgreSQL..."
  BACKUP_DIR="${SCRIPT_DIR}/pg_migration_backups"
  mkdir -p "$BACKUP_DIR"
  chmod 700 "$BACKUP_DIR"
  STAMP="$(date +%Y%m%d_%H%M%S)"
  DUMP_FILE="${BACKUP_DIR}/glennbot_supabase_${STAMP}.sql"

  docker run --rm \
    -e PGSSLMODE=require \
    pgvector/pgvector:pg16 \
    pg_dump \
      --no-owner \
      --no-privileges \
      --clean \
      --if-exists \
      --schema=public \
      --table='public.glennbot_*' \
      --table='public.apscheduler_jobs' \
      "$NORM_SOURCE_URL" > "$DUMP_FILE"

  if [[ ! -s "$DUMP_FILE" ]]; then
    echo "ERROR: Supabase pg_dump returned an empty file. Your .env was NOT modified."
    exit 1
  fi
  chmod 600 "$DUMP_FILE"
  echo "      Backup saved -> ${DUMP_FILE} ($(du -h "$DUMP_FILE" | cut -f1))"

  docker exec -i glennbot-postgres psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 < "$DUMP_FILE" >/dev/null
  echo "      Restore completed cleanly!"
fi

# 5. Verify migrated tables + pgvector extension
echo "[5/6] Verifying pgvector extension and migrated table row counts..."
docker exec -i glennbot-postgres psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "
SELECT extname, extversion FROM pg_extension WHERE extname = 'vector';
SELECT table_name,
       (xpath('/row/cnt/text()', query_to_xml(format('SELECT count(*) AS cnt FROM public.%I', table_name), false, true, '')))[1]::text::int AS row_count
FROM information_schema.tables
WHERE table_schema = 'public'
  AND (table_name LIKE 'glennbot_%' OR table_name = 'apscheduler_jobs')
ORDER BY table_name;
"

# 6. Safely back up .env and switch DATABASE_URL to Hetzner PostgreSQL
if [[ -f "$APP_ENV_FILE" ]]; then
  ENV_BAK="${APP_ENV_FILE}.bak.$(date +%Y%m%d_%H%M%S)"
  cp -p "$APP_ENV_FILE" "$ENV_BAK"
  chmod 600 "$ENV_BAK"
  echo "[6/6] Backed up ${APP_ENV_FILE} -> ${ENV_BAK} and updating DATABASE_URL..."
  python3 - "$APP_ENV_FILE" "$HETZNER_DB_URL" <<'PYEOF'
import sys
env_path, new_url = sys.argv[1], sys.argv[2]
with open(env_path, "r", encoding="utf-8") as f:
    lines = f.readlines()
replaced = False
out = []
for ln in lines:
    if ln.startswith("DATABASE_URL="):
        out.append(f"DATABASE_URL={new_url}\n")
        replaced = True
    else:
        out.append(ln)
if not replaced:
    if out and not out[-1].endswith("\n"):
        out[-1] += "\n"
    out.append(f"DATABASE_URL={new_url}\n")
with open(env_path, "w", encoding="utf-8") as f:
    f.writelines(out)
PYEOF
  echo "      Updated DATABASE_URL in ${APP_ENV_FILE} -> postgresql://${POSTGRES_USER}:****@127.0.0.1:${POSTGRES_PORT}/${POSTGRES_DB}"
else
  echo "[6/6] Note: ${APP_ENV_FILE} not found. Set DATABASE_URL in your GlennBot .env (or Coolify/Docker env) to:"
  echo "      postgresql://${POSTGRES_USER}:<POSTGRES_PASSWORD_FROM_.env.postgres>@127.0.0.1:${POSTGRES_PORT}/${POSTGRES_DB}"
fi

# Attempt automatic service restart if a common process manager is detected
echo ""
if command -v systemctl >/dev/null 2>&1 && systemctl list-units --type=service --all | grep -qi "glennbot"; then
  SVC_NAME="$(systemctl list-units --type=service --all --no-legend | grep -i glennbot | awk '{print $1}' | head -n 1)"
  echo "Restarting systemd service: ${SVC_NAME}..."
  systemctl restart "$SVC_NAME"
elif command -v pm2 >/dev/null 2>&1 && pm2 list | grep -qi "glennbot"; then
  echo "Restarting PM2 app..."
  pm2 restart all
else
  echo "Next: Restart your GlennBot server process (systemd / pm2 / Coolify / docker compose)."
fi

echo ""
echo "ALL DONE! Verify live pgvector RAG status by opening GET /api/rag/status (as Admin) — pgvector_enabled should be true."
