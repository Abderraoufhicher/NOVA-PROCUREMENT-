# Owner export import

`scripts/import_owner_exports.py` imports the owner's XLSX exports
(Partners, Inventory, Products_Suppliers, Products_Locations,
Products_MinMax_Stocks, PurchaseRequests, PurchaseOrders,
Warehouse_Products, Warehouse_Transfers) into the correct NOVA Procurement
sections. It is idempotent (deterministic natural-reference keys; re-running
creates no duplicates), preserves every source column verbatim in
`data.source_row`, groups request/order/transfer item rows by their document
number, merges min/max stock into matching warehouse stock rows, and prints a
JSON report with per-file row counts, per-section created/updated counts,
skips and warnings.

```bash
DATABASE_URL=postgresql+psycopg://user:pass@host/nova_procurement \
python scripts/import_owner_exports.py --dir /path/to/exports \
    --company-name "My Company" --company-slug my-company \
    --admin-email owner@example.com --report import-report.json
```

Notes: the request/order exports contain no status column, so requests are
imported as `submitted` and orders as `active`, with quantities, dates and
amounts preserved exactly; supplier invoices are derived from the invoice
number/date fields present on order lines. Run Alembic migrations first on a
production database (`alembic upgrade head` in `backend/`).
