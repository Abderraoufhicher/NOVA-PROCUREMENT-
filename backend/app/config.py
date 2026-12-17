import os

def env(name, default=""):
    return os.getenv(name, default)

DATABASE_URL = env("DATABASE_URL", "sqlite:///./nova_procurement.db")
JWT_SECRET = env("JWT_SECRET", "dev-only-change-me" if env("APP_ENV", "development").lower() not in ("production", "prod") else "")
JWT_EXPIRE_MINUTES = int(env("JWT_EXPIRE_MINUTES", "10080"))
CORS_ORIGINS = [o.strip() for o in env("CORS_ORIGINS", "*" if env("APP_ENV", "development").lower() not in ("production", "prod") else "").split(",") if o.strip()]
APP_ENV = env("APP_ENV", "development")
AUTH_RATE_LIMIT = int(env("AUTH_RATE_LIMIT", "30"))  # per minute per ip+identifier
MAX_UPLOAD_BYTES = int(env("MAX_UPLOAD_BYTES", str(10 * 1024 * 1024)))
LICENSE_SIGNING_SECRET = env("LICENSE_SIGNING_SECRET", "dev-license-secret" if env("APP_ENV", "development").lower() not in ("production", "prod") else "")
LICENSE_GRACE_DAYS = int(env("LICENSE_GRACE_DAYS", "14"))
SMTP_HOST = env("SMTP_HOST", "")
SMTP_PORT = int(env("SMTP_PORT", "587"))
SMTP_FROM = env("SMTP_FROM", "")


def validate_production_config():
    """Fail closed before serving production traffic when secrets/origins are unsafe."""
    if APP_ENV.lower() not in ("production", "prod"):
        return
    for name, value in (("JWT_SECRET", JWT_SECRET), ("LICENSE_SIGNING_SECRET", LICENSE_SIGNING_SECRET)):
        if not value or len(value) < 32 or value.startswith("dev-"):
            raise RuntimeError(f"{name} must be a unique high-entropy secret (at least 32 characters) in production")
    if not CORS_ORIGINS or "*" in CORS_ORIGINS:
        raise RuntimeError("CORS_ORIGINS must contain explicit trusted origins in production")
    if any(not (origin.startswith("https://") or origin.startswith("http://")) for origin in CORS_ORIGINS):
        raise RuntimeError("Every production CORS_ORIGINS entry must be an absolute HTTP(S) origin")

# Canonical roles. Display names: Admin / FullAccess / Access / Requester /
# Approver / Purchaser / Auditor. Aliases (any case, spaces/hyphens) are
# normalized on input; responses carry both `role` (canonical) and
# `role_label` (display).
ROLES = ["admin", "full_access", "access", "requester", "approver",
         "purchaser", "auditor"]
ROLE_LABELS = {"admin": "Admin", "full_access": "FullAccess", "access": "Access",
               "requester": "Requester", "approver": "Approver",
               "purchaser": "Purchaser", "auditor": "Auditor", "pending": "Pending"}
ROLE_ALIASES = {"fullaccess": "full_access", "full-access": "full_access",
                "full access": "full_access", "owner": "admin",
                "administrator": "admin", "buyer": "purchaser"}

def normalize_role(role):
    if not role:
        return None
    r = str(role).strip().lower()
    r = ROLE_ALIASES.get(r, r.replace("-", "_").replace(" ", "_"))
    return r if r in ROLES else None

READ_ONLY_ROLES = {"auditor"}
ADMIN_ROLES = {"admin"}                    # company/user administration
FULL_ROLES = {"admin", "full_access"}      # unrestricted domain write
# Roles allowed to see money detail (AP, evaluations, analytics money).
SENSITIVE_ROLES = {"admin", "full_access", "access", "approver", "purchaser", "auditor"}

PLANS = {
    "trial": {"entitlements": ["procurement"], "limits": {"users": 5, "purchase_requests": 100}},
    "starter": {"entitlements": ["procurement"], "limits": {"users": 15, "purchase_requests": 1000}},
    "professional": {"entitlements": ["procurement", "reports", "api"], "limits": {"users": 50, "purchase_requests": 10000}},
    "enterprise": {"entitlements": ["procurement", "reports", "api", "sso"], "limits": {"users": 10000, "purchase_requests": 1000000}},
    "self_hosted": {"entitlements": ["procurement", "reports", "api", "sso"], "limits": {"users": 10000, "purchase_requests": 1000000}},
}
RESERVED_SLUGS = {"www", "api", "admin", "app", "platform", "support", "help", "mail",
                  "billing", "auth", "login", "register", "public", "static", "nova",
                  "root", "system", "internal", "test", "demo", "dev", "staging", "prod",
                  "procurement", "purchasing"}

PRODUCT_CATALOG_ENTRY = {
    "key": "nova-procurement",
    "name": "NOVA Procurement",
    "description": "Independent procurement SaaS (purchase requests, approvals, "
                   "tenders, purchase orders, receivings, accounts payable, "
                   "inventory, supplier evaluation, analytics).",
    "identity_client_id": "nova-procurement",
    "identity_audience": "nova-procurement",
    "oidc_scopes": ["openid", "profile", "email"],
    "entitlement": "procurement",
    "hosting_modes": ["cloud", "self_hosted"],
    "workspace_slug_pattern": "{slug}",
    "registration": "external_config",
}

def identity_config():
    issuer = env("IDENTITY_ISSUER", "").rstrip("/")
    return {
        "issuer": issuer,
        "client_id": env("IDENTITY_CLIENT_ID", "nova-procurement"),
        "audience": env("IDENTITY_AUDIENCE", "nova-procurement"),
        "client_secret": env("IDENTITY_CLIENT_SECRET", ""),
        "jwks_url": env("IDENTITY_JWKS_URL", f"{issuer}/.well-known/jwks.json" if issuer else ""),
        "redirect_uris": [u.strip() for u in env("IDENTITY_REDIRECT_URIS", "").split(",") if u.strip()],
        "enabled": bool(issuer),
    }
