import json, time
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa, padding
from cryptography.hazmat.primitives import hashes
from conftest import register, auth
from app import identity as idp
from app.config import identity_config
from app.security import b64url

ISSUER = "https://identity.example.test"
REDIRECT = "https://procurement.example.test/auth/callback"

_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

def _jwk(key, kid="test-key-1"):
    nums = key.public_key().public_numbers()
    return {"kty": "RSA", "kid": kid, "use": "sig", "alg": "RS256",
            "n": b64url(nums.n.to_bytes((nums.n.bit_length() + 7) // 8, "big")),
            "e": b64url(nums.e.to_bytes((nums.e.bit_length() + 7) // 8, "big"))}

JWKS = {"keys": [_jwk(_key)]}

def make_token(key=_key, kid="test-key-1", alg="RS256", **overrides):
    now = int(time.time())
    claims = {"iss": ISSUER, "aud": "nova-procurement", "sub": "user-123",
              "email": "sso.user@example.com", "email_verified": True,
              "name": "SSO User", "iat": now, "exp": now + 600, "nonce": "nonce-1"}
    claims.update(overrides)
    head = b64url(json.dumps({"alg": alg, "typ": "JWT", "kid": kid}).encode())
    body = b64url(json.dumps(claims).encode())
    signing = f"{head}.{body}".encode()
    sig = key.sign(signing, padding.PKCS1v15(), hashes.SHA256())
    return f"{head}.{body}.{b64url(sig)}"

@pytest.fixture()
def idp_env(monkeypatch):
    monkeypatch.setenv("IDENTITY_ISSUER", ISSUER)
    monkeypatch.setenv("IDENTITY_CLIENT_ID", "nova-procurement")
    monkeypatch.setenv("IDENTITY_AUDIENCE", "nova-procurement")
    monkeypatch.setenv("IDENTITY_REDIRECT_URIS", REDIRECT)
    monkeypatch.setattr(idp, "fetch_jwks", lambda cfg=None: JWKS)
    idp._cache.update(discovery=None, jwks=None, at=0)
    return identity_config()

def test_validate_rs256_happy(idp_env):
    claims = idp.validate_rs256(make_token(), idp_env, expected_nonce="nonce-1", jwks=JWKS)
    assert claims["sub"] == "user-123"

@pytest.mark.parametrize("kwargs,nonce", [
    ({"iss": "https://evil.example.test"}, "nonce-1"),          # wrong issuer
    ({"aud": "nova-people"}, "nonce-1"),                            # wrong audience
    ({"exp": int(time.time()) - 10}, "nonce-1"),                 # expired
    ({}, "wrong-nonce"),                                         # nonce mismatch
    ({"sub": ""}, "nonce-1"),                                    # no subject
    ({"alg": "HS256"}, "nonce-1"),                               # alg confusion
    ({"kid": "unknown-kid"}, "nonce-1"),                         # unknown kid
])
def test_validate_rs256_negative(idp_env, kwargs, nonce):
    with pytest.raises(idp.IdentityInvalid):
        idp.validate_rs256(make_token(**kwargs), idp_env, expected_nonce=nonce, jwks=JWKS)

def test_validate_rs256_bad_signature(idp_env):
    with pytest.raises(idp.IdentityInvalid):
        idp.validate_rs256(make_token(key=_other_key), idp_env,
                           expected_nonce="nonce-1", jwks=JWKS)
    with pytest.raises(idp.IdentityInvalid):
        idp.validate_rs256("not-a-token", idp_env, jwks=JWKS)

def test_sso_config_pkce_and_redirect_allowlist(client, idp_env, monkeypatch):
    monkeypatch.setattr(idp, "discovery", lambda cfg=None: {
        "issuer": ISSUER, "authorization_endpoint": f"{ISSUER}/oauth/authorize",
        "token_endpoint": f"{ISSUER}/oauth/token",
        "revocation_endpoint": f"{ISSUER}/oauth/revoke",
        "jwks_uri": f"{ISSUER}/.well-known/jwks.json"})
    r = client.get("/api/auth/sso/config", params={"redirect_uri": REDIRECT})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["enabled"] is True and body["client_id"] == "nova-procurement"
    assert "code_challenge_method=S256" in body["authorize_url"]
    assert body["code_verifier"] and body["nonce"] and body["state"]
    r = client.get("/api/auth/sso/config",
                   params={"redirect_uri": "https://evil.example.test/cb"})
    assert r.status_code == 400

def test_sso_callback_pending_user_then_assign(client, idp_env, monkeypatch):
    token = make_token(sub="pending-1", email="pending1@example.com")
    monkeypatch.setattr(idp, "exchange_code",
                        lambda code, verifier, redirect, cfg=None: {
                            "id_token": token, "refresh_token": "refresh-1"})
    r = client.post("/api/auth/sso/callback",
                    json={"code": "code-1", "code_verifier": "v", "redirect_uri": REDIRECT,
                          "nonce": "nonce-1", "state": "state-1"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["pending"] is True
    assert body["user"]["company_id"] is None and body["user"]["role"] == "pending"
    # pending user has no tenant access
    assert client.get("/api/resources/partners", headers=auth(body["token"])).status_code == 403
    assert client.get("/api/dashboard", headers=auth(body["token"])).status_code == 403
    # admin assigns company + role; then access works with own RBAC
    owner = register(client)
    pending = client.get("/api/users/pending", headers=auth(owner["token"])).json()
    assert any(u["email"] == "pending1@example.com" for u in pending)
    uid = [u for u in pending if u["email"] == "pending1@example.com"][0]["id"]
    assigned = client.post(f"/api/users/{uid}/assign", headers=auth(owner["token"]),
                           json={"role": "purchaser"})
    assert assigned.status_code == 200 and assigned.json()["role"] == "purchaser"
    assert client.get("/api/resources/partners", headers=auth(body["token"])).status_code == 200
    # second SSO login maps by (iss, sub) to the same assigned user
    r2 = client.post("/api/auth/sso/callback",
                     json={"code": "code-2", "code_verifier": "v", "redirect_uri": REDIRECT,
                           "nonce": "nonce-1", "state": "state-1"})
    assert r2.json()["pending"] is False
    assert r2.json()["user"]["id"] == uid

def test_sso_callback_rejects_bad_redirect_and_token(client, idp_env, monkeypatch):
    monkeypatch.setattr(idp, "exchange_code",
                        lambda code, verifier, redirect, cfg=None: {
                            "id_token": make_token(aud="nova-people")})
    r = client.post("/api/auth/sso/callback",
                    json={"code": "c", "code_verifier": "v",
                          "redirect_uri": "https://evil.example.test/cb", "nonce": "nonce-1", "state": "state-1"})
    assert r.status_code == 400
    r = client.post("/api/auth/sso/callback",
                    json={"code": "c", "code_verifier": "v", "redirect_uri": REDIRECT,
                          "nonce": "nonce-1", "state": "state-1"})
    assert r.status_code == 401  # wrong audience

def test_identity_down_503_local_sessions_survive(client, idp_env, monkeypatch):
    owner = register(client)
    def boom(*a, **k):
        raise idp.IdentityUnavailable("NOVA Identity unreachable: simulated outage")
    monkeypatch.setattr(idp, "exchange_code", boom)
    r = client.post("/api/auth/sso/callback",
                    json={"code": "c", "code_verifier": "v", "redirect_uri": REDIRECT,
                          "nonce": "nonce-1", "state": "state-1"})
    assert r.status_code == 503
    # existing local session + local login keep working during the outage
    assert client.get("/api/me", headers=auth(owner["token"])).status_code == 200
    login = client.post("/api/auth/login",
                        json={"email": owner["user"]["email"], "password": "password123"})
    assert login.status_code == 200

def test_sso_logout_revocation(client, idp_env, monkeypatch):
    calls = []
    monkeypatch.setattr(idp, "revoke", lambda token, cfg=None: calls.append(token) or {})
    r = client.post("/api/auth/sso/logout", json={"refresh_token": "refresh-1"})
    assert r.status_code == 200 and r.json()["revoked"] is True
    assert calls == ["refresh-1"]
    r = client.post("/api/auth/sso/logout", json={})
    assert r.json()["local_only"] is True

def test_sso_unconfigured(client, monkeypatch):
    monkeypatch.delenv("IDENTITY_ISSUER", raising=False)
    r = client.get("/api/auth/sso/config")
    assert r.json()["enabled"] is False
    r = client.post("/api/auth/sso/callback",
                    json={"code": "c", "code_verifier": "v", "redirect_uri": REDIRECT})
    assert r.status_code == 503
