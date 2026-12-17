# NOVA Procurement — Backend API contract

FastAPI + SQLAlchemy + Alembic. PostgreSQL-ready (`DATABASE_URL`), SQLite
for local/tests. All endpoints under `/api` unless noted; JSON; errors
`{"detail": "..."}`. Money and quantities are **Decimal, serialized as
strings** (e.g. `"total_amount": "2000.00"`, `"quantity": "6.000"`).
Auth: `Authorization: Bearer <token>`.

## Run / test
```bash
cd backend
pip install -r requirements-dev.txt
DATABASE_URL=sqlite:///./nova_procurement.db alembic upgrade head
uvicorn app.main:app --port 8000
python -m pytest tests -q
```
Env: `DATABASE_URL`, `JWT_SECRET`, `JWT_EXPIRE_MINUTES`, `CORS_ORIGINS`,
`APP_ENV`, `AUTH_RATE_LIMIT`, `MAX_UPLOAD_BYTES`, `LICENSE_SIGNING_SECRET`,
`LICENSE_GRACE_DAYS`, `IDENTITY_ISSUER/CLIENT_ID/AUDIENCE/CLIENT_SECRET/
JWKS_URL/REDIRECT_URIS`, `SMTP_HOST/PORT/FROM`. See root `.env.example`.

## Tenancy, roles, RBAC
Every domain row carries `company_id`; all queries are scoped to the
caller's company — cross-tenant access is **404** (IDOR-safe), cross-tenant
references in payloads are 422. Roles (canonical / label): `admin` Admin,
`full_access` FullAccess, `access` Access, `requester` Requester,
`approver` Approver, `purchaser` Purchaser, `auditor` Auditor. Labels are
accepted on input; responses carry `role` + `role_label`. Server-side
enforcement: Admin manages users/company/license; FullAccess writes all
domain data; Purchaser runs buying operations (partners, products,
catalogs, tenders, orders, receivings, AP, inventory); Approver approves/
rejects and evaluates suppliers; Access manages organization/projects and
reads most data; Requester creates purchase requests and sees **only their
own** requests/tasks/messages, never AP money or supplier evaluations;
Auditor is read-only (incl. audit logs). Registering creates a company +
Admin. Plans/entitlements: `procurement` entitlement required; license
expiry never locks data (writes stop only after grace).

## Auth
- `POST /api/auth/register` `{email,password,company_name,slug?,hosting_mode:cloud|self_hosted,plan?,currency?,country?,timezone?,settings?}` → 201 `{token,user,company}`
- `POST /api/auth/login` `{email,password}` → `{token,user,company}`
- `GET|PATCH /api/me` (also `/api/auth/me`), `POST /api/auth/change-password`
- NOVA Identity OIDC relying party, client `nova-procurement`, PKCE S256:
  `GET /api/auth/sso/config?redirect_uri=` (allowlist-enforced; returns
  authorize URL + verifier/state/nonce), `POST /api/auth/sso/callback`
  `{code,code_verifier,redirect_uri,state,nonce}` — RS256 ID/access tokens
  validated against JWKS (iss/aud/exp/nonce/signature). **New SSO users are
  pending with no company and no role — a central account alone grants no
  access**; an Admin assigns company+role via `POST /api/users/{id}/assign`.
  Verified-email match links to an existing local user. Identity outage →
  503; local sessions/login keep working. `POST /api/auth/sso/logout`
  revokes the refresh token when configured.
- `GET /health`, `GET /ready`, `GET /api/health`, `GET /api/config`
  (roles, resources, statuses/tabs, plans, identity config, product
  catalog entry for platform registration — external configuration).

## Company / users / invites / audit
`GET|PATCH /api/company` (PATCH Admin), `GET /api/license`,
`POST /api/license/validate|activate` (offline HMAC-signed license),
`GET|POST /api/users`, `GET /api/users/pending`,
`POST /api/users/{id}/assign`, `PATCH|DELETE /api/users/{id}` (Admin),
`POST /api/team-invites` = `POST /api/user-invites` (token shown once,
hash stored, 7-day expiry), `POST /api/{team,user}-invites/{id}/accept`,
`GET /api/audit-logs` (Admin/FullAccess/Auditor), `GET /api/search?q=`
(tenant- and RBAC-scoped).

