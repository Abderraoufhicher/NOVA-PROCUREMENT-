import base64, hashlib, hmac, json, secrets, time
from .config import JWT_SECRET, JWT_EXPIRE_MINUTES, LICENSE_SIGNING_SECRET

def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 200_000)
    return f"pbkdf2_sha256$200000${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"

def verify_password(password: str, stored: str) -> bool:
    try:
        _, iters, salt_b64, dk_b64 = stored.split("$")
        dk = hashlib.pbkdf2_hmac("sha256", password.encode(), base64.b64decode(salt_b64), int(iters))
        return hmac.compare_digest(base64.b64encode(dk).decode(), dk_b64)
    except Exception:
        return False

def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()

def b64url_decode(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))

def create_jwt(user_id, company_id, role) -> str:
    now = int(time.time())
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {"sub": str(user_id), "company_id": company_id, "role": role,
               "iat": now, "exp": now + JWT_EXPIRE_MINUTES * 60, "iss": "nova-procurement"}
    signing = f"{b64url(json.dumps(header).encode())}.{b64url(json.dumps(payload).encode())}"
    sig = hmac.new(JWT_SECRET.encode(), signing.encode(), hashlib.sha256).digest()
    return f"{signing}.{b64url(sig)}"

def decode_jwt(token: str):
    try:
        head, payload, sig = token.split(".")
        expected = b64url(hmac.new(JWT_SECRET.encode(), f"{head}.{payload}".encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(expected, sig):
            return None
        data = json.loads(b64url_decode(payload))
        if data.get("exp", 0) < int(time.time()):
            return None
        return data
    except Exception:
        return None

def pkce_pair():
    verifier = secrets.token_urlsafe(64)
    challenge = b64url(hashlib.sha256(verifier.encode()).digest())
    return verifier, challenge

def sign_license(payload: dict) -> str:
    body = b64url(json.dumps(payload, sort_keys=True).encode())
    sig = b64url(hmac.new(LICENSE_SIGNING_SECRET.encode(), body.encode(), hashlib.sha256).digest())
    return f"{body}.{sig}"

def verify_license(token: str):
    """Offline signed-license validation (HMAC; manage the secret out-of-band in prod)."""
    try:
        body, sig = token.strip().split(".")
        expected = b64url(hmac.new(LICENSE_SIGNING_SECRET.encode(), body.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(expected, sig):
            return None
        return json.loads(b64url_decode(body))
    except Exception:
        return None
