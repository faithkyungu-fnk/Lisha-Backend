"""reset the littleorbit customer password

Revision ID: c3d9e5f1a7b2
Revises: 9f2c7a1b4d6e
Create Date: 2026-12-21 12:00:00.000000

The customer account littleorbit01@gmail.com cannot sign in with the
password shared by the owner. Reset it once so the owner can access it.
"""

from alembic import op
from werkzeug.security import generate_password_hash

revision = "c3d9e5f1a7b2"
down_revision = "9f2c7a1b4d6e"
branch_labels = None
depends_on = None

CUSTOMER_EMAIL = "littleorbit01@gmail.com"
NEW_PASSWORD = "qwerty1234567"


def upgrade():
    password_hash = generate_password_hash(NEW_PASSWORD)
    op.execute(
        "UPDATE users SET password_hash = '{}' WHERE email = '{}'".format(
            password_hash.replace("'", "''"),
            CUSTOMER_EMAIL,
        )
    )


def downgrade():
    pass
