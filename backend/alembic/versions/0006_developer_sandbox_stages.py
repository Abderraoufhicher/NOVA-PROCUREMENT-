"""Add staged analysis, sandbox and verification reports to company development requests."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "0006_developer_sandbox_stages"
down_revision = "0005_company_dev_workspace"
branch_labels = None
depends_on = None

def upgrade():
    bind = op.get_bind()
    cols = {c["name"] for c in inspect(bind).get_columns("company_development_requests")}
    if "analysis" not in cols:
        op.add_column("company_development_requests", sa.Column("analysis", sa.JSON(), nullable=True))
    if "sandbox" not in cols:
        op.add_column("company_development_requests", sa.Column("sandbox", sa.JSON(), nullable=True))
    if "test_report" not in cols:
        op.add_column("company_development_requests", sa.Column("test_report", sa.JSON(), nullable=True))
    bind.execute(sa.text("UPDATE company_development_requests SET status='submitted' WHERE status='pending_owner_approval'"))

def downgrade():
    # Retain customer development history and reports.
    pass
