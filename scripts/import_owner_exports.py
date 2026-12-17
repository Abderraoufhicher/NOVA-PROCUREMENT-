#!/usr/bin/env python3
"""Import owner's ViaCorex-style XLSX exports into NOVA Procurement precisely.

Idempotent: every imported row carries a deterministic idempotency_key derived
from its natural/external reference, so re-running updates nothing twice.
Every source column is preserved verbatim in data["source_row"] (dates ISO,
numbers as strings) in addition to the mapped typed fields, so no column is
lost. Values are never invented: referenced master data (warehouses, cost
centers, projects, resources, ledger accounts, groups, tags) is created by
name only, exactly as named in the exports.

Usage:
  DATABASE_URL=sqlite:///./nova-procurement.db \
  python scripts/import_owner_exports.py --dir ~/workspace/user/files \
      --company-name "My Company" --company-slug my-company \
      --admin-email owner@example.com [--commit] [--report import-report.json]
"""
import argparse, collections, hashlib, json, os, re, sys
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))
os.environ.setdefault("DATABASE_URL", "sqlite:///./nova-procurement.db")

import openpyxl  # noqa: E402
from app.db import SessionLocal  # noqa: E402
from app.models import Company, User, RESOURCE_MODELS  # noqa: E402

REPORT = {"files": {}, "sections": collections.Counter(), "created": collections.Counter(),
          "updated": collections.Counter(), "skipped": [], "warnings": []}


def clean(v):
    if v is None:
        return None
    if isinstance(v, str):
        v = v.strip()
        return v or None
    return v


def s(v):
    v = clean(v)
    if v is None:
        return None
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


def dec(v):
    v = clean(v)
    if v is None:
        return None
    try:
        return Decimal(str(v).replace(",", ""))
    except InvalidOperation:
        REPORT["warnings"].append(f"non-decimal value preserved as text: {v!r}")
        return None


def yes(v):
    return str(clean(v) or "").lower() in ("yes", "true", "1", "y")


def read_rows(path, sheet):
    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    if sheet not in wb.sheetnames:
        REPORT["warnings"].append(f"{path.name}: sheet {sheet!r} missing")
        return [], []
    ws = wb[sheet]
    it = ws.iter_rows(values_only=True)
    headers, seen = [], {}
    for h in next(it, []):
        h = s(h)
        if h and h in seen:
            seen[h] += 1
            h = f"{h}#{seen[h]}"
        elif h:
            seen[h] = 1
        headers.append(h)
    rows = []
    for i, r in enumerate(it, start=2):
        if not any(clean(v) is not None for v in r):
            continue
        rows.append((i, {h: v for h, v in zip(headers, r) if h}))
    REPORT["files"].setdefault(path.name, {})[sheet] = {
        "data_rows": len(rows), "columns": [h for h in headers if h]}
    return rows, headers


def source_row(row):
    return {k: s(v) for k, v in row.items() if clean(v) is not None}


