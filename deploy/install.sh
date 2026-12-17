#!/usr/bin/env bash
# First-time self-hosted install helper.
# Usage: deploy/install.sh [domain]
# Creates .env with generated secrets (if absent), builds, migrates, starts.
set -euo pipefail
cd "$(dirname "$0")/.."

DOMAIN="${1:-localhost}"
if [ ! -f .env ]; then
  echo "[install] generating .env for domain '$DOMAIN'"
  gen() { openssl rand -hex 32; }
  PG_PASS="$(gen)"
  cat > .env <<ENV
DOMAIN=$DOMAIN
ACME_EMAIL=
POSTGRES_DB=nova_procurement
POSTGRES_USER=nova
POSTGRES_PASSWORD=$PG_PASS
JWT_SECRET=$(gen)
APP_ENV=production
CORS_ORIGINS=https://$DOMAIN
IDENTITY_ISSUER=
IDENTITY_CLIENT_ID=nova-procurement
IDENTITY_AUDIENCE=nova-procurement
IDENTITY_CLIENT_SECRET=
IDENTITY_REDIRECT_URIS=https://$DOMAIN/#/auth/sso/callback
LICENSE_SIGNING_SECRET=$(gen)
ENV
  chmod 600 .env
  echo "[install] .env written (chmod 600). Back it up somewhere safe and private."
else
  echo "[install] .env already exists; leaving it untouched"
fi

# Upgrade older .env files that predate the mandatory license-signing secret.
if ! grep -q '^LICENSE_SIGNING_SECRET=.' .env; then
  sed -i '/^LICENSE_SIGNING_SECRET=/d' .env
  echo "LICENSE_SIGNING_SECRET=$(openssl rand -hex 32)" >> .env
  chmod 600 .env
  echo "[install] generated missing LICENSE_SIGNING_SECRET without changing existing credentials"
fi

echo "[install] building images"
docker compose build
echo "[install] starting database and applying migrations"
docker compose up -d db
docker compose run --rm backend alembic upgrade head
echo "[install] starting full stack"
docker compose up -d
docker compose ps
echo "[install] open https://$DOMAIN (or http://$DOMAIN for localhost trials),"
echo "[install] register your company and choose 'Self-hosted' as the hosting mode."
echo "[install] then schedule backups: see deploy/backup.sh header."
