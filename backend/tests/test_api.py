import itertools
from conftest import register, auth, make_user, create

_n = itertools.count(1)
def uniq(prefix):
    return f"{prefix}{next(_n)}@example.com"

GENERIC = ["branches", "departments", "cost-centers", "partners", "partner-contacts",
           "contracts", "tenders", "tender-bids", "tender-templates", "tasks",
           "products", "product-groups", "purchase-catalog", "supplier-catalogs",
           "projects", "project-estimates", "fixed-assets", "warehouses",
           "stock-items", "stock-transfers", "stock-writeoffs", "inventorizations",
           "documents", "messages", "tags", "groups", "delivery-addresses",
           "resources", "module-field-settings", "evaluation-criteria",
           "supplier-evaluations"]

def test_health_config_roles(client):
    assert client.get("/health").json()["service"] == "nova-procurement"
    cfg = client.get("/api/config").json()
    assert cfg["roles"] == ["admin", "full_access", "access", "requester",
                            "approver", "purchaser", "auditor"]
    assert cfg["role_labels"]["full_access"] == "FullAccess"
    assert cfg["identity"]["client_id"] == "nova-procurement"
    for r in GENERIC:
        assert r.replace("-", "_") in cfg["resources"], r

def test_register_login_me_and_role_labels(client):
    a = register(client)
    assert a["user"]["role"] == "admin" and a["user"]["role_label"] == "Admin"
    assert a["company"]["entitlements"] == ["procurement"]
    me = client.get("/api/me", headers=auth(a["token"])).json()
    assert me["pending"] is False
    # role labels accepted on user creation, canonical stored
    tok, uid = make_user(client, a["token"], uniq("full"), "FullAccess")
    users = client.get("/api/users", headers=auth(a["token"])).json()
    assert [u for u in users if u["id"] == uid][0]["role"] == "full_access"
    bad = client.post("/api/users", headers=auth(a["token"]),
                      json={"email": uniq("x"), "password": "password123", "role": "superuser"})
    assert bad.status_code == 422
    assert client.post("/api/auth/login",
                       json={"email": a["user"]["email"], "password": "wrong"}).status_code == 401
    assert client.get("/api/me").status_code == 401

def test_generic_crud_all_resources_and_decimal_strings(client):
    a = register(client); t = a["token"]
    for resource in GENERIC:
        obj = create(client, t, resource,
                     {"name": f"{resource} one", "status": "active",
                      "amount": "12.50", "quantity": "3"})
        assert obj["amount"] == "12.50" and isinstance(obj["amount"], str)
        got = client.get(f"/api/resources/{resource}/{obj['id']}", headers=auth(t))
        assert got.status_code == 200 and got.json()["name"] == f"{resource} one"
        patched = client.patch(f"/api/resources/{resource}/{obj['id']}", headers=auth(t),
                               json={"description": "updated"})
        assert patched.json()["description"] == "updated"
        listed = client.get(f"/api/resources/{resource}", headers=auth(t)).json()
        assert listed["total"] >= 1
    assert client.get("/api/resources/nope", headers=auth(t)).status_code == 404

def test_tenant_isolation_idor(client):
    a = register(client); b = register(client)
    partner = create(client, a["token"], "partners", {"name": "A Supplier"})
    pr = client.post("/api/purchase-requests", headers=auth(a["token"]),
                     json={"title": "A secret", "items": [{"name": "x", "quantity": "1",
                                                           "unit_price": "5"}]}).json()
    for path in (f"/api/resources/partners/{partner['id']}",
                 f"/api/purchase-requests/{pr['id']}",
                 f"/api/purchase-requests/{pr['id']}/history"):
        assert client.get(path, headers=auth(b["token"])).status_code == 404, path
    assert client.patch(f"/api/resources/partners/{partner['id']}",
                        headers=auth(b["token"]), json={"name": "hijack"}).status_code == 404
    assert client.delete(f"/api/resources/partners/{partner['id']}",
                         headers=auth(b["token"])).status_code == 404
    assert client.post(f"/api/purchase-requests/{pr['id']}/approve",
                       headers=auth(b["token"]), json={}).status_code == 404
    # cross-tenant reference rejected, no leak
    r = client.post("/api/resources/contracts", headers=auth(b["token"]),
                    json={"name": "c", "supplier_id": partner["id"]})
    assert r.status_code == 422
    # search + lists are tenant scoped
    assert client.get("/api/search", params={"q": "A Supplier"},
                      headers=auth(b["token"])).json()["results"] == []
    assert client.get("/api/resources/partners", headers=auth(b["token"])).json()["total"] == 0