## Generic tenant resources
`GET|POST /api/resources/{resource}`, `GET|PATCH|DELETE
/api/resources/{resource}/{id}` — resource names accept hyphens or
underscores; list supports `q`/`search`, `status`, `limit`, `offset` and
returns `{resource,items,count,total}`. Create supports `idempotency_key`
(unique per company). Common columns: `status,code,name,title,description,
currency,stage,amount,total_amount,paid_amount,quantity,unit_price,
parent_id,reference_id,assigned_user_id`; all other fields are stored and
returned as-is (references like `supplier_id`, `department_id`,
`product_id` are tenant-validated). `items:[{product_id?,name,quantity,
unit_price}]` are normalized with computed `line_total` and
`total_amount`.

Resources: branches, departments, cost-centers, partners, partner-contacts, roles, user-groups, approvals, project-spends, purchase-request-items, purchase-order-items, catalog-items,
contracts, tenders, tender-bids, tender-templates, tasks, products,
product-groups, purchase-catalog, supplier-catalogs, projects,
project-estimates, fixed-assets, warehouses, stock-items, stock-transfers,
stock-writeoffs, inventorizations, documents, messages, tags, groups,
delivery-addresses, resources, module-field-settings, user-invites,
evaluation-criteria, supplier-evaluations (score averaged from
`criteria_scores`), purchase-requests, purchase-orders, receivings,
purchase-returns, goods-receipts, supplier-invoices, invoice-returns,
payments, price-history, notifications.

## Purchase requests
Statuses/tabs: `draft, submitted, incoming, approval, approved, rejected,
archive` (+ `converted`, `cancelled`). 
- `GET /api/purchase-requests?tab=&status=&q=&department_id=&project_id=&cost_center_id=&group_id=&requester_id=&assigned_user_id=&date_from=&date_to=` → `{items,count,total,tab_counts}` (Requester: own only; incoming = awaiting action by others)
- `POST /api/purchase-requests` (`submit:true` to submit immediately), `GET|PATCH|DELETE /api/purchase-requests/{id}`
- `POST .../{id}/submit|approve|reject|archive|restore|cancel` — approve/reject: Approver/Admin/FullAccess, never own request (except Admin/FullAccess), assigned approver enforced; reject takes `reason`.
- `POST .../{id}/assign-purchaser` `{purchaser_id}` (role must be Purchaser/Admin/FullAccess), `POST .../{id}/assign-approver`
- `GET|POST .../{id}/items`, `DELETE .../{id}/items/{index}` (totals recomputed)
- `GET .../{id}/history`, `GET|POST .../{id}/messages`, `GET|POST .../{id}/documents`
- `POST .../{id}/convert-to-po` (alias `convert-to-order`) `{supplier_id?,warehouse_id?,status?}` and `POST .../{id}/convert-to-tender` — approved only, once only (409 on repeat), Purchaser/Admin/FullAccess; request becomes `converted` with `converted_purchase_order_id`/`converted_tender_id`.

## Purchase orders, receivings, returns
Statuses: `cart, draft, active, partially_received, received, archive, cancelled`.
- `GET /api/purchase-orders?tab=cart|draft|active|archive&status=&supplier_id=&q=`, `POST`, `GET|PATCH|DELETE /api/purchase-orders/{id}`
- `POST .../{id}/activate|archive|cancel|restore`
- `POST .../{id}/items` (alias `.../cart/items`) — same product+price merges quantities (cart behaviour)
- `POST .../{id}/receivings` `{items:[{product_id|item_index|name,quantity}],warehouse_id?,date?}` — **partial receiving** supported; over-receiving 422; updates item `received_quantity`, PO status, stock, price history; creates a receiving + goods receipt (GRN). Empty `items` receives everything outstanding. `GET .../{id}/receivings`
- `POST .../{id}/returns` — bounded by received-not-returned; decrements stock. `GET .../{id}/returns`
- Order payloads carry `ordered/received/returned/outstanding_quantity`.

