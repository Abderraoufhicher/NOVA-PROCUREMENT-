"""NOVA Procurement API — independent procurement SaaS (original product).

REST /api/* JSON, Bearer token auth, errors {detail}. Money/quantities are
Decimal, serialized as strings. Tenant isolation: every domain row carries
company_id and every query is scoped to the caller's company; cross-tenant
access is 404. RBAC (Admin/FullAccess/Access/Requester/Approver/Purchaser/
Auditor) is enforced server-side; Requesters only see their own requests.
Generic tenant CRUD: /api/resources/{resource} (hyphens or underscores).
Domain workflows: purchase requests (tabs, approval, conversion), purchase
orders (cart/draft/active/archive, partial receivings, returns), accounts
payable (invoices/returns/goods receipts/payment receipts), inventory,
analytics (+CSV), CSV import. See backend/README.md for the full contract."""
import csv, hashlib, io, json, re, secrets, smtplib, time
from collections import defaultdict
from datetime import datetime, timezone, timedelta, date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from email.message import EmailMessage
from urllib.parse import urlencode

from fastapi import FastAPI, APIRouter, Depends, HTTPException, Request, UploadFile, File
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse, Response
from sqlalchemy.orm import Session

from .config import (ROLES, ROLE_LABELS, normalize_role, READ_ONLY_ROLES, ADMIN_ROLES,
                     FULL_ROLES, SENSITIVE_ROLES, PLANS, RESERVED_SLUGS, CORS_ORIGINS,
                     AUTH_RATE_LIMIT, MAX_UPLOAD_BYTES, LICENSE_GRACE_DAYS, APP_ENV, validate_production_config,
                     SMTP_HOST, SMTP_PORT, SMTP_FROM, PRODUCT_CATALOG_ENTRY, identity_config)
from .db import get_db, Base, engine
from .models import (Company, User, AuditLog, DocumentBlob, RESOURCES, RESOURCE_MODELS,
                     READ_RESTRICTED, REQUESTER_OWNED)
from .security import hash_password, verify_password, create_jwt, decode_jwt, pkce_pair, verify_license
from . import identity as idp

app = FastAPI(title="NOVA Procurement API", version="1.0.0")
app.add_middleware(CORSMiddleware, allow_origins=CORS_ORIGINS, allow_credentials=True,
                   allow_methods=["*"], allow_headers=["*"])
router = APIRouter(prefix="/api")

COLUMN_FIELDS = {"parent_id", "reference_id", "assigned_user_id", "status",
                 "code", "name", "title", "description", "currency", "stage", "amount",
                 "total_amount", "paid_amount", "quantity", "unit_price", "idempotency_key"}
MONEY_FIELDS = {"amount", "total_amount", "paid_amount", "unit_price"}
HIDDEN_KEYS = {"invite_token_hash", "token_hash", "password", "password_hash"}
REFERENCE_PREFIX = {"purchase_requests": "PR", "purchase_orders": "PO", "tenders": "TND",
                    "contracts": "CTR", "supplier_invoices": "INV", "receivings": "RCV",
                    "goods_receipts": "GRN", "purchase_returns": "RET",
                    "invoice_returns": "CN", "payments": "PAY", "partners": "PTR",
                    "products": "PRD", "projects": "PRJ", "fixed_assets": "FA",
                    "stock_transfers": "TRF", "stock_writeoffs": "WO",
                    "inventorizations": "CNT", "tasks": "TSK"}
PR_STATUSES = {"draft", "submitted", "incoming", "approval", "approved",
               "rejected", "archive", "converted", "cancelled"}
PR_TABS = {  # tab -> statuses included
    "draft": {"draft"}, "submitted": {"submitted"},
    "incoming": {"submitted", "incoming", "approval"},
    "approval": {"incoming", "approval"}, "approved": {"approved", "converted"},
    "rejected": {"rejected"}, "archive": {"archive", "cancelled", "converted"},
    "all": PR_STATUSES}
PO_STATUSES = {"cart", "draft", "active", "partially_received", "received",
               "archive", "cancelled"}
_rate = defaultdict(list)

def D(v, default="0"):
    try:
        return Decimal(str(v)) if v is not None and v != "" else Decimal(default)
    except (InvalidOperation, ValueError):
        raise HTTPException(422, f"Invalid decimal value: {v!r}")

def money(v):
    return str(D(v).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))

def qty_str(v):
    return str(D(v).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP))

def data_of(obj):
    try: return json.loads(obj.data or "{}")
    except Exception: return {}

def set_data(obj, data):
    obj.data = json.dumps(data, default=str)

def audit(db, user, action, resource, rid=None, detail=""):
    db.add(AuditLog(company_id=getattr(user, "company_id", None), user_id=getattr(user, "id", None),
                    action=action, resource=resource, resource_id=rid, detail=str(detail)[:500]))

def serialize(obj, user=None):
    if obj is None: return None
    out = {k: v for k, v in data_of(obj).items() if k not in HIDDEN_KEYS}
    for f in ["id", "company_id", "parent_id", "reference_id", "assigned_user_id",
              "status", "code", "name", "title", "description", "currency", "stage",
              "idempotency_key", "created_by"]:
        out[f] = getattr(obj, f)
    for f in MONEY_FIELDS | {"quantity"}:
        v = getattr(obj, f)
        out[f] = str(v) if v is not None else None
    out["created_at"] = obj.created_at.isoformat() if obj.created_at else None
    out["updated_at"] = obj.updated_at.isoformat() if obj.updated_at else None
    return out

def company_out(c):
    return {"id": c.id, "name": c.name, "slug": c.slug, "hosting_mode": c.hosting_mode,
            "plan": c.plan, "entitlements": c.entitlements_list(), "currency": c.currency,
            "country": c.country, "timezone": c.timezone, "status": c.status,
            "settings": c.settings_dict(), "owner_user_id": c.owner_user_id,
            "license_expires_at": c.license_expires_at.isoformat() if c.license_expires_at else None,
            "license_status": license_status(c)}

def user_out(u, company=None):
    return {"id": u.id, "email": u.email, "name": u.name, "role": u.role,
            "role_label": ROLE_LABELS.get(u.role, u.role), "status": u.status,
            "company_id": u.company_id, "department_id": u.department_id,
            "branch_id": u.branch_id, "phone": getattr(u, "phone", "") or "",
            "job_title": getattr(u, "job_title", "") or "",
            "email_notifications": (json.loads(getattr(u, "profile_settings", "{}") or "{}").get("email_notifications", True)),
            "company": company_out(company) if company else None}

def license_status(c):
    if not c.license_expires_at:
        return "active" if c.hosting_mode == "cloud" else "unlicensed"
    exp = c.license_expires_at
    if exp.tzinfo is None: exp = exp.replace(tzinfo=timezone.utc)
    now = datetime.now(timezone.utc)
    if now <= exp: return "active"
    if now <= exp + timedelta(days=LICENSE_GRACE_DAYS): return "grace"
    return "expired"

def auth_payload(user, company):
    token = create_jwt(user.id, user.company_id, user.role)
    return {"token": token, "access_token": token, "token_type": "bearer",
            "user": user_out(user, company),
            "company": company_out(company) if company else None}

# ---------- auth deps ----------
def current_user(request: Request, db: Session = Depends(get_db)):
    auth = request.headers.get("authorization", "")
    if not auth.lower().startswith("bearer "):
        raise HTTPException(401, "Missing bearer token")
    payload = decode_jwt(auth[7:].strip())
    if not payload:
        raise HTTPException(401, "Invalid or expired token")
    user = db.query(User).filter(User.id == int(payload["sub"])).first()
    if not user or user.status == "disabled":
        raise HTTPException(401, "User not found or disabled")
    return user

def require_company(user=Depends(current_user), db: Session = Depends(get_db)):
    if not user.company_id or user.status == "pending":
        raise HTTPException(403, "Account is pending: no company assigned. An administrator must assign a company and role.")
    company = db.query(Company).filter(Company.id == user.company_id).first()
    if not company:
        raise HTTPException(403, "Company not found")
    if "procurement" not in company.entitlements_list():
        raise HTTPException(403, "Company plan does not include the procurement entitlement")
    return user

def get_company(db, user):
    return db.query(Company).filter(Company.id == user.company_id).first()

def require_company_owner(db, user):
    company = get_company(db, user)
    if not company or company.owner_user_id != user.id:
        raise HTTPException(403, "Only the registered company owner can change company interface settings")
    return company

def check_license_write(db, user):
    # No data lock: reads/exports always work; only writes stop after grace.
    c = get_company(db, user)
    if c and license_status(c) == "expired":
        raise HTTPException(403, "License expired beyond grace period; writes are blocked but data remains readable and exportable")

def rate_limit(request: Request, identifier: str):
    key = f"{request.client.host if request.client else '?'}:{(identifier or '').lower()}"
    now = time.time()
    _rate[key] = [t for t in _rate[key] if now - t < 60]
    if len(_rate[key]) >= AUTH_RATE_LIMIT:
        raise HTTPException(429, "Too many authentication attempts; try again later")
    _rate[key].append(now)

# ---------- RBAC / scoping ----------
def norm_resource(resource):
    return (resource or "").replace("-", "_")

def can_read(user, resource):
    if user.role in FULL_ROLES:
        return True
    if resource in READ_RESTRICTED:
        return user.role in READ_RESTRICTED[resource]
    return user.role in ROLES

def require_read(user, resource):
    if not can_read(user, resource):
        raise HTTPException(403, f"Role {ROLE_LABELS.get(user.role, user.role)} cannot read {resource}")

def can_write(user, resource):
    if user.role in READ_ONLY_ROLES:
        return False
    if user.role in FULL_ROLES:
        return True
    return user.role in RESOURCES.get(resource, [])

def require_write(user, resource):
    if not can_write(user, resource):
        raise HTTPException(403, f"Role {ROLE_LABELS.get(user.role, user.role)} cannot write {resource}")

def visible(user, resource, obj, db=None):
    """Requester row-level scope on top of tenant scope, including PR line items."""
    if user.role != "requester":
        return True
    if resource == "purchase_request_items":
        parent = db.query(RESOURCE_MODELS["purchase_requests"]).filter(
            RESOURCE_MODELS["purchase_requests"].company_id == user.company_id,
            RESOURCE_MODELS["purchase_requests"].id == obj.parent_id).first() if db else None
        return bool(parent and (parent.created_by == user.id or parent.assigned_user_id == user.id
                                or data_of(parent).get("requester_id") == user.id))
    if resource in REQUESTER_OWNED:
        d = data_of(obj)
        return (obj.created_by == user.id or obj.assigned_user_id == user.id or
                d.get("requester_id") == user.id)
    return True

def get_obj(db, user, resource, rid, check_read=True):
    if check_read:
        require_read(user, resource)
    model = RESOURCE_MODELS[resource]
    obj = (db.query(model).filter(model.company_id == user.company_id, model.id == rid).first())
    if not obj or not visible(user, resource, obj, db):
        raise HTTPException(404, f"{resource[:-1].replace('_', ' ')} not found")
    return obj

def all_objs(db, user, resource):
    model = RESOURCE_MODELS[resource]
    rows = db.query(model).filter(model.company_id == user.company_id).all()
    return [r for r in rows if visible(user, resource, r, db)]

def find_tenant(db, user, resource, rid):
    if not rid:
        return None
    try:
        rid = int(rid)
    except (TypeError, ValueError):
        return None
    model = RESOURCE_MODELS[resource]
    return db.query(model).filter(model.company_id == user.company_id, model.id == rid).first()

REF_MAP = {"partner_id": "partners", "supplier_id": "partners", "customer_id": "partners",
           "partner_contact_id": "partner_contacts", "branch_id": "branches",
           "department_id": "departments", "cost_center_id": "cost_centers",
           "contract_id": "contracts", "tender_id": "tenders",
           "tender_template_id": "tender_templates", "product_id": "products",
           "product_group_id": "product_groups", "group_id": "groups",
           "project_id": "projects", "project_estimate_id": "project_estimates",
           "fixed_asset_id": "fixed_assets", "warehouse_id": "warehouses",
           "from_warehouse_id": "warehouses", "to_warehouse_id": "warehouses",
           "stock_item_id": "stock_items", "delivery_address_id": "delivery_addresses",
           "purchase_request_id": "purchase_requests",
           "purchase_order_id": "purchase_orders", "receiving_id": "receivings",
           "goods_receipt_id": "goods_receipts", "invoice_id": "supplier_invoices",
           "supplier_invoice_id": "supplier_invoices", "document_id": "documents",
           "evaluation_criterion_id": "evaluation_criteria",
           "supplier_catalog_id": "supplier_catalogs", "catalog_id": "purchase_catalog",
           "task_id": "tasks", "tag_id": "tags"}

def _validate_refs(db, user, data):
    """Cross-tenant references are rejected (no existence leak beyond the id given)."""
    for key, res in REF_MAP.items():
        rid = data.get(key)
        if rid and not find_tenant(db, user, res, rid):
            raise HTTPException(422, f"Referenced {res[:-1].replace('_', ' ')} {rid} not found in this company")
    for item in data.get("items") or []:
        if isinstance(item, dict) and item.get("product_id") and \
                not find_tenant(db, user, "products", item["product_id"]):
            raise HTTPException(422, f"Referenced product {item['product_id']} not found in this company")

def normalize_items(items):
    """Validate/normalize line items; money as Decimal strings, line totals computed."""
    out = []
    for i, item in enumerate(items or []):
        if not isinstance(item, dict):
            raise HTTPException(422, "items must be objects")
        qty = D(item.get("quantity", "1"))
        price = D(item.get("unit_price", "0"))
        if qty < 0 or price < 0:
            raise HTTPException(422, "item quantity/unit_price cannot be negative")
        row = dict(item)
        row["quantity"] = qty_str(qty)
        row["unit_price"] = money(price)
        row["line_total"] = money(qty * price)
        if "received_quantity" in row:
            row["received_quantity"] = qty_str(row["received_quantity"])
        if "returned_quantity" in row:
            row["returned_quantity"] = qty_str(row["returned_quantity"])
        out.append(row)
    return out

def items_total(items):
    return sum((D(i.get("line_total", D(i.get("quantity", 0)) * D(i.get("unit_price", 0))))
                for i in items or []), Decimal("0"))

def split_payload(payload):
    cols, data = {}, {}
    for k, v in (payload or {}).items():
        if k in ("id", "company_id", "created_by", "created_at", "updated_at"):
            continue
        if k in COLUMN_FIELDS:
            cols[k] = D(v) if k in MONEY_FIELDS | {"quantity"} and v is not None else v
        else:
            data[k] = v
    if "items" in data:
        data["items"] = normalize_items(data["items"])
    return cols, data

def _assign_reference(db, resource, obj):
    if resource in REFERENCE_PREFIX and not obj.code:
        obj.code = f"{REFERENCE_PREFIX[resource]}-{datetime.now(timezone.utc).year}-{obj.id:06d}"
        db.flush()

def _raw_create(db, user, resource, payload):
    model = RESOURCE_MODELS[resource]
    cols, data = split_payload(payload)
    if cols.get("idempotency_key"):
        ex = db.query(model).filter(model.company_id == user.company_id,
                                    model.idempotency_key == cols["idempotency_key"]).first()
        if ex: return ex
    if data.get("items") is not None and cols.get("total_amount") is None:
        cols["total_amount"] = items_total(data["items"])
    obj = model(company_id=user.company_id, created_by=user.id,
                data=json.dumps(data, default=str), **cols)
    db.add(obj); db.flush()
    _assign_reference(db, resource, obj)
    return obj

