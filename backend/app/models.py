"""Models. Core entities explicit; procurement domain resources are real
per-resource tables built by a factory with a shared tenant-scoped shape
(Decimal money/quantity columns + JSON `data` for resource-specific
attributes, merged on serialization) — same convention as the other
independent NOVA products. Every domain row carries company_id; all queries
are scoped to the caller's company (cross-tenant access is 404)."""
import json
from datetime import datetime, timezone
from sqlalchemy import Column, Integer, String, Text, DateTime, Numeric, LargeBinary, UniqueConstraint, Index, ForeignKey
from .db import Base

def now():
    return datetime.now(timezone.utc)

class Company(Base):
    __tablename__ = "companies"
    id = Column(Integer, primary_key=True)
    name = Column(String(255), nullable=False)
    slug = Column(String(120), unique=True, nullable=False, index=True)
    owner_user_id = Column(Integer, ForeignKey('users.id', ondelete='SET NULL'), nullable=True, index=True)
    hosting_mode = Column(String(30), default="cloud")  # cloud | self_hosted
    plan = Column(String(50), default="trial")
    entitlements = Column(Text, default='["procurement"]')
    currency = Column(String(10), default="USD")
    country = Column(String(80), default="")
    timezone = Column(String(80), default="UTC")
    license_key = Column(Text, default="")
    license_expires_at = Column(DateTime(timezone=True), nullable=True)
    settings = Column(Text, default="{}")
    status = Column(String(30), default="active")
    created_at = Column(DateTime(timezone=True), default=now)
    updated_at = Column(DateTime(timezone=True), default=now, onupdate=now)
    def entitlements_list(self):
        try: return json.loads(self.entitlements or "[]")
        except Exception: return []
    def settings_dict(self):
        try: return json.loads(self.settings or "{}")
        except Exception: return {}

class User(Base):
    __tablename__ = "users"
    __table_args__ = (UniqueConstraint("identity_iss", "identity_sub", name="uq_identity_subject"),)
    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, nullable=True, index=True)  # null = pending SSO, no access
    email = Column(String(255), unique=True, nullable=False, index=True)
    name = Column(String(255), default="")
    password_hash = Column(String(512), default="")
    role = Column(String(50), default="pending")
    status = Column(String(30), default="active")  # active | pending | disabled
    department_id = Column(Integer, nullable=True)
    branch_id = Column(Integer, nullable=True)
    phone = Column(String(50), default="")
    job_title = Column(String(255), default="")
    profile_settings = Column(Text, default="{}")
    identity_iss = Column(String(512), nullable=True)
    identity_sub = Column(String(255), nullable=True)
    created_at = Column(DateTime(timezone=True), default=now)
    updated_at = Column(DateTime(timezone=True), default=now, onupdate=now)

class AuditLog(Base):
    __tablename__ = "audit_logs"
    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, nullable=True, index=True)
    user_id = Column(Integer, nullable=True)
    action = Column(String(120))
    resource = Column(String(120))
    resource_id = Column(Integer, nullable=True)
    detail = Column(Text, default="")
    created_at = Column(DateTime(timezone=True), default=now)

class DocumentBlob(Base):
    __tablename__ = "document_blobs"
    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, nullable=False, index=True)
    document_id = Column(Integer, nullable=False, index=True)
    content = Column(LargeBinary, nullable=False)
    created_at = Column(DateTime(timezone=True), default=now)

