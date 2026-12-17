#!/usr/bin/env bash
# Restore a database backup created by deploy/backup.sh.
# Usage: deploy/restore.sh backups/nova-procurement-YYYYMMDD-HHMMSS.sql.gz
# DESTRUCTIVE: replaces current database contents. A safety backup of the
# current state is taken first unless SKIP_SAFETY_BACKUP=1.
set -euo pipefail
cd "$(dirname "$0")/.."

FILE="${1:?Usage: deploy/restore.sh <backup.sql.gz>}"
[ -f "$FILE" ] || { echo "Backup file not found: $FILE" >&2; exit 1; }

if [ -f "$FILE.sha256" ]; then
  echo "[restore] verifying checksum"
  sha256sum -c "$FILE.sha256"
fi

if [ -f .env ]; then set -a; # shellcheck disable=SC1091
  . ./.env; set +a; fi
DB="${POSTGRES_DB:-nova_procurement}"
USER_NAME="${POSTGRES_USER:-nova}"

if [ "${SKIP_SAFETY_BACKUP:-0}" != "1" ]; then
  echo "[restore] taking safety backup of current state first"
  deploy/backup.sh ./backups
fi

echo "[restore] stopping backend (database stays up)"
docker compose stop backend frontend proxy || true
docker compose up -d db

echo "[restore] restoring $FILE into '$DB'"
gunzip -c "$FILE" | docker compose exec -T db psql -U "$USER_NAME" -d "$DB" -v ON_ERROR_STOP=1

echo "[restore] starting stack"
docker compose up -d
echo "[restore] done. Verify: curl -fsS https://\${DOMAIN:-localhost}/health"
