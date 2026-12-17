"""Tenant-isolated NOVA Developer workflow with mandatory company-owner approval."""
import re
import json
import hashlib
from datetime import datetime, timezone, date
from math import isfinite
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from .db import get_db
from .developer_models import CompanyDevelopmentRequest, CompanyUIConfig, CompanyDevelopmentAudit, CompanyCustomRecord
from .main import current_user, require_company, get_company, check_license_write

router = APIRouter(prefix="/api/developer", tags=["NOVA Developer"])
ALLOWED_VIEWS = {"dashboard", "tasks", "messages", "purchase-requests", "purchase-orders", "catalogs",
                 "tenders", "partners", "contracts", "inventory", "warehouses", "payables", "analytics",
                 "projects", "assets", "documents", "import", "settings"}
ALLOWED_FIELD_TYPES = {"text", "number", "date", "boolean", "select"}

def _now():
    return datetime.now(timezone.utc)

def _owner(company, user):
    if not company.owner_user_id or company.owner_user_id != user.id:
        raise HTTPException(403, "Only the registered company owner can approve or publish interface changes")

def _validate_proposal(raw):
    if not isinstance(raw, dict) or set(raw) - {"navigation", "modules", "theme"}:
        raise HTTPException(422, "Proposal supports only navigation, modules and theme")
    nav, modules, theme = raw.get("navigation", []), raw.get("modules", []), raw.get("theme", {})
    if not isinstance(nav, list) or len(nav) > len(ALLOWED_VIEWS):
        raise HTTPException(422, "Invalid navigation configuration")
    seen, clean_nav = set(), []
    for item in nav:
        if not isinstance(item, dict) or set(item) - {"view", "label", "visible", "order"}:
            raise HTTPException(422, "Unsupported navigation properties")
        view, label = item.get("view"), str(item.get("label", "")).strip()
        order = item.get("order", len(clean_nav))
        if view not in ALLOWED_VIEWS or view in seen or not label or len(label) > 80:
            raise HTTPException(422, "Navigation view or label is invalid")
        if not isinstance(item.get("visible", True), bool) or not isinstance(order, int) or order < 0 or order > 100:
            raise HTTPException(422, "Invalid navigation visibility or order")
        seen.add(view)
        clean_nav.append({"view": view, "label": label, "visible": item.get("visible", True), "order": order})
    if not isinstance(modules, list) or len(modules) > 12:
        raise HTTPException(422, "At most 12 custom modules are allowed")
    seen_modules, clean_modules = set(), []
    for module in modules:
        if not isinstance(module, dict) or set(module) - {"key", "name", "description", "fields"}:
            raise HTTPException(422, "Custom modules must use the supported declarative schema")
        key, name = str(module.get("key", "")), str(module.get("name", "")).strip()
        description, fields = str(module.get("description", "")).strip(), module.get("fields", [])
        if not re.fullmatch(r"[a-z][a-z0-9_]{1,39}", key) or key in seen_modules:
            raise HTTPException(422, "Custom module key is invalid or duplicated")
        if not name or len(name) > 100 or len(description) > 500 or not isinstance(fields, list) or not 1 <= len(fields) <= 30:
            raise HTTPException(422, "Invalid custom module definition")
        seen_fields, clean_fields = set(), []
        for field in fields:
            if not isinstance(field, dict) or set(field) - {"key", "label", "type", "required", "options"}:
                raise HTTPException(422, "Unsupported custom field properties")
            fkey, label, ftype = field.get("key"), str(field.get("label", "")).strip(), field.get("type")
            options = field.get("options", [])
            if not isinstance(fkey, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,39}", fkey) or fkey in seen_fields:
                raise HTTPException(422, "Field key is invalid or duplicated")
            if not label or len(label) > 80 or ftype not in ALLOWED_FIELD_TYPES:
                raise HTTPException(422, "Field label or type is invalid")
            if not isinstance(field.get("required", False), bool):
                raise HTTPException(422, "Field required flag must be boolean")
            if ftype == "select":
                if not isinstance(options, list) or not 1 <= len(options) <= 30 or any(not isinstance(v, str) or not v.strip() or len(v) > 80 for v in options) or len(set(options)) != len(options):
                    raise HTTPException(422, "Select options must be unique and non-empty")
            elif options:
                raise HTTPException(422, "Options are only valid for select fields")
            seen_fields.add(fkey)
            clean_fields.append({"key": fkey, "label": label, "type": ftype, "required": field.get("required", False), "options": options})
        seen_modules.add(key)
        clean_modules.append({"key": key, "name": name, "description": description, "fields": clean_fields})
    if not isinstance(theme, dict) or set(theme) - {"accent", "logo_text"}:
        raise HTTPException(422, "Unsupported theme properties")
    accent, logo = theme.get("accent", ""), theme.get("logo_text", "")
    if accent and (not isinstance(accent, str) or not re.fullmatch(r"#[0-9A-Fa-f]{6}", accent)):
        raise HTTPException(422, "Accent must be a six-digit hex color")
    if logo and (not isinstance(logo, str) or len(logo) > 40):
        raise HTTPException(422, "Logo text is too long")
    return {"navigation": clean_nav, "modules": clean_modules, "theme": {"accent": accent, "logo_text": logo}}

