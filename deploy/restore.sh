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

BACKUP_DIR="$(cd "$(dirname "$FILE")" && pwd)"
FILE="$BACKUP_DIR/$(basename "$FILE")"
if [ -f "$FILE.sha256" ]; then
  echo "[restore] verifying database checksum"
  (cd "$BACKUP_DIR" && sha256sum -c "$(basename "$FILE").sha256")
else
  echo "[restore] WARNING: no database checksum sidecar; integrity is not independently verified." >&2
fi
gzip -t "$FILE"

BASE="$(basename "$FILE")"
STAMP="${BASE#nova-procurement-}"
STAMP="${STAMP%.sql.gz}"
UPLOADS="$BACKUP_DIR/uploads-$STAMP.tar.gz"
RESTORE_UPLOADS="${RESTORE_UPLOADS:-1}"
STRIP_COMPONENTS=0
if [ "$RESTORE_UPLOADS" = "1" ]; then
  [ -f "$UPLOADS" ] || { echo "Matching uploads archive not found: $UPLOADS (set RESTORE_UPLOADS=0 only for an intentional database-only restore)" >&2; exit 1; }
  if [ -f "$UPLOADS.sha256" ]; then
    echo "[restore] verifying uploads checksum"
    (cd "$BACKUP_DIR" && sha256sum -c "$(basename "$UPLOADS").sha256")
  else
    echo "[restore] WARNING: no uploads checksum sidecar; integrity is not independently verified." >&2
  fi
  tar -tzf "$UPLOADS" >/dev/null
  if ! tar -tvzf "$UPLOADS" | awk 'substr($0,1,1) !~ /^[-d]$/ { bad=1 } END { exit bad }'; then
    echo "Uploads archive contains links or special files; refusing unsafe extraction." >&2
    exit 1
  fi
  FIRST_ENTRY="$(tar -tzf "$UPLOADS" | sed -n '1p')"
  [ -n "$FIRST_ENTRY" ] || { echo "Uploads archive is empty; refusing restore." >&2; exit 1; }
  case "$FIRST_ENTRY" in uploads|uploads/*) STRIP_COMPONENTS=1 ;; esac
  while IFS= read -r ENTRY; do
    case "$ENTRY" in
      /*) echo "Unsafe absolute path in uploads archive: $ENTRY" >&2; exit 1 ;;
    esac
    case "/$ENTRY/" in
      */../*) echo "Unsafe parent traversal in uploads archive: $ENTRY" >&2; exit 1 ;;
    esac
  done < <(tar -tzf "$UPLOADS")
fi

if [ -f .env ]; then set -a; # shellcheck disable=SC1091
  . ./.env
  set +a
fi
DB="${POSTGRES_DB:-nova_procurement}"
USER_NAME="${POSTGRES_USER:-nova}"
HELPER="$(pwd)/deploy/restore-uploads.sh"
[ -f "$HELPER" ] || { echo "[restore] missing helper: $HELPER" >&2; exit 1; }

if [ "${SKIP_SAFETY_BACKUP:-0}" != "1" ]; then
  echo "[restore] taking verified safety backup of current state"
  deploy/backup.sh ./backups
fi

echo "[restore] stopping application services"
docker compose stop backend frontend proxy
docker compose up -d db

run_upload_helper() {
  docker compose run --rm -T --no-deps \
    -v "$BACKUP_DIR:/backup:ro" \
    -v "$HELPER:/restore-uploads.sh:ro" \
    --entrypoint sh backend /restore-uploads.sh "$@"
}

STAGED=0
DB_RESTORED=0
UPLOADS_COMMITTED=0
cleanup_on_exit() {
  status=$?
  trap - EXIT INT TERM
  if [ "$STAGED" = "1" ] && [ "$DB_RESTORED" = "0" ] && [ "$UPLOADS_COMMITTED" = "0" ]; then
    echo "[restore] database restore did not complete; removing unused staged uploads"
    run_upload_helper cleanup || echo "[restore] WARNING: staging cleanup failed; inspect uploads volume before retrying." >&2
  elif [ "$DB_RESTORED" = "1" ] && [ "$UPLOADS_COMMITTED" = "0" ]; then
    echo "[restore] WARNING: database was restored but uploads were not committed. Keep services stopped and recover using the verified safety backup." >&2
  fi
  exit "$status"
}
trap cleanup_on_exit EXIT INT TERM

if [ "$RESTORE_UPLOADS" = "1" ]; then
  echo "[restore] extracting and validating uploads into staging BEFORE changing the database"
  STAGED=1
  run_upload_helper stage "$(basename "$UPLOADS")" "$STRIP_COMPONENTS"
fi

echo "[restore] restoring database into '$DB'"
gunzip -c "$FILE" | docker compose exec -T db psql -U "$USER_NAME" -d "$DB" -v ON_ERROR_STOP=1
DB_RESTORED=1

if [ "$RESTORE_UPLOADS" = "1" ]; then
  echo "[restore] committing staged uploads while retaining rollback copy until complete"
  run_upload_helper commit
  UPLOADS_COMMITTED=1
fi

echo "[restore] starting stack"
docker compose up -d
trap - EXIT INT TERM
echo "[restore] restore command completed; verify application health and business data before reopening access."
