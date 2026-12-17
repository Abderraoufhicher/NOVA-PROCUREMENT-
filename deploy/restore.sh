#!/usr/bin/env bash
# Restore a matching database + uploads backup created by deploy/backup.sh.
# Usage: deploy/restore.sh backups/nova-procurement-YYYYMMDD-HHMMSS.sql.gz
# DESTRUCTIVE: replaces current database and uploads contents.
set -euo pipefail
cd "$(dirname "$0")/.."

FILE="${1:?Usage: deploy/restore.sh <backup.sql.gz>}"
[ -f "$FILE" ] || { echo "Backup file not found: $FILE" >&2; exit 1; }
case "$FILE" in
  *nova-procurement-*.sql.gz) ;;
  *) echo "Unrecognized backup filename; expected nova-procurement-*.sql.gz" >&2; exit 1 ;;
esac

if [ -f "$FILE.sha256" ]; then
  echo "[restore] verifying database checksum"
  sha256sum -c "$FILE.sha256"
else
  echo "[restore] WARNING: no database checksum sidecar; integrity is not independently verified." >&2
fi
gzip -t "$FILE"

BASE="$(basename "$FILE")"
STAMP="${BASE#nova-procurement-}"
STAMP="${STAMP%.sql.gz}"
UPLOADS="$(dirname "$FILE")/uploads-$STAMP.tar.gz"
RESTORE_UPLOADS="${RESTORE_UPLOADS:-1}"
if [ "$RESTORE_UPLOADS" = "1" ]; then
  [ -f "$UPLOADS" ] || { echo "Matching uploads archive not found: $UPLOADS (set RESTORE_UPLOADS=0 only for an intentional database-only restore)" >&2; exit 1; }
  if [ -f "$UPLOADS.sha256" ]; then
    echo "[restore] verifying uploads checksum"
    sha256sum -c "$UPLOADS.sha256"
  else
    echo "[restore] WARNING: no uploads checksum sidecar; integrity is not independently verified." >&2
  fi
  tar -tzf "$UPLOADS" >/dev/null
  FIRST_ENTRY="$(tar -tzf "$UPLOADS" | sed -n '1p')"
  [ -n "$FIRST_ENTRY" ] || { echo "Uploads archive is empty; refusing restore." >&2; exit 1; }
  STRIP_COMPONENTS=0
  case "$FIRST_ENTRY" in
    uploads|uploads/*) STRIP_COMPONENTS=1 ;;
  esac
fi

if [ -f .env ]; then set -a; # shellcheck disable=SC1091
  . ./.env
  set +a
fi
DB="${POSTGRES_DB:-nova_procurement}"
USER_NAME="${POSTGRES_USER:-nova}"

if [ "${SKIP_SAFETY_BACKUP:-0}" != "1" ]; then
  echo "[restore] taking verified safety backup of current state"
  deploy/backup.sh ./backups
fi

echo "[restore] stopping application services"
docker compose stop backend frontend proxy || true
docker compose up -d db

echo "[restore] restoring database into '$DB'"
gunzip -c "$FILE" | docker compose exec -T db psql -U "$USER_NAME" -d "$DB" -v ON_ERROR_STOP=1

if [ "$RESTORE_UPLOADS" = "1" ]; then
  echo "[restore] replacing uploads volume contents"
  docker compose run --rm -T --no-deps \
    -v "$(cd "$(dirname "$UPLOADS")" && pwd):/backup:ro" \
    --entrypoint sh backend -c \
    "find /app/uploads -mindepth 1 -maxdepth 1 -exec rm -rf -- {} + && tar -xzf '/backup/$(basename "$UPLOADS")' -C /app/uploads --no-same-owner ${STRIP_COMPONENTS:+}"
  if [ "$STRIP_COMPONENTS" = "1" ]; then
    # Legacy archives contain a leading uploads/ directory; extract with one component stripped.
    docker compose run --rm -T --no-deps \
      -v "$(cd "$(dirname "$UPLOADS")" && pwd):/backup:ro" \
      --entrypoint sh backend -c "find /app/uploads -mindepth 1 -maxdepth 1 -exec rm -rf -- {} + && tar -xzf '/backup/$(basename "$UPLOADS")' -C /app/uploads --no-same-owner --strip-components=1"
  fi
fi

echo "[restore] starting stack"
docker compose up -d
echo "[restore] restore command completed; verify application health and business data before reopening access."