def _out(row):
    return {"id": row.id, "company_id": row.company_id, "created_by": row.created_by, "title": row.title,
            "request_text": row.request_text, "proposal": row.proposal, "analysis": row.analysis, "sandbox": row.sandbox, "test_report": row.test_report, "status": row.status,
            "review_note": row.review_note, "approved_by": row.approved_by,
            "approved_at": row.approved_at.isoformat() if row.approved_at else None,
            "published_at": row.published_at.isoformat() if row.published_at else None,
            "created_at": row.created_at.isoformat() if row.created_at else None}

def _audit(db, user, row, action, details=None):
    db.add(CompanyDevelopmentAudit(company_id=user.company_id, request_id=row.id, actor_id=user.id,
                                   action=action, details=details or {}))

@router.get("/ui-config")
def get_ui_config(user=Depends(require_company), db: Session = Depends(get_db)):
    row = db.query(CompanyUIConfig).filter(CompanyUIConfig.company_id == user.company_id).first()
    if not row:
        return {"version": 0, "config": {"navigation": [], "modules": [], "theme": {"accent": "", "logo_text": ""}}}
    return {"version": row.version, "config": row.config,
            "updated_at": row.updated_at.isoformat() if row.updated_at else None}

@router.get("/requests")
def list_requests(user=Depends(require_company), db: Session = Depends(get_db)):
    rows = db.query(CompanyDevelopmentRequest).filter(
        CompanyDevelopmentRequest.company_id == user.company_id
    ).order_by(CompanyDevelopmentRequest.created_at.desc()).limit(100).all()
    return {"items": [_out(row) for row in rows], "owner": get_company(db, user).owner_user_id == user.id}

@router.post("/requests", status_code=201)
def create_request(payload: dict, user=Depends(require_company), db: Session = Depends(get_db)):
    check_license_write(db, user)
    title, description = str(payload.get("title", "")).strip(), str(payload.get("request_text", "")).strip()
    if not title or len(title) > 180 or len(description) < 10 or len(description) > 12000:
        raise HTTPException(422, "A title and request description (10–12000 characters) are required")
    proposal = _validate_proposal(payload.get("proposal", {}))
    row = CompanyDevelopmentRequest(company_id=user.company_id, created_by=user.id, title=title,
                                    request_text=description, proposal=proposal, status="submitted")
    db.add(row)
    db.flush()
    _audit(db, user, row, "submitted", {"proposal_keys": sorted(proposal.keys())})
    db.commit()
    db.refresh(row)
    return _out(row)