def add_history(obj, user, action, detail=""):
    d = data_of(obj)
    hist = d.get("history") or []
    hist.append({"action": action, "detail": str(detail)[:300], "by_user_id": user.id,
                 "by_role": user.role, "at": datetime.now(timezone.utc).isoformat()})
    d["history"] = hist
    set_data(obj, d)
    return d

def notify(db, user, title, body="", assigned_user_id=None):
    return _raw_create(db, user, "notifications",
                       {"title": title, "name": title, "description": body, "status": "unread",
                        "assigned_user_id": assigned_user_id, "email_sent": False,
                        "email_status": "queued" if SMTP_HOST else "unconfigured"})

def send_email(to, subject, body):
    if not SMTP_HOST or not SMTP_FROM:
        return False, "unconfigured"
    try:
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = SMTP_FROM, to, subject
        msg.set_content(body)
        with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=10) as s:
            s.send_message(msg)
        return True, "sent"
    except Exception as e:
        return False, f"error: {e}"

def create_obj(db, user, resource, payload, commit=True):
    model = RESOURCE_MODELS[resource]
    cols, data = split_payload(payload)
    if cols.get("idempotency_key"):
        existing = db.query(model).filter(model.company_id == user.company_id,
                                          model.idempotency_key == cols["idempotency_key"]).first()
        if existing:
            return existing, False
    _validate_refs(db, user, data)
    if resource == "purchase_requests":
        status = cols.get("status") or "draft"
        if status not in PR_STATUSES:
            raise HTTPException(422, f"Invalid purchase request status {status!r}")
        cols["status"] = status
        data.setdefault("requester_id", user.id)
    if resource == "purchase_orders":
        status = cols.get("status") or "draft"
        if status not in PO_STATUSES:
            raise HTTPException(422, f"Invalid purchase order status {status!r}")
        cols["status"] = status
    if data.get("items") is not None and cols.get("total_amount") is None:
        cols["total_amount"] = items_total(data["items"])
    obj = model(company_id=user.company_id, created_by=user.id,
                data=json.dumps(data, default=str), **cols)
    db.add(obj); db.flush()
    _assign_reference(db, resource, obj)
    if resource in ("purchase_requests", "purchase_orders", "tenders"):
        add_history(obj, user, "created", obj.status)
    audit(db, user, "create", resource, obj.id)
    if commit: db.commit(); db.refresh(obj)
    return obj, True

def parse_date(v):
    if isinstance(v, date) and not isinstance(v, datetime):
        return v
    try:
        return date.fromisoformat(str(v)[:10])
    except Exception:
        raise HTTPException(422, f"Invalid date: {v!r}")

def parse_dt(v):
    if isinstance(v, datetime):
        dt = v
    else:
        try:
            dt = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
        except Exception:
            raise HTTPException(422, f"Invalid datetime: {v!r}")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt

def obj_date(obj, data=None):
    """Business date of a row: data date fields first, else created_at."""
    d = data if data is not None else data_of(obj)
    for k in ("date", "request_date", "order_date", "invoice_date", "due_date",
              "needed_by", "delivery_date"):
        if d.get(k):
            try: return parse_date(d[k])
            except HTTPException: pass
    return obj.created_at.date() if obj.created_at else date.today()

# ---------- health / config ----------
@app.get("/health")
def health_root(): return {"status": "ok", "service": "nova-procurement"}
@app.get("/ready")
def ready(db: Session = Depends(get_db)):
    db.execute(__import__("sqlalchemy").text("SELECT 1"))
    return {"status": "ready"}
@router.get("/health")
def health(): return {"status": "ok", "service": "nova-procurement"}

@router.get("/config")
def public_config():
    cfg = identity_config()
    return {"service": "nova-procurement", "roles": ROLES,
            "role_labels": {r: ROLE_LABELS[r] for r in ROLES},
            "resources": sorted(RESOURCES),
            "purchase_request_statuses": sorted(PR_STATUSES),
            "purchase_request_tabs": sorted(PR_TABS),
            "purchase_order_statuses": sorted(PO_STATUSES),
            "plans": PLANS, "hosting_modes": ["cloud", "self_hosted"],
            "identity": {"enabled": cfg["enabled"], "client_id": cfg["client_id"],
                         "audience": cfg["audience"], "issuer": cfg["issuer"] or None,
                         "redirect_uris": cfg["redirect_uris"]},
            "email": {"configured": bool(SMTP_HOST and SMTP_FROM)},
            "product_catalog_entry": {**PRODUCT_CATALOG_ENTRY,
                                      "redirect_uris": cfg["redirect_uris"]},
            "platform_note": "Registering the product catalog entry and the "
                             "nova-procurement Identity client in the platform "
                             "portal is external configuration."}

# ---------- auth (local) ----------
def slugify(s):
    return re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-")[:80]

@router.post("/auth/register", status_code=201)
def register(payload: dict, request: Request, db: Session = Depends(get_db)):
    rate_limit(request, payload.get("email", ""))
    email = (payload.get("email") or "").strip().lower()
    password = payload.get("password") or ""
    company_name = payload.get("company_name") or payload.get("company") or ""
    if not email or len(password) < 8 or not company_name:
        raise HTTPException(422, "email, password (>=8 chars) and company_name are required")
    if db.query(User).filter(User.email == email).first():
        raise HTTPException(409, "Email already registered")
    hosting = payload.get("hosting_mode", "cloud")
    if hosting not in ("cloud", "self_hosted"):
        raise HTTPException(422, "hosting_mode must be cloud or self_hosted")
    slug = slugify(payload.get("slug") or company_name)
    if not slug or slug in RESERVED_SLUGS:
        raise HTTPException(422, "Invalid or reserved slug")
    if db.query(Company).filter(Company.slug == slug).first():
        raise HTTPException(409, "Slug already taken")
    plan = payload.get("plan") or ("self_hosted" if hosting == "self_hosted" else "trial")
    if plan not in PLANS: raise HTTPException(422, "Unknown plan")
    settings = {"approval_threshold_amount": "10000", "default_currency": payload.get("currency", "USD")}
    if isinstance(payload.get("settings"), dict):
        settings.update(payload["settings"])
    company = Company(name=company_name, slug=slug, hosting_mode=hosting, plan=plan,
                      entitlements=json.dumps(PLANS[plan]["entitlements"]),
                      currency=payload.get("currency", "USD"), country=payload.get("country", ""),
                      timezone=payload.get("timezone", "UTC"), settings=json.dumps(settings))
    db.add(company); db.flush()
    user = User(company_id=company.id, email=email, name=payload.get("name", ""),
                password_hash=hash_password(password), role="admin", status="active")
    db.add(user); db.flush()
    company.owner_user_id = user.id
    audit(db, user, "register", "companies", company.id)
    db.commit(); db.refresh(user)
    return auth_payload(user, company)

@router.post("/auth/login")
def login(payload: dict, request: Request, db: Session = Depends(get_db)):
    email = (payload.get("email") or "").strip().lower()
    rate_limit(request, email)
    user = db.query(User).filter(User.email == email).first()
    if not user or not user.password_hash or not verify_password(payload.get("password") or "", user.password_hash):
        raise HTTPException(401, "Incorrect email or password")
    if user.status == "disabled":
        raise HTTPException(403, "Account disabled")
    company = get_company(db, user) if user.company_id else None
    return auth_payload(user, company)

# ---------- NOVA Identity SSO (OIDC relying party, client nova-procurement) ----------
@router.get("/auth/sso/config")
@router.get("/identity/config")
def sso_config(redirect_uri: str = ""):
    cfg = identity_config()
    if not cfg["enabled"]:
        return {"enabled": False, "client_id": cfg["client_id"], "audience": cfg["audience"],
                "issuer": None, "authorize_url": None, "launch_url": None,
                "message": "NOVA Identity not configured; local login remains available"}
    if redirect_uri and cfg["redirect_uris"] and redirect_uri not in cfg["redirect_uris"]:
        raise HTTPException(400, "redirect_uri is not in the allowlist")
    if cfg["redirect_uris"] and not redirect_uri:
        redirect_uri = cfg["redirect_uris"][0]
    try:
        doc = idp.discovery(cfg)
    except idp.IdentityUnavailable as e:
        raise HTTPException(503, str(e))
    verifier, challenge = pkce_pair()
    state, nonce = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    params = {"response_type": "code", "client_id": cfg["client_id"], "redirect_uri": redirect_uri,
              "scope": "openid profile email", "state": state, "nonce": nonce,
              "code_challenge": challenge, "code_challenge_method": "S256",
              "audience": cfg["audience"]}
    authorize_url = f"{doc['authorization_endpoint']}?{urlencode(params)}"
    return {"enabled": True, "issuer": cfg["issuer"], "client_id": cfg["client_id"],
            "audience": cfg["audience"], "jwks_url": cfg["jwks_url"],
            "authorize_url": authorize_url, "launch_url": authorize_url,
            "code_verifier": verifier, "code_challenge": challenge,
            "code_challenge_method": "S256", "state": state, "nonce": nonce,
            "redirect_uri": redirect_uri}

@router.post("/identity/callback")
@router.post("/auth/sso/callback")
def sso_callback(payload: dict, request: Request, db: Session = Depends(get_db)):
    cfg = identity_config()
    if not cfg["enabled"]:
        raise HTTPException(503, "NOVA Identity is not configured; use local login")
    rate_limit(request, "sso")
    redirect_uri = payload.get("redirect_uri") or ""
    if cfg["redirect_uris"] and redirect_uri not in cfg["redirect_uris"]:
        raise HTTPException(400, "redirect_uri is not in the allowlist")
    if not payload.get("code") or not payload.get("code_verifier"):
        raise HTTPException(422, "code and code_verifier are required")
    if not payload.get("state") or not payload.get("nonce"):
        raise HTTPException(422, "state and nonce are required for the SSO callback")
    try:
        tokens = idp.exchange_code(payload["code"], payload["code_verifier"], redirect_uri, cfg)
        id_token = tokens.get("id_token")
        if not id_token:
            raise idp.IdentityInvalid("Identity returned no ID token")
        claims = idp.validate_rs256(id_token, cfg, expected_nonce=payload["nonce"])
        if tokens.get("access_token") and tokens["access_token"] != id_token and tokens["access_token"].count(".") == 2:
            idp.validate_rs256(tokens["access_token"], cfg)
    except idp.IdentityUnavailable as e:
        raise HTTPException(503, f"{e}. Existing local sessions remain valid until expiry; local login is available.")
    except idp.IdentityInvalid as e:
        raise HTTPException(401, str(e))
    iss, sub = claims["iss"], str(claims["sub"])
    user = db.query(User).filter(User.identity_iss == iss, User.identity_sub == sub).first()
    if not user:
        email = (claims.get("email") or f"{sub}@identity.invalid").lower()
        existing = db.query(User).filter(User.email == email).first()
        if existing and claims.get("email_verified"):
            existing.identity_iss, existing.identity_sub = iss, sub
            user = existing
        else:
            # NEVER auto-grant: new SSO users are pending with no company/role.
            # A central account alone grants no access; own RBAC + entitlement decide.
            if existing:
                email = f"{sub}@identity.invalid"
            user = User(company_id=None, email=email, name=claims.get("name", ""),
                        password_hash="", role="pending", status="pending",
                        identity_iss=iss, identity_sub=sub)
            db.add(user)
        db.commit(); db.refresh(user)
    if user.status == "disabled":
        raise HTTPException(403, "Account disabled")
    company = get_company(db, user) if user.company_id else None
    if company and "procurement" not in company.entitlements_list():
        raise HTTPException(403, "Company plan does not include the procurement entitlement")
    out = auth_payload(user, company)
    out.update({"pending": user.company_id is None,
                "identity_refresh_token": tokens.get("refresh_token")})
    return out

@router.post("/auth/sso/logout")
def sso_logout(payload: dict):
    cfg = identity_config()
    token = payload.get("refresh_token") or payload.get("token") or ""
    if not cfg["enabled"] or not token:
        return {"revoked": False, "local_only": True,
                "message": "Local session discarded by client; no Identity revocation performed"}
    try:
        idp.revoke(token, cfg)
    except idp.IdentityUnavailable as e:
        raise HTTPException(503, str(e))
    except idp.IdentityInvalid as e:
        raise HTTPException(401, str(e))
    return {"revoked": True, "local_only": False}

@router.get("/me")
@router.get("/me")
@router.get("/auth/me")
def me(user=Depends(current_user), db: Session = Depends(get_db)):
    company = get_company(db, user) if user.company_id else None
    return {**user_out(user, company), "roles": ROLES,
            "role_labels": {r: ROLE_LABELS[r] for r in ROLES},
            "pending": user.company_id is None}

@router.patch("/me")
@router.patch("/auth/me")
def update_me(payload: dict, user=Depends(current_user), db: Session = Depends(get_db)):
    if any(k in payload for k in ("role", "company_id", "status", "department_id", "branch_id")):
        raise HTTPException(403, "Profile updates cannot change role, company, or account status")
    if "email" in payload:
        email = str(payload["email"] or "").strip().lower()
        if not email or "@" not in email:
            raise HTTPException(422, "A valid email is required")
        if db.query(User).filter(User.email == email, User.id != user.id).first():
            raise HTTPException(409, "Email is already in use")
        user.email = email
    if "name" in payload:
        user.name = str(payload["name"] or "").strip()[:255]
    if "phone" in payload:
        user.phone = str(payload["phone"] or "").strip()[:50]
    if "job_title" in payload:
        user.job_title = str(payload["job_title"] or "").strip()[:255]
    if "email_notifications" in payload:
        try:
            preferences = json.loads(user.profile_settings or "{}")
        except Exception:
            preferences = {}
        preferences["email_notifications"] = bool(payload["email_notifications"])
        user.profile_settings = json.dumps(preferences)
    db.commit(); db.refresh(user)
    return user_out(user, get_company(db, user) if user.company_id else None)

@router.post("/auth/change-password")
def change_password(payload: dict, user=Depends(current_user), db: Session = Depends(get_db)):
    if not verify_password(payload.get("current_password") or "", user.password_hash):
        raise HTTPException(400, "Current password is incorrect")
    new_password = payload.get("new_password") or ""
    if len(new_password) < 12:
        raise HTTPException(422, "New password must be at least 12 characters")
    user.password_hash = hash_password(new_password)
    db.commit()
    return {"changed": True}

# ---------- company / license / users ----------
@router.get("/company")
def company(user=Depends(require_company), db: Session = Depends(get_db)):
    return company_out(get_company(db, user))

@router.patch("/company")
def update_company(payload: dict, user=Depends(require_company), db: Session = Depends(get_db)):
    if user.role not in ADMIN_ROLES:
        raise HTTPException(403, "Only Admin can update company settings")
    check_license_write(db, user)
    c = get_company(db, user)
    for f in ("name", "currency", "country", "timezone", "hosting_mode"):
        if f in payload:
            if f == "hosting_mode" and payload[f] not in ("cloud", "self_hosted"):
                raise HTTPException(422, "hosting_mode must be cloud or self_hosted")
            setattr(c, f, payload[f])
    if "slug" in payload:
        new_slug = slugify(payload["slug"])
        if not new_slug or new_slug in RESERVED_SLUGS:
            raise HTTPException(422, "Invalid or reserved company slug")
        conflict = db.query(Company).filter(Company.slug == new_slug, Company.id != c.id).first()
        if conflict:
            raise HTTPException(409, "Company slug already taken")
        c.slug = new_slug
    if "settings" in payload:
        merged = c.settings_dict(); merged.update(payload["settings"] or {})
        c.settings = json.dumps(merged)
    audit(db, user, "update", "companies", c.id); db.commit()
    return company_out(c)

