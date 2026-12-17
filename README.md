# NOVA Procurement

Independent procurement SaaS (part of the NOVA family; not an ERP module).
Multi-tenant companies with slug workspaces, cloud or self-hosted,
NOVA Identity SSO (client `nova-procurement`) plus local login, 7-role
server-side RBAC (Admin / FullAccess / Access / Requester / Approver /
Purchaser / Auditor), and real domain logic: organization (branches,
departments, cost centers, groups), partners & contacts, contracts,
tenders/bids/templates, products & purchase/supplier catalogs, projects &
estimates, fixed assets, warehouses & inventory (stock items with min/max,
transfers, write-offs, stock counts, price history), purchase requests
(draft/submitted/incoming/approval/approved/rejected/archive tabs, items,
approval, purchaser assignment, conversion to purchase order or tender,
history/messages/documents), purchase orders (cart/draft/active/archive,
partial receivings, returns), accounts payable (supplier invoices, credit
returns, goods receipts, payment receipts), supplier evaluation criteria &
evaluations, tasks, documents with SHA-256 integrity, messages, tags,
delivery addresses, module field settings, user invites, dashboard
KPIs/queues, analytics (period/product/department/group/cost-center/
project/supplier-KPI/tender/employee/requester/expiry/older-vs-newer,
JSON + CSV) and idempotent CSV import (partners/products/requests/orders).

- `backend/` — FastAPI + SQLAlchemy + Alembic API (PostgreSQL-ready,
  SQLite for tests). **API contract: `backend/README.md`.**
- `frontend/` — web SPA (built against the backend contract).
- `docs/` — architecture, identity-integration, cloud, self-hosted,
  security, data-ownership, integrations.
- `docker-compose.yml` + `deploy/` — self-hosted stack (Caddy → frontend/
  backend → PostgreSQL) with install/backup/restore/upgrade/rollback.

Quick start (backend): see `backend/README.md`.
Self-hosted: `deploy/install.sh <domain>` — see `docs/self-hosted.md`.

License/subscription expiry never locks company data: reads and exports
keep working; only writes stop after the grace period.
