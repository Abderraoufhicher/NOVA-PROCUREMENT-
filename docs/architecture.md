# Architecture — NOVA Procurement

Independent procurement SaaS in the NOVA family (not an ERP module; own
database, RBAC and tenant isolation). FastAPI + SQLAlchemy + Alembic
backend (PostgreSQL in production, SQLite for tests), React SPA frontend,
Caddy reverse proxy in the self-hosted stack.

- Tenancy: every domain row carries `company_id`; every query is scoped to
  the caller's company. Cross-tenant access returns 404; cross-tenant
  references in payloads are rejected with 422. Company workspaces use
  unique slugs.
- Domain resources are real per-resource tables sharing a tenant-scoped
  shape: Decimal money/quantity columns plus a JSON `data` column for
  resource-specific attributes, merged on serialization. Line items live in
  `data.items` with Decimal-string quantities/prices and computed totals.
- Workflows are explicit endpoints (purchase-request approval/conversion,
  order receivings/returns, AP payments, inventory movements) that
  validate state transitions, write audit logs and history entries, and
  update stock/price-history atomically in one transaction.
- RBAC is enforced server-side (Admin/FullAccess/Access/Requester/
  Approver/Purchaser/Auditor); hiding frontend controls is not security.
  Requesters additionally have row-level scope on their own requests.
- Auth: local email/password (PBKDF2) issuing HS256 session tokens, plus
  NOVA Identity OIDC relying party (see identity-integration.md).
- Hosting: NOVA Cloud (multi-tenant) or customer self-hosted
  (Docker/PostgreSQL). Self-hosted data stays on customer infrastructure.
  License/subscription expiry never deletes or locks data.
