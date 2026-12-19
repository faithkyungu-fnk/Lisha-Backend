"""add order collection audit fields

Revision ID: 9fa10a370a3b
Revises: 739432c28365
Create Date: 2026-12-18 23:34:43.072613
"""

import sqlalchemy as sa
from alembic import op

revision = "9fa10a370a3b"
down_revision = "739432c28365"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("orders", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "collected_at",
                sa.DateTime(timezone=True),
                nullable=True,
            )
        )
        batch_op.add_column(
            sa.Column(
                "collected_by_id",
                sa.Integer(),
                nullable=True,
            )
        )
        batch_op.create_foreign_key(
            "fk_orders_collected_by_id_users",
            "users",
            ["collected_by_id"],
            ["id"],
            ondelete="RESTRICT",
        )


def downgrade():
    with op.batch_alter_table("orders", schema=None) as batch_op:
        batch_op.drop_constraint(
            "fk_orders_collected_by_id_users",
            type_="foreignkey",
        )
        batch_op.drop_column("collected_by_id")
        batch_op.drop_column("collected_at")