def test_rbac_matrix(client):
    a = register(client); t = a["token"]
    req_tok, _ = make_user(client, t, uniq("req"), "Requester")
    app_tok, _ = make_user(client, t, uniq("app"), "Approver")
    pur_tok, _ = make_user(client, t, uniq("pur"), "Purchaser")
    aud_tok, _ = make_user(client, t, uniq("aud"), "Auditor")
    acc_tok, _ = make_user(client, t, uniq("acc"), "Access")
    full_tok, _ = make_user(client, t, uniq("full"), "full_access")
    partner = create(client, pur_tok, "partners", {"name": "Supplier"})
    # requester: cannot write partners/products/PO, cannot read AP/evaluations
    assert client.post("/api/resources/partners", headers=auth(req_tok),
                       json={"name": "no"}).status_code == 403
    assert client.post("/api/purchase-orders", headers=auth(req_tok),
                       json={"title": "no"}).status_code == 403
    assert client.get("/api/accounts-payable", headers=auth(req_tok)).status_code == 403
    assert client.get("/api/resources/supplier-evaluations",
                      headers=auth(req_tok)).status_code == 403
    assert client.get("/api/analytics/supplier-kpi", headers=auth(req_tok)).status_code == 403
    # approver cannot create PO/partners; access cannot either, but can do org data
    assert client.post("/api/purchase-orders", headers=auth(app_tok),
                       json={"title": "no"}).status_code == 403
    assert client.post("/api/resources/partners", headers=auth(acc_tok),
                       json={"name": "no"}).status_code == 403
    assert client.post("/api/resources/departments", headers=auth(acc_tok),
                       json={"name": "Ops"}).status_code == 201
    # auditor read-only everywhere
    assert client.get(f"/api/resources/partners/{partner['id']}",
                      headers=auth(aud_tok)).status_code == 200
    assert client.post("/api/resources/partners", headers=auth(aud_tok),
                       json={"name": "no"}).status_code == 403
    assert client.patch(f"/api/resources/partners/{partner['id']}",
                        headers=auth(aud_tok), json={"name": "no"}).status_code == 403
    assert client.get("/api/audit-logs", headers=auth(aud_tok)).status_code == 200
    # full access writes anything; only admin manages users/company
    assert client.post("/api/resources/partners", headers=auth(full_tok),
                       json={"name": "Full Supplier"}).status_code == 201
    assert client.post("/api/users", headers=auth(full_tok),
                       json={"email": uniq("z"), "password": "password123",
                             "role": "requester"}).status_code == 403
    assert client.patch("/api/company", headers=auth(pur_tok),
                        json={"name": "no"}).status_code == 403
    # UI field settings are owner-only; role elevation does not grant owner approval.
    assert client.post("/api/resources/module-field-settings", headers=auth(pur_tok),
                       json={"name": "f"}).status_code == 403
    assert client.post("/api/resources/module-field-settings", headers=auth(full_tok),
                       json={"name": "f"}).status_code == 403
    assert client.post("/api/resources/module-field-settings", headers=auth(t),
                       json={"name": "f"}).status_code == 201

def _setup_people(client):
    a = register(client); t = a["token"]
    req_tok, req_id = make_user(client, t, uniq("req"), "requester")
    req2_tok, _ = make_user(client, t, uniq("req2"), "requester")
    app_tok, app_id = make_user(client, t, uniq("app"), "approver")
    pur_tok, pur_id = make_user(client, t, uniq("pur"), "purchaser")
    dept = create(client, t, "departments", {"name": "Operations"})
    product = create(client, pur_tok, "products", {"name": "Laptop", "unit_price": "1000"})
    partner = create(client, pur_tok, "partners", {"name": "Supplier Co"})
    warehouse = create(client, pur_tok, "warehouses", {"name": "Main WH"})
    return locals()

