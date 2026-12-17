#!/bin/sh
# Internal helper invoked by deploy/restore.sh inside the backend container.
set -eu
MODE="${1:?mode required}"
ROOT=/app/uploads
STAGE="$ROOT/.nova-restore-stage"
OLD="$ROOT/.nova-restore-old"

case "$MODE" in
  stage)
    ARCHIVE="${2:?archive filename required}"
    STRIP="${3:-0}"
    [ ! -e "$STAGE" ] && [ ! -e "$OLD" ] || {
      echo "[restore] stale staging/rollback directory exists; inspect $ROOT before retrying" >&2
      exit 1
    }
    mkdir -p "$STAGE"
    if [ "$STRIP" = "1" ]; then
      tar -xzf "/backup/$ARCHIVE" -C "$STAGE" --no-same-owner --no-same-permissions --strip-components=1
    else
      tar -xzf "/backup/$ARCHIVE" -C "$STAGE" --no-same-owner --no-same-permissions
    fi
    [ -d "$STAGE" ] || { echo "[restore] staging failed" >&2; exit 1; }
    ;;
  cleanup)
    [ ! -e "$OLD" ] || { echo "[restore] rollback directory exists; refusing cleanup" >&2; exit 1; }
    rm -rf "$STAGE"
    ;;
  commit)
    [ -d "$STAGE" ] || { echo "[restore] staged uploads are missing" >&2; exit 1; }
    [ ! -e "$OLD" ] || { echo "[restore] rollback directory already exists" >&2; exit 1; }
    mkdir "$OLD"
    PHASE=1
    rollback() {
      status=$?
      trap - EXIT HUP INT TERM
      set +e
      if [ "$PHASE" = "2" ]; then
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
      rm -rf "$STAGE" "$OLD"
      exit "$status"
    }
    trap rollback EXIT HUP INT TERM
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
    trap - EXIT HUP INT TERM
    rm -rf "$STAGE" "$OLD" || echo "[restore] WARNING: restored uploads but could not remove rollback staging directories" >&2
    ;;
  *)
    echo "unknown mode: $MODE" >&2
    exit 2
    ;;
esac
