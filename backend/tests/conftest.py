import os, tempfile
os.environ.setdefault("DATABASE_URL", f"sqlite:///{tempfile.mkdtemp()}/test.db")
os.environ.setdefault("JWT_SECRET", "test-secret")
os.environ.setdefault("LICENSE_SIGNING_SECRET", "test-license-secret")
os.environ.setdefault("AUTH_RATE_LIMIT", "1000")
import pytest
from fastapi.testclient import TestClient
from app.db import Base, engine
from app.main import app

@pytest.fixture(scope="session")
def client():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    with TestClient(app) as c:
        yield c

_counter = [0]
def register(client, slug=None, hosting="cloud", settings=None):
    _counter[0] += 1
    n = _counter[0]
    slug = slug or f"co-{n}"
    payload = {"email": f"admin{n}@example.com", "password": "password123", "name": "Admin",
               "company_name": f"Company {n}", "slug": slug, "hosting_mode": hosting}
    if settings:
        payload["settings"] = settings
    r = client.post("/api/auth/register", json=payload)
    assert r.status_code == 201, r.text
    return r.json()

def auth(token):
    return {"Authorization": f"Bearer {token}"}

def make_user(client, admin_token, email, role):
    r = client.post("/api/users", headers=auth(admin_token),
                    json={"email": email, "password": "password123", "name": email, "role": role})
    assert r.status_code == 201, r.text
    login = client.post("/api/auth/login", json={"email": email, "password": "password123"})
    assert login.status_code == 200, login.text
    return login.json()["token"], r.json()["id"]

def create(client, token, resource, payload):
    r = client.post(f"/api/resources/{resource}", headers=auth(token), json=payload)
    assert r.status_code == 201, (resource, r.text)
    return r.json()
