"""remove payment provider default

Revision ID: ef511dc6872d
Revises: ea6c10956892
Create Date: 2026-12-17
"""

import sqlalchemy as sa
from alembic import op

revision = "ef511dc6872d"
down_revision = "ea6c10956892"
branch_labels = None
depends_on = None


def upgrade():
    op.alter_column(
        "payments",
        "provider",
        existing_type=sa.String(length=20),
        existing_nullable=True,
        server_default=None,
    )


def downgrade():
    op.alter_column(
        "payments",
        "provider",
        existing_type=sa.String(length=20),
        existing_nullable=True,
        server_default="MPESA",
    )