def _pr_workflow(client):
    s = _setup_people(client)
    # draft -> items -> submit -> tabs -> approve (not own) -> assign -> convert PO
    r = client.post("/api/purchase-requests", headers=auth(s["req_tok"]),
                    json={"title": "Laptops", "department_id": s["dept"]["id"],
                          "items": [{"product_id": s["product"]["id"], "name": "Laptop",
                                     "quantity": "2", "unit_price": "1000.00"}]})
    assert r.status_code == 201, r.text
    pr = r.json()
    assert pr["status"] == "draft" and pr["total_amount"] == "2000.00"
    assert pr["code"].startswith("PR-")
    # other requester cannot see it (row scope)
    assert client.get(f"/api/purchase-requests/{pr['id']}",
                      headers=auth(s["req2_tok"])).status_code == 404
    tabs = client.get("/api/purchase-requests", params={"tab": "draft"},
                      headers=auth(s["req_tok"])).json()
    assert any(i["id"] == pr["id"] for i in tabs["items"])
    assert tabs["tab_counts"]["draft"] >= 1
    # requester cannot approve; approver cannot approve a draft
    assert client.post(f"/api/purchase-requests/{pr['id']}/approve",
                       headers=auth(s["req_tok"]), json={}).status_code == 403
    assert client.post(f"/api/purchase-requests/{pr['id']}/approve",
                       headers=auth(s["app_tok"]), json={}).status_code == 409
    sub = client.post(f"/api/purchase-requests/{pr['id']}/submit",
                      headers=auth(s["req_tok"]), json={})
    assert sub.json()["status"] == "submitted"
    incoming = client.get("/api/purchase-requests", params={"tab": "incoming"},
                          headers=auth(s["app_tok"])).json()
    assert any(i["id"] == pr["id"] for i in incoming["items"])
    # messages + documents + history
    msg = client.post(f"/api/purchase-requests/{pr['id']}/messages",
                      headers=auth(s["app_tok"]), json={"body": "Why two?"})
    assert msg.status_code == 201
    doc = client.post(f"/api/purchase-requests/{pr['id']}/documents",
                      headers=auth(s["req_tok"]), json={"name": "quote.pdf"})
    assert doc.status_code == 201
    assert client.get(f"/api/purchase-requests/{pr['id']}/messages",
                      headers=auth(s["req_tok"])).json()["count"] == 1
    assert client.get(f"/api/purchase-requests/{pr['id']}/documents",
                      headers=auth(s["req_tok"])).json()["count"] == 1
    # assign purchaser (moves to approval tab), then approve
    assigned = client.post(f"/api/purchase-requests/{pr['id']}/assign-purchaser",
                           headers=auth(s["app_tok"]),
                           json={"purchaser_id": s["pur_id"]})
    assert assigned.status_code == 200, assigned.text
    assert assigned.json()["purchaser_id"] == s["pur_id"]
    approved = client.post(f"/api/purchase-requests/{pr['id']}/approve",
                           headers=auth(s["app_tok"]), json={"comment": "ok"})
    assert approved.json()["status"] == "approved"
    hist = client.get(f"/api/purchase-requests/{pr['id']}/history",
                      headers=auth(s["req_tok"])).json()
    actions = [h["action"] for h in hist["history"]]
    assert "submit" in actions and "approve" in actions and "assign_purchaser" in actions
    # convert to PO once only
    conv = client.post(f"/api/purchase-requests/{pr['id']}/convert-to-po",
                       headers=auth(s["pur_tok"]),
                       json={"supplier_id": s["partner"]["id"],
                             "warehouse_id": s["warehouse"]["id"]})
    assert conv.status_code == 201, conv.text
    po = conv.json()["purchase_order"]
    assert po["total_amount"] == "2000.00" and po["purchase_request_id"] == pr["id"]
    assert conv.json()["purchase_request"]["status"] == "converted"
    assert client.post(f"/api/purchase-requests/{pr['id']}/convert-to-po",
                       headers=auth(s["pur_tok"]), json={}).status_code == 409
    return s, po

def test_purchase_request_workflow(client):
    _pr_workflow(client)