## Accounts payable
- `GET /api/accounts-payable[/invoices]?status=&supplier_id=&overdue=true` → totals outstanding/paid
- `POST /api/accounts-payable/invoices` — items copied from `purchase_order_id` or `goods_receipt_id` when omitted; `GET .../invoices/{id}` with `balance`
- `POST .../invoices/{id}/pay` `{amount?,method?,reference?,date?}` — partial payments; overpayment 422; creates a payment receipt (PAY); status `open → partially_paid → paid`
- `POST .../invoices/{id}/returns` `{amount|items,reason}` — credit note reducing balance
- `GET|POST /api/accounts-payable/goods-receipts`, `GET /api/accounts-payable/receipts` (= `/payments`), `GET /api/accounts-payable/returns`

## Inventory
- `GET /api/inventory[/stock]?warehouse_id=&below_min=true` → quantity, min/max, `below_min`/`above_max`, stock value
- `GET /api/inventory/price-history?product_id=&supplier_id=` → entries + min/max/average/latest/change %
- `POST /api/inventory/transfers` `{from_warehouse_id,to_warehouse_id,items}` (insufficient stock 422), `POST /api/inventory/writeoffs`, `POST /api/inventory/inventorizations` `{warehouse_id,items:[{product_id,counted_quantity}]}` → variances

## Dashboard & analytics
`GET /api/dashboard` — request/order counts by status and tab, approval
queue (+items), purchaser queue, open orders, values, AP outstanding,
overdue invoices, open tenders, contracts expiring ≤30d, below-min stock,
stock value, open tasks (money fields null without money access).
`GET /api/analytics/{report}` (alias `/api/reports/{report}`),
`?format=json|csv&date_from=&date_to=&days=` — reports: `period, product,
department, group, cost-center, project, supplier, supplier-kpi, tender,
employee, requester, expiry, older-vs-newer, status`. Supplier-KPI:
orders/value, invoiced/paid/outstanding, fulfilment %, evaluation average.
Expiry: contracts/documents/assets/products/catalogs/tenders expiring
within `days` (default 90) incl. already-expired. Older-vs-newer compares
the last `days` window with the preceding equal window.

## CSV import
`POST /api/import/{partners|products|purchase-requests|requests|purchase-orders|orders}`
— multipart `file`, raw `text/csv` body, or JSON `{"csv": "..."}`.
Header row required; `external_ref` makes re-import **idempotent**
(existing rows skipped). Requests/orders accept
`item_name,quantity,unit_price,product_id` for a single line item.
Response: `{target,resource,created,skipped,errors:[{row,error}],created_ids}`.

## Documents & notifications
`POST /api/documents/upload` (multipart; extension allowlist, size limit,
SHA-256 stored; optional `purchase_request_id/purchase_order_id/partner_id/
contract_id`), `GET /api/documents/{id}/download` (tenant-scoped,
integrity-checked). Notifications are records; `POST /api/notifications/mark-all-read` marks
the caller's notifications read (non-admin users only affect records
assigned to or created by themselves). `POST /api/notifications/{id}/send`
uses the SMTP adapter — unconfigured SMTP reports
`email_sent:false, email_status:"unconfigured"`; nothing is claimed sent.
Local JWT logout is client-side (token removal); SSO token revocation uses
`POST /api/auth/sso/logout` when an Identity refresh token is available.


## Production schema and data safety

The application never runs SQLAlchemy `create_all()` during startup. Apply schema changes with `alembic upgrade head` before starting the service; the backend Docker image runs this migration step. Production startup fails closed unless `JWT_SECRET` and `LICENSE_SIGNING_SECRET` are strong non-default values (at least 32 characters) and `CORS_ORIGINS` is an explicit allowlist. Migration downgrades intentionally do not drop tenant tables or company data. The owner XLSX import script is rollback-only by default; pass `--commit` only after reviewing its report.
