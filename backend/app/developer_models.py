"""Company-isolated, owner-approved UI and extension blueprint records."""
from datetime import datetime, timezone
from sqlalchemy import Column, DateTime, ForeignKey, Integer, JSON, String, Text, UniqueConstraint
from .db import Base

def _now():
    return datetime.now(timezone.utc)

class CompanyDevelopmentRequest(Base):
    __tablename__ = "company_development_requests"
    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=False)
    title = Column(String(180), nullable=False)
    request_text = Column(Text, nullable=False)
    proposal = Column(JSON, nullable=False)
    analysis = Column(JSON, nullable=True)
    sandbox = Column(JSON, nullable=True)
    test_report = Column(JSON, nullable=True)
    status = Column(String(32), nullable=False, default="submitted", index=True)
    review_note = Column(Text, nullable=False, default="")
    approved_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    approved_at = Column(DateTime(timezone=True), nullable=True)
    published_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_now)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=_now, onupdate=_now)

class CompanyUIConfig(Base):
    __tablename__ = "company_ui_configs"
    __table_args__ = (UniqueConstraint("company_id", name="uq_company_ui_config_company"),)
    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True)
    version = Column(Integer, nullable=False, default=1)
    config = Column(JSON, nullable=False, default=dict)
    updated_by = Column(Integer, ForeignKey("users.id"), nullable=False)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=_now, onupdate=_now)

class CompanyDevelopmentAudit(Base):
    __tablename__ = "company_development_audits"
    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True)
    request_id = Column(Integer, ForeignKey("company_development_requests.id", ondelete="CASCADE"), nullable=False, index=True)
    actor_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    action = Column(String(40), nullable=False)
    details = Column(JSON, nullable=False, default=dict)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_now)

class CompanyCustomRecord(Base):
    __tablename__ = "company_custom_records"
    id = Column(Integer, primary_key=True)
    company_id = Column(Integer, ForeignKey("companies.id", ondelete="CASCADE"), nullable=False, index=True)
    module_key = Column(String(40), nullable=False, index=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=False)
    data = Column(JSON, nullable=False, default=dict)
    created_at = Column(DateTime(timezone=True), nullable=False, default=_now)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=_now, onupdate=_now)