# Write-role matrix (admin/full_access always allowed; auditor never writes).
_PUR = ["purchaser"]                       # purchasers run buying operations
_ACC = ["access", "purchaser"]             # general access + purchaser
_REQ = ["requester", "access", "purchaser"]
_APP = ["approver", "purchaser"]
RESOURCES = {
    # organization
    "branches": _ACC, "departments": _ACC, "cost_centers": _ACC,
    "ledger_accounts": _ACC, "employees": _ACC,
    "groups": _ACC, "user_groups": _ACC, "roles": [], "tags": _REQ, "delivery_addresses": _REQ,
    "resources": _ACC, "module_field_settings": [],  # admin/full only
    # partners & sourcing
    "partners": _PUR, "partner_contacts": _PUR, "contracts": _PUR,
    "tenders": _PUR, "tender_bids": _PUR, "tender_templates": _PUR,
    "evaluation_criteria": _APP, "supplier_evaluations": _APP,
    "supplier_catalogs": _PUR, "purchase_catalog": _PUR, "catalog_items": _PUR,
    # catalog & projects & assets
    "products": _PUR, "product_groups": _PUR,
    "product_suppliers": _PUR, "product_locations": _PUR,
    "projects": _ACC, "project_estimates": _ACC, "project_spends": _ACC, "fixed_assets": _ACC,
    # inventory
    "warehouses": _PUR, "stock_items": _PUR, "stock_transfers": _PUR,
    "stock_writeoffs": _PUR, "inventorizations": _PUR, "price_history": _PUR,
    # collaboration
    "tasks": _REQ + ["approver"], "documents": _REQ + ["approver"],
    "approvals": _APP, "purchase_request_items": _REQ, "purchase_order_items": _PUR,
    "messages": _REQ + ["approver"], "notifications": _PUR,
    "user_invites": [],  # admin only (dedicated endpoints)
    # domain workflows (also exposed via dedicated endpoints)
    "purchase_requests": _REQ,
    "purchase_orders": _PUR,
    "receivings": _PUR, "purchase_returns": _PUR,
    "goods_receipts": _PUR,
    "supplier_invoices": _PUR, "invoice_returns": _PUR,
    "payments": _PUR,  # payment receipts against AP invoices
}

# Reads restricted beyond the default (all company roles may read most
# resources; requesters never see AP money or supplier evaluations).
_NO_REQ = ["admin", "full_access", "access", "approver", "purchaser", "auditor"]
READ_RESTRICTED = {
    "supplier_invoices": _NO_REQ, "invoice_returns": _NO_REQ,
    "payments": _NO_REQ, "supplier_evaluations": _NO_REQ,
    "evaluation_criteria": _NO_REQ, "contracts": _NO_REQ,
    "tender_bids": _NO_REQ, "module_field_settings": _NO_REQ,
    "user_invites": ["admin", "auditor"],
    "fixed_assets": _NO_REQ, "project_estimates": _NO_REQ,
}
# Requester row-level scope: only own rows for these resources.
REQUESTER_OWNED = {"purchase_requests", "tasks", "messages"}

def _make_resource(name):
    attrs = {
        "__tablename__": name,
        "__table_args__": (Index(f"ix_{name}_company_status", "company_id", "status"),
                           UniqueConstraint("company_id", "idempotency_key", name=f"uq_{name}_idem")),
        "id": Column(Integer, primary_key=True),
        "company_id": Column(Integer, nullable=False, index=True),
        "parent_id": Column(Integer, nullable=True),
        "reference_id": Column(Integer, nullable=True),
        "assigned_user_id": Column(Integer, nullable=True),
        "status": Column(String(50), default="draft"),
        "code": Column(String(120), default=""),
        "name": Column(String(500), default=""),
        "title": Column(String(500), default=""),
        "description": Column(Text, default=""),
        "currency": Column(String(10), default=""),
        "stage": Column(String(50), default=""),
        "amount": Column(Numeric(18, 2), nullable=True),
        "total_amount": Column(Numeric(18, 2), nullable=True),
        "paid_amount": Column(Numeric(18, 2), nullable=True),
        "quantity": Column(Numeric(18, 3), nullable=True),
        "unit_price": Column(Numeric(18, 2), nullable=True),
        "idempotency_key": Column(String(255), nullable=True),
        "data": Column(Text, default="{}"),
        "created_by": Column(Integer, nullable=True),
        "created_at": Column(DateTime(timezone=True), default=now),
        "updated_at": Column(DateTime(timezone=True), default=now, onupdate=now),
    }
    return type("".join(p.title() for p in name.split("_")), (Base,), attrs)

RESOURCE_MODELS = {name: _make_resource(name) for name in RESOURCES}
