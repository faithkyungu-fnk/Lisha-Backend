
"""Add user accounts

Revision ID: 3ccbda954f45
Revises: 2552c2196bd6
Create Date: 2026-12-15 18:42:01.216822

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "3ccbda954f45"
down_revision = "2552c2196bd6"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "users",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("full_name", sa.String(length=150), nullable=False),
        sa.Column("email", sa.String(length=254), nullable=True),
        sa.Column("phone", sa.String(length=20), nullable=True),
        sa.Column("password_hash", sa.String(length=255), nullable=False),
        sa.Column(
            "role",
            sa.String(length=20),
            server_default="customer",
            nullable=False,
        ),
        sa.Column(
            "is_active",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column(
            "email_verified_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
        sa.Column(
            "phone_verified_at",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "role IN ('customer', 'staff', 'admin')",
            name="ck_users_role_valid",
        ),
        sa.CheckConstraint(
            "(email IS NOT NULL AND length(trim(email)) > 0) "
            "OR (phone IS NOT NULL AND length(trim(phone)) > 0)",
            name="ck_users_requires_contact",
        ),
        sa.CheckConstraint(
            "email IS NULL OR length(trim(email)) > 0",
            name="ck_users_email_not_empty",
        ),
        sa.CheckConstraint(
            "length(trim(full_name)) > 0",
            name="ck_users_full_name_not_empty",
        ),
        sa.CheckConstraint(
            "phone IS NULL OR length(trim(phone)) > 0",
            name="ck_users_phone_not_empty",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("phone", name="uq_users_phone"),
    )

    op.create_index(
        "uq_users_email_lower",
        "users",
        [sa.literal_column("lower(email)")],
        unique=True,
    )


def downgrade():
    op.drop_index("uq_users_email_lower", table_name="users")
    op.drop_table("users")
