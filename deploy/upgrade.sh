#!/usr/bin/env bash
# Upgrade NOVA Procurement in place.
# Usage: deploy/upgrade.sh [git-ref]
# Takes a backup, records the current version for rollback, pulls/builds,
# applies database migrations, restarts, and health-checks the result.
set -euo pipefail
cd "$(dirname "$0")/.."

REF="${1:-}"
mkdir -p backups
if git rev-parse HEAD >/dev/null 2>&1; then
  git rev-parse HEAD > backups/last-known-good.ref
  echo "[upgrade] recorded current revision $(cat backups/last-known-good.ref)"
fi

echo "[upgrade] pre-upgrade backup"
deploy/backup.sh ./backups

if [ -n "$REF" ]; then
  echo "[upgrade] checking out $REF"
  git fetch --tags origin || true
  git checkout "$REF"
elif git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  echo "[upgrade] pulling latest"
  git pull --ff-only || { echo "[upgrade] ERROR: git pull failed; aborting before build or migration." >&2; exit 1; }
fi

echo "[upgrade] building images"
docker compose build

echo "[upgrade] applying database migrations"
docker compose up -d db
docker compose run --rm backend alembic upgrade head

echo "[upgrade] restarting stack"
docker compose up -d

echo "[upgrade] waiting for backend health"
for i in $(seq 1 30); do
  if docker compose exec -T backend python -c \
      "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)" 2>/dev/null; then
    echo "[upgrade] healthy after ${i} checks"
    docker compose ps
    exit 0
  fi
  sleep 4
done
echo "[upgrade] ERROR: backend did not become healthy. See: docker compose logs backend" >&2
echo "[upgrade] Roll back with: deploy/rollback.sh" >&2
exit 1