@router.get("/license")
def license_info(user=Depends(require_company), db: Session = Depends(get_db)):
    c = get_company(db, user)
    return {"hosting_mode": c.hosting_mode, "plan": c.plan, "entitlements": c.entitlements_list(),
            "status": license_status(c), "grace_days": LICENSE_GRACE_DAYS,
            "data_lock": False,
            "expires_at": c.license_expires_at.isoformat() if c.license_expires_at else None}

@router.post("/license/validate")
def license_validate(payload: dict, user=Depends(require_company), db: Session = Depends(get_db)):
    claims = verify_license(payload.get("license_key") or "")
    if not claims:
        raise HTTPException(400, "Invalid license signature")
    return {"valid": True, "claims": claims}

@router.post("/license/activate")
def license_activate(payload: dict, user=Depends(require_company), db: Session = Depends(get_db)):
    if user.role not in ADMIN_ROLES:
        raise HTTPException(403, "Only Admin can activate a license")
    claims = verify_license(payload.get("license_key") or "")
    if not claims:
        raise HTTPException(400, "Invalid license signature")
    c = get_company(db, user)
    if claims.get("slug") and claims["slug"] != c.slug:
        raise HTTPException(400, "License was issued for a different company slug")
    c.license_key = payload["license_key"]
    if claims.get("plan") in PLANS: c.plan = claims["plan"]
    if claims.get("entitlements"): c.entitlements = json.dumps(claims["entitlements"])
    if claims.get("expires_at"):
        c.license_expires_at = parse_dt(claims["expires_at"])
    audit(db, user, "activate", "licenses", c.id); db.commit()
    return license_info(user, db)

def _check_user_refs(db, user, payload):
    for field, res in (("department_id", "departments"), ("branch_id", "branches")):
        if payload.get(field) and not find_tenant(db, user, res, payload[field]):
            raise HTTPException(422, f"Referenced {res[:-1]} not found in this company")

@router.get("/users")
def list_users(user=Depends(require_company), db: Session = Depends(get_db)):
    if user.role not in FULL_ROLES and user.role != "auditor":
        raise HTTPException(403, "Only Admin/FullAccess/Auditor can list users")
    return [user_out(u) for u in db.query(User).filter(User.company_id == user.company_id).all()]

@router.get("/users/pending")
def pending_users(user=Depends(require_company), db: Session = Depends(get_db)):
    if user.role not in ADMIN_ROLES:
        raise HTTPException(403, "Only Admin can view pending users")
    return [user_out(u) for u in db.query(User).filter(User.company_id.is_(None),
                                                       User.status == "pending").all()]

@router.post("/users", status_code=201)
def create_user(payload: dict, user=Depends(require_company), db: Session = Depends(get_db)):
    if user.role not in ADMIN_ROLES:
        raise HTTPException(403, "Only Admin can create users")
    check_license_write(db, user)
    email = (payload.get("email") or "").strip().lower()
    role = normalize_role(payload.get("role", "requester"))
    if not role: raise HTTPException(422, f"role must be one of {ROLES} (labels accepted)")
    if not email or len(payload.get("password") or "") < 8:
        raise HTTPException(422, "email and password (>=8 chars) are required")
    if db.query(User).filter(User.email == email).first():
        raise HTTPException(409, "Email already registered")
    _check_user_refs(db, user, payload)
    u = User(company_id=user.company_id, email=email, name=payload.get("name", ""),
             password_hash=hash_password(payload["password"]), role=role, status="active",
             department_id=payload.get("department_id"), branch_id=payload.get("branch_id"))
    db.add(u); db.flush()
    audit(db, user, "create", "users", u.id, role); db.commit(); db.refresh(u)
    return user_out(u)

@router.post("/users/{uid}/assign")
def assign_pending_user(uid: int, payload: dict, user=Depends(require_company), db: Session = Depends(get_db)):
    """Assign a pending SSO user to the admin's company with an explicit role."""
    if user.role not in ADMIN_ROLES:
        raise HTTPException(403, "Only Admin can assign pending users")
    role = normalize_role(payload.get("role", "requester"))
    if not role: raise HTTPException(422, f"role must be one of {ROLES} (labels accepted)")
    u = db.query(User).filter(User.id == uid, User.company_id.is_(None)).first()
    if not u: raise HTTPException(404, "pending user not found")
    _check_user_refs(db, user, payload)
    u.company_id, u.role, u.status = user.company_id, role, "active"
    u.department_id = payload.get("department_id", u.department_id)
    u.branch_id = payload.get("branch_id", u.branch_id)
    audit(db, user, "assign", "users", u.id, role); db.commit()
    return user_out(u, get_company(db, user))

@router.patch("/users/{uid}")
def update_user(uid: int, payload: dict, user=Depends(require_company), db: Session = Depends(get_db)):
    if user.role not in ADMIN_ROLES:
        raise HTTPException(403, "Only Admin can update users")
    u = db.query(User).filter(User.id == uid, User.company_id == user.company_id).first()
    if not u: raise HTTPException(404, "user not found")
    company = get_company(db, user)
    if u.id == company.owner_user_id:
        if user.id != company.owner_user_id:
            raise HTTPException(403, "Only the company owner can manage the owner account")
        if "role" in payload and normalize_role(payload["role"]) != "admin":
            raise HTTPException(403, "The company owner account must retain Admin access")
        if "status" in payload and payload["status"] != "active":
            raise HTTPException(403, "The company owner account cannot be disabled")
    if "role" in payload:
        role = normalize_role(payload["role"])
        if not role: raise HTTPException(422, "Invalid role")
        u.role = role
    _check_user_refs(db, user, payload)
    for f in ("name", "status", "department_id", "branch_id"):
        if f in payload: setattr(u, f, payload[f])
    audit(db, user, "update", "users", u.id); db.commit()
    return user_out(u)

@router.delete("/users/{uid}")
def delete_user(uid: int, user=Depends(require_company), db: Session = Depends(get_db)):
    if user.role not in ADMIN_ROLES:
        raise HTTPException(403, "Only Admin can delete users")
    u = db.query(User).filter(User.id == uid, User.company_id == user.company_id).first()
    if not u: raise HTTPException(404, "user not found")
    if u.id == get_company(db, user).owner_user_id:
        raise HTTPException(403, "The company owner account cannot be deleted")
    if u.id == user.id: raise HTTPException(422, "Cannot delete yourself")
    audit(db, user, "delete", "users", u.id); db.delete(u); db.commit()
    return {"deleted": True, "id": uid}

# ---------- user invites ----------
@router.post("/team-invites", status_code=201)
@router.post("/user-invites", status_code=201)
def create_invite(payload: dict, user=Depends(require_company), db: Session = Depends(get_db)):
    if user.role not in ADMIN_ROLES:
        raise HTTPException(403, "Only Admin can invite team members")
    check_license_write(db, user)
    email = (payload.get("email") or "").strip().lower()
    role = normalize_role(payload.get("role", "requester"))
    if not email: raise HTTPException(422, "email is required")
    if not role: raise HTTPException(422, f"role must be one of {ROLES} (labels accepted)")
    _check_user_refs(db, user, payload)
    token = secrets.token_urlsafe(32)
    invite = _raw_create(db, user, "user_invites",
                         {"name": email, "email": email, "role": role, "status": "pending",
                          "department_id": payload.get("department_id"),
                          "branch_id": payload.get("branch_id"),
                          "invite_token_hash": hashlib.sha256(token.encode()).hexdigest(),
                          "expires_at": (datetime.now(timezone.utc) + timedelta(days=7)).isoformat()})
    audit(db, user, "invite", "user_invites", invite.id, email); db.commit(); db.refresh(invite)
    out = serialize(invite, user); out["invite_token"] = token  # shown once; hash stored
    out["email_sent"] = False
    return out

@router.post("/team-invites/{invite_id}/accept")
@router.post("/user-invites/{invite_id}/accept")
def accept_invite(invite_id: int, payload: dict, db: Session = Depends(get_db)):
    model = RESOURCE_MODELS["user_invites"]
    invite = db.query(model).filter(model.id == invite_id).first()
    if not invite: raise HTTPException(404, "invite not found")
    d = data_of(invite)
    token = payload.get("invite_token") or payload.get("token") or ""
    if invite.status != "pending" or not token or \
            hashlib.sha256(token.encode()).hexdigest() != d.get("invite_token_hash"):
        raise HTTPException(400, "Invalid or already-used invite")
    if d.get("expires_at") and parse_dt(d["expires_at"]) < datetime.now(timezone.utc):
        raise HTTPException(400, "Invite expired")
    email = (payload.get("email") or d.get("email") or "").strip().lower()
    if email != (d.get("email") or "").lower():
        raise HTTPException(400, "Invite was issued for a different email")
    if len(payload.get("password") or "") < 8:
        raise HTTPException(422, "password (>=8 chars) is required")
    if db.query(User).filter(User.email == email).first():
        raise HTTPException(409, "Email already registered")
    u = User(company_id=invite.company_id, email=email, name=payload.get("name", ""),
             password_hash=hash_password(payload["password"]),
             role=d.get("role", "requester"), status="active",
             department_id=d.get("department_id"), branch_id=d.get("branch_id"))
    db.add(u); invite.status = "accepted"; db.flush()
    audit(db, u, "accept_invite", "user_invites", invite.id)
    db.commit(); db.refresh(u)
    company = db.query(Company).filter(Company.id == u.company_id).first()
    return auth_payload(u, company)

@router.get("/audit-logs")
def audit_logs(user=Depends(require_company), db: Session = Depends(get_db)):
    if user.role not in FULL_ROLES and user.role != "auditor":
        raise HTTPException(403, "Only Admin/FullAccess/Auditor can read audit logs")
    rows = (db.query(AuditLog).filter(AuditLog.company_id == user.company_id)
            .order_by(AuditLog.id.desc()).limit(500).all())
    return [{"id": r.id, "company_id": r.company_id, "user_id": r.user_id, "action": r.action,
             "resource": r.resource, "resource_id": r.resource_id, "detail": r.detail,
             "created_at": r.created_at.isoformat() if r.created_at else None} for r in rows]

# ---------- purchase requests ----------
def pr_out(db, user, pr):
    out = serialize(pr, user)
    d = data_of(pr)
    out["tab"] = next((t for t in ("draft", "submitted", "incoming", "approval",
                                   "approved", "rejected", "archive")
                       if pr.status in PR_TABS[t] and t != "incoming"), pr.status)
    if pr.status in ("submitted", "incoming", "approval"):
        out["tab"] = "incoming" if pr.created_by != user.id else "submitted"
    out["items"] = d.get("items") or []
    out["total_amount"] = money(pr.total_amount or items_total(out["items"]))
    return out

@router.get("/purchase-requests")
def list_prs(tab: str = "", status: str = "", q: str = "", department_id: int = 0,
             project_id: int = 0, cost_center_id: int = 0, group_id: int = 0,
             requester_id: int = 0, assigned_user_id: int = 0,
             date_from: str = "", date_to: str = "", limit: int = 200, offset: int = 0,
             user=Depends(require_company), db: Session = Depends(get_db)):
    rows = all_objs(db, user, "purchase_requests")  # requester-scoped
    if tab:
        if tab not in PR_TABS:
            raise HTTPException(422, f"tab must be one of {sorted(PR_TABS)}")
        rows = [r for r in rows if r.status in PR_TABS[tab]]
        if tab == "incoming" and user.role not in FULL_ROLES:
            rows = [r for r in rows if r.created_by != user.id]
        if tab == "approval" and user.role == "approver":
            rows = [r for r in rows if not data_of(r).get("approver_id")
                    or data_of(r).get("approver_id") == user.id]
    if status:
        rows = [r for r in rows if r.status == status]
    for field, val in (("department_id", department_id), ("project_id", project_id),
                       ("cost_center_id", cost_center_id), ("group_id", group_id),
                       ("requester_id", requester_id)):
        if val:
            rows = [r for r in rows if data_of(r).get(field) == val]
    if assigned_user_id:
        rows = [r for r in rows if r.assigned_user_id == assigned_user_id
                or data_of(r).get("purchaser_id") == assigned_user_id]
    if date_from:
        rows = [r for r in rows if obj_date(r) >= parse_date(date_from)]
    if date_to:
        rows = [r for r in rows if obj_date(r) <= parse_date(date_to)]
    if q:
        ql = q.lower()
        rows = [r for r in rows if ql in " ".join(
            str(x or "") for x in (r.code, r.name, r.title, r.description)).lower()
            or ql in json.dumps(data_of(r), default=str).lower()]
    rows.sort(key=lambda r: r.id, reverse=True)
    counts = {t: len([r for r in all_objs(db, user, "purchase_requests")
                      if r.status in PR_TABS[t]]) for t in PR_TABS if t != "all"}
    page = rows[offset:offset + max(1, min(limit, 1000))]
    return {"items": [pr_out(db, user, r) for r in page], "count": len(page),
            "total": len(rows), "tab": tab or None, "tab_counts": counts}

@router.post("/purchase-requests", status_code=201)
def create_pr(payload: dict, user=Depends(require_company), db: Session = Depends(get_db)):
    require_write(user, "purchase_requests"); check_license_write(db, user)
    payload = dict(payload)
    payload.setdefault("status", "draft")
    if payload.get("submit"):
        payload["status"] = "submitted"; payload.pop("submit")
    if user.role == "requester":
        payload["requester_id"] = user.id  # cannot create for someone else
    if not payload.get("department_id") and user.department_id:
        payload["department_id"] = user.department_id
    if not payload.get("branch_id") and user.branch_id:
        payload["branch_id"] = user.branch_id
    pr, _ = create_obj(db, user, "purchase_requests", payload)
    return pr_out(db, user, pr)

@router.get("/purchase-requests/{rid}")
def get_pr(rid: int, user=Depends(require_company), db: Session = Depends(get_db)):
    return pr_out(db, user, get_obj(db, user, "purchase_requests", rid))

@router.patch("/purchase-requests/{rid}")
def update_pr(rid: int, payload: dict, user=Depends(require_company), db: Session = Depends(get_db)):
    require_write(user, "purchase_requests"); check_license_write(db, user)
    pr = get_obj(db, user, "purchase_requests", rid, check_read=False)
    if pr.status in ("approved", "converted") and user.role not in FULL_ROLES:
        raise HTTPException(409, f"Purchase request is {pr.status} and cannot be edited")
    cols, data = split_payload(payload)
    _validate_refs(db, user, data)
    if "status" in cols:
        if cols["status"] not in PR_STATUSES:
            raise HTTPException(422, f"Invalid purchase request status {cols['status']!r}")
        if cols["status"] in ("approved", "rejected") and user.role not in FULL_ROLES:
            raise HTTPException(403, "Use the approve/reject endpoints")
    for k, v in cols.items():
        setattr(pr, k, v)
    if data:
        merged = data_of(pr); merged.update(data); set_data(pr, merged)
        if data.get("items") is not None:
            pr.total_amount = items_total(data["items"])
    add_history(pr, user, "updated", pr.status)
    audit(db, user, "update", "purchase_requests", pr.id)
    db.commit(); db.refresh(pr)
    return pr_out(db, user, pr)

