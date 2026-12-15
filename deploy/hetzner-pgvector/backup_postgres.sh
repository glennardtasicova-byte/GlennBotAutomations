#!/usr/bin/env bash
set -euo pipefail

# Daily automated backup for self-hosted Hetzner PostgreSQL + pgvector
# Supports both native Ubuntu PostgreSQL and Docker glennbot-postgres container.
# Example crontab (3:30 AM daily):
#   30 3 * * * /opt/glennbot/deploy/hetzner-pgvector/backup_postgres.sh >> /var/log/glennbot_pg_backup.log 2>&1

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PG_ENV_FILE="${SCRIPT_DIR}/.env.postgres"
if [[ -f "$PG_ENV_FILE" ]]; then
  set -a
  # shellcheck disable=SC1090
  source "$PG_ENV_FILE"
  set +a
fi

BACKUP_DIR="${BACKUP_DIR:-/var/backups/glennbot-postgres}"
RETENTION_DAYS="${RETENTION_DAYS:-14}"
POSTGRES_USER="${POSTGRES_USER:-glennbot}"
POSTGRES_DB="${POSTGRES_DB:-glennbot}"
POSTGRES_PORT="${POSTGRES_PORT:-5432}"

mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"
OUT_FILE="${BACKUP_DIR}/glennbot_${POSTGRES_DB}_$(date +%Y%m%d_%H%M%S).sql.gz"

if command -v docker >/dev/null 2>&1 && docker ps --format '{{.Names}}' | grep -qx 'glennbot-postgres'; then
  docker exec glennbot-postgres pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --no-owner --no-privileges | gzip -9 > "$OUT_FILE"
else
  PGPASSWORD="${POSTGRES_PASSWORD:-}" pg_dump -h 127.0.0.1 -p "$POSTGRES_PORT" -U "$POSTGRES_USER" -d "$POSTGRES_DB" --no-owner --no-privileges | gzip -9 > "$OUT_FILE"
fi

chmod 600 "$OUT_FILE"
find "$BACKUP_DIR" -type f -name "*.sql.gz" -mtime "+${RETENTION_DAYS}" -delete

echo "[$(date -Iseconds)] Backup saved: ${OUT_FILE} ($(du -h "$OUT_FILE" | cut -f1))"
