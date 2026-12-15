# Hetzner Internal PostgreSQL 16 + `pgvector` Setup & Migration Guide

This folder spins up GlennBot's self-hosted **PostgreSQL 16 + `pgvector`** database on your Hetzner server and migrates 100% of your tables and `glennbot_kv_state` configs from Supabase.

## Fast Path (1 Command — Fully Automated!)
SSH into your Hetzner server (`ssh root@2.29.196.54`), go into your GlennBot project folder, and run:

```bash
bash deploy/hetzner-pgvector/setup_and_migrate_all.sh
```

This single script automatically generates a strong password (`chmod 600`), starts `pgvector/pgvector:pg16` on `127.0.0.1:5432`, reads your current Supabase `DATABASE_URL` from `.env`, migrates & verifies all tables, backs up `.env`, switches `DATABASE_URL` to Hetzner PostgreSQL, and restarts GlennBot if managed by `systemd`/`pm2`.

---

## Manual Step-by-Step Alternative
## 1. Create Database Credentials (Local to Hetzner Only)
Inside `deploy/hetzner-pgvector/`, create `.env.postgres` (never commit this file):

```bash
cat <<'EOF' > .env.postgres
POSTGRES_DB=glennbot
POSTGRES_USER=glennbot
POSTGRES_PASSWORD=REPLACE_WITH_STRONG_32_CHAR_PASSWORD
POSTGRES_PORT=5432
EOF
chmod 600 .env.postgres
```

## 2. Start PostgreSQL 16 + `pgvector`
```bash
cd deploy/hetzner-pgvector
docker compose --env-file .env.postgres up -d
docker compose ps
```
> Security note: Port `5432` is bound strictly to `127.0.0.1`, so it is reachable only from inside your Hetzner server and never exposed to the public internet.

## 3. Migrate All Tables from Supabase
Make sure GlennBot has booted at least once after Step 1 so all 11 configs are backfilled into `glennbot_kv_state` in Supabase, then run:

```bash
export SUPABASE_DATABASE_URL="postgresql://postgres.<ref>:<supabase_pass>@<supabase_host>:5432/postgres"
export HETZNER_DATABASE_URL="postgresql://glennbot:<hetzner_pass>@127.0.0.1:5432/glennbot"
bash migrate_from_supabase.sh
```
Check the printed row counts for every `glennbot_*` table (including `glennbot_kv_state` and `apscheduler_jobs`).

## 4. Point GlennBot to Hetzner PostgreSQL
In your GlennBot `.env` on Hetzner, update `DATABASE_URL`:
```env
DATABASE_URL=postgresql://glennbot:<hetzner_pass>@127.0.0.1:5432/glennbot
```
*(If GlennBot itself runs inside a separate Docker container on the same Docker network, attach both containers to a shared network and use `glennbot-postgres:5432` instead of `127.0.0.1:5432`.)*

Restart GlennBot. On first boot it will automatically:
1. Enable `CREATE EXTENSION IF NOT EXISTS vector;` and the HNSW index on `glennbot_rag_chunks`.
2. Index `Script.xlsx` into `pgvector` using your existing `GEMINI_API_KEY` (and re-index only changed rows whenever you edit `Script.xlsx` in Google Drive or the Dashboard!).

## 5. Verify `pgvector` Hybrid RAG & Automated Backups
- Call `GET /api/rag/status` (signed in as Admin or with `X-API-Key`) to confirm `"pgvector_enabled": true` and `"indexed_chunks" > 0`.
- Optional: Schedule daily backups via `crontab -e`:
  ```cron
  30 3 * * * /path/to/repo/deploy/hetzner-pgvector/backup_postgres.sh >> /var/log/glennbot_pg_backup.log 2>&1
  ```
- Once verified for a few days, you can safely remove `CLOUDINARY_*` credentials from `.env` and pause/delete your Supabase project.
