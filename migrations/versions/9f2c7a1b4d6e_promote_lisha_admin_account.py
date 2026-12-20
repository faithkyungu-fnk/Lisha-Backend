"""promote the Lisha Agrovet owner account to administrator

Revision ID: 9f2c7a1b4d6e
Revises: 7c1a9e4d2b60
Create Date: 2026-12-21 00:30:00.000000

The owner account lishaagrovet@gmail.com was created through public signup
and therefore has the customer role. Promote it once so the owner can open
the admin portal after login.
"""

from alembic import op

revision = "9f2c7a1b4d6e"
down_revision = "7c1a9e4d2b60"
branch_labels = None
depends_on = None

ADMIN_EMAIL = "lishaagrovet@gmail.com"


def upgrade():
    op.execute(
        f"UPDATE users SET role = 'admin' WHERE email = '{ADMIN_EMAIL}'"
    )


def downgrade():
    op.execute(
        f"UPDATE users SET role = 'customer' WHERE email = '{ADMIN_EMAIL}'"
    )
