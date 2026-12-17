"""import resources: ledger_accounts, employees, product_suppliers, product_locations"""
from alembic import op
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from app.db import Base
from app import models  # noqa
revision = "0002_import_resources"
down_revision = "0001_initial"
branch_labels = None
depends_on = None
NEW = ["ledger_accounts", "employees", "product_suppliers", "product_locations"]
def upgrade():
    bind = op.get_bind()
    for name in NEW:
        Base.metadata.tables[name].create(bind=bind, checkfirst=True)
def downgrade():
    bind = op.get_bind()
    for name in reversed(NEW):
        Base.metadata.tables[name].drop(bind=bind, checkfirst=True)