@router.delete("/purchase-requests/{rid}")
def delete_pr(rid: int, user=Depends(require_company), db: Session = Depends(get_db)):
    require_write(user, "purchase_requests"); check_license_write(db, user)
    pr = get_obj(db, user, "purchase_requests", rid, check_read=False)
    if pr.status not in ("draft", "rejected", "archive") and user.role not in FULL_ROLES:
        raise HTTPException(409, "Only draft/rejected/archived requests can be deleted; archive it instead")
    audit(db, user, "delete", "purchase_requests", pr.id)
    db.delete(pr); db.commit()
    return {"deleted": True, "id": rid}

def _pr_transition(db, user, rid, action, payload=None):
    payload = payload or {}
    check_license_write(db, user)
    pr = get_obj(db, user, "purchase_requests", rid, check_read=False)
    d = data_of(pr)
    if action == "submit":
        require_write(user, "purchase_requests")
        if pr.status not in ("draft", "rejected"):
            raise HTTPException(409, f"Cannot submit a request in status {pr.status}")
        if not (d.get("items")):
            raise HTTPException(422, "Purchase request needs at least one item before submitting")
        pr.status = "submitted"
        d["submitted_at"] = datetime.now(timezone.utc).isoformat()
        d.pop("rejection_reason", None)
    elif action in ("approve", "reject"):
        if user.role not in FULL_ROLES and user.role != "approver":
            raise HTTPException(403, "Only Approver/Admin/FullAccess can approve or reject")
        if pr.status not in ("submitted", "incoming", "approval"):
            raise HTTPException(409, f"Cannot {action} a request in status {pr.status}")
        if pr.created_by == user.id and user.role not in FULL_ROLES:
            raise HTTPException(403, "You cannot approve or reject your own purchase request")
        if d.get("approver_id") and d["approver_id"] != user.id and user.role not in FULL_ROLES:
            raise HTTPException(403, "This request is assigned to another approver")
        if action == "approve":
            pr.status = "approved"
            d["approved_by"] = user.id
            d["approved_at"] = datetime.now(timezone.utc).isoformat()
            d["approval_comment"] = payload.get("comment", "")
        else:
            pr.status = "rejected"
            d["rejected_by"] = user.id
            d["rejection_reason"] = payload.get("reason") or payload.get("comment", "")
    elif action == "archive":
        require_write(user, "purchase_requests")
        if pr.status == "archive":
            raise HTTPException(409, "Already archived")
        pr.status = "archive"
    elif action == "restore":
        require_write(user, "purchase_requests")
        if pr.status not in ("archive", "rejected", "cancelled"):
            raise HTTPException(409, f"Cannot restore a request in status {pr.status}")
        pr.status = "draft"
    elif action == "cancel":
        require_write(user, "purchase_requests")
        if pr.status in ("approved", "converted"):
            raise HTTPException(409, f"Cannot cancel a request in status {pr.status}")
        pr.status = "cancelled"
    set_data(pr, d)
    add_history(pr, user, action, payload.get("comment") or payload.get("reason", ""))
    audit(db, user, action, "purchase_requests", pr.id)
    notify(db, user, f"Purchase request {pr.code or pr.id} {action}",
           f"Status is now {pr.status}", assigned_user_id=pr.created_by)
    db.commit(); db.refresh(pr)
    return pr

@router.post("/purchase-requests/{rid}/submit")
def submit_pr(rid: int, payload: dict = None, user=Depends(require_company), db: Session = Depends(get_db)):
    return pr_out(db, user, _pr_transition(db, user, rid, "submit", payload))

@router.post("/purchase-requests/{rid}/approve")
def approve_pr(rid: int, payload: dict = None, user=Depends(require_company), db: Session = Depends(get_db)):
    return pr_out(db, user, _pr_transition(db, user, rid, "approve", payload))

@router.post("/purchase-requests/{rid}/reject")
def reject_pr(rid: int, payload: dict = None, user=Depends(require_company), db: Session = Depends(get_db)):
    return pr_out(db, user, _pr_transition(db, user, rid, "reject", payload))

@router.post("/purchase-requests/{rid}/archive")
def archive_pr(rid: int, payload: dict = None, user=Depends(require_company), db: Session = Depends(get_db)):
    return pr_out(db, user, _pr_transition(db, user, rid, "archive", payload))

@router.post("/purchase-requests/{rid}/restore")
def restore_pr(rid: int, payload: dict = None, user=Depends(require_company), db: Session = Depends(get_db)):
    return pr_out(db, user, _pr_transition(db, user, rid, "restore", payload))

@router.post("/purchase-requests/{rid}/cancel")
def cancel_pr(rid: int, payload: dict = None, user=Depends(require_company), db: Session = Depends(get_db)):
    return pr_out(db, user, _pr_transition(db, user, rid, "cancel", payload))

def _company_user(db, user, uid):
    u = db.query(User).filter(User.id == uid, User.company_id == user.company_id,
                              User.status == "active").first()
    if not u:
        raise HTTPException(422, f"User {uid} not found in this company")
    return u

@router.post("/purchase-requests/{rid}/assign-purchaser")
@router.post("/purchase-requests/{rid}/assign")
def assign_purchaser(rid: int, payload: dict, user=Depends(require_company), db: Session = Depends(get_db)):
    if user.role not in FULL_ROLES and user.role not in ("approver", "purchaser", "access"):
        raise HTTPException(403, "Only Approver/Purchaser/Access/Admin/FullAccess can assign a purchaser")
    check_license_write(db, user)
    pr = get_obj(db, user, "purchase_requests", rid, check_read=False)
    uid = payload.get("purchaser_id") or payload.get("assigned_user_id") or payload.get("user_id")
    if not uid:
        raise HTTPException(422, "purchaser_id is required")
    purchaser = _company_user(db, user, uid)
    if purchaser.role not in ("purchaser", "admin", "full_access"):
        raise HTTPException(422, f"User role {purchaser.role} cannot be assigned as purchaser")
    d = data_of(pr)
    d["purchaser_id"] = purchaser.id
    pr.assigned_user_id = purchaser.id
    if pr.status in ("submitted", "incoming"):
        pr.status = "approval"
    set_data(pr, d)
    add_history(pr, user, "assign_purchaser", str(purchaser.id))
    audit(db, user, "assign_purchaser", "purchase_requests", pr.id, str(purchaser.id))
    notify(db, user, f"You were assigned purchase request {pr.code or pr.id}",
           pr.title or pr.name, assigned_user_id=purchaser.id)
    db.commit(); db.refresh(pr)
    return pr_out(db, user, pr)

@router.post("/purchase-requests/{rid}/assign-approver")
def assign_approver(rid: int, payload: dict, user=Depends(require_company), db: Session = Depends(get_db)):
    if user.role not in FULL_ROLES and user.role not in ("approver", "access", "purchaser"):
        raise HTTPException(403, "Cannot assign an approver")
    check_license_write(db, user)
    pr = get_obj(db, user, "purchase_requests", rid, check_read=False)
    uid = payload.get("approver_id") or payload.get("user_id")
    if not uid:
        raise HTTPException(422, "approver_id is required")
    approver = _company_user(db, user, uid)
    if approver.role not in ("approver", "admin", "full_access"):
        raise HTTPException(422, f"User role {approver.role} cannot approve")
    d = data_of(pr); d["approver_id"] = approver.id; set_data(pr, d)
    if pr.status in ("submitted", "incoming"):
        pr.status = "approval"
    add_history(pr, user, "assign_approver", str(approver.id))
    audit(db, user, "assign_approver", "purchase_requests", pr.id, str(approver.id))
    db.commit(); db.refresh(pr)
    return pr_out(db, user, pr)

@router.get("/purchase-requests/{rid}/items")
def list_pr_items(rid: int, user=Depends(require_company), db: Session = Depends(get_db)):
    """Return line items using the same tenant and requester scope as the parent request."""
    pr = get_obj(db, user, "purchase_requests", rid)
    items = data_of(pr).get("items") or []
    return {"purchase_request_id": pr.id, "items": items, "count": len(items)}


@router.post("/purchase-requests/{rid}/items", status_code=201)
def add_pr_item(rid: int, payload: dict, user=Depends(require_company), db: Session = Depends(get_db)):
    require_write(user, "purchase_requests"); check_license_write(db, user)
    pr = get_obj(db, user, "purchase_requests", rid, check_read=False)
    if pr.status in ("approved", "converted") and user.role not in FULL_ROLES:
        raise HTTPException(409, f"Purchase request is {pr.status}; items are locked")
    _validate_refs(db, user, {"items": [payload]})
    d = data_of(pr)
    items = d.get("items") or []
    items.extend(normalize_items([payload]))
    d["items"] = items; set_data(pr, d)
    pr.total_amount = items_total(items)
    add_history(pr, user, "item_added", payload.get("name", ""))
    audit(db, user, "item_added", "purchase_requests", pr.id)
    db.commit(); db.refresh(pr)
    return pr_out(db, user, pr)

@router.delete("/purchase-requests/{rid}/items/{index}")
def delete_pr_item(rid: int, index: int, user=Depends(require_company), db: Session = Depends(get_db)):
    require_write(user, "purchase_requests"); check_license_write(db, user)
    pr = get_obj(db, user, "purchase_requests", rid, check_read=False)
    d = data_of(pr); items = d.get("items") or []
    if index < 0 or index >= len(items):
        raise HTTPException(404, "item not found")
    items.pop(index); d["items"] = items; set_data(pr, d)
    pr.total_amount = items_total(items)
    audit(db, user, "item_removed", "purchase_requests", pr.id)
    db.commit(); db.refresh(pr)
    return pr_out(db, user, pr)

@router.get("/purchase-requests/{rid}/history")
def pr_history(rid: int, user=Depends(require_company), db: Session = Depends(get_db)):
    pr = get_obj(db, user, "purchase_requests", rid)
    rows = (db.query(AuditLog).filter(AuditLog.company_id == user.company_id,
                                      AuditLog.resource == "purchase_requests",
                                      AuditLog.resource_id == pr.id)
            .order_by(AuditLog.id).all())
    return {"purchase_request_id": pr.id, "code": pr.code, "status": pr.status,
            "history": data_of(pr).get("history") or [],
            "audit": [{"action": r.action, "user_id": r.user_id, "detail": r.detail,
                       "at": r.created_at.isoformat() if r.created_at else None} for r in rows]}

def _linked(db, user, resource, key, rid):
    return [o for o in all_objs(db, user, resource) if data_of(o).get(key) == rid]

@router.get("/purchase-requests/{rid}/messages")
def pr_messages(rid: int, user=Depends(require_company), db: Session = Depends(get_db)):
    pr = get_obj(db, user, "purchase_requests", rid)
    rows = _linked(db, user, "messages", "purchase_request_id", pr.id)
    return {"items": [serialize(r, user) for r in sorted(rows, key=lambda r: r.id)],
            "count": len(rows)}

@router.post("/purchase-requests/{rid}/messages", status_code=201)
def pr_add_message(rid: int, payload: dict, user=Depends(require_company), db: Session = Depends(get_db)):
    require_write(user, "messages"); check_license_write(db, user)
    pr = get_obj(db, user, "purchase_requests", rid, check_read=False)
    body = payload.get("body") or payload.get("message") or payload.get("description") or ""
    if not str(body).strip():
        raise HTTPException(422, "message body is required")
    msg, _ = create_obj(db, user, "messages",
                        {"status": "sent", "title": payload.get("title", ""),
                         "description": body, "body": body,
                         "purchase_request_id": pr.id,
                         "assigned_user_id": payload.get("assigned_user_id") or
                         (pr.created_by if user.id != pr.created_by else None)})
    add_history(pr, user, "message", str(body)[:120])
    db.commit()
    return serialize(msg, user)

@router.get("/purchase-requests/{rid}/documents")
def pr_documents(rid: int, user=Depends(require_company), db: Session = Depends(get_db)):
    pr = get_obj(db, user, "purchase_requests", rid)
    rows = _linked(db, user, "documents", "purchase_request_id", pr.id)
    return {"items": [serialize(r, user) for r in rows], "count": len(rows)}

@router.post("/purchase-requests/{rid}/documents", status_code=201)
def pr_add_document(rid: int, payload: dict, user=Depends(require_company), db: Session = Depends(get_db)):
    require_write(user, "documents"); check_license_write(db, user)
    pr = get_obj(db, user, "purchase_requests", rid, check_read=False)
    doc, _ = create_obj(db, user, "documents",
                        {**payload, "purchase_request_id": pr.id,
                         "status": payload.get("status", "active")})
    add_history(pr, user, "document_added", doc.name or doc.title)
    db.commit()
    return serialize(doc, user)

def _convert_pr(db, user, rid, payload, target):
    if user.role not in FULL_ROLES and user.role != "purchaser":
        raise HTTPException(403, "Only Purchaser/Admin/FullAccess can convert a purchase request")
    check_license_write(db, user)
    pr = get_obj(db, user, "purchase_requests", rid, check_read=False)
    d = data_of(pr)
    if pr.status != "approved" and not (payload.get("force") and user.role in FULL_ROLES):
        raise HTTPException(409, f"Only an approved purchase request can be converted (status is {pr.status})")
    key = f"converted_{target}_id"
    if d.get(key) and not payload.get("force"):
        raise HTTPException(409, f"Already converted to {target} #{d[key]}")
    items = d.get("items") or []
    if target == "purchase_order":
        supplier_id = payload.get("supplier_id") or payload.get("partner_id") or d.get("supplier_id")
        if supplier_id and not find_tenant(db, user, "partners", supplier_id):
            raise HTTPException(422, "Referenced partner not found in this company")
        obj, _ = create_obj(db, user, "purchase_orders",
                            {"status": payload.get("status", "draft"),
                             "title": payload.get("title") or pr.title or pr.name,
                             "name": payload.get("name") or pr.name,
                             "description": pr.description, "currency": pr.currency,
                             "items": items, "supplier_id": supplier_id,
                             "partner_id": supplier_id,
                             "purchase_request_id": pr.id,
                             "department_id": d.get("department_id"),
                             "cost_center_id": d.get("cost_center_id"),
                             "project_id": d.get("project_id"),
                             "group_id": d.get("group_id"),
                             "branch_id": d.get("branch_id"),
                             "delivery_address_id": d.get("delivery_address_id"),
                             "warehouse_id": payload.get("warehouse_id") or d.get("warehouse_id"),
                             "assigned_user_id": d.get("purchaser_id") or user.id},
                            commit=False)
    else:
        obj, _ = create_obj(db, user, "tenders",
                            {"status": payload.get("status", "draft"),
                             "title": payload.get("title") or pr.title or pr.name,
                             "name": payload.get("name") or pr.name,
                             "description": pr.description, "currency": pr.currency,
                             "items": items, "purchase_request_id": pr.id,
                             "department_id": d.get("department_id"),
                             "project_id": d.get("project_id"),
                             "deadline": payload.get("deadline") or d.get("needed_by")},
                            commit=False)
    d[key] = obj.id
    d["converted_at"] = datetime.now(timezone.utc).isoformat()
    set_data(pr, d)
    pr.status = "converted"
    add_history(pr, user, f"converted_to_{target}", str(obj.id))
    audit(db, user, f"convert_{target}", "purchase_requests", pr.id, str(obj.id))
    db.commit(); db.refresh(obj); db.refresh(pr)
    return {"purchase_request": pr_out(db, user, pr),
            target: serialize(obj, user)}

@router.post("/purchase-requests/{rid}/convert-to-order", status_code=201)
@router.post("/purchase-requests/{rid}/convert-to-po", status_code=201)
def convert_pr_po(rid: int, payload: dict = None, user=Depends(require_company), db: Session = Depends(get_db)):
    return _convert_pr(db, user, rid, payload or {}, "purchase_order")

