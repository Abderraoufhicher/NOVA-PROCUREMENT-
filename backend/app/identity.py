"""NOVA Identity relying-party support: OIDC discovery, PKCE code exchange,
RS256 validation via JWKS, revocation. Uses cryptography when available and
falls back to a pure-Python RSASSA-PKCS1-v1_5 verification (verify-only)."""
import json, time, urllib.request, urllib.parse, urllib.error
from .config import identity_config
from .security import b64url_decode

class IdentityUnavailable(Exception): pass
class IdentityInvalid(Exception): pass

_cache = {"discovery": None, "jwks": None, "at": 0}

def _get_json(url, timeout=5):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return json.loads(r.read().decode())
    except Exception as e:
        raise IdentityUnavailable(f"NOVA Identity unreachable: {e}")

def _post_form(url, data, timeout=5):
    body = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        raise IdentityInvalid(f"Identity token endpoint returned {e.code}")
    except Exception as e:
        raise IdentityUnavailable(f"NOVA Identity unreachable: {e}")

def discovery(cfg=None):
    cfg = cfg or identity_config()
    if not cfg["issuer"]:
        raise IdentityUnavailable("NOVA Identity is not configured (IDENTITY_ISSUER unset)")
    if _cache["discovery"] and time.time() - _cache["at"] < 300:
        return _cache["discovery"]
    try:
        doc = _get_json(f"{cfg['issuer']}/.well-known/openid-configuration")
    except IdentityUnavailable:
        # Conventional fallbacks if discovery is unavailable but issuer is set.
        doc = {}
    iss = cfg["issuer"]
    doc.setdefault("issuer", iss)
    doc.setdefault("authorization_endpoint", f"{iss}/oauth/authorize")
    doc.setdefault("token_endpoint", f"{iss}/oauth/token")
    doc.setdefault("revocation_endpoint", f"{iss}/oauth/revoke")
    doc.setdefault("jwks_uri", cfg["jwks_url"] or f"{iss}/.well-known/jwks.json")
    _cache.update(discovery=doc, at=time.time())
    return doc

def fetch_jwks(cfg=None):
    cfg = cfg or identity_config()
    url = cfg["jwks_url"] or discovery(cfg).get("jwks_uri")
    if not url:
        raise IdentityUnavailable("No JWKS URL configured")
    return _get_json(url)

def _rsa_verify_pure(signing_input: bytes, signature: bytes, n: int, e: int) -> bool:
    import hashlib
    k = (n.bit_length() + 7) // 8
    if len(signature) != k:
        return False
    m = pow(int.from_bytes(signature, "big"), e, n).to_bytes(k, "big")
    digest = hashlib.sha256(signing_input).digest()
    prefix = bytes.fromhex("3031300d060960864801650304020105000420")  # SHA-256 DigestInfo
    expected_tail = prefix + digest
    if not m.startswith(b"\x00\x01"):
        return False
    sep = m.find(b"\x00", 2)
    if sep < 0 or m[2:sep] != b"\xff" * (sep - 2):
        return False
    return m[sep + 1:] == expected_tail

def _rsa_verify(signing_input, signature, jwk):
    n = int.from_bytes(b64url_decode(jwk["n"]), "big")
    e = int.from_bytes(b64url_decode(jwk["e"]), "big")
    try:
        from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicNumbers
        from cryptography.hazmat.primitives.asymmetric import padding
        from cryptography.hazmat.primitives import hashes
        from cryptography.exceptions import InvalidSignature
        pub = RSAPublicNumbers(e, n).public_key()
        try:
            pub.verify(signature, signing_input, padding.PKCS1v15(), hashes.SHA256())
            return True
        except InvalidSignature:
            return False
    except ImportError:
        return _rsa_verify_pure(signing_input, signature, n, e)

def validate_rs256(token: str, cfg=None, expected_nonce=None, jwks=None):
    """Validate iss/aud/exp/nonce + RS256 signature. Raises IdentityInvalid/Unavailable."""
    cfg = cfg or identity_config()
    try:
        head_b, payload_b, sig_b = token.split(".")
        header = json.loads(b64url_decode(head_b))
        claims = json.loads(b64url_decode(payload_b))
        signature = b64url_decode(sig_b)
    except Exception:
        raise IdentityInvalid("Malformed token")
    if header.get("alg") != "RS256":
        raise IdentityInvalid("Token alg is not RS256")
    if claims.get("iss") != cfg["issuer"]:
        raise IdentityInvalid("Invalid issuer")
    aud = claims.get("aud")
    auds = aud if isinstance(aud, list) else [aud]
    if cfg["audience"] not in auds and cfg["client_id"] not in auds:
        raise IdentityInvalid("Invalid audience")
    if int(claims.get("exp", 0)) < int(time.time()):
        raise IdentityInvalid("Token expired")
    if expected_nonce and claims.get("nonce") != expected_nonce:
        raise IdentityInvalid("Invalid nonce")
    if not claims.get("sub"):
        raise IdentityInvalid("Token has no subject")
    keys = (jwks or fetch_jwks(cfg)).get("keys", [])
    kid = header.get("kid")
    candidates = [k for k in keys if not kid or k.get("kid") == kid]
    if not candidates:
        raise IdentityInvalid("No matching JWKS key")
    signing_input = f"{head_b}.{payload_b}".encode()
    if not any(_rsa_verify(signing_input, signature, k) for k in candidates):
        raise IdentityInvalid("Invalid token signature")
    return claims

def exchange_code(code, code_verifier, redirect_uri, cfg=None):
    cfg = cfg or identity_config()
    doc = discovery(cfg)
    data = {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri,
            "client_id": cfg["client_id"], "code_verifier": code_verifier}
    if cfg["client_secret"]:
        data["client_secret"] = cfg["client_secret"]
    return _post_form(doc["token_endpoint"], data)

def revoke(token, cfg=None):
    cfg = cfg or identity_config()
    doc = discovery(cfg)
    data = {"token": token, "client_id": cfg["client_id"]}
    if cfg["client_secret"]:
        data["client_secret"] = cfg["client_secret"]
    return _post_form(doc["revocation_endpoint"], data)