def test_purchase_request_reject_archive_tender(client):
    s = _setup_people(client)
    pr = client.post("/api/purchase-requests", headers=auth(s["req_tok"]),
                     json={"title": "Chairs", "status": "submitted",
                           "items": [{"name": "Chair", "quantity": "10",
                                      "unit_price": "50"}]}).json()
    # convert before approval blocked
    assert client.post(f"/api/purchase-requests/{pr['id']}/convert-to-tender",
                       headers=auth(s["pur_tok"]), json={}).status_code == 409
    rej = client.post(f"/api/purchase-requests/{pr['id']}/reject",
                      headers=auth(s["app_tok"]), json={"reason": "budget"})
    assert rej.json()["status"] == "rejected"
    assert rej.json()["rejection_reason"] == "budget"
    arch = client.post(f"/api/purchase-requests/{pr['id']}/archive",
                       headers=auth(s["req_tok"]), json={})
    assert arch.json()["status"] == "archive"
    # approved -> tender
    pr2 = client.post("/api/purchase-requests", headers=auth(s["req_tok"]),
                      json={"title": "Services", "status": "submitted",
                            "items": [{"name": "Cleaning", "quantity": "1",
                                       "unit_price": "5000"}]}).json()
    client.post(f"/api/purchase-requests/{pr2['id']}/approve",
                headers=auth(s["app_tok"]), json={})
    conv = client.post(f"/api/purchase-requests/{pr2['id']}/convert-to-tender",
                       headers=auth(s["pur_tok"]), json={"deadline": "2027-01-01"})
    assert conv.status_code == 201, conv.text
    assert conv.json()["tender"]["purchase_request_id"] == pr2["id"]
    # empty request cannot submit
    empty = client.post("/api/purchase-requests", headers=auth(s["req_tok"]),
                        json={"title": "Empty"}).json()
    assert client.post(f"/api/purchase-requests/{empty['id']}/submit",
                       headers=auth(s["req_tok"]), json={}).status_code == 422

def test_po_cart_receiving_partial_returns_ap(client):
    s = _setup_people(client)
    po = client.post("/api/purchase-orders", headers=auth(s["pur_tok"]),
                     json={"title": "Order", "status": "cart",
                           "supplier_id": s["partner"]["id"],
                           "warehouse_id": s["warehouse"]["id"]}).json()
    assert po["status"] == "cart"
    for _ in range(2):  # cart merge same product
        po = client.post(f"/api/purchase-orders/{po['id']}/items",
                         headers=auth(s["pur_tok"]),
                         json={"product_id": s["product"]["id"], "name": "Laptop",
                               "quantity": "3", "unit_price": "1000"}).json()
    assert len(po["items"]) == 1 and po["items"][0]["quantity"] == "6.000"
    assert po["total_amount"] == "6000.00"
    po = client.post(f"/api/purchase-orders/{po['id']}/activate",
                     headers=auth(s["pur_tok"])).json()
    assert po["status"] == "active"
    # partial receiving
    rec = client.post(f"/api/purchase-orders/{po['id']}/receivings",
                      headers=auth(s["pur_tok"]),
                      json={"items": [{"product_id": s["product"]["id"], "quantity": "4"}]})
    assert rec.status_code == 201, rec.text
    body = rec.json()
    assert body["partial"] is True
    assert body["purchase_order"]["status"] == "partially_received"
    assert body["purchase_order"]["received_quantity"] == "4.000"
    assert body["goods_receipt"]["code"].startswith("GRN-")
    # over-receive blocked
    assert client.post(f"/api/purchase-orders/{po['id']}/receivings",
                       headers=auth(s["pur_tok"]),
                       json={"items": [{"product_id": s["product"]["id"],
                                        "quantity": "3"}]}).status_code == 422
    # stock increased; price history recorded
    inv = client.get("/api/inventory", headers=auth(s["pur_tok"])).json()
    assert inv["items"][0]["quantity"] == "4.000"
    ph = client.get("/api/inventory/price-history",
                    params={"product_id": s["product"]["id"]},
                    headers=auth(s["pur_tok"])).json()
    assert ph["count"] >= 1 and ph["summary"]["latest"] == "1000.00"
    # receive rest
    rec2 = client.post(f"/api/purchase-orders/{po['id']}/receivings",
                       headers=auth(s["pur_tok"]),
                       json={"items": [{"product_id": s["product"]["id"], "quantity": "2"}]})
    assert rec2.json()["purchase_order"]["status"] == "received"
    assert rec2.json()["partial"] is False
    # return 1 (stock back to 5), over-return blocked
    ret = client.post(f"/api/purchase-orders/{po['id']}/returns",
                      headers=auth(s["pur_tok"]),
                      json={"items": [{"product_id": s["product"]["id"], "quantity": "1"}],
                            "reason": "damaged"})
    assert ret.status_code == 201 and ret.json()["return"]["total_amount"] == "1000.00"
    assert client.post(f"/api/purchase-orders/{po['id']}/returns",
                       headers=auth(s["pur_tok"]),
                       json={"items": [{"product_id": s["product"]["id"],
                                        "quantity": "99"}]}).status_code == 422
    inv = client.get("/api/inventory", headers=auth(s["pur_tok"])).json()
    assert inv["items"][0]["quantity"] == "5.000"
    # AP invoice from PO, partial pay, credit return, pay rest
    inv_doc = client.post("/api/accounts-payable/invoices", headers=auth(s["pur_tok"]),
                          json={"name": "INV-1", "purchase_order_id": po["id"],
                                "due_date": "2020-01-01"})
    assert inv_doc.status_code == 201, inv_doc.text
    invoice = inv_doc.json()
    assert invoice["total_amount"] == "6000.00" and invoice["balance"] == "6000.00"
    assert client.get("/api/accounts-payable", params={"overdue": True},
                      headers=auth(s["pur_tok"])).json()["count"] == 1
    pay1 = client.post(f"/api/accounts-payable/invoices/{invoice['id']}/pay",
                       headers=auth(s["pur_tok"]), json={"amount": "2000"})
    assert pay1.json()["invoice"]["status"] == "partially_paid"
    assert pay1.json()["invoice"]["balance"] == "4000.00"
    assert pay1.json()["receipt"]["code"].startswith("PAY-")
    assert client.post(f"/api/accounts-payable/invoices/{invoice['id']}/pay",
                       headers=auth(s["pur_tok"]),
                       json={"amount": "99999"}).status_code == 422
    cred = client.post(f"/api/accounts-payable/invoices/{invoice['id']}/returns",
                       headers=auth(s["pur_tok"]),
                       json={"amount": "1000", "reason": "returned laptop"})
    assert cred.json()["invoice"]["balance"] == "3000.00"
    pay2 = client.post(f"/api/accounts-payable/invoices/{invoice['id']}/pay",
                       headers=auth(s["pur_tok"]), json={})
    assert pay2.json()["invoice"]["status"] == "paid"
    assert pay2.json()["invoice"]["balance"] == "0.00"
    receipts = client.get("/api/accounts-payable/receipts",
                          headers=auth(s["pur_tok"])).json()
    assert receipts["count"] == 2 and receipts["total"] == "5000.00"
    grns = client.get("/api/accounts-payable/goods-receipts",
                      headers=auth(s["pur_tok"])).json()
    assert grns["count"] == 2