@router.post("/purchase-requests/{rid}/convert-to-tender", status_code=201)
def convert_pr_tender(rid: int, payload: dict = None, user=Depends(require_company), db: Session = Depends(get_db)):
    return _convert_pr(db, user, rid, payload or {}, "tender")

# ---------- purchase orders, receivings, returns ----------
def po_out(user, po):
    out = serialize(po, user)
    d = data_of(po)
    out["items"] = d.get("items") or []
    out["total_amount"] = money(po.total_amount or items_total(out["items"]))
    ordered = sum((D(i.get("quantity", 0)) for i in out["items"]), Decimal("0"))
    received = sum((D(i.get("received_quantity", 0)) for i in out["items"]), Decimal("0"))
    returned = sum((D(i.get("returned_quantity", 0)) for i in out["items"]), Decimal("0"))
    out["ordered_quantity"] = qty_str(ordered)
    out["received_quantity"] = qty_str(received)
    out["returned_quantity"] = qty_str(returned)
    out["outstanding_quantity"] = qty_str(max(ordered - received, Decimal("0")))
    return out

@router.get("/purchase-orders")
def list_pos(tab: str = "", status: str = "", q: str = "", supplier_id: int = 0,
             limit: int = 200, offset: int = 0,
             user=Depends(require_company), db: Session = Depends(get_db)):
    require_read(user, "purchase_orders")
    rows = all_objs(db, user, "purchase_orders")
    tabs = {"cart": {"cart"}, "draft": {"draft", "cart"},
            "active": {"active", "partially_received"},
            "archive": {"archive", "cancelled", "received"}, "all": PO_STATUSES}
    if tab:
        if tab not in tabs:
            raise HTTPException(422, f"tab must be one of {sorted(tabs)}")
        rows = [r for r in rows if r.status in tabs[tab]]
    if status:
        rows = [r for r in rows if r.status == status]
    if supplier_id:
        rows = [r for r in rows if data_of(r).get("supplier_id") == supplier_id
                or data_of(r).get("partner_id") == supplier_id]
    if q:
        ql = q.lower()
        rows = [r for r in rows if ql in " ".join(
            str(x or "") for x in (r.code, r.name, r.title, r.description)).lower()]
    rows.sort(key=lambda r: r.id, reverse=True)
    counts = {t: len([r for r in all_objs(db, user, "purchase_orders")
                      if r.status in tabs[t]]) for t in tabs if t != "all"}
    page = rows[offset:offset + max(1, min(limit, 1000))]
    return {"items": [po_out(user, r) for r in page], "count": len(page),
            "total": len(rows), "tab_counts": counts}

@router.post("/purchase-orders", status_code=201)
def create_po(payload: dict, user=Depends(require_company), db: Session = Depends(get_db)):
    require_write(user, "purchase_orders"); check_license_write(db, user)
    payload = dict(payload); payload.setdefault("status", "draft")
    po, _ = create_obj(db, user, "purchase_orders", payload)
    return po_out(user, po)

@router.get("/purchase-orders/{oid}")
def get_po(oid: int, user=Depends(require_company), db: Session = Depends(get_db)):
    return po_out(user, get_obj(db, user, "purchase_orders", oid))

@router.patch("/purchase-orders/{oid}")
def update_po(oid: int, payload: dict, user=Depends(require_company), db: Session = Depends(get_db)):
    require_write(user, "purchase_orders"); check_license_write(db, user)
    po = get_obj(db, user, "purchase_orders", oid, check_read=False)
    cols, data = split_payload(payload)
    _validate_refs(db, user, data)
    if "status" in cols and cols["status"] not in PO_STATUSES:
        raise HTTPException(422, f"Invalid purchase order status {cols['status']!r}")
    for k, v in cols.items():
        setattr(po, k, v)
    if data:
        merged = data_of(po); merged.update(data); set_data(po, merged)
        if data.get("items") is not None:
            po.total_amount = items_total(data["items"])
    add_history(po, user, "updated", po.status)
    audit(db, user, "update", "purchase_orders", po.id)
    db.commit(); db.refresh(po)
    return po_out(user, po)

@router.delete("/purchase-orders/{oid}")
def delete_po(oid: int, user=Depends(require_company), db: Session = Depends(get_db)):
    require_write(user, "purchase_orders"); check_license_write(db, user)
    po = get_obj(db, user, "purchase_orders", oid, check_read=False)
    if po.status not in ("cart", "draft", "archive", "cancelled") and user.role not in FULL_ROLES:
        raise HTTPException(409, "Only cart/draft/archived orders can be deleted")
    audit(db, user, "delete", "purchase_orders", po.id)
    db.delete(po); db.commit()
    return {"deleted": True, "id": oid}

def _po_transition(db, user, oid, action):
    require_write(user, "purchase_orders"); check_license_write(db, user)
    po = get_obj(db, user, "purchase_orders", oid, check_read=False)
    flows = {"activate": ({"cart", "draft"}, "active"),
             "archive": ({"cart", "draft", "active", "partially_received", "received"}, "archive"),
             "cancel": ({"cart", "draft", "active"}, "cancelled"),
             "restore": ({"archive", "cancelled"}, "draft")}
    allowed, target = flows[action]
    if po.status not in allowed:
        raise HTTPException(409, f"Cannot {action} an order in status {po.status}")
    if action == "activate" and not (data_of(po).get("items")):
        raise HTTPException(422, "Purchase order needs at least one item before activating")
    po.status = target
    add_history(po, user, action, target)
    audit(db, user, action, "purchase_orders", po.id)
    db.commit(); db.refresh(po)
    return po

@router.post("/purchase-orders/{oid}/activate")
def activate_po(oid: int, user=Depends(require_company), db: Session = Depends(get_db)):
    return po_out(user, _po_transition(db, user, oid, "activate"))

@router.post("/purchase-orders/{oid}/archive")
def archive_po(oid: int, user=Depends(require_company), db: Session = Depends(get_db)):
    return po_out(user, _po_transition(db, user, oid, "archive"))

@router.post("/purchase-orders/{oid}/cancel")
def cancel_po(oid: int, user=Depends(require_company), db: Session = Depends(get_db)):
    return po_out(user, _po_transition(db, user, oid, "cancel"))

@router.post("/purchase-orders/{oid}/restore")
def restore_po(oid: int, user=Depends(require_company), db: Session = Depends(get_db)):
    return po_out(user, _po_transition(db, user, oid, "restore"))

@router.post("/purchase-orders/{oid}/items", status_code=201)
@router.post("/purchase-orders/{oid}/cart/items", status_code=201)
def add_po_item(oid: int, payload: dict, user=Depends(require_company), db: Session = Depends(get_db)):
    require_write(user, "purchase_orders"); check_license_write(db, user)
    po = get_obj(db, user, "purchase_orders", oid, check_read=False)
    if po.status in ("received", "archive", "cancelled"):
        raise HTTPException(409, f"Order is {po.status}; items are locked")
    _validate_refs(db, user, {"items": [payload]})
    d = data_of(po); items = d.get("items") or []
    new = normalize_items([payload])[0]
    # Cart behaviour: same product merges quantities.
    merged = False
    if new.get("product_id"):
        for it in items:
            if it.get("product_id") == new["product_id"] and \
                    D(it.get("unit_price", 0)) == D(new["unit_price"]):
                it["quantity"] = qty_str(D(it["quantity"]) + D(new["quantity"]))
                it["line_total"] = money(D(it["quantity"]) * D(it["unit_price"]))
                merged = True
                break
    if not merged:
        items.append(new)
    d["items"] = items; set_data(po, d)
    po.total_amount = items_total(items)
    audit(db, user, "item_added", "purchase_orders", po.id)
    db.commit(); db.refresh(po)
    return po_out(user, po)

def _stock_item_for(db, user, warehouse_id, product_id, name=""):
    for s in all_objs(db, user, "stock_items"):
        d = data_of(s)
        if d.get("warehouse_id") == warehouse_id and product_id and d.get("product_id") == product_id:
            return s
    return None

def _adjust_stock(db, user, warehouse_id, product_id, delta, name="", unit_price=None):
    """Adjust (or create) a stock item; returns it or None without a warehouse."""
    if not warehouse_id:
        return None
    stock = _stock_item_for(db, user, warehouse_id, product_id, name)
    if stock is None:
        stock, _ = create_obj(db, user, "stock_items",
                              {"status": "active", "name": name,
                               "warehouse_id": warehouse_id, "product_id": product_id,
                               "quantity": "0", "min_quantity": "0", "max_quantity": None},
                              commit=False)
    d = data_of(stock)
    current = D(stock.quantity if stock.quantity is not None else d.get("quantity", 0))
    new_qty = current + D(delta)
    if new_qty < 0:
        raise HTTPException(422, f"Insufficient stock for {stock.name or name}: "
                                 f"have {qty_str(current)}, need {qty_str(-D(delta))}")
    stock.quantity = new_qty
    d["quantity"] = qty_str(new_qty)
    if unit_price is not None:
        d["last_unit_price"] = money(unit_price)
        stock.unit_price = D(unit_price)
    set_data(stock, d)
    return stock

def _record_price(db, user, product_id, supplier_id, unit_price, source, source_id):
    if unit_price is None:
        return None
    return _raw_create(db, user, "price_history",
                       {"status": "active", "product_id": product_id,
                        "supplier_id": supplier_id, "partner_id": supplier_id,
                        "unit_price": money(unit_price), "source": source,
                        "source_id": source_id,
                        "date": date.today().isoformat()})

def _match_item(items, ref):
    """Find an order item by index, product_id or name."""
    if ref.get("item_index") is not None:
        i = int(ref["item_index"])
        return items[i] if 0 <= i < len(items) else None
    if ref.get("product_id"):
        for it in items:
            if it.get("product_id") == ref["product_id"]:
                return it
    if ref.get("name"):
        for it in items:
            if (it.get("name") or "").lower() == str(ref["name"]).lower():
                return it
    return None

@router.post("/purchase-orders/{oid}/receivings", status_code=201)
@router.post("/purchase-orders/{oid}/receive", status_code=201)
def receive_po(oid: int, payload: dict, user=Depends(require_company), db: Session = Depends(get_db)):
    require_write(user, "receivings"); check_license_write(db, user)
    po = get_obj(db, user, "purchase_orders", oid, check_read=False)
    if po.status not in ("active", "partially_received", "draft"):
        raise HTTPException(409, f"Cannot receive against an order in status {po.status}")
    d = data_of(po); items = d.get("items") or []
    if not items:
        raise HTTPException(422, "Order has no items to receive")
    lines = payload.get("items") or []
    if not lines:  # receive everything outstanding
        lines = [{"product_id": it.get("product_id"), "name": it.get("name"),
                  "quantity": qty_str(D(it.get("quantity", 0)) - D(it.get("received_quantity", 0)))}
                 for it in items
                 if D(it.get("quantity", 0)) > D(it.get("received_quantity", 0))]
    warehouse_id = payload.get("warehouse_id") or d.get("warehouse_id")
    if warehouse_id and not find_tenant(db, user, "warehouses", warehouse_id):
        raise HTTPException(422, "Referenced warehouse not found in this company")
    received_lines, total = [], Decimal("0")
    for line in lines:
        if not isinstance(line, dict):
            raise HTTPException(422, "receiving items must be objects")
        item = _match_item(items, line)
        if item is None:
            raise HTTPException(422, f"Receiving line does not match an order item: {line}")
        qty = D(line.get("quantity", 0))
        if qty <= 0:
            raise HTTPException(422, "receiving quantity must be positive")
        outstanding = D(item.get("quantity", 0)) - D(item.get("received_quantity", 0))
        if qty > outstanding:
            raise HTTPException(422, f"Cannot receive {qty_str(qty)} of "
                                     f"{item.get('name') or item.get('product_id')}: "
                                     f"only {qty_str(outstanding)} outstanding")
        item["received_quantity"] = qty_str(D(item.get("received_quantity", 0)) + qty)
        price = D(line.get("unit_price", item.get("unit_price", 0)))
        total += qty * price
        received_lines.append({"product_id": item.get("product_id"),
                               "name": item.get("name", ""), "quantity": qty_str(qty),
                               "unit_price": money(price), "line_total": money(qty * price)})
        _adjust_stock(db, user, warehouse_id, item.get("product_id"), qty,
                      name=item.get("name", ""), unit_price=price)
        _record_price(db, user, item.get("product_id"), d.get("supplier_id"), price,
                      "receiving", po.id)
    d["items"] = items; set_data(po, d)
    fully = all(D(it.get("received_quantity", 0)) >= D(it.get("quantity", 0)) for it in items)
    po.status = "received" if fully else "partially_received"
    receiving, _ = create_obj(db, user, "receivings",
                              {"status": "completed", "purchase_order_id": po.id,
                               "supplier_id": d.get("supplier_id"),
                               "warehouse_id": warehouse_id, "items": received_lines,
                               "total_amount": money(total),
                               "date": payload.get("date") or date.today().isoformat(),
                               "note": payload.get("note", "")}, commit=False)
    grn, _ = create_obj(db, user, "goods_receipts",
                        {"status": "completed", "purchase_order_id": po.id,
                         "receiving_id": receiving.id, "supplier_id": d.get("supplier_id"),
                         "warehouse_id": warehouse_id, "items": received_lines,
                         "total_amount": money(total),
                         "date": payload.get("date") or date.today().isoformat()},
                        commit=False)
    add_history(po, user, "receiving", f"{receiving.code or receiving.id}: {money(total)}")
    audit(db, user, "receive", "purchase_orders", po.id, money(total))
    db.commit(); db.refresh(po); db.refresh(receiving); db.refresh(grn)
    return {"purchase_order": po_out(user, po), "receiving": serialize(receiving, user),
            "goods_receipt": serialize(grn, user), "partial": not fully}

@router.get("/purchase-orders/{oid}/receivings")
def list_receivings(oid: int, user=Depends(require_company), db: Session = Depends(get_db)):
    po = get_obj(db, user, "purchase_orders", oid)
    rows = _linked(db, user, "receivings", "purchase_order_id", po.id)
    return {"items": [serialize(r, user) for r in rows], "count": len(rows)}

@router.post("/purchase-orders/{oid}/returns", status_code=201)
def return_po(oid: int, payload: dict, user=Depends(require_company), db: Session = Depends(get_db)):
    require_write(user, "purchase_returns"); check_license_write(db, user)
    po = get_obj(db, user, "purchase_orders", oid, check_read=False)
    d = data_of(po); items = d.get("items") or []
    lines = payload.get("items") or []
    if not lines:
        raise HTTPException(422, "return items are required")
    warehouse_id = payload.get("warehouse_id") or d.get("warehouse_id")
    if warehouse_id and not find_tenant(db, user, "warehouses", warehouse_id):
        raise HTTPException(422, "Referenced warehouse not found in this company")
    return_lines, total = [], Decimal("0")
    for line in lines:
        item = _match_item(items, line)
        if item is None:
            raise HTTPException(422, f"Return line does not match an order item: {line}")
        qty = D(line.get("quantity", 0))
        if qty <= 0:
            raise HTTPException(422, "return quantity must be positive")
        returnable = D(item.get("received_quantity", 0)) - D(item.get("returned_quantity", 0))
        if qty > returnable:
            raise HTTPException(422, f"Cannot return {qty_str(qty)} of "
                                     f"{item.get('name') or item.get('product_id')}: "
                                     f"only {qty_str(returnable)} received and not yet returned")
        item["returned_quantity"] = qty_str(D(item.get("returned_quantity", 0)) + qty)
        price = D(line.get("unit_price", item.get("unit_price", 0)))
        total += qty * price
        return_lines.append({"product_id": item.get("product_id"), "name": item.get("name", ""),
                             "quantity": qty_str(qty), "unit_price": money(price),
                             "line_total": money(qty * price)})
        _adjust_stock(db, user, warehouse_id, item.get("product_id"), -qty,
                      name=item.get("name", ""))
    d["items"] = items; set_data(po, d)
    ret, _ = create_obj(db, user, "purchase_returns",
                        {"status": "completed", "purchase_order_id": po.id,
                         "supplier_id": d.get("supplier_id"), "warehouse_id": warehouse_id,
                         "items": return_lines, "total_amount": money(total),
                         "reason": payload.get("reason", ""),
                         "date": payload.get("date") or date.today().isoformat()},
                        commit=False)
    add_history(po, user, "return", f"{ret.code or ret.id}: {money(total)}")
    audit(db, user, "return", "purchase_orders", po.id, money(total))
    db.commit(); db.refresh(po); db.refresh(ret)
    return {"purchase_order": po_out(user, po), "return": serialize(ret, user)}

