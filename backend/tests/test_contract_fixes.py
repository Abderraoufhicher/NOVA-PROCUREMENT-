from conftest import auth, register, make_user


def test_profile_update_password_and_company_settings(client):
    account = register(client)
    headers = auth(account["token"])

    profile = client.patch("/api/auth/me", headers=headers,
                           json={"name": "Updated Owner", "email": "updated-owner@example.com",
                                 "phone": "+971500000000", "job_title": "Buyer",
                                 "email_notifications": False})
    assert profile.status_code == 200, profile.text
    assert profile.json()["name"] == "Updated Owner"
    assert profile.json()["email"] == "updated-owner@example.com"
    assert profile.json()["phone"] == "+971500000000"
    assert profile.json()["job_title"] == "Buyer"
    assert profile.json()["email_notifications"] is False
    assert client.patch("/api/auth/me", headers=headers,
                        json={"role": "admin"}).status_code == 403

    company = client.patch("/api/company", headers=headers,
                           json={"name": "Updated Company",
                                 "settings": {"tax_number": "TAX-123", "address": "HQ"}})
    assert company.status_code == 200, company.text
    assert company.json()["name"] == "Updated Company"
    assert company.json()["settings"]["tax_number"] == "TAX-123"
    assert company.json()["settings"]["address"] == "HQ"

    changed = client.post("/api/auth/change-password", headers=headers,
                          json={"current_password": "password123",
                                "new_password": "new-password-123"})
    assert changed.status_code == 200, changed.text
    login = client.post("/api/auth/login", json={"email": "updated-owner@example.com",
                                                 "password": "new-password-123"})
    assert login.status_code == 200, login.text


def test_generic_resource_aliases_and_tenant_parent_validation(client):
    account = register(client)
    headers = auth(account["token"])
    partner = client.post("/api/resources/partners", headers=headers,
                          json={"name": "Alias Supplier"})
    assert partner.status_code == 201, partner.text
    tender = client.post("/api/resources/tenders", headers=headers,
                         json={"name": "Alias Tender"})
    assert tender.status_code == 201, tender.text
    bid = client.post("/api/resources/bids", headers=headers,
                      json={"name": "Alias Bid", "tender_id": tender.json()["id"],
                            "supplier_id": partner.json()["id"]})
    assert bid.status_code == 201, bid.text
    listed = client.get("/api/resources/bids", headers=headers)
    assert listed.status_code == 200, listed.text
    assert listed.json()["resource"] == "tender_bids"
    assert listed.json()["total"] == 1

    request = client.post("/api/purchase-requests", headers=headers,
                          json={"title": "Parent request", "status": "draft"})
    assert request.status_code == 201, request.text
    item = client.post("/api/resources/purchase-request-items", headers=headers,
                       json={"purchase_request_id": request.json()["id"],
                             "name": "Parent line", "quantity": "2"})
    assert item.status_code == 201, item.text
    foreign = register(client)
    bad_item = client.post("/api/resources/purchase-request-items",
                           headers=auth(foreign["token"]),
                           json={"purchase_request_id": request.json()["id"], "name": "Cross tenant"})
    assert bad_item.status_code == 422


def test_requester_cannot_read_other_company_purchase_request_items(client):
    owner = register(client)
    owner_headers = auth(owner["token"])
    pr = client.post("/api/purchase-requests", headers=owner_headers,
                     json={"title": "Private parent", "status": "draft"})
    assert pr.status_code == 201, pr.text
    item = client.post("/api/resources/purchase-request-items", headers=owner_headers,
                       json={"purchase_request_id": pr.json()["id"], "name": "Private line"})
    assert item.status_code == 201, item.text
    requester_token, _ = make_user(client, owner["token"], "isolated-requester@example.com", "requester")
    result = client.get("/api/resources/purchase-request-items", headers=auth(requester_token))
    assert result.status_code == 200, result.text
    assert result.json()["total"] == 0
    denied = client.post("/api/resources/purchase-request-items", headers=auth(requester_token),
                         json={"purchase_request_id": pr.json()["id"], "name": "Unauthorized line"})
    assert denied.status_code == 422
