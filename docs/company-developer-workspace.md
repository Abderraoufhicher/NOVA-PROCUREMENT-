# Company-owned NOVA Developer Workspace

Every Procurement company receives a private development workspace. Company users can submit a requested change and a declarative UI/module proposal, but the proposal remains inactive until the immutable company owner approves it. Approval and publication are one server-side transaction. Admin or FullAccess status alone does not grant approval authority.

New companies record the registering user as owner. Migration 0005 assigns existing companies to the earliest Admin account, preserving a stable owner identity independent of later role changes. Ownership transfer is intentionally not exposed through the ordinary developer API.

Requests, active UI configuration and audit events carry company_id. All operations are scoped to the authenticated user's company. Only the owner_user_id may approve or reject. Every request and decision is audited. Rejected or pending proposals never change the active configuration.

Supported declarative changes: reorder, relabel or hide existing navigation views; define company-owned custom modules with typed fields (text, number, date, boolean, select); set a constrained accent color and workspace logo text.

Security boundary: this release accepts validated declarative JSON manifests, not arbitrary executable code. Python, JavaScript, SQL and shell are rejected and never executed. A true company-specific source-code runtime requires a separate isolated worker, scoped capability tokens, quotas, test environment, artifact signing, rollback and security review. The current API is the approval and publication control plane for that future runtime.

API endpoints: GET /api/developer/ui-config; GET /api/developer/requests; POST /api/developer/requests; POST /api/developer/requests/{id}/approve; POST /api/developer/requests/{id}/reject; GET /api/developer/audits.

Custom module record API: GET /api/developer/modules/{module_key}/records, POST /api/developer/modules/{module_key}/records, DELETE /api/developer/modules/{module_key}/records/{record_id}. Records are validated against the published module schema and isolated by company_id.