@router.get("/purchase-orders/{oid}/returns")
def list_po_returns(oid: int, user=Depends(require_company), db: Session = Depends(get_db)):
    po = get_obj(db, user, "purchase_orders", oid)
    rows = _linked(db, user, "purchase_returns", "purchase_order_id", po.id)
    return {"items": [serialize(r, user) for r in rows], "count": len(rows)}

# ---------- accounts payable ----------
def invoice_out(user, inv):
    out = serialize(inv, user)
    total = D(inv.total_amount or inv.amount or 0)
    paid = D(inv.paid_amount or 0)
    out["total_amount"] = money(total)
    out["paid_amount"] = money(paid)
    out["balance"] = money(total - paid)
    out["items"] = data_of(inv).get("items") or []
    return out

@router.get("/accounts-payable")
@router.get("/accounts-payable/invoices")
def list_ap(status: str = "", supplier_id: int = 0, overdue: bool = False,
            user=Depends(require_company), db: Session = Depends(get_db)):
    require_read(user, "supplier_invoices")
    rows = all_objs(db, user, "supplier_invoices")
    if status:
        rows = [r for r in rows if r.status == status]
    if supplier_id:
        rows = [r for r in rows if data_of(r).get("supplier_id") == supplier_id
                or data_of(r).get("partner_id") == supplier_id]
    if overdue:
        today = date.today()
        rows = [r for r in rows if r.status not in ("paid", "cancelled", "void")
                and data_of(r).get("due_date") and parse_date(data_of(r)["due_date"]) < today]
    rows.sort(key=lambda r: r.id, reverse=True)
    open_rows = [r for r in rows if r.status not in ("paid", "cancelled", "void")]
    return {"items": [invoice_out(user, r) for r in rows], "count": len(rows),
            "total_outstanding": money(sum(
                (D(r.total_amount or r.amount or 0) - D(r.paid_amount or 0)
                 for r in open_rows), Decimal("0"))),
            "total_paid": money(sum((D(r.paid_amount or 0) for r in rows), Decimal("0")))}

@router.post("/accounts-payable/invoices", status_code=201)
def create_invoice(payload: dict, user=Depends(require_company), db: Session = Depends(get_db)):
    require_write(user, "supplier_invoices"); check_license_write(db, user)
    payload = dict(payload)
    payload.setdefault("status", "open")
    if payload.get("purchase_order_id") and not payload.get("items"):
        po = find_tenant(db, user, "purchase_orders", payload["purchase_order_id"])
        if not po:
            raise HTTPException(422, "Referenced purchase order not found in this company")
        payload["items"] = data_of(po).get("items") or []
        payload.setdefault("supplier_id", data_of(po).get("supplier_id"))
        payload.setdefault("partner_id", payload.get("supplier_id"))
    if payload.get("goods_receipt_id") and not payload.get("items"):
        grn = find_tenant(db, user, "goods_receipts", payload["goods_receipt_id"])
        if not grn:
            raise HTTPException(422, "Referenced goods receipt not found in this company")
        payload["items"] = data_of(grn).get("items") or []
        payload.setdefault("supplier_id", data_of(grn).get("supplier_id"))
    inv, _ = create_obj(db, user, "supplier_invoices", payload)
    return invoice_out(user, inv)

@router.get("/accounts-payable/invoices/{iid}")
def get_invoice(iid: int, user=Depends(require_company), db: Session = Depends(get_db)):
    return invoice_out(user, get_obj(db, user, "supplier_invoices", iid))

@router.post("/accounts-payable/invoices/{iid}/pay", status_code=201)
def pay_invoice(iid: int, payload: dict, user=Depends(require_company), db: Session = Depends(get_db)):
    require_write(user, "payments"); check_license_write(db, user)
    inv = get_obj(db, user, "supplier_invoices", iid, check_read=False)
    if inv.status in ("paid", "cancelled", "void"):
        raise HTTPException(409, f"Invoice is {inv.status} and cannot be paid")
    total = D(inv.total_amount or inv.amount or 0)
    paid = D(inv.paid_amount or 0)
    balance = total - paid
    amount = D(payload.get("amount", balance))
    if amount <= 0:
        raise HTTPException(422, "payment amount must be positive")
    if amount > balance:
        raise HTTPException(422, f"Payment {money(amount)} exceeds outstanding balance {money(balance)}")
    inv.paid_amount = paid + amount
    inv.status = "paid" if inv.paid_amount >= total else "partially_paid"
    receipt, _ = create_obj(db, user, "payments",
                            {"status": "completed", "supplier_invoice_id": inv.id,
                             "invoice_id": inv.id,
                             "supplier_id": data_of(inv).get("supplier_id"),
                             "amount": money(amount), "total_amount": money(amount),
                             "method": payload.get("method", "bank_transfer"),
                             "reference": payload.get("reference", ""),
                             "date": payload.get("date") or date.today().isoformat()},
                            commit=False)
    audit(db, user, "pay", "supplier_invoices", inv.id, money(amount))
    db.commit(); db.refresh(inv); db.refresh(receipt)
    return {"invoice": invoice_out(user, inv), "receipt": serialize(receipt, user),
            "payment": serialize(receipt, user)}

@router.post("/accounts-payable/invoices/{iid}/returns", status_code=201)
def invoice_return(iid: int, payload: dict, user=Depends(require_company), db: Session = Depends(get_db)):
    """Credit note / invoice return reducing the payable balance."""
    require_write(user, "invoice_returns"); check_license_write(db, user)
    inv = get_obj(db, user, "supplier_invoices", iid, check_read=False)
    if inv.status in ("cancelled", "void"):
        raise HTTPException(409, f"Invoice is {inv.status}")
    amount = D(payload.get("amount", 0))
    if payload.get("items"):
        amount = items_total(normalize_items(payload["items"]))
    if amount <= 0:
        raise HTTPException(422, "return amount (or items) is required and must be positive")
    total = D(inv.total_amount or inv.amount or 0)
    if amount > total - D(inv.paid_amount or 0):
        raise HTTPException(422, "Return amount exceeds the outstanding balance")
    inv.total_amount = total - amount
    if D(inv.paid_amount or 0) >= inv.total_amount:
        inv.status = "paid"
    ret, _ = create_obj(db, user, "invoice_returns",
                        {"status": "completed", "supplier_invoice_id": inv.id,
                         "invoice_id": inv.id, "supplier_id": data_of(inv).get("supplier_id"),
                         "amount": money(amount), "total_amount": money(amount),
                         "items": payload.get("items") or [],
                         "reason": payload.get("reason", ""),
                         "date": payload.get("date") or date.today().isoformat()},
                        commit=False)
    audit(db, user, "invoice_return", "supplier_invoices", inv.id, money(amount))
    db.commit(); db.refresh(inv); db.refresh(ret)
    return {"invoice": invoice_out(user, inv), "return": serialize(ret, user)}

@router.get("/accounts-payable/goods-receipts")
def list_goods_receipts(user=Depends(require_company), db: Session = Depends(get_db)):
    require_read(user, "goods_receipts")
    rows = sorted(all_objs(db, user, "goods_receipts"), key=lambda r: r.id, reverse=True)
    return {"items": [serialize(r, user) for r in rows], "count": len(rows)}

@router.post("/accounts-payable/goods-receipts", status_code=201)
def create_goods_receipt(payload: dict, user=Depends(require_company), db: Session = Depends(get_db)):
    require_write(user, "goods_receipts"); check_license_write(db, user)
    payload = dict(payload); payload.setdefault("status", "completed")
    grn, _ = create_obj(db, user, "goods_receipts", payload)
    return serialize(grn, user)

@router.get("/accounts-payable/receipts")
@router.get("/accounts-payable/payments")
def list_receipts(user=Depends(require_company), db: Session = Depends(get_db)):
    require_read(user, "payments")
    rows = sorted(all_objs(db, user, "payments"), key=lambda r: r.id, reverse=True)
    return {"items": [serialize(r, user) for r in rows], "count": len(rows),
            "total": money(sum((D(r.total_amount or r.amount or 0) for r in rows), Decimal("0")))}

@router.get("/accounts-payable/returns")
def list_invoice_returns(user=Depends(require_company), db: Session = Depends(get_db)):
    require_read(user, "invoice_returns")
    rows = sorted(all_objs(db, user, "invoice_returns"), key=lambda r: r.id, reverse=True)
    return {"items": [serialize(r, user) for r in rows], "count": len(rows)}

# ---------- inventory ----------
def stock_out(user, s):
    out = serialize(s, user)
    d = data_of(s)
    qty = D(s.quantity if s.quantity is not None else d.get("quantity", 0))
    min_q = D(d["min_quantity"]) if d.get("min_quantity") not in (None, "") else None
    max_q = D(d["max_quantity"]) if d.get("max_quantity") not in (None, "") else None
    out["quantity"] = qty_str(qty)
    out["min_quantity"] = qty_str(min_q) if min_q is not None else None
    out["max_quantity"] = qty_str(max_q) if max_q is not None else None
    out["below_min"] = bool(min_q is not None and qty < min_q)
    out["above_max"] = bool(max_q is not None and qty > max_q)
    out["stock_value"] = money(qty * D(s.unit_price or d.get("last_unit_price", 0)))
    return out

@router.get("/inventory")
@router.get("/inventory/stock")
def inventory(warehouse_id: int = 0, below_min: bool = False,
              user=Depends(require_company), db: Session = Depends(get_db)):
    require_read(user, "stock_items")
    rows = all_objs(db, user, "stock_items")
    if warehouse_id:
        rows = [r for r in rows if data_of(r).get("warehouse_id") == warehouse_id]
    items = [stock_out(user, r) for r in rows]
    if below_min:
        items = [i for i in items if i["below_min"]]
    return {"items": items, "count": len(items),
            "below_min_count": len([i for i in items if i["below_min"]]),
            "above_max_count": len([i for i in items if i["above_max"]]),
            "total_stock_value": money(sum((D(i["stock_value"]) for i in items), Decimal("0")))}

@router.get("/inventory/price-history")
def price_history(product_id: int = 0, supplier_id: int = 0,
                  user=Depends(require_company), db: Session = Depends(get_db)):
    require_read(user, "price_history")
    rows = all_objs(db, user, "price_history")
    if product_id:
        rows = [r for r in rows if data_of(r).get("product_id") == product_id]
    if supplier_id:
        rows = [r for r in rows if data_of(r).get("supplier_id") == supplier_id]
    rows.sort(key=lambda r: r.id)
    items = [serialize(r, user) for r in rows]
    summary = {}
    if items:
        prices = [D(i["unit_price"]) for i in items if i.get("unit_price") is not None]
        if prices:
            summary = {"count": len(prices), "min": money(min(prices)),
                       "max": money(max(prices)),
                       "average": money(sum(prices, Decimal("0")) / len(prices)),
                       "latest": money(prices[-1]),
                       "first": money(prices[0]),
                       "change_percent": (str(((prices[-1] - prices[0]) * 100 / prices[0])
                                              .quantize(Decimal("0.1")))
                                          if prices[0] else None)}
    return {"items": items, "count": len(items), "summary": summary}

@router.post("/inventory/transfers", status_code=201)
def stock_transfer(payload: dict, user=Depends(require_company), db: Session = Depends(get_db)):
    require_write(user, "stock_transfers"); check_license_write(db, user)
    src, dst = payload.get("from_warehouse_id"), payload.get("to_warehouse_id")
    if not src or not dst or src == dst:
        raise HTTPException(422, "from_warehouse_id and a different to_warehouse_id are required")
    for wid in (src, dst):
        if not find_tenant(db, user, "warehouses", wid):
            raise HTTPException(422, "Referenced warehouse not found in this company")
    lines = payload.get("items") or [{"product_id": payload.get("product_id"),
                                      "name": payload.get("name", ""),
                                      "quantity": payload.get("quantity", 0)}]
    moved = []
    for line in lines:
        qty = D(line.get("quantity", 0))
        if qty <= 0:
            raise HTTPException(422, "transfer quantity must be positive")
        _adjust_stock(db, user, src, line.get("product_id"), -qty, name=line.get("name", ""))
        _adjust_stock(db, user, dst, line.get("product_id"), qty, name=line.get("name", ""))
        moved.append({"product_id": line.get("product_id"), "name": line.get("name", ""),
                      "quantity": qty_str(qty)})
    trf, _ = create_obj(db, user, "stock_transfers",
                        {"status": "completed", "from_warehouse_id": src,
                         "to_warehouse_id": dst, "items": moved,
                         "date": payload.get("date") or date.today().isoformat()},
                        commit=False)
    audit(db, user, "transfer", "stock_transfers", trf.id)
    db.commit(); db.refresh(trf)
    return serialize(trf, user)

@router.post("/inventory/writeoffs", status_code=201)
def stock_writeoff(payload: dict, user=Depends(require_company), db: Session = Depends(get_db)):
    require_write(user, "stock_writeoffs"); check_license_write(db, user)
    warehouse_id = payload.get("warehouse_id")
    if not warehouse_id or not find_tenant(db, user, "warehouses", warehouse_id):
        raise HTTPException(422, "warehouse_id (in this company) is required")
    lines = payload.get("items") or [{"product_id": payload.get("product_id"),
                                      "name": payload.get("name", ""),
                                      "quantity": payload.get("quantity", 0)}]
    done = []
    for line in lines:
        qty = D(line.get("quantity", 0))
        if qty <= 0:
            raise HTTPException(422, "writeoff quantity must be positive")
        _adjust_stock(db, user, warehouse_id, line.get("product_id"), -qty,
                      name=line.get("name", ""))
        done.append({"product_id": line.get("product_id"), "name": line.get("name", ""),
                     "quantity": qty_str(qty)})
    wo, _ = create_obj(db, user, "stock_writeoffs",
                       {"status": "completed", "warehouse_id": warehouse_id, "items": done,
                        "reason": payload.get("reason", ""),
                        "date": payload.get("date") or date.today().isoformat()},
                       commit=False)
    audit(db, user, "writeoff", "stock_writeoffs", wo.id)
    db.commit(); db.refresh(wo)
    return serialize(wo, user)

