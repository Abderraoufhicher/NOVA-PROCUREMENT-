from conftest import register, auth, make_user

def proposal(label="My Dashboard"):
    return {"navigation": [{"view": "dashboard", "label": label, "visible": True, "order": 0}],
            "modules": [{"key": "asset_register", "name": "Asset Register",
                         "description": "Company-only asset tracking",
                         "fields": [{"key": "asset_name", "label": "Asset name", "type": "text", "required": True},
                                    {"key": "purchase_date", "label": "Purchase date", "type": "date", "required": False}]}],
            "theme": {"accent": "#123456", "logo_text": "ACME"}}

def test_owner_approval_requires_sandbox_tests_before_company_publication(client):
    a = register(client)
    token, _ = make_user(client, a["token"], "developer-staff@example.com", "full_access")
    submitted = client.post("/api/developer/requests", headers=auth(token), json={"title": "Customize our workspace", "request_text": "Add our own dashboard and asset register.", "proposal": proposal()})
    assert submitted.status_code == 201, submitted.text
    request_id = submitted.json()["id"]
    assert submitted.json()["status"] == "submitted"
    assert client.get("/api/developer/ui-config", headers=auth(token)).json()["version"] == 0
    analyzed = client.post(f"/api/developer/requests/{request_id}/analyze", headers=auth(token), json={})
    assert analyzed.status_code == 200, analyzed.text
    assert analyzed.json()["request"]["status"] == "analyzed"
    assert client.post(f"/api/developer/requests/{request_id}/approve", headers=auth(token), json={}).status_code == 403
    approved = client.post(f"/api/developer/requests/{request_id}/approve", headers=auth(a["token"]), json={})
    assert approved.status_code == 200, approved.text
    assert approved.json()["request"]["status"] == "approved_for_sandbox"
    assert client.get("/api/developer/ui-config", headers=auth(a["token"])).json()["version"] == 0
    built = client.post(f"/api/developer/requests/{request_id}/build-sandbox", headers=auth(a["token"]), json={})
    assert built.status_code == 200, built.text
    assert built.json()["request"]["status"] == "sandbox_ready"
    tested = client.post(f"/api/developer/requests/{request_id}/test-sandbox", headers=auth(a["token"]), json={})
    assert tested.status_code == 200, tested.text
    assert tested.json()["test_report"]["passed"] is True
    published = client.post(f"/api/developer/requests/{request_id}/publish-sandbox", headers=auth(a["token"]), json={})
    assert published.status_code == 200, published.text
    assert published.json()["config_version"] == 1
    active = client.get("/api/developer/ui-config", headers=auth(a["token"])).json()
    assert active["config"]["navigation"][0]["label"] == "My Dashboard"
    assert active["config"]["modules"][0]["key"] == "asset_register"

def test_developer_workspace_is_tenant_scoped(client):
    a, b = register(client), register(client)
    created = client.post("/api/developer/requests", headers=auth(a["token"]), json={
        "title": "Private workspace change", "request_text": "Add a company-only custom section.",
        "proposal": proposal()})
    assert created.status_code == 201, created.text
    request_id = created.json()["id"]
    assert client.get("/api/developer/requests", headers=auth(b["token"])).json()["items"] == []
    assert client.post(f"/api/developer/requests/{request_id}/approve", headers=auth(b["token"]), json={}).status_code == 403
    assert client.get("/api/developer/ui-config", headers=auth(b["token"])).json()["version"] == 0

def test_developer_manifest_rejects_executable_code_and_invalid_fields(client):
    a = register(client)
    bad = proposal()
    bad["modules"][0]["python"] = "import os; os.system('whoami')"
    response = client.post("/api/developer/requests", headers=auth(a["token"]), json={
        "title": "Unsafe code", "request_text": "Try to inject arbitrary executable source.",
        "proposal": bad})
    assert response.status_code == 422
    bad = proposal()
    bad["modules"][0]["fields"][0]["type"] = "javascript"
    response = client.post("/api/developer/requests", headers=auth(a["token"]), json={
        "title": "Unsupported code", "request_text": "Try an unsupported executable field type.",
        "proposal": bad})
    assert response.status_code == 422

def test_owner_can_reject_and_rejected_change_never_activates(client):
    a = register(client)
    created = client.post("/api/developer/requests", headers=auth(a["token"]), json={
        "title": "Rejected change", "request_text": "Propose a change that should be rejected.",
        "proposal": proposal()}).json()
    rejected = client.post(f"/api/developer/requests/{created['id']}/reject",
                           headers=auth(a["token"]), json={"note": "Not approved"})
    assert rejected.status_code == 200
    assert rejected.json()["status"] == "rejected"
    assert client.get("/api/developer/ui-config", headers=auth(a["token"])).json()["version"] == 0

def test_published_custom_module_records_are_tenant_scoped_and_schema_validated(client):
    a, b = register(client), register(client)
    created = client.post("/api/developer/requests", headers=auth(a["token"]), json={
        "title": "Publish a custom module", "request_text": "Add a private asset register for our company.",
        "proposal": proposal()})
    assert created.status_code == 201, created.text
    request_id = created.json()["id"]
    assert client.post(f"/api/developer/requests/{request_id}/analyze", headers=auth(a["token"]), json={}).status_code == 200
    assert client.post(f"/api/developer/requests/{request_id}/approve", headers=auth(a["token"]), json={}).status_code == 200
    assert client.post(f"/api/developer/requests/{request_id}/build-sandbox", headers=auth(a["token"]), json={}).status_code == 200
    assert client.post(f"/api/developer/requests/{request_id}/test-sandbox", headers=auth(a["token"]), json={}).status_code == 200
    assert client.post(f"/api/developer/requests/{request_id}/publish-sandbox", headers=auth(a["token"]), json={}).status_code == 200
    saved = client.post("/api/developer/modules/asset_register/records", headers=auth(a["token"]),
                        json={"data": {"asset_name": "Excavator"}})
    assert saved.status_code == 201, saved.text
    assert client.get("/api/developer/modules/asset_register/records", headers=auth(a["token"])).json()["items"][0]["data"]["asset_name"] == "Excavator"
    assert client.get("/api/developer/modules/asset_register/records", headers=auth(b["token"])).status_code == 404
    bad = client.post("/api/developer/modules/asset_register/records", headers=auth(a["token"]),
                      json={"data": {"asset_name": 12}})
    assert bad.status_code == 422

def test_company_owner_account_cannot_be_demoted_disabled_or_deleted(client):
    company = register(client)
    admin_token, _ = make_user(client, company["token"], "second-admin@example.com", "admin")
    owner_id = company["user"]["id"]
    demote = client.patch(f"/api/users/{owner_id}", headers=auth(admin_token), json={"role": "requester"})
    disable = client.patch(f"/api/users/{owner_id}", headers=auth(admin_token), json={"status": "disabled"})
    delete = client.delete(f"/api/users/{owner_id}", headers=auth(admin_token))
    direct_ui_change = client.post("/api/resources/module_field_settings", headers=auth(admin_token), json={"name": "Unsafe direct field change"})
    assert demote.status_code == 403
    assert disable.status_code == 403
    assert delete.status_code == 403
    assert direct_ui_change.status_code == 403
    self_disable = client.patch(f"/api/users/{owner_id}", headers=auth(company["token"]), json={"status": "disabled"})
    assert self_disable.status_code == 403
    me = client.get("/api/me", headers=auth(company["token"])).json()
    assert me["status"] == "active"
    assert me["company"]["owner_user_id"] == owner_id