def test_inventory_transfer_writeoff_count_minmax(client):
    s = _setup_people(client)
    wh2 = create(client, s["pur_tok"], "warehouses", {"name": "Second WH"})
    stock = create(client, s["pur_tok"], "stock-items",
                   {"name": "Laptop", "warehouse_id": s["warehouse"]["id"],
                    "product_id": s["product"]["id"], "quantity": "10",
                    "min_quantity": "3", "max_quantity": "20", "unit_price": "1000"})
    trf = client.post("/api/inventory/transfers", headers=auth(s["pur_tok"]),
                      json={"from_warehouse_id": s["warehouse"]["id"],
                            "to_warehouse_id": wh2["id"],
                            "items": [{"product_id": s["product"]["id"], "quantity": "4"}]})
    assert trf.status_code == 201, trf.text
    wo = client.post("/api/inventory/writeoffs", headers=auth(s["pur_tok"]),
                     json={"warehouse_id": s["warehouse"]["id"], "reason": "broken",
                           "items": [{"product_id": s["product"]["id"], "quantity": "1"}]})
    assert wo.status_code == 201
    # over-transfer blocked (only 5 left in main)
    assert client.post("/api/inventory/transfers", headers=auth(s["pur_tok"]),
                       json={"from_warehouse_id": s["warehouse"]["id"],
                             "to_warehouse_id": wh2["id"],
                             "items": [{"product_id": s["product"]["id"],
                                        "quantity": "99"}]}).status_code == 422
    count = client.post("/api/inventory/inventorizations", headers=auth(s["pur_tok"]),
                        json={"warehouse_id": wh2["id"],
                              "items": [{"product_id": s["product"]["id"],
                                         "counted_quantity": "2"}]})
    assert count.status_code == 201, count.text
    assert count.json()["variances"][0]["variance"] == "-2.000"
    wh2_stock = client.get("/api/inventory", params={"warehouse_id": wh2["id"]},
                           headers=auth(s["pur_tok"])).json()["items"][0]
    client.patch(f"/api/resources/stock-items/{wh2_stock['id']}",
                 headers=auth(s["pur_tok"]), json={"min_quantity": "3"})
    inv = client.get("/api/inventory", params={"below_min": True},
                     headers=auth(s["pur_tok"])).json()
    assert inv["below_min_count"] == 1 and inv["items"][0]["below_min"] is True
    main = client.get("/api/inventory", params={"warehouse_id": s["warehouse"]["id"]},
                      headers=auth(s["pur_tok"])).json()
    assert main["items"][0]["quantity"] == "5.000"
    assert main["items"][0]["below_min"] is False