class Importer:
    def __init__(self, db, company, user_id):
        self.db, self.company, self.user_id = db, company, user_id
        self.cache = {}

    def upsert(self, resource, key, *, name="", code="", title="", status="active",
               currency="", amount=None, total=None, quantity=None, unit_price=None,
               parent_id=None, reference_id=None, description="", data=None):
        model = RESOURCE_MODELS[resource]
        idem = f"owner-export:{resource}:{key}"[:255]
        obj = (self.db.query(model)
               .filter(model.company_id == self.company.id,
                       model.idempotency_key == idem).first())
        payload = dict(name=(name or "")[:500], code=(code or "")[:120],
                       title=(title or name or "")[:500], status=status,
                       currency=(currency or "")[:10], amount=amount,
                       total_amount=total, quantity=quantity, unit_price=unit_price,
                       parent_id=parent_id, reference_id=reference_id,
                       description=description or "")
        if obj is None:
            obj = model(company_id=self.company.id, created_by=self.user_id,
                        idempotency_key=idem, data="{}", **payload)
            self.db.add(obj)
            REPORT["created"][resource] += 1
        else:
            for k, v in payload.items():
                setattr(obj, k, v)
            REPORT["updated"][resource] += 1
        merged = {}
        try:
            merged = json.loads(obj.data or "{}")
        except Exception:
            pass
        merged.update(data or {})
        merged["external_ref"] = key
        merged["import_source"] = "owner_export"
        obj.data = json.dumps(merged, default=str)
        self.db.flush()
        REPORT["sections"][resource] += 1
        return obj

    def named(self, resource, name, extra=None):
        """Master data referenced by name in exports; created by name only."""
        name = s(name)
        if not name:
            return None
        cache_key = (resource, name.lower())
        if cache_key in self.cache:
            return self.cache[cache_key]
        obj = self.upsert(resource, f"name:{name.lower()}", name=name,
                          data={"referenced_by_import": True, **(extra or {})})
        self.cache[cache_key] = obj
        return obj

    def tags(self, value):
        ids = []
        for t in re.split(r"[;,]", s(value) or ""):
            t = t.strip()
            if t:
                ids.append(self.named("tags", t).id)
        return ids


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", required=True)
    ap.add_argument("--company-name", default="Owner Company")
    ap.add_argument("--company-slug", default="owner-company")
    ap.add_argument("--admin-email", default="")
    ap.add_argument("--report", default="")
    ap.add_argument("--commit", action="store_true", help="Apply the import. Without this flag, the script performs a rollback-only dry run.")
    args = ap.parse_args()
    src = Path(args.dir).expanduser()

    db = SessionLocal()
    company = db.query(Company).filter(Company.slug == args.company_slug).first()
    if not company:
        ap.error(f"Company slug {args.company_slug!r} does not exist. Run Alembic migrations and select the existing company; this importer never creates companies.")
    if not args.admin_email:
        ap.error("--admin-email is required and must identify an existing company administrator")
    user = db.query(User).filter(User.email == args.admin_email.strip().lower(),
                                 User.company_id == company.id,
                                 User.role.in_(["admin", "full_access"]),
                                 User.status == "active").first()
    if not user:
        ap.error("The supplied admin email must be an existing active Admin/FullAccess member of the selected company")
    user_id = user.id
    imp = Importer(db, company, user_id)
    REPORT["mode"] = "commit" if args.commit else "dry_run"

    def f(name):
        p = src / name
        if not p.exists():
            REPORT["warnings"].append(f"missing file {name}")
        return p

    # ---- partners + contacts ----
    partners_by_company_id, partners_by_name = {}, {}
    rows, _ = read_rows(f("Partners_17122026.xlsx"), "Partners")
    for lineno, r in rows:
        name = s(r.get("Name*"))
        if not name:
            REPORT["skipped"].append({"file": "Partners", "row": lineno, "reason": "no name"})
            continue
        cid = s(r.get("Company ID*"))
        key = f"company-id:{cid}" if cid else f"name:{name.lower()}"
        group = imp.named("groups", r.get("Group"), {"group_type": "partner"})
        obj = imp.upsert(
            "partners", key, name=name, code=s(r.get("Internal partner code")) or cid or "",
            amount=dec(r.get("Credit Limit")),
            data={"company_id_external": cid, "vat_id": s(r.get("VAT ID*")),
                  "country": s(r.get("Country")), "contact_person": s(r.get("Contact person")),
                  "email": s(r.get("E-mail")), "website": s(r.get("Website")),
                  "phone": s(r.get("Phone")), "street": s(r.get("Street")),
                  "city": s(r.get("City")), "postal_code": s(r.get("Postal Code")),
                  "is_buyer": yes(r.get("Buyer*")), "is_supplier": yes(r.get("Supplier*")),
                  "group": s(r.get("Group")), "group_id": group.id if group else None,
                  "account_manager": s(r.get("Account manager (Sales)")),
                  "introduction": s(r.get("Introduction")),
                  "credit_limit": s(r.get("Credit Limit")),
                  "payment_terms_days": s(r.get("Payment terms (days)")),
                  "vat_code": s(r.get("VAT code (tax accounting)")),
                  "vat_percent": s(r.get("VAT %")),
                  "additional_info": s(r.get("Additional info")),
                  "priority": s(r.get("Priority")), "tag_ids": imp.tags(r.get("Tags")),
                  "last_kpi": s(r.get("Last KPI")), "source_row": source_row(r)})
        if cid:
            partners_by_company_id[cid] = obj
        partners_by_name[name.lower()] = obj
    rows, _ = read_rows(f("Partners_17122026.xlsx"), "Contacts")
    for lineno, r in rows:
        cid, full = s(r.get("Company ID*")), s(r.get("Full Name*"))
        partner = partners_by_company_id.get(cid)
        if not full:
            REPORT["skipped"].append({"file": "Contacts", "row": lineno, "reason": "no name"})
            continue
        imp.upsert("partner_contacts", f"{cid}:{full.lower()}", name=full,
                   parent_id=partner.id if partner else None,
                   reference_id=partner.id if partner else None,
                   data={"partner_id": partner.id if partner else None,
                         "company_id_external": cid, "title": s(r.get("Title")),
                         "email": s(r.get("E-mail")), "phone": s(r.get("Phone")),
                         "tag_ids": imp.tags(r.get("Tags")), "source_row": source_row(r)})
        if not partner:
            REPORT["warnings"].append(f"Contacts row {lineno}: partner Company ID not found")

    # ---- products + groups ----
    products = {}
    rows, _ = read_rows(f("Inventory_17122026.xlsx"), "Products")
    for lineno, r in rows:
        sku, name = s(r.get("SKU*")), s(r.get("Name*"))
        if not sku or not name:
            REPORT["skipped"].append({"file": "Inventory", "row": lineno, "reason": "no SKU/name"})
            continue
        path = [s(r.get(k)) for k in ("Folder*", "Subfolder", "Subfolder#2", "Subfolder#3")]
        path = [p for p in path if p]
        parent, group_obj = None, None
        for depth, part in enumerate(path):
            group_obj = imp.upsert("product_groups", "path:" + "/".join(path[:depth + 1]).lower(),
                                   name=part, parent_id=parent,
                                   data={"path": "/".join(path[:depth + 1])})
            parent = group_obj.id
        supplier = partners_by_name.get((s(r.get("Supplier")) or "").lower())
        data = {"sku": sku, "type": s(r.get("Type*")), "brand": s(r.get("Brand")),
                "barcode": s(r.get("Barcode")), "group_path": "/".join(path),
                "product_group_id": group_obj.id if group_obj else None,
                "for_buying": yes(r.get("For buying*")), "for_selling": yes(r.get("For selling*")),
                "unit": s(r.get("Base unit*")), "currency": s(r.get("Currency")),
                "supplier_id": supplier.id if supplier else None,
                "supplier_name": s(r.get("Supplier")),
                "supplier_sku": s(r.get("Supplier product SKU")),
                "supplier_product_name": s(r.get("Supplier product name")),
                "supplier_price": s(r.get("Supplier price without VAT")),
                "supplier_currency": s(r.get("Supplier currency")),
                "tag_ids": imp.tags(r.get("Tags")), "source_row": source_row(r)}
        obj = imp.upsert("products", f"sku:{sku}", name=name, code=sku,
                         description=s(r.get("Description")) or "",
                         currency=s(r.get("Currency")) or "",
                         unit_price=dec(r.get("Selling price without VAT")),
                         parent_id=group_obj.id if group_obj else None,
                         reference_id=supplier.id if supplier else None, data=data)
        products[sku] = obj
        ledger = imp.named("ledger_accounts", r.get("Ledger account"))
        if ledger:
            d = json.loads(obj.data); d["ledger_account_id"] = ledger.id
            obj.data = json.dumps(d, default=str)

    # ---- product-supplier links ----
    rows, _ = read_rows(f("Products_Suppliers_17122026.xlsx"), "Suppliers")
    for lineno, r in rows:
        sku, sup_name = s(r.get("SKU")), s(r.get("Supplier"))
        product, supplier = products.get(sku), partners_by_name.get((sup_name or "").lower())
        imp.upsert("product_suppliers", f"{sku}:{(sup_name or '').lower()}",
                   name=f"{sku} — {sup_name}", code=sku or "",
                   currency=s(r.get("Currency")) or "",
                   unit_price=dec(r.get("Price without VAT")),
                   parent_id=product.id if product else None,
                   reference_id=supplier.id if supplier else None,
                   data={"product_id": product.id if product else None, "sku": sku,
                         "supplier_id": supplier.id if supplier else None,
                         "supplier_name": sup_name,
                         "supplier_sku": s(r.get("Supplier product SKU")),
                         "supplier_product_name": s(r.get("Supplier product name")),
                         "is_default": yes(r.get("Is Default")),
                         "source_row": source_row(r)})
        if not product or not supplier:
            REPORT["warnings"].append(f"Products_Suppliers row {lineno}: unresolved product/supplier")

    # ---- product locations (may be empty) ----
    rows, _ = read_rows(f("Products_Locations_17122026.xlsx"), "Locations")
    for lineno, r in rows:
        sku = s(r.get("SKU*")); wh = imp.named("warehouses", r.get("Warehouse*"))
        product = products.get(sku)
        imp.upsert("product_locations", f"{sku}:{(s(r.get('Warehouse*')) or '').lower()}",
                   name=s(r.get("Name")) or sku or "", code=sku or "",
                   parent_id=product.id if product else None,
                   reference_id=wh.id if wh else None,
                   data={"product_id": product.id if product else None, "sku": sku,
                         "warehouse_id": wh.id if wh else None,
                         "zone": s(r.get("Zone")), "rack": s(r.get("Rack")),
                         "shelf": s(r.get("Shelf")), "source_row": source_row(r)})

    # ---- warehouse stock + LOT/SN/FA, then min/max merged ----
    stock = {}
    def stock_row(r, lot=False):
        sku, wh_name = s(r.get("SKU")), s(r.get("Warehouse name"))
        wh = imp.named("warehouses", wh_name)
        product = products.get(sku)
        suffix = ""
        if lot:
            suffix = ":" + "|".join(s(r.get(k)) or "" for k in
                                     ("LOT", "Serial number", "Fixed asset"))
            # 16 source rows share SKU+warehouse+LOT; content hash keeps
            # every row distinct while staying deterministic/idempotent.
            suffix += ":" + hashlib.sha256(
                json.dumps(source_row(r), sort_keys=True).encode()).hexdigest()[:12]
        key = f"{sku}:{(wh_name or '').lower()}{suffix}"
        data = {"product_id": product.id if product else None, "sku": sku,
                "warehouse_id": wh.id if wh else None, "warehouse_name": wh_name,
                "unit": s(r.get("Units")), "zone": s(r.get("Zone")),
                "rack": s(r.get("Rack")), "shelf": s(r.get("Shelf")),
                "unit_price": s(r.get("Unit price")),
                "overall_weight_kg": s(r.get("Overall weight (Kg)")),
                "employee_id_external": s(r.get("Employee ID")),
                "creation_date": s(r.get("Creation date")),
                "update_date": s(r.get("Update date")),
                "purchase_date": s(r.get("Purchase date")),
                "source_row": source_row(r)}
        if lot:
            data.update({"lot": s(r.get("LOT")), "serial_number": s(r.get("Serial number")),
                         "fixed_asset_ref": s(r.get("Fixed asset")),
                         "expiration_date": s(r.get("Expiration date")),
                         "manufacture_date": s(r.get("Manufacture date")),
                         "is_fixed_asset": yes(r.get("Is fixed asset")),
                         "is_long_term_asset": yes(r.get("Is long-term asset"))})
        obj = imp.upsert("stock_items", key, name=s(r.get("Name")) or sku or "",
                         code=sku or "", quantity=dec(r.get("Stock quantity")),
                         unit_price=dec(r.get("Unit price")),
                         parent_id=product.id if product else None,
                         reference_id=wh.id if wh else None, data=data)
        if not lot:
            stock[(sku, (wh_name or "").lower())] = obj
        if lot and yes(r.get("Is fixed asset")):
            imp.upsert("fixed_assets", key, name=s(r.get("Name")) or sku or "",
                       code=s(r.get("Fixed asset")) or sku or "",
                       quantity=dec(r.get("Stock quantity")),
                       unit_price=dec(r.get("Unit price")),
                       parent_id=product.id if product else None,
                       reference_id=wh.id if wh else None,
                       data={**data, "stock_item_id": obj.id})
        return obj

    rows, _ = read_rows(f("Warehouse_Products_17122026.xlsx"), "Products")
    for _, r in rows:
        stock_row(r)
    rows, _ = read_rows(f("Warehouse_Products_17122026.xlsx"), "LOT-SN-FA")
    for _, r in rows:
        stock_row(r, lot=True)

    rows, _ = read_rows(f("Products_MinMax_Stocks_17122026.xlsx"), "Min Max Stocks")
    merged = created_only = 0
    for _, r in rows:
        sku, wh_name = s(r.get("SKU*")), s(r.get("Warehouse*"))
        wh = imp.named("warehouses", wh_name)
        product = products.get(sku)
        existing = stock.get((sku, (wh_name or "").lower()))
        if existing:
            d = json.loads(existing.data)
            d.update({"min_stock_quantity": s(r.get("Min stock quantity*")),
                      "max_stock_quantity": s(r.get("Max stock quantity*")),
                      "minmax_source_row": source_row(r)})
            existing.data = json.dumps(d, default=str)
            REPORT["sections"]["stock_items_minmax_merged"] += 1
            merged += 1
        else:
            imp.upsert("stock_items", f"{sku}:{(wh_name or '').lower()}",
                       name=s(r.get("Name")) or sku or "", code=sku or "",
                       parent_id=product.id if product else None,
                       reference_id=wh.id if wh else None,
                       data={"product_id": product.id if product else None, "sku": sku,
                             "warehouse_id": wh.id if wh else None,
                             "warehouse_name": wh_name,
                             "min_stock_quantity": s(r.get("Min stock quantity*")),
                             "max_stock_quantity": s(r.get("Max stock quantity*")),
                             "source_row": source_row(r)})
            created_only += 1
    REPORT["minmax"] = {"merged_into_stock": merged, "created_without_stock_row": created_only}

    # ---- purchase requests grouped by Number, items preserved ----
    rows, _ = read_rows(f("PurchaseRequests_export_17122026.xlsx"), "Requests")
    groups = collections.OrderedDict()
    for lineno, r in rows:
        groups.setdefault(s(r.get("Number")), []).append((lineno, r))
    pr_by_number = {}
    for number, items in groups.items():
        head = items[0][1]
        project = imp.named("projects", head.get("Project"))
        cc = imp.named("cost_centers", head.get("Cost center"))
        ledger = imp.named("ledger_accounts", head.get("Ledger account"))
        resource = imp.named("resources", head.get("Resource"))
        line_items = []
        for _, r in items:
            product = products.get(s(r.get("Item code")))
            line_items.append({
                "name": s(r.get("Item name")), "sku": s(r.get("Item code")),
                "product_id": product.id if product else None,
                "quantity": s(r.get("Requested qty.")) or "0",
                "ordered_quantity": s(r.get("Ordered qty.")),
                "received_quantity": s(r.get("Received qty.")),
                "from_warehouse_quantity": s(r.get("From warehouse qty.")),
                "unit": s(r.get("Unit")), "unit_price": s(r.get("Price")) or "0",
                "estimate_price": s(r.get("Estimate price")),
                "currency": s(r.get("Currency")), "sum": s(r.get("Sum")),
                "total_weight_kg": s(r.get("Total weight (Kg)")),
                "source_row": source_row(r)})
        obj = imp.upsert(
            "purchase_requests", f"number:{number}",
            name=s(head.get("Subject")) or number, code=number, status="submitted",
            currency=s(head.get("Currency")) or "", total=dec(head.get("Total amount")),
            data={"number": number, "subject": s(head.get("Subject")),
                  "requester_name": s(head.get("Requester")),
                  "purchaser_name": s(head.get("Purchaser")),
                  "submitted_date": s(head.get("Submitted date")),
                  "delivery_date": s(head.get("Delivery date")),
                  "total_amount_source": s(head.get("Total amount")),
                  "project_id": project.id if project else None,
                  "project_name": s(head.get("Project")),
                  "cost_center_id": cc.id if cc else None,
                  "cost_center_name": s(head.get("Cost center")),
                  "ledger_account_id": ledger.id if ledger else None,
                  "resource_id": resource.id if resource else None,
                  "items": line_items, "item_count": len(line_items),
                  "source_status": None,
                  "status_note": "export has no status column; imported as submitted"})
        pr_by_number[number] = obj
    REPORT["purchase_request_items"] = len(rows)

    # ---- purchase orders grouped by Order number + supplier invoices ----
    rows, _ = read_rows(f("PurchaseOrders_export_17122026.xlsx"), "Purchase Orders")
    groups = collections.OrderedDict()
    for lineno, r in rows:
        groups.setdefault(s(r.get("Order number")), []).append((lineno, r))
    invoice_groups = collections.OrderedDict()
    for number, items in groups.items():
        head = items[0][1]
        supplier = partners_by_name.get((s(head.get("Supplier")) or "").lower())
        wh = imp.named("warehouses", head.get("Warehouse"))
        request_numbers = sorted({s(r.get("Request number")) for _, r in items
                                  if s(r.get("Request number"))})
        line_items, total = [], Decimal("0")
        for _, r in items:
            product = products.get(s(r.get("Item code")))
            line_total = dec(r.get("Total without VAT")) or Decimal("0")
            total += line_total
            line_items.append({
                "name": s(r.get("Item name")), "description": s(r.get("Item description")),
                "sku": s(r.get("Item code")),
                "product_id": product.id if product else None,
                "supplier_item_code": s(r.get("Supplier item code")),
                "warehouse_name": s(r.get("Warehouse")),
                "quantity": s(r.get("Quantity")) or "0", "unit": s(r.get("Unit")),
                "unit_price": s(r.get("Price without VAT")) or "0",
                "line_total": s(r.get("Total without VAT")),
                "ledger_account": s(r.get("Ledger account")),
                "cost_center": s(r.get("Cost center")), "project": s(r.get("Project")),
                "resource": s(r.get("Resource")),
                "estimate_price": s(r.get("Estimate price")),
                "total_estimate_price": s(r.get("Total estimate price")),
                "total_weight_kg": s(r.get("Total weight (Kg)")),
                "tag_ids": imp.tags(r.get("Tags")), "source_row": source_row(r)})
            imp.named("cost_centers", r.get("Cost center"))
            imp.named("projects", r.get("Project"))
            imp.named("resources", r.get("Resource"))
            imp.named("ledger_accounts", r.get("Ledger account"))
            if s(r.get("Invoice number")):
                invoice_groups.setdefault(s(r.get("Invoice number")), []).append(r)
        obj = imp.upsert(
            "purchase_orders", f"number:{number}",
            name=f"PO {number}", code=number, status="active",
            currency=s(head.get("Currency")) or "", total=total,
            reference_id=supplier.id if supplier else None,
            data={"number": number, "supplier_id": supplier.id if supplier else None,
                  "supplier_name": s(head.get("Supplier")),
                  "supplier_company_id": s(head.get("Company ID")),
                  "supplier_vat_number": s(head.get("Company VAT number")),
                  "country": s(head.get("Country")),
                  "partner_type": s(head.get("Partner type")),
                  "order_date": s(head.get("Order date")),
                  "request_numbers": request_numbers,
                  "purchase_request_id": (pr_by_number[request_numbers[0]].id
                                          if request_numbers and
                                          request_numbers[0] in pr_by_number else None),
                  "tender_number": s(head.get("Tender number")),
                  "delivery_terms": s(head.get("Delivery terms")),
                  "invoice_type": s(head.get("Invoice type")),
                  "tax_rate": s(head.get("Tax rate")),
                  "payment_terms": s(head.get("Payment terms")),
                  "receive_date": s(head.get("Receive date")),
                  "user_name": s(head.get("User")),
                  "warehouse_id": wh.id if wh else None,
                  "warehouse_name": s(head.get("Warehouse")),
                  "items": line_items, "item_count": len(line_items),
                  "total_amount_source_exact": str(total),
                  "source_status": None,
                  "status_note": "export has no status column; imported as active"})
    REPORT["purchase_order_items"] = len(rows)
    for inv_no, items in invoice_groups.items():
        head = items[0]
        supplier = partners_by_name.get((s(head.get("Supplier")) or "").lower())
        total = sum((dec(r.get("Total without VAT")) or Decimal("0")) for r in items)
        imp.upsert("supplier_invoices", f"number:{inv_no}", name=f"Invoice {inv_no}",
                   code=inv_no, status="recorded", currency=s(head.get("Currency")) or "",
                   total=total, reference_id=supplier.id if supplier else None,
                   data={"number": inv_no, "supplier_id": supplier.id if supplier else None,
                         "supplier_name": s(head.get("Supplier")),
                         "invoice_type": s(head.get("Invoice type")),
                         "invoice_date": s(head.get("Invoice date")),
                         "tax_rate": s(head.get("Tax rate")),
                         "payment_terms": s(head.get("Payment terms")),
                         "order_numbers": sorted({s(r.get("Order number")) for r in items}),
                         "item_count": len(items),
                         "items": [source_row(r) for r in items]})

    # ---- warehouse transfers grouped by Document No. ----
    rows, _ = read_rows(f("Warehouse_Transfers_17122026.xlsx"), "Products")
    groups = collections.OrderedDict()
    for lineno, r in rows:
        groups.setdefault(s(r.get("Document No.")), []).append((lineno, r))
    for doc_no, items in groups.items():
        head = items[0][1]
        from_wh = imp.named("warehouses", head.get("Ship from"))
        to_wh = imp.named("warehouses", head.get("Ship to"))
        statuses = sorted({s(r.get("Status")) for _, r in items if s(r.get("Status"))})
        line_items, total = [], Decimal("0")
        for _, r in items:
            product = products.get(s(r.get("Product code")))
            total += dec(r.get("Total price")) or Decimal("0")
            line_items.append({
                "name": s(r.get("Product name")), "sku": s(r.get("Product code")),
                "product_id": product.id if product else None,
                "fa_sn_lot": s(r.get("FA/SN/LOT")), "status": s(r.get("Status")),
                "ledger_account": s(r.get("Ledger account")),
                "request_number": s(r.get("Request number")),
                "quantity": s(r.get("Quantity")) or "0", "unit": s(r.get("Unit")),
                "unit_price": s(r.get("Price")) or "0",
                "line_total": s(r.get("Total price")),
                "total_weight_kg": s(r.get("Total weight (Kg)")),
                "tag_ids": imp.tags(r.get("Tags")), "source_row": source_row(r)})
        imp.upsert("stock_transfers", f"document:{doc_no}", name=f"Transfer {doc_no}",
                   code=doc_no, status=(statuses[0].lower() if len(statuses) == 1
                                        else "mixed"),
                   total=total, reference_id=to_wh.id if to_wh else None,
                   data={"document_number": doc_no, "statuses": statuses,
                         "last_operation_date": s(head.get("Last oper. date")),
                         "from_warehouse_id": from_wh.id if from_wh else None,
                         "from_warehouse_name": s(head.get("Ship from")),
                         "to_warehouse_id": to_wh.id if to_wh else None,
                         "to_warehouse_name": s(head.get("Ship to")),
                         "created_by_name": s(head.get("Created by")),
                         "items": line_items, "item_count": len(line_items)})
    REPORT["transfer_items"] = len(rows)

    # Preview counts are collected before either commit or rollback.
    # No production write occurs unless --commit is explicitly supplied.
    # verification counts straight from DB
    verify = {}
    for name, model in RESOURCE_MODELS.items():
        n = db.query(model).filter(model.company_id == company.id).count()
        if n:
            verify[name] = n
    REPORT["db_counts"] = verify
    REPORT["company"] = {"id": company.id, "slug": company.slug}
    if args.commit:
        db.commit()
        REPORT["committed"] = True
    else:
        db.rollback()
        REPORT["committed"] = False
    db.close()
    out = {k: (dict(v) if isinstance(v, collections.Counter) else v)
           for k, v in REPORT.items()}
    text = json.dumps(out, indent=2, default=str)
    if args.report:
        Path(args.report).write_text(text)
    print(text)


if __name__ == "__main__":
    main()
