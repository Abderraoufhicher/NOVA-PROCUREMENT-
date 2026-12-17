#!/usr/bin/env bash
# Roll back to the revision recorded by deploy/upgrade.sh
# (backups/last-known-good.ref), or an explicit ref argument.
# Usage: deploy/rollback.sh [git-ref] [backup.sql.gz]
# Code rollback does NOT undo database migrations automatically: if the
# failed upgrade migrated the schema, pass the pre-upgrade backup file as
# the second argument to restore data as well.
set -euo pipefail
cd "$(dirname "$0")/.."

REF="${1:-}"
BACKUP_FILE="${2:-}"
if [ -z "$REF" ] && [ -f backups/last-known-good.ref ]; then
  REF="$(cat backups/last-known-good.ref)"
fi
[ -n "$REF" ] || { echo "No rollback ref given and backups/last-known-good.ref not found." >&2; exit 1; }

echo "[rollback] safety backup of current (failed) state"
deploy/backup.sh ./backups || echo "[rollback] WARNING: safety backup failed; continuing"

echo "[rollback] checking out $REF"
git checkout "$REF"

if [ -n "$BACKUP_FILE" ]; then
  echo "[rollback] restoring database from $BACKUP_FILE"
  SKIP_SAFETY_BACKUP=1 deploy/restore.sh "$BACKUP_FILE"
fi

echo "[rollback] rebuilding and restarting"
docker compose build
docker compose up -d

echo "[rollback] waiting for backend health"
for i in $(seq 1 30); do
  if docker compose exec -T backend python -c \
      "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)" 2>/dev/null; then
    echo "[rollback] healthy. Now running $REF"
    docker compose ps
    exit 0
  fi
  sleep 4
done
echo "[rollback] ERROR: backend still unhealthy. Inspect: docker compose logs backend db" >&2
exit 1
