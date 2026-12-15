#!/usr/bin/env bash
set -euo pipefail

# Daily automated backup for self-hosted Hetzner PostgreSQL + pgvector
# Example crontab (3:30 AM daily):
#   30 3 * * * /path/to/repo/deploy/hetzner-pgvector/backup_postgres.sh >> /var/log/glennbot_pg_backup.log 2>&1

BACKUP_DIR="${BACKUP_DIR:-/var/backups/glennbot-postgres}"
RETENTION_DAYS="${RETENTION_DAYS:-14}"
POSTGRES_USER="${POSTGRES_USER:-glennbot}"
POSTGRES_DB="${POSTGRES_DB:-glennbot}"

mkdir -p "$BACKUP_DIR"
OUT_FILE="${BACKUP_DIR}/glennbot_${POSTGRES_DB}_$(date +%Y%m%d_%H%M%S).sql.gz"

docker exec glennbot-postgres pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --no-owner --no-privileges | gzip -9 > "$OUT_FILE"
find "$BACKUP_DIR" -type f -name "*.sql.gz" -mtime "+${RETENTION_DAYS}" -delete

echo "[$(date -Iseconds)] Backup saved: ${OUT_FILE} ($(du -h "$OUT_FILE" | cut -f1))"
