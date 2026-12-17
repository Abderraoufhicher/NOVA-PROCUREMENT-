"""Add missing UI-backed procurement resources without touching existing rows."""
from alembic import op
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from app.db import Base
from app import models  # noqa: F401

revision = "0003_add_missing_resources"
down_revision = "0002_import_resources"
branch_labels = None
depends_on = None

NEW = ["user_groups", "roles", "project_spends", "approvals",
       "purchase_request_items", "purchase_order_items", "catalog_items"]

def upgrade():
    bind = op.get_bind()
    for name in NEW:
        Base.metadata.tables[name].create(bind=bind, checkfirst=True)

def downgrade():
    # Intentionally preserve business records. This migration is additive and
    # rollback must never delete tenant-owned records automatically.
    pass
