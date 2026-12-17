# NOVA Cloud hosting — NOVA Procurement

Multi-tenant cloud mode: companies register a slug workspace
(`hosting_mode=cloud`), plan entitlements gate the `procurement`
entitlement, and tenant isolation is enforced per query. Provisioning,
DNS/TLS, email sending and subscription billing are platform/external
configuration; the backend exposes plan/entitlement state via
`GET /api/company` and `GET /api/license`. Subscription expiry never
locks company data: reads/exports keep working, writes stop only after
the grace period (`LICENSE_GRACE_DAYS`).