@router.post("/inventory/inventorizations", status_code=201)
def inventorization(payload: dict, user=Depends(require_company), db: Session = Depends(get_db)):
    """Stock count: set counted quantities, report variances."""
    require_write(user, "inventorizations"); check_license_write(db, user)
    warehouse_id = payload.get("warehouse_id")
    if not warehouse_id or not find_tenant(db, user, "warehouses", warehouse_id):
        raise HTTPException(422, "warehouse_id (in this company) is required")
    lines = payload.get("items") or []
    if not lines:
        raise HTTPException(422, "count items are required")
    variances = []
    for line in lines:
        counted = D(line.get("counted_quantity", line.get("quantity", 0)))
        if counted < 0:
            raise HTTPException(422, "counted quantity cannot be negative")
        stock = _stock_item_for(db, user, warehouse_id, line.get("product_id"))
        before = D(stock.quantity or 0) if stock else Decimal("0")
        if stock is None:
            stock = _adjust_stock(db, user, warehouse_id, line.get("product_id"), counted,
                                  name=line.get("name", ""))
        else:
            _adjust_stock(db, user, warehouse_id, line.get("product_id"), counted - before,
                          name=line.get("name", ""))
        variances.append({"product_id": line.get("product_id"), "name": line.get("name", ""),
                          "expected_quantity": qty_str(before),
                          "counted_quantity": qty_str(counted),
                          "variance": qty_str(counted - before)})
    inv, _ = create_obj(db, user, "inventorizations",
                        {"status": "completed", "warehouse_id": warehouse_id,
                         "items": variances,
                         "date": payload.get("date") or date.today().isoformat()},
                        commit=False)
    audit(db, user, "inventorization", "inventorizations", inv.id)
    db.commit(); db.refresh(inv)
    out = serialize(inv, user); out["variances"] = variances
    return out

# ---------- dashboard / search ----------
@router.get("/dashboard")
def dashboard(user=Depends(require_company), db: Session = Depends(get_db)):
    prs = all_objs(db, user, "purchase_requests")
    pos = all_objs(db, user, "purchase_orders")
    can_money = user.role in SENSITIVE_ROLES
    invoices = all_objs(db, user, "supplier_invoices") if can_money else []
    today = date.today()
    def by_status(rows):
        out = defaultdict(int)
        for r in rows: out[r.status] += 1
        return dict(out)
    approval_queue = [r for r in prs if r.status in ("submitted", "incoming", "approval")
                      and r.created_by != user.id]
    if user.role == "approver":
        approval_queue = [r for r in approval_queue
                          if not data_of(r).get("approver_id")
                          or data_of(r).get("approver_id") == user.id]
    my_queue = [r for r in prs if r.assigned_user_id == user.id
                or data_of(r).get("purchaser_id") == user.id]
    overdue_invoices = [r for r in invoices
                        if r.status not in ("paid", "cancelled", "void")
                        and data_of(r).get("due_date")
                        and parse_date(data_of(r)["due_date"]) < today]
    stock = [stock_out(user, s) for s in all_objs(db, user, "stock_items")]
    tenders = all_objs(db, user, "tenders")
    expiring_contracts = []
    for c in all_objs(db, user, "contracts"):
        end = data_of(c).get("end_date") or data_of(c).get("expires_at")
        if end and today <= parse_date(end) <= today + timedelta(days=30):
            expiring_contracts.append(c)
    return {
        "purchase_requests_total": len(prs),
        "purchase_requests_by_status": by_status(prs),
        "purchase_request_tabs": {t: len([r for r in prs if r.status in PR_TABS[t]])
                                  for t in PR_TABS if t != "all"},
        "approval_queue": len(approval_queue),
        "approval_queue_items": [pr_out(db, user, r) for r in approval_queue[:20]],
        "my_purchaser_queue": len([r for r in my_queue if r.status == "approved"]),
        "purchase_orders_total": len(pos),
        "purchase_orders_by_status": by_status(pos),
        "open_purchase_orders": len([r for r in pos if r.status in ("active", "partially_received")]),
        "purchase_order_value": money(sum((D(r.total_amount or 0) for r in pos
                                           if r.status not in ("cancelled", "archive")),
                                          Decimal("0"))) if can_money else None,
        "approved_request_value": money(sum((D(r.total_amount or 0) for r in prs
                                             if r.status in ("approved", "converted")),
                                            Decimal("0"))) if can_money else None,
        "accounts_payable_outstanding": money(sum(
            (D(r.total_amount or r.amount or 0) - D(r.paid_amount or 0)
             for r in invoices if r.status not in ("paid", "cancelled", "void")),
            Decimal("0"))) if can_money else None,
        "overdue_invoices": len(overdue_invoices),
        "partners_total": len(all_objs(db, user, "partners")),
        "products_total": len(all_objs(db, user, "products")),
        "tenders_open": len([t for t in tenders if t.status in ("open", "active", "published")]),
        "contracts_expiring_30d": len(expiring_contracts),
        "stock_below_min": len([s for s in stock if s["below_min"]]),
        "stock_value": money(sum((D(s["stock_value"]) for s in stock), Decimal("0"))),
        "tasks_open": len([t for t in all_objs(db, user, "tasks")
                           if t.status not in ("done", "completed", "cancelled")]),
        "currency": get_company(db, user).currency,
    }

@router.get("/search")
def search(q: str = "", user=Depends(require_company), db: Session = Depends(get_db)):
    ql = (q or "").strip().lower()
    results = []
    if not ql:
        return {"query": q, "results": []}
    for resource in sorted(RESOURCES):
        if not can_read(user, resource):
            continue
        for obj in all_objs(db, user, resource):
            hay = " ".join(str(x or "") for x in
                           (obj.code, obj.name, obj.title, obj.description, obj.status)).lower()
            hay += " " + json.dumps({k: v for k, v in data_of(obj).items()
                                     if k not in HIDDEN_KEYS}, default=str).lower()
            if ql in hay:
                results.append({"resource": resource, "id": obj.id, "code": obj.code,
                                "name": obj.name or obj.title, "status": obj.status})
                if len(results) >= 100:
                    return {"query": q, "results": results}
    return {"query": q, "results": results}

# ---------- analytics ----------
ANALYTICS_REPORTS = {"period", "product", "department", "group", "cost_center",
                     "cost-center", "project", "supplier_kpi", "supplier-kpi",
                     "tender", "employee", "requester", "expiry",
                     "older_vs_newer", "older-vs-newer", "supplier", "status"}

def _name_of(db, user, resource, rid, fallback=""):
    if not rid:
        return fallback or "—"
    obj = find_tenant(db, user, resource, rid)
    return (obj.name or obj.title or obj.code or str(rid)) if obj else str(rid)

def _user_name(db, uid):
    if not uid:
        return "—"
    u = db.query(User).filter(User.id == uid).first()
    return (u.name or u.email) if u else str(uid)

def _analytics_rows(db, user, report, date_from, date_to, days):
    """Returns (columns, rows) — rows are dicts; money as Decimal strings."""
    report = report.replace("-", "_")
    prs = [r for r in all_objs(db, user, "purchase_requests")
           if r.status not in ("draft", "cancelled")]
    pos = [r for r in all_objs(db, user, "purchase_orders") if r.status != "cancelled"]
    def in_range(obj):
        d = obj_date(obj)
        return (not date_from or d >= date_from) and (not date_to or d <= date_to)
    prs = [r for r in prs if in_range(r)]
    pos = [r for r in pos if in_range(r)]

    if report == "expiry":
        horizon = date.today() + timedelta(days=days or 90)
        rows = []
        for resource in ("contracts", "documents", "fixed_assets", "products",
                         "supplier_catalogs", "tenders"):
            if not can_read(user, resource):
                continue
            for obj in all_objs(db, user, resource):
                d = data_of(obj)
                end = d.get("end_date") or d.get("expires_at") or d.get("expiry_date") \
                    or d.get("deadline") or d.get("warranty_end")
                if not end:
                    continue
                try:
                    end_d = parse_date(end)
                except HTTPException:
                    continue
                if end_d <= horizon:
                    rows.append({"resource": resource, "id": obj.id, "code": obj.code,
                                 "name": obj.name or obj.title, "status": obj.status,
                                 "expires_at": end_d.isoformat(),
                                 "days_remaining": (end_d - date.today()).days,
                                 "expired": end_d < date.today()})
        rows.sort(key=lambda r: r["expires_at"])
        return ["resource", "id", "code", "name", "status", "expires_at",
                "days_remaining", "expired"], rows

    if report == "older_vs_newer":
        # Compare the most recent `days` window with the preceding equal window.
        span = days or 30
        end = date_to or date.today()
        newer_from = end - timedelta(days=span - 1)
        older_to = newer_from - timedelta(days=1)
        older_from = older_to - timedelta(days=span - 1)
        def window(rows, lo, hi):
            sel = [r for r in rows if lo <= obj_date(r) <= hi]
            return len(sel), sum((D(r.total_amount or 0) for r in sel), Decimal("0"))
        all_prs = [r for r in all_objs(db, user, "purchase_requests")
                   if r.status not in ("draft", "cancelled")]
        all_pos = [r for r in all_objs(db, user, "purchase_orders") if r.status != "cancelled"]
        rows = []
        for label, dataset in (("purchase_requests", all_prs), ("purchase_orders", all_pos)):
            oc, ov = window(dataset, older_from, older_to)
            nc, nv = window(dataset, newer_from, end)
            rows.append({"dataset": label,
                         "older_period": f"{older_from}..{older_to}",
                         "newer_period": f"{newer_from}..{end}",
                         "older_count": oc, "newer_count": nc,
                         "count_change": nc - oc,
                         "older_value": money(ov), "newer_value": money(nv),
                         "value_change": money(nv - ov),
                         "value_change_percent": (str(((nv - ov) * 100 / ov)
                                                      .quantize(Decimal("0.1")))
                                                  if ov else None)})
        return list(rows[0].keys()), rows

    if report == "supplier_kpi":
        rows = []
        evaluations = all_objs(db, user, "supplier_evaluations") \
            if can_read(user, "supplier_evaluations") else []
        invoices = all_objs(db, user, "supplier_invoices") \
            if can_read(user, "supplier_invoices") else []
        for partner in all_objs(db, user, "partners"):
            sup_pos = [p for p in pos if data_of(p).get("supplier_id") == partner.id
                       or data_of(p).get("partner_id") == partner.id]
            sup_inv = [i for i in invoices if data_of(i).get("supplier_id") == partner.id
                       or data_of(i).get("partner_id") == partner.id]
            scores = [D(data_of(e).get("score", e.amount or 0)) for e in evaluations
                      if data_of(e).get("supplier_id") == partner.id
                      or data_of(e).get("partner_id") == partner.id]
            received = sum((D(it.get("received_quantity", 0)) for p in sup_pos
                            for it in data_of(p).get("items") or []), Decimal("0"))
            ordered = sum((D(it.get("quantity", 0)) for p in sup_pos
                           for it in data_of(p).get("items") or []), Decimal("0"))
            rows.append({
                "supplier_id": partner.id, "supplier": partner.name or partner.code,
                "orders": len(sup_pos),
                "order_value": money(sum((D(p.total_amount or 0) for p in sup_pos), Decimal("0"))),
                "invoices": len(sup_inv),
                "invoiced": money(sum((D(i.total_amount or i.amount or 0) for i in sup_inv), Decimal("0"))),
                "paid": money(sum((D(i.paid_amount or 0) for i in sup_inv), Decimal("0"))),
                "outstanding": money(sum((D(i.total_amount or i.amount or 0) - D(i.paid_amount or 0)
                                           for i in sup_inv
                                           if i.status not in ("paid", "cancelled", "void")),
                                          Decimal("0"))),
                "fulfilment_percent": (str((received * 100 / ordered).quantize(Decimal("0.1")))
                                       if ordered else None),
                "evaluations": len(scores),
                "average_score": (str((sum(scores, Decimal("0")) / len(scores))
                                      .quantize(Decimal("0.01"))) if scores else None)})
        rows.sort(key=lambda r: D(r["order_value"]), reverse=True)
        return (list(rows[0].keys()) if rows else
                ["supplier_id", "supplier", "orders", "order_value"]), rows

    if report == "tender":
        bids = all_objs(db, user, "tender_bids")
        rows = []
        for t in all_objs(db, user, "tenders"):
            if not in_range(t):
                continue
            tb = [b for b in bids if data_of(b).get("tender_id") == t.id]
            amounts = [D(b.total_amount or b.amount or 0) for b in tb]
            rows.append({"tender_id": t.id, "code": t.code, "name": t.name or t.title,
                         "status": t.status, "bids": len(tb),
                         "lowest_bid": money(min(amounts)) if amounts else None,
                         "highest_bid": money(max(amounts)) if amounts else None,
                         "average_bid": (money(sum(amounts, Decimal("0")) / len(amounts))
                                         if amounts else None),
                         "estimated_value": money(t.total_amount or t.amount or 0)})
        return (list(rows[0].keys()) if rows else ["tender_id", "code", "bids"]), rows

    # Grouped spend reports over purchase orders (+ request counts where apt).
    def group_key(obj):
        d = data_of(obj)
        if report == "period":
            dt = obj_date(obj)
            return f"{dt.year:04d}-{dt.month:02d}", f"{dt.year:04d}-{dt.month:02d}"
        if report == "department":
            return d.get("department_id"), _name_of(db, user, "departments", d.get("department_id"), "No department")
        if report == "group":
            return d.get("group_id"), _name_of(db, user, "groups", d.get("group_id"), "No group")
        if report == "cost_center":
            return d.get("cost_center_id"), _name_of(db, user, "cost_centers", d.get("cost_center_id"), "No cost center")
        if report == "project":
            return d.get("project_id"), _name_of(db, user, "projects", d.get("project_id"), "No project")
        if report == "supplier":
            sid = d.get("supplier_id") or d.get("partner_id")
            return sid, _name_of(db, user, "partners", sid, "No supplier")
        if report == "status":
            return obj.status, obj.status
        if report in ("employee", "requester"):
            uid = d.get("requester_id") or obj.created_by
            return uid, _user_name(db, uid)
        return None, "—"

    if report == "product":
        agg = {}
        for po in pos:
            for it in data_of(po).get("items") or []:
                pid = it.get("product_id")
                label = it.get("name") or _name_of(db, user, "products", pid, "No product")
                key = pid or label
                row = agg.setdefault(key, {"product_id": pid, "product": label,
                                           "orders": 0, "quantity": Decimal("0"),
                                           "value": Decimal("0")})
                row["orders"] += 1
                row["quantity"] += D(it.get("quantity", 0))
                row["value"] += D(it.get("line_total", 0))
        rows = [{"product_id": r["product_id"], "product": r["product"],
                 "order_lines": r["orders"], "quantity": qty_str(r["quantity"]),
                 "value": money(r["value"]),
                 "average_unit_price": (money(r["value"] / r["quantity"])
                                        if r["quantity"] else None)}
                for r in agg.values()]
        rows.sort(key=lambda r: D(r["value"]), reverse=True)
        return ["product_id", "product", "order_lines", "quantity", "value",
                "average_unit_price"], rows

    agg = {}
    for po in pos:
        key, label = group_key(po)
        row = agg.setdefault(str(key), {"key": key, "label": label, "orders": 0,
                                        "order_value": Decimal("0"), "requests": 0,
                                        "request_value": Decimal("0")})
        row["orders"] += 1
        row["order_value"] += D(po.total_amount or 0)
    for pr in prs:
        key, label = group_key(pr)
        row = agg.setdefault(str(key), {"key": key, "label": label, "orders": 0,
                                        "order_value": Decimal("0"), "requests": 0,
                                        "request_value": Decimal("0")})
        row["requests"] += 1
        row["request_value"] += D(pr.total_amount or 0)
    rows = [{"key": r["key"], "label": r["label"], "requests": r["requests"],
             "request_value": money(r["request_value"]), "orders": r["orders"],
             "order_value": money(r["order_value"]),
             "average_order_value": (money(r["order_value"] / r["orders"])
                                     if r["orders"] else None)}
            for r in agg.values()]
    rows.sort(key=lambda r: (str(r["label"]) if report == "period"
                             else -float(D(r["order_value"]))))
    if report == "period":
        rows.sort(key=lambda r: str(r["label"]))
    return ["key", "label", "requests", "request_value", "orders", "order_value",
            "average_order_value"], rows

