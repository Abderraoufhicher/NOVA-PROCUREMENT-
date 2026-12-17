# Self-hosted — NOVA Procurement

Customer infrastructure, customer data. Requirements: Docker + Compose,
a domain pointing at the host (or `localhost` for trials).

```bash
deploy/install.sh procurement.example.com   # generates .env (chmod 600), builds, migrates, starts
```

Stack (`docker-compose.yml`): Caddy (TLS via ACME for real domains) →
frontend (static SPA) and backend (FastAPI, `/api/*`) → PostgreSQL 16
(named volume, never published). The frontend is built same-origin
(empty `VITE_API_BASE_URL`), so there is no CORS surface in production.

Operations: `deploy/backup.sh` (pg_dump + uploads, checksums, retention —
copy backups off-server and encrypt), `deploy/restore.sh`,
`deploy/upgrade.sh [ref]` (backup → build → migrate → health check),
`deploy/rollback.sh`. The installer generates `POSTGRES_PASSWORD`, `JWT_SECRET` and `LICENSE_SIGNING_SECRET` in `.env`; it also fills a missing legacy license secret without changing existing credentials. Never commit `.env`. Schema migrations run exactly once as an explicit step in `deploy/install.sh` and `deploy/upgrade.sh`, before the application containers are started. Backend container startup does not run migrations; this avoids concurrent migration attempts during restarts or scaling. For first-time setup, use the installer rather than starting the Compose stack directly. Never use `create_all()` against a live tenant database. Optional:
NOVA Identity SSO (`IDENTITY_*`) and SMTP (`SMTP_*`) — see
identity-integration.md and integrations.md. License expiry never locks
data (see data-ownership.md).