@router.post("/requests/{request_id}/analyze")
def analyze_request(request_id: int, user=Depends(require_company), db: Session = Depends(get_db)):
    check_license_write(db, user)
    row = db.query(CompanyDevelopmentRequest).filter(
        CompanyDevelopmentRequest.id == request_id, CompanyDevelopmentRequest.company_id == user.company_id
    ).with_for_update().first()
    if not row:
        raise HTTPException(404, "Development request not found")
    if row.status not in {"submitted", "analyzed"}:
        raise HTTPException(409, "Only submitted requests can be analyzed")
    validated = _validate_proposal(row.proposal)
    analysis = {
        "engine": "nova_procurement_developer_planner_v1",
        "mode": "deterministic_offline_plan",
        "summary": row.request_text[:1200],
        "proposed_navigation_changes": len(validated["navigation"]),
        "proposed_custom_modules": len(validated["modules"]),
        "proposed_custom_fields": sum(len(m["fields"]) for m in validated["modules"]),
        "quality_gates": ["schema_validation", "company_isolation", "owner_approval", "sandbox_integrity", "pre_publish_tests"],
        "security_controls": ["no_executable_source", "no_cross_company_access", "no_core_code_changes", "owner_approval_required"],
        "production_changed": False,
        "requires_owner_approval": True,
    }
    row.analysis = analysis
    row.status = "analyzed"
    _audit(db, user, row, "development_analyzed", {"engine": analysis["engine"], "scope": "company_only"})
    db.commit()
    db.refresh(row)
    return {"request": _out(row), "analysis": analysis}


@router.post("/requests/{request_id}/approve")
def approve_request(request_id: int, user=Depends(require_company), db: Session = Depends(get_db)):
    check_license_write(db, user)
    _owner(get_company(db, user), user)
    row = db.query(CompanyDevelopmentRequest).filter(
        CompanyDevelopmentRequest.id == request_id, CompanyDevelopmentRequest.company_id == user.company_id
    ).with_for_update().first()
    if not row:
        raise HTTPException(404, "Development request not found")
    if row.status != "analyzed":
        raise HTTPException(409, "Analyze the request before owner approval")
    row.status, row.approved_by = "approved_for_sandbox", user.id
    row.approved_at = _now()
    row.review_note = "Approved by company owner for isolated sandbox only; production remains unchanged"
    _audit(db, user, row, "approved_for_sandbox", {"scope": "company_only"})
    db.commit()
    db.refresh(row)
    return {"request": _out(row)}