@router.get("/analytics/{report}")
@router.get("/reports/{report}")
def analytics(report: str, format: str = "json", date_from: str = "", date_to: str = "",
              days: int = 0, user=Depends(require_company), db: Session = Depends(get_db)):
    if report not in ANALYTICS_REPORTS:
        raise HTTPException(404, f"Unknown report {report!r}; available: {sorted(ANALYTICS_REPORTS)}")
    if user.role == "requester" and report.replace("-", "_") not in ("period", "status"):
        # Requesters see only their own data through the scoped queries above;
        # money-grouped reports are for procurement roles.
        raise HTTPException(403, "Analytics reports are not available for Requester")
    cols, rows = _analytics_rows(db, user, report,
                                 parse_date(date_from) if date_from else None,
                                 parse_date(date_to) if date_to else None, days)
    if format == "csv":
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=cols, extrasaction="ignore")
        writer.writeheader()
        for r in rows:
            writer.writerow({k: ("" if r.get(k) is None else r.get(k)) for k in cols})
        return PlainTextResponse(buf.getvalue(), media_type="text/csv", headers={
            "Content-Disposition": f'attachment; filename="nova-procurement-{report}.csv"'})
    return {"report": report, "columns": cols, "rows": rows, "count": len(rows),
            "currency": get_company(db, user).currency}

# ---------- CSV import ----------
IMPORT_TARGETS = {"partners": "partners", "products": "products",
                  "purchase-requests": "purchase_requests", "requests": "purchase_requests",
                  "purchase_requests": "purchase_requests",
                  "purchase-orders": "purchase_orders", "orders": "purchase_orders",
                  "purchase_orders": "purchase_orders"}

def _find_by_external_ref(db, user, resource, ref):
    if not ref:
        return None
    for obj in all_objs(db, user, resource):
        if str(data_of(obj).get("external_ref") or "") == str(ref):
            return obj
    return None

@router.post("/import/{target}")
async def import_csv(target: str, request: Request, file: UploadFile = File(None),
                     user=Depends(require_company), db: Session = Depends(get_db)):
    resource = IMPORT_TARGETS.get(target)
    if not resource:
        raise HTTPException(404, f"Import target must be one of {sorted(IMPORT_TARGETS)}")
    require_write(user, resource); check_license_write(db, user)
    if file is not None:
        raw = await file.read()
        if len(raw) > MAX_UPLOAD_BYTES:
            raise HTTPException(413, "CSV file too large")
        text = raw.decode("utf-8-sig", errors="replace")
    else:
        body = await request.body()
        if len(body) > MAX_UPLOAD_BYTES:
            raise HTTPException(413, "CSV body too large")
        text = body.decode("utf-8-sig", errors="replace")
        if text.strip().startswith("{"):
            try:
                text = json.loads(text).get("csv", "")
            except Exception:
                raise HTTPException(422, "JSON body must contain a 'csv' string")
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise HTTPException(422, "CSV must have a header row")
    created, skipped, errors, ids = 0, 0, [], []
    for lineno, row in enumerate(reader, start=2):
        try:
            clean = {k.strip(): (v.strip() if isinstance(v, str) else v)
                     for k, v in row.items() if k and v not in (None, "")}
            if not clean:
                skipped += 1
                continue
            ref = clean.get("external_ref")
            if ref and _find_by_external_ref(db, user, resource, ref):
                skipped += 1
                continue
            payload = dict(clean)
            # Typed coercions for known numeric/id fields.
            for f in ("department_id", "project_id", "cost_center_id", "group_id",
                      "supplier_id", "partner_id", "product_group_id", "warehouse_id",
                      "branch_id", "delivery_address_id"):
                if payload.get(f):
                    payload[f] = int(payload[f])
            if resource in ("purchase_requests", "purchase_orders"):
                if payload.get("product_id") or payload.get("item_name") or payload.get("quantity"):
                    item = {"name": payload.pop("item_name", payload.get("title", "")),
                            "quantity": payload.pop("quantity", "1"),
                            "unit_price": payload.pop("unit_price", "0")}
                    if payload.get("product_id"):
                        item["product_id"] = int(payload.pop("product_id"))
                    payload["items"] = [item]
                payload.setdefault("status", "draft")
                if resource == "purchase_requests" and payload["status"] not in PR_STATUSES:
                    raise ValueError(f"invalid status {payload['status']!r}")
                if resource == "purchase_orders" and payload["status"] not in PO_STATUSES:
                    raise ValueError(f"invalid status {payload['status']!r}")
            if not (payload.get("name") or payload.get("title")):
                raise ValueError("name or title is required")
            obj, was_created = create_obj(db, user, resource, payload, commit=False)
            db.flush()
            if was_created:
                created += 1; ids.append(obj.id)
            else:
                skipped += 1
        except HTTPException as e:
            errors.append({"row": lineno, "error": str(e.detail)})
        except Exception as e:
            errors.append({"row": lineno, "error": str(e)})
    audit(db, user, "import", resource, None,
          f"created={created} skipped={skipped} errors={len(errors)}")
    db.commit()
    return {"target": target, "resource": resource, "created": created,
            "skipped": skipped, "errors": errors, "created_ids": ids}

# ---------- documents upload/download ----------
ALLOWED_DOC_EXT = {".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".txt", ".csv",
                   ".doc", ".docx", ".xls", ".xlsx", ".odt", ".ods"}

@router.post("/documents/upload", status_code=201)
async def upload_document(file: UploadFile = File(...), title: str = "",
                          purchase_request_id: int = 0, purchase_order_id: int = 0,
                          partner_id: int = 0, contract_id: int = 0,
                          user=Depends(require_company), db: Session = Depends(get_db)):
    require_write(user, "documents"); check_license_write(db, user)
    ext = "." + (file.filename or "").rsplit(".", 1)[-1].lower() if "." in (file.filename or "") else ""
    if ext not in ALLOWED_DOC_EXT:
        raise HTTPException(422, f"File type {ext or '(none)'} not allowed")
    content = await file.read()
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "File too large")
    payload = {"status": "active", "name": title or file.filename, "title": title or file.filename,
               "filename": file.filename, "content_type": file.content_type,
               "size_bytes": len(content),
               "sha256": hashlib.sha256(content).hexdigest()}
    for key, val in (("purchase_request_id", purchase_request_id),
                     ("purchase_order_id", purchase_order_id),
                     ("partner_id", partner_id), ("contract_id", contract_id)):
        if val:
            payload[key] = val
    doc, _ = create_obj(db, user, "documents", payload, commit=False)
    db.add(DocumentBlob(company_id=user.company_id, document_id=doc.id, content=content))
    audit(db, user, "upload", "documents", doc.id, file.filename)
    db.commit(); db.refresh(doc)
    return serialize(doc, user)

@router.get("/documents/{did}/download")
def download_document(did: int, user=Depends(require_company), db: Session = Depends(get_db)):
    doc = get_obj(db, user, "documents", did)
    blob = (db.query(DocumentBlob)
            .filter(DocumentBlob.company_id == user.company_id,
                    DocumentBlob.document_id == doc.id).first())
    if not blob:
        raise HTTPException(404, "document content not found")
    d = data_of(doc)
    if d.get("sha256") and hashlib.sha256(blob.content).hexdigest() != d["sha256"]:
        raise HTTPException(500, "document integrity check failed")
    return Response(content=blob.content,
                    media_type=d.get("content_type") or "application/octet-stream",
                    headers={"Content-Disposition":
                             f'attachment; filename="{d.get("filename") or doc.name or "document"}"'})

@router.post("/notifications/mark-all-read")
def mark_all_notifications_read(user=Depends(require_company), db: Session = Depends(get_db)):
    """Mark the caller's notifications as read without touching other users' records."""
    require_read(user, "notifications")
    rows = all_objs(db, user, "notifications")
    if user.role not in FULL_ROLES:
        rows = [row for row in rows
                if row.assigned_user_id == user.id or row.created_by == user.id]
    changed = 0
    for note in rows:
        if note.status == "unread":
            note.status = "read"
            audit(db, user, "mark_read", "notifications", note.id)
            changed += 1
    if changed:
        db.commit()
    return {"updated": changed}


@router.post("/notifications/{nid}/send")
def send_notification(nid: int, user=Depends(require_company), db: Session = Depends(get_db)):
    require_write(user, "notifications"); check_license_write(db, user)
    note = get_obj(db, user, "notifications", nid, check_read=False)
    d = data_of(note)
    to = d.get("email") or d.get("recipient_email") or ""
    sent, status = (False, "unconfigured") if not to else send_email(to, note.title, note.description)
    if not to:
        status = "no_recipient"
    d.update({"email_sent": sent, "email_status": status,
              "sent_at": datetime.now(timezone.utc).isoformat() if sent else None})
    set_data(note, d)
    audit(db, user, "send", "notifications", note.id, status)
    db.commit(); db.refresh(note)
    out = serialize(note, user); out["email_sent"] = sent; out["email_status"] = status
    return out

# ---------- generic tenant CRUD ----------
RESOURCE_ALIASES = {
    "bids": "tender_bids", "partner_evaluations": "supplier_evaluations",
    "stock_levels": "stock_items", "catalogs": "supplier_catalogs",
    "ap_invoices": "supplier_invoices",
    "ap_receipts": "payments", "warehouse_transfers": "stock_transfers",
    "write_offs": "stock_writeoffs",
}

def _check_resource(resource):
    resource = norm_resource(resource)
    resource = RESOURCE_ALIASES.get(resource, resource)
    if resource not in RESOURCES:
        raise HTTPException(404, f"Unknown resource {resource!r}")
    return resource

@router.get("/resources/{resource}")
def list_resource(resource: str, q: str = "", search: str = "", status: str = "",
                  limit: int = 200, offset: int = 0,
                  user=Depends(require_company), db: Session = Depends(get_db)):
    resource = _check_resource(resource); require_read(user, resource)
    rows = all_objs(db, user, resource)
    term = (q or search or "").strip().lower()
    if term:
        def match(o):
            hay = " ".join(str(x or "") for x in (o.code, o.name, o.title, o.description, o.status)).lower()
            hay += " " + json.dumps({k: v for k, v in data_of(o).items()
                                     if k not in HIDDEN_KEYS}, default=str).lower()
            return term in hay
        rows = [r for r in rows if match(r)]
    if status:
        rows = [r for r in rows if r.status == status]
    rows.sort(key=lambda r: r.id)
    total = len(rows)
    page = rows[offset:offset + max(1, min(limit, 1000))]
    return {"resource": resource, "items": [serialize(r, user) for r in page],
            "count": len(page), "total": total}

@router.post("/resources/{resource}", status_code=201)
def create_resource(resource: str, payload: dict, user=Depends(require_company), db: Session = Depends(get_db)):
    resource = _check_resource(resource); require_write(user, resource); check_license_write(db, user)
    if resource == "module_field_settings": require_company_owner(db, user)
    payload = dict(payload)
    parent_specs = {"purchase_request_items": ("purchase_request_id", "purchase_requests"),
                    "purchase_order_items": ("purchase_order_id", "purchase_orders")}
    if resource in parent_specs:
        field, parent_resource = parent_specs[resource]
        parent_id = payload.get(field) or payload.get("parent_id")
        parent = find_tenant(db, user, parent_resource, parent_id)
        if not parent or not visible(user, parent_resource, parent, db):
            raise HTTPException(422, f"{field} must reference a record you can access in this company")
        payload["parent_id"] = parent.id
    if resource == "approvals":
        entity = str(payload.get("entity_type") or "").replace("-", "_")
        entity_resources = {"purchase_request": "purchase_requests", "purchase_order": "purchase_orders",
                            "tender": "tenders", "contract": "contracts", "invoice": "supplier_invoices",
                            "write_off": "stock_writeoffs"}
        target = entity_resources.get(entity)
        if not target or not find_tenant(db, user, target, payload.get("entity_id")):
            raise HTTPException(422, "Approval must reference a supported record in this company")
    if resource == "supplier_evaluations":
        payload = dict(payload)
        criteria = payload.get("criteria_scores") or payload.get("scores") or {}
        if isinstance(criteria, dict) and criteria and not payload.get("score"):
            vals = [D(v) for v in criteria.values()]
            payload["score"] = str((sum(vals, Decimal("0")) / len(vals)).quantize(Decimal("0.01")))
            payload.setdefault("amount", payload["score"])
    obj, _ = create_obj(db, user, resource, payload)
    return serialize(obj, user)

@router.get("/resources/{resource}/{rid}")
def get_resource(resource: str, rid: int, user=Depends(require_company), db: Session = Depends(get_db)):
    resource = _check_resource(resource)
    return serialize(get_obj(db, user, resource, rid), user)

@router.patch("/resources/{resource}/{rid}")
def update_resource(resource: str, rid: int, payload: dict, user=Depends(require_company), db: Session = Depends(get_db)):
    resource = _check_resource(resource); require_write(user, resource); check_license_write(db, user)
    if resource == "module_field_settings": require_company_owner(db, user)
    if resource in ("purchase_request_items", "purchase_order_items"):
        parent_field, parent_resource = (("purchase_request_id", "purchase_requests") if resource == "purchase_request_items"
                                         else ("purchase_order_id", "purchase_orders"))
        parent_id = payload.get(parent_field) or payload.get("parent_id")
        if parent_id is not None:
            parent = find_tenant(db, user, parent_resource, parent_id)
            if not parent or not visible(user, parent_resource, parent, db):
                raise HTTPException(422, f"{parent_field} must reference a record you can access in this company")
    obj = get_obj(db, user, resource, rid, check_read=False)
    cols, data = split_payload(payload)
    _validate_refs(db, user, data)
    if resource == "purchase_requests" and cols.get("status") in ("approved", "rejected") \
            and user.role not in FULL_ROLES:
        raise HTTPException(403, "Use the approve/reject endpoints")
    for k, v in cols.items():
        setattr(obj, k, v)
    if data:
        merged = data_of(obj); merged.update(data); set_data(obj, merged)
        if data.get("items") is not None:
            obj.total_amount = items_total(data["items"])
    audit(db, user, "update", resource, obj.id)
    db.commit(); db.refresh(obj)
    return serialize(obj, user)

@router.delete("/resources/{resource}/{rid}")
def delete_resource(resource: str, rid: int, user=Depends(require_company), db: Session = Depends(get_db)):
    resource = _check_resource(resource); require_write(user, resource); check_license_write(db, user)
    if resource == "module_field_settings": require_company_owner(db, user)
    obj = get_obj(db, user, resource, rid, check_read=False)
    audit(db, user, "delete", resource, obj.id)
    if resource == "documents":
        db.query(DocumentBlob).filter(DocumentBlob.company_id == user.company_id,
                                      DocumentBlob.document_id == obj.id).delete()
    db.delete(obj); db.commit()
    return {"deleted": True, "id": rid, "resource": resource}

app.include_router(router)

# Company-scoped Developer workspace; imported after auth dependencies are defined.
from .developer import router as developer_router
app.include_router(developer_router)

@app.on_event("startup")
def _startup():
    # Alembic is the only schema authority; never mutate a live tenant database at boot.
    validate_production_config()
