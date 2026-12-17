"""Add immutable company owner and owner-approved developer workspace."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "0005_company_dev_workspace"
down_revision = "0004_user_profile_fields"
branch_labels = None
depends_on = None

def upgrade():
    bind = op.get_bind()
    columns = {c["name"] for c in inspect(bind).get_columns("companies")}
    if "owner_user_id" not in columns:
        op.add_column("companies", sa.Column("owner_user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True))
        op.create_index("ix_companies_owner_user_id", "companies", ["owner_user_id"], unique=False)
    bind.execute(sa.text("""
        UPDATE companies SET owner_user_id = (
            SELECT users.id FROM users
            WHERE users.company_id = companies.id AND users.role = 'admin'
            ORDER BY users.id ASC LIMIT 1
        ) WHERE owner_user_id IS NULL
    """))
    tables = set(inspect(bind).get_table_names())
    if "company_development_requests" not in tables:
        op.create_table(
            "company_development_requests",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id", ondelete="CASCADE"), nullable=False),
            sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("title", sa.String(180), nullable=False),
            sa.Column("request_text", sa.Text(), nullable=False),
            sa.Column("proposal", sa.JSON(), nullable=False),
            sa.Column("status", sa.String(32), nullable=False, server_default="pending_owner_approval"),
            sa.Column("review_note", sa.Text(), nullable=False, server_default=""),
            sa.Column("approved_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
            sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False))
        op.create_index("ix_company_development_requests_company_id", "company_development_requests", ["company_id"])
        op.create_index("ix_company_development_requests_status", "company_development_requests", ["status"])
    if "company_ui_configs" not in tables:
        op.create_table(
            "company_ui_configs",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id", ondelete="CASCADE"), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("config", sa.JSON(), nullable=False),
            sa.Column("updated_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.UniqueConstraint("company_id", name="uq_company_ui_config_company"))
        op.create_index("ix_company_ui_configs_company_id", "company_ui_configs", ["company_id"])
    if "company_development_audits" not in tables:
        op.create_table(
            "company_development_audits",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id", ondelete="CASCADE"), nullable=False),
            sa.Column("request_id", sa.Integer(), sa.ForeignKey("company_development_requests.id", ondelete="CASCADE"), nullable=False),
            sa.Column("actor_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("action", sa.String(40), nullable=False),
            sa.Column("details", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False))
        op.create_index("ix_company_development_audits_company_id", "company_development_audits", ["company_id"])
        op.create_index("ix_company_development_audits_request_id", "company_development_audits", ["request_id"])

    if "company_custom_records" not in tables:
        op.create_table(
            "company_custom_records",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id", ondelete="CASCADE"), nullable=False),
            sa.Column("module_key", sa.String(40), nullable=False),
            sa.Column("created_by", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
            sa.Column("data", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False))
        op.create_index("ix_company_custom_records_company_id", "company_custom_records", ["company_id"])
        op.create_index("ix_company_custom_records_module_key", "company_custom_records", ["module_key"])

def downgrade():
    # Keep owner identity and customer development history.
    pass
