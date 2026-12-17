"""Add user profile fields without rewriting existing account data."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "0004_user_profile_fields"
down_revision = "0003_add_missing_resources"
branch_labels = None
depends_on = None

COLUMNS = {
    "phone": sa.Column("phone", sa.String(length=50), nullable=True),
    "job_title": sa.Column("job_title", sa.String(length=255), nullable=True),
    "profile_settings": sa.Column("profile_settings", sa.Text(), nullable=True),
}

def upgrade():
    bind = op.get_bind()
    existing = {column["name"] for column in inspect(bind).get_columns("users")}
    for name, column in COLUMNS.items():
        if name not in existing:
            op.add_column("users", column)

def downgrade():
    # Never remove user profile data automatically.
    pass