@router.post("/requests/{request_id}/build-sandbox")
def build_sandbox(request_id: int, user=Depends(require_company), db: Session = Depends(get_db)):
    check_license_write(db, user)
    _owner(get_company(db, user), user)
    row = db.query(CompanyDevelopmentRequest).filter(
        CompanyDevelopmentRequest.id == request_id, CompanyDevelopmentRequest.company_id == user.company_id
    ).with_for_update().first()
    if not row:
        raise HTTPException(404, "Development request not found")
    if row.status != "approved_for_sandbox":
        raise HTTPException(409, "Owner approval is required before sandbox creation")
    validated = _validate_proposal(row.proposal)
    snapshot = {"company_id": user.company_id, "request_id": row.id, "proposal": validated}
    digest = hashlib.sha256(json.dumps(snapshot, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()
    row.sandbox = {"engine": "nova_company_execution_engine_v1", "mode": "declarative_isolated_workspace",
                   "scope": "company_only", "snapshot": snapshot, "snapshot_digest": digest,
                   "status": "ready", "source_execution": False, "production_changed": False}
    row.status = "sandbox_ready"
    _audit(db, user, row, "sandbox_built", {"snapshot_digest": digest, "source_execution": False})
    db.commit()
    db.refresh(row)
    return {"request": _out(row), "sandbox": row.sandbox}


@router.post("/requests/{request_id}/test-sandbox")
def test_sandbox(request_id: int, user=Depends(require_company), db: Session = Depends(get_db)):
    check_license_write(db, user)
    _owner(get_company(db, user), user)
    row = db.query(CompanyDevelopmentRequest).filter(
        CompanyDevelopmentRequest.id == request_id, CompanyDevelopmentRequest.company_id == user.company_id
    ).with_for_update().first()
    if not row:
        raise HTTPException(404, "Development request not found")
    if row.status != "sandbox_ready" or not row.sandbox:
        raise HTTPException(409, "Build the approved sandbox before testing")
    validated = _validate_proposal(row.proposal)
    snapshot = {"company_id": user.company_id, "request_id": row.id, "proposal": validated}
    digest = hashlib.sha256(json.dumps(snapshot, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()
    integrity = digest == row.sandbox.get("snapshot_digest")
    checks = [
        {"name": "manifest_schema", "passed": True, "detail": "Declarative manifest passed strict schema validation"},
        {"name": "tenant_isolation", "passed": row.company_id == user.company_id and row.sandbox.get("scope") == "company_only", "detail": "Sandbox is scoped to the authenticated company"},
        {"name": "snapshot_integrity", "passed": integrity, "detail": "Sandbox snapshot has not changed since build"},
        {"name": "execution_safety", "passed": row.sandbox.get("source_execution") is False, "detail": "No Python, JavaScript, SQL, shell, network or secret access is enabled"},
        {"name": "production_protection", "passed": row.sandbox.get("production_changed") is False, "detail": "Production and shared NOVA code remain unchanged"},
    ]
    passed = all(check["passed"] for check in checks)
    report = {"engine": "nova_sandbox_validator_v1", "passed": passed, "checks": checks,
              "tested_at": _now().isoformat(), "production_changed": False}
    row.test_report = report
    row.sandbox = {**row.sandbox, "status": "tested" if passed else "failed", "test_report": report}
    row.status = "sandbox_tested" if passed else "sandbox_failed"
    _audit(db, user, row, "sandbox_tests_passed" if passed else "sandbox_tests_failed",
           {"checks": checks, "snapshot_digest": digest})
    db.commit()
    db.refresh(row)
    return {"request": _out(row), "test_report": report}


@router.post("/requests/{request_id}/publish-sandbox")
def publish_sandbox(request_id: int, user=Depends(require_company), db: Session = Depends(get_db)):
    check_license_write(db, user)
    _owner(get_company(db, user), user)
    row = db.query(CompanyDevelopmentRequest).filter(
        CompanyDevelopmentRequest.id == request_id, CompanyDevelopmentRequest.company_id == user.company_id
    ).with_for_update().first()
    if not row:
        raise HTTPException(404, "Development request not found")
    if row.status != "sandbox_tested" or not row.test_report or row.test_report.get("passed") is not True:
        raise HTTPException(409, "Sandbox tests must pass before publication")
    validated = _validate_proposal(row.proposal)
    snapshot = {"company_id": user.company_id, "request_id": row.id, "proposal": validated}
    digest = hashlib.sha256(json.dumps(snapshot, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")).hexdigest()
    if digest != (row.sandbox or {}).get("snapshot_digest"):
        raise HTTPException(409, "Sandbox changed after testing; rebuild and retest before publication")
    config = db.query(CompanyUIConfig).filter(
        CompanyUIConfig.company_id == user.company_id
    ).with_for_update().first()
    if config:
        config.version += 1
        config.config = validated
        config.updated_by = user.id
        config.updated_at = _now()
    else:
        config = CompanyUIConfig(company_id=user.company_id, version=1, config=validated, updated_by=user.id)
        db.add(config)
    row.status, row.published_at = "published", _now()
    row.review_note = "Sandbox tests passed and company owner published the change"
    row.sandbox = {**row.sandbox, "status": "published"}
    _audit(db, user, row, "sandbox_published", {"config_version": config.version, "snapshot_digest": digest})
    db.commit()
    db.refresh(row)
    return {"request": _out(row), "config_version": config.version}

@router.post("/requests/{request_id}/reject")
def reject_request(request_id: int, payload: dict, user=Depends(require_company), db: Session = Depends(get_db)):
    check_license_write(db, user)
    _owner(get_company(db, user), user)
    row = db.query(CompanyDevelopmentRequest).filter(
        CompanyDevelopmentRequest.id == request_id, CompanyDevelopmentRequest.company_id == user.company_id
    ).with_for_update().first()
    if not row:
        raise HTTPException(404, "Development request not found")
    if row.status not in {"submitted", "analyzed"}:
        raise HTTPException(409, "Only unapproved requests can be rejected")
    note = str(payload.get("note", "")).strip()[:2000]
    row.status, row.review_note = "rejected", note
    _audit(db, user, row, "rejected", {"note": note})
    db.commit()
    return _out(row)

@router.get("/audits")
def list_audits(user=Depends(require_company), db: Session = Depends(get_db)):
    rows = db.query(CompanyDevelopmentAudit).filter(
        CompanyDevelopmentAudit.company_id == user.company_id
    ).order_by(CompanyDevelopmentAudit.created_at.desc()).limit(200).all()
    return {"items": [{"id": r.id, "request_id": r.request_id, "actor_id": r.actor_id,
                       "action": r.action, "details": r.details,
                       "created_at": r.created_at.isoformat() if r.created_at else None} for r in rows]}

def _active_module(db, company_id, module_key):
    config = db.query(CompanyUIConfig).filter(CompanyUIConfig.company_id == company_id).first()
    if not config:
        raise HTTPException(404, "Published company module not found")
    for module in (config.config or {}).get("modules", []):
        if module.get("key") == module_key:
            return module
    raise HTTPException(404, "Published company module not found")


def _validate_record_data(module, raw):
    if not isinstance(raw, dict):
        raise HTTPException(422, "Record data must be an object")
    fields = {field["key"]: field for field in module["fields"]}
    if set(raw) - set(fields):
        raise HTTPException(422, "Record contains fields not defined by the published module")
    clean = {}
    for key, field in fields.items():
        value = raw.get(key)
        if value in (None, ""):
            if field.get("required"):
                raise HTTPException(422, f"{field['label']} is required")
            if value is not None:
                clean[key] = ""
            continue
        kind = field["type"]
        if kind == "text":
            if not isinstance(value, str) or len(value) > 5000:
                raise HTTPException(422, f"{field['label']} must be text up to 5000 characters")
        elif kind == "number":
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value):
                raise HTTPException(422, f"{field['label']} must be a finite number")
        elif kind == "date":
            if not isinstance(value, str):
                raise HTTPException(422, f"{field['label']} must be an ISO date")
            try:
                date.fromisoformat(value)
            except ValueError:
                raise HTTPException(422, f"{field['label']} must be an ISO date")
        elif kind == "boolean":
            if not isinstance(value, bool):
                raise HTTPException(422, f"{field['label']} must be boolean")
        elif kind == "select":
            if value not in field.get("options", []):
                raise HTTPException(422, f"{field['label']} has an invalid option")
        clean[key] = value
    return clean


@router.get("/modules/{module_key}/records")
def list_custom_module_records(module_key: str, user=Depends(require_company), db: Session = Depends(get_db)):
    module = _active_module(db, user.company_id, module_key)
    rows = db.query(CompanyCustomRecord).filter(
        CompanyCustomRecord.company_id == user.company_id,
        CompanyCustomRecord.module_key == module_key,
    ).order_by(CompanyCustomRecord.created_at.desc()).limit(500).all()
    return {"module": module, "items": [{"id": row.id, "data": row.data,
            "created_by": row.created_by, "created_at": row.created_at.isoformat()} for row in rows]}


@router.post("/modules/{module_key}/records", status_code=201)
def create_custom_module_record(module_key: str, payload: dict, user=Depends(require_company), db: Session = Depends(get_db)):
    check_license_write(db, user)
    if user.role == "auditor":
        raise HTTPException(403, "Auditors have read-only access")
    module = _active_module(db, user.company_id, module_key)
    data = _validate_record_data(module, payload.get("data", {}))
    row = CompanyCustomRecord(company_id=user.company_id, module_key=module_key,
                              created_by=user.id, data=data)
    db.add(row)
    db.commit()
    db.refresh(row)
    return {"id": row.id, "module_key": module_key, "data": row.data,
            "created_by": row.created_by, "created_at": row.created_at.isoformat()}


@router.delete("/modules/{module_key}/records/{record_id}")
def delete_custom_module_record(module_key: str, record_id: int, user=Depends(require_company), db: Session = Depends(get_db)):
    check_license_write(db, user)
    if user.role == "auditor":
        raise HTTPException(403, "Auditors have read-only access")
    _active_module(db, user.company_id, module_key)
    row = db.query(CompanyCustomRecord).filter(
        CompanyCustomRecord.id == record_id,
        CompanyCustomRecord.company_id == user.company_id,
        CompanyCustomRecord.module_key == module_key,
    ).first()
    if not row:
        raise HTTPException(404, "Custom module record not found")
    db.delete(row)
    db.commit()
    return {"deleted": True, "id": record_id}