def test_dashboard_and_analytics_csv(client):
    s, po = _pr_workflow(client)
    dash = client.get("/api/dashboard", headers=auth(s["pur_tok"])).json()
    assert dash["purchase_requests_total"] >= 1
    assert dash["purchase_orders_total"] >= 1
    assert "approval_queue" in dash and "accounts_payable_outstanding" in dash
    # seed grouped data
    cc = create(client, s["t"], "cost-centers", {"name": "CC1"})
    proj = create(client, s["t"], "projects", {"name": "Alpha"})
    grp = create(client, s["t"], "groups", {"name": "IT"})
    client.post("/api/purchase-orders", headers=auth(s["pur_tok"]),
                json={"title": "Grouped", "status": "active",
                      "supplier_id": s["partner"]["id"],
                      "department_id": s["dept"]["id"], "cost_center_id": cc["id"],
                      "project_id": proj["id"], "group_id": grp["id"],
                      "items": [{"product_id": s["product"]["id"], "name": "Laptop",
                                 "quantity": "1", "unit_price": "1000"}]})
    create(client, s["t"], "contracts",
           {"name": "Expiring", "supplier_id": s["partner"]["id"],
            "end_date": "2020-06-01", "status": "active"})
    tender = create(client, s["pur_tok"], "tenders", {"name": "T1", "status": "open"})
    create(client, s["pur_tok"], "tender-bids",
           {"name": "bid", "tender_id": tender["id"], "supplier_id": s["partner"]["id"],
            "total_amount": "900"})
    create(client, s["t"], "supplier-evaluations",
           {"name": "eval", "supplier_id": s["partner"]["id"],
            "criteria_scores": {"quality": "5", "delivery": "3"}})
    for report in ("period", "product", "department", "group", "cost-center",
                   "project", "supplier-kpi", "tender", "employee", "requester",
                   "expiry", "older-vs-newer"):
        r = client.get(f"/api/analytics/{report}", headers=auth(s["pur_tok"]))
        assert r.status_code == 200, (report, r.text)
        assert r.json()["count"] >= 1, report
        csv_r = client.get(f"/api/analytics/{report}", params={"format": "csv"},
                           headers=auth(s["pur_tok"]))
        assert csv_r.status_code == 200 and "text/csv" in csv_r.headers["content-type"]
        assert csv_r.text.splitlines()[0]
    kpi = client.get("/api/analytics/supplier-kpi", headers=auth(s["pur_tok"])).json()
    row = [r for r in kpi["rows"] if r["supplier_id"] == s["partner"]["id"]][0]
    assert row["average_score"] == "4.00"
    expiry = client.get("/api/analytics/expiry", headers=auth(s["pur_tok"])).json()
    assert any(r["expired"] for r in expiry["rows"])
    assert client.get("/api/analytics/nope", headers=auth(s["pur_tok"])).status_code == 404

