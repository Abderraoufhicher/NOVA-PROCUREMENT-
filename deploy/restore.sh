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
  (cd "$(dirname "$FILE")" && sha256sum -c "$(basename "$FILE").sha256")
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
    (cd "$(dirname "$UPLOADS")" && sha256sum -c "$(basename "$UPLOADS").sha256")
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
  STRIP_COMPONENTS=0
  case "$FIRST_ENTRY" in
    uploads|uploads/*) STRIP_COMPONENTS=1 ;;
  esac
  # Reject absolute paths and parent traversal before any extraction.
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
  echo "[restore] staging and validating uploads before replacing current files"
  docker compose run --rm -T --no-deps \
    -v "$(cd "$(dirname "$UPLOADS")" && pwd):/backup:ro" \
    --entrypoint sh backend -c '
      set -eu
      ARCHIVE="/backup/'"$(basename "$UPLOADS")"'"
      ROOT=/app/uploads
      STAGE="$ROOT/.nova-restore-stage"
      OLD="$ROOT/.nova-restore-old"
      PHASE=0
      rollback_uploads() {
        status=$?
        if [ "$PHASE" = "2" ]; then
          echo "[restore] upload replacement failed; rolling back previous files" >&2
          for item in "$ROOT"/* "$ROOT"/.[!.]* "$ROOT"/..?*; do
            [ -e "$item" ] || [ -L "$item" ] || continue
            case "$item" in "$STAGE"|"$OLD") continue ;; esac
            rm -rf -- "$item"
          done
        fi
        for item in "$OLD"/* "$OLD"/.[!.]* "$OLD"/..?*; do
          [ -e "$item" ] || [ -L "$item" ] || continue
          mv -- "$item" "$ROOT"/
        done
        rm -rf -- "$STAGE" "$OLD"
        exit "$status"
      }
      rm -rf -- "$STAGE" "$OLD"
      mkdir -p "$STAGE" "$OLD"
      trap rollback_uploads EXIT
      tar -xzf "$ARCHIVE" -C "$STAGE" --no-same-owner --no-same-permissions '"$( [ "$STRIP_COMPONENTS" = "1" ] && printf '%s' '--strip-components=1' )"'
      # Keep the previous tree until every staged entry has been moved successfully.
      for item in "$ROOT"/* "$ROOT"/.[!.]* "$ROOT"/..?*; do
        [ -e "$item" ] || [ -L "$item" ] || continue
        case "$item" in "$STAGE"|"$OLD") continue ;; esac
        mv -- "$item" "$OLD"/
      done
      PHASE=2
      for item in "$STAGE"/* "$STAGE"/.[!.]* "$STAGE"/..?*; do
        [ -e "$item" ] || [ -L "$item" ] || continue
        mv -- "$item" "$ROOT"/
      done
      PHASE=0
      rm -rf -- "$STAGE" "$OLD"
      trap - EXIT
    '
fi

echo "[restore] starting stack"
docker compose up -d
echo "[restore] restore command completed; verify application health and business data before reopening access."
