# Security — NOVA Procurement

- Tenant isolation: `company_id` on every domain row, all queries scoped
  to the caller's company, cross-tenant access 404, cross-tenant
  references 422, tenant-scoped search/downloads.
- RBAC server-side across APIs, reports/exports and workflows:
  Admin (users/company/license), FullAccess (all domain writes), Access
  (organization/projects), Requester (own requests only, no AP money),
  Approver (approve/reject, supplier evaluation), Purchaser (buying
  operations), Auditor (read-only). Approval separation: approvers cannot
  approve their own requests.
- Auth: PBKDF2-HMAC-SHA256 password hashing, HS256 session tokens,
  auth rate limiting, invite tokens stored only as SHA-256 hashes and
  shown once. Identity SSO: PKCE S256, redirect allowlist, RS256/JWKS
  validation, pending-no-grant provisioning.
- Money/quantities are Decimal end-to-end, serialized as strings.
- Documents: extension allowlist, size limit, SHA-256 integrity check on
  download. Audit log for creates/updates/deletes/workflow actions.
- Secrets come from environment only; `.env` is never committed. No
  payment, email or government submission is performed without external
  configuration — adapters report `unconfigured` honestly.