def test_csv_import_idempotent(client):
    s = _setup_people(client)
    csv_text = ("name,external_ref,email\n"
                "Imported Supplier,EXT-1,a@example.com\n"
                "Second Supplier,EXT-2,b@example.com\n"
                ",EXT-3,c@example.com\n")
    r = client.post("/api/import/partners", headers=auth(s["pur_tok"]),
                    files={"file": ("partners.csv", csv_text, "text/csv")})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["created"] == 2 and len(body["errors"]) == 1
    assert body["errors"][0]["row"] == 4
    again = client.post("/api/import/partners", headers=auth(s["pur_tok"]),
                        files={"file": ("partners.csv", csv_text, "text/csv")}).json()
    assert again["created"] == 0 and again["skipped"] == 2
    # products + requests + orders via raw body / JSON
    r = client.post("/api/import/products",
                    headers={**auth(s["pur_tok"]), "Content-Type": "text/csv"},
                    content="name,external_ref,unit_price\nMouse,P-1,25.50\n")
    assert r.json()["created"] == 1
    r = client.post("/api/import/requests", headers=auth(s["pur_tok"]),
                    json={"csv": "title,external_ref,item_name,quantity,unit_price\n"
                                 "Need mice,R-1,Mouse,10,25.50\n"})
    assert r.json()["created"] == 1, r.text
    reqs = client.get("/api/purchase-requests", headers=auth(s["pur_tok"])).json()
    imported = [i for i in reqs["items"] if i.get("external_ref") == "R-1"][0]
    assert imported["total_amount"] == "255.00"
    r = client.post("/api/import/orders", headers=auth(s["pur_tok"]),
                    json={"csv": "title,external_ref,item_name,quantity,unit_price\n"
                                 "Order mice,O-1,Mouse,10,25.50\n"})
    assert r.json()["created"] == 1
    # requester cannot import partners
    assert client.post("/api/import/partners", headers=auth(s["req_tok"]),
                       json={"csv": "name\nX\n"}).status_code == 403
    assert client.post("/api/import/nope", headers=auth(s["pur_tok"]),
                       json={"csv": "name\nX\n"}).status_code == 404

def test_invites_documents_audit(client):
    a = register(client); t = a["token"]
    email = uniq("invited")
    invite = client.post("/api/user-invites", headers=auth(t),
                         json={"email": email, "role": "Approver"})
    assert invite.status_code == 201, invite.text
    body = invite.json()
    assert body["invite_token"] and "invite_token_hash" not in body
    assert client.post(f"/api/user-invites/{body['id']}/accept",
                       json={"invite_token": "wrong", "password": "password123"}
                       ).status_code == 400
    accepted = client.post(f"/api/user-invites/{body['id']}/accept",
                           json={"invite_token": body["invite_token"],
                                 "password": "password123", "name": "Invited"})
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["user"]["role"] == "approver"
    # document upload/download with integrity
    up = client.post("/api/documents/upload", headers=auth(t),
                     files={"file": ("note.txt", b"hello procurement", "text/plain")})
    assert up.status_code == 201, up.text
    assert up.json()["sha256"]
    dl = client.get(f"/api/documents/{up.json()['id']}/download", headers=auth(t))
    assert dl.content == b"hello procurement"
    bad = client.post("/api/documents/upload", headers=auth(t),
                      files={"file": ("evil.exe", b"x", "application/octet-stream")})
    assert bad.status_code == 422
    logs = client.get("/api/audit-logs", headers=auth(t)).json()
    assert any(l["action"] == "upload" for l in logs)
    assert any(l["action"] == "invite" for l in logs)


def test_frontend_contract_purchase_request_items_and_mark_all_notifications(client):
    a = register(client); token = a["token"]
    pr = client.post("/api/purchase-requests", headers=auth(token),
                     json={"title": "API contract request",
                           "items": [{"name": "Cement", "quantity": "3", "unit_price": "12.50"}]})
    assert pr.status_code == 201, pr.text
    request_id = pr.json()["id"]
    item_response = client.get(f"/api/purchase-requests/{request_id}/items",
                               headers=auth(token))
    assert item_response.status_code == 200, item_response.text
    assert item_response.json()["count"] == 1
    assert item_response.json()["items"][0]["name"] == "Cement"
    assert item_response.json()["items"][0]["line_total"] == "37.50"

    first = create(client, token, "notifications", {"title": "First", "status": "unread"})
    second = create(client, token, "notifications", {"title": "Second", "status": "unread"})
    other = register(client)
    other_note = create(client, other["token"], "notifications",
                        {"title": "Other company", "status": "unread"})

    marked = client.post("/api/notifications/mark-all-read", headers=auth(token), json={})
    assert marked.status_code == 200, marked.text
    assert marked.json()["updated"] == 2
    assert client.get(f"/api/resources/notifications/{first['id']}",
                      headers=auth(token)).json()["status"] == "read"
    assert client.get(f"/api/resources/notifications/{second['id']}",
                      headers=auth(token)).json()["status"] == "read"
    assert client.get(f"/api/resources/notifications/{other_note['id']}",
                      headers=auth(other["token"])).json()["status"] == "unread"
    assert client.get(f"/api/purchase-requests/{request_id}/items",
                      headers=auth(other["token"])).status_code == 404
    assert client.post("/api/notifications/mark-all-read").status_code == 401
