"""initial schema (all NOVA Procurement tables)"""
from alembic import op
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from app.db import Base
from app import models  # noqa
revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None
def upgrade():
    Base.metadata.create_all(bind=op.get_bind())
def downgrade():
    # Never drop tenant/business data as part of an automatic rollback.
    pass
