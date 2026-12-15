#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# GlennBot: Zero-Data-Loss Migration from Supabase -> Hetzner PostgreSQL + pgvector
# ==============================================================================
# Usage:
#   export SUPABASE_DATABASE_URL="postgresql://postgres.<ref>:<pass>@aws-0-....pooler.supabase.com:5432/postgres"
#   export HETZNER_DATABASE_URL="postgresql://glennbot:<pass>@127.0.0.1:5432/glennbot"
#   bash deploy/hetzner-pgvector/migrate_from_supabase.sh
# ==============================================================================

if [[ -z "${SUPABASE_DATABASE_URL:-}" ]]; then
  echo "ERROR: Set SUPABASE_DATABASE_URL first (use Supabase Direct or Session Pooler port 5432 URL)."
  exit 1
fi

if [[ -z "${HETZNER_DATABASE_URL:-}" ]]; then
  echo "ERROR: Set HETZNER_DATABASE_URL first (e.g. postgresql://glennbot:<pass>@127.0.0.1:5432/glennbot)."
  exit 1
fi

NORM_SUPABASE_URL="${SUPABASE_DATABASE_URL/postgresql+psycopg:\/\//postgresql:\/\/}"
NORM_SUPABASE_URL="${NORM_SUPABASE_URL/postgresql+psycopg2:\/\//postgresql:\/\/}"
NORM_SUPABASE_URL="${NORM_SUPABASE_URL/postgres:\/\//postgresql:\/\/}"

BACKUP_DIR="${BACKUP_DIR:-./pg_migration_backups}"
mkdir -p "$BACKUP_DIR"
STAMP="$(date +%Y%m%d_%H%M%S)"
DUMP_FILE="${BACKUP_DIR}/glennbot_supabase_${STAMP}.sql"

echo "[1/4] Dumping GlennBot public tables from Supabase..."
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
    "$NORM_SUPABASE_URL" > "$DUMP_FILE"

if [[ ! -s "$DUMP_FILE" ]]; then
  echo "ERROR: Dump file is empty. Check SUPABASE_DATABASE_URL and network connectivity."
  exit 1
fi
echo "      Saved verified dump -> ${DUMP_FILE} ($(du -h "$DUMP_FILE" | cut -f1))"

echo "[2/4] Enabling pgvector extension on Hetzner PostgreSQL..."
docker exec -i glennbot-postgres psql "$HETZNER_DATABASE_URL" -v ON_ERROR_STOP=1 -c "CREATE EXTENSION IF NOT EXISTS vector;"

echo "[3/4] Restoring dump into Hetzner PostgreSQL..."
docker exec -i glennbot-postgres psql "$HETZNER_DATABASE_URL" -v ON_ERROR_STOP=1 < "$DUMP_FILE"

echo "[4/4] Verifying migrated table row counts on Hetzner PostgreSQL..."
docker exec -i glennbot-postgres psql "$HETZNER_DATABASE_URL" -c "
SELECT table_name,
       (xpath('/row/cnt/text()', query_to_xml(format('SELECT count(*) AS cnt FROM public.%I', table_name), false, true, '')))[1]::text::int AS row_count
FROM information_schema.tables
WHERE table_schema = 'public'
  AND (table_name LIKE 'glennbot_%' OR table_name = 'apscheduler_jobs')
ORDER BY table_name;
"

echo ""
echo "DONE! Verify the row counts above (especially glennbot_kv_state = 11 keys), then:"
echo "  1. Update DATABASE_URL in GlennBot's .env to your HETZNER_DATABASE_URL"
echo "  2. Restart GlennBot"
echo "  3. Verify via GET /api/rag/status (pgvector_enabled should be true!)"
