"""Add inventory tracking

Revision ID: 2552c2196bd6
Revises: 78bbf70c74b9
Create Date: 2026-12-14 16:03:23.063672

"""
from alembic import op
import sqlalchemy as sa


revision = "2552c2196bd6"
down_revision = "78bbf70c74b9"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "inventory_balances",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("variant_id", sa.Integer(), nullable=False),
        sa.Column(
            "quantity_on_hand",
            sa.Numeric(precision=12, scale=3),
            nullable=False,
        ),
        sa.Column(
            "low_stock_threshold",
            sa.Numeric(precision=12, scale=3),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
        ),
        sa.CheckConstraint(
            "low_stock_threshold >= 0",
            name="ck_inventory_threshold_nonnegative",
        ),
        sa.CheckConstraint(
            "quantity_on_hand >= 0",
            name="ck_inventory_quantity_nonnegative",
        ),
        sa.ForeignKeyConstraint(
            ["variant_id"],
            ["product_variants.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("variant_id"),
    )

    op.create_table(
        "stock_movements",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("variant_id", sa.Integer(), nullable=False),
        sa.Column("movement_type", sa.String(length=20), nullable=False),
        sa.Column(
            "quantity_change",
            sa.Numeric(precision=12, scale=3),
            nullable=False,
        ),
        sa.Column("reason", sa.String(length=255), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
        ),
        sa.CheckConstraint(
            "movement_type IN "
            "('RECEIPT', 'SALE', 'RETURN', 'DAMAGE', 'EXPIRY', 'ADJUSTMENT')",
            name="ck_stock_movement_type_valid",
        ),
        sa.CheckConstraint(
            "quantity_change != 0",
            name="ck_stock_movement_quantity_nonzero",
        ),
        sa.CheckConstraint(
            "(movement_type IN ('RECEIPT', 'RETURN') "
            "AND quantity_change > 0) "
            "OR (movement_type IN ('SALE', 'DAMAGE', 'EXPIRY') "
            "AND quantity_change < 0) "
            "OR movement_type = 'ADJUSTMENT'",
            name="ck_stock_movement_quantity_direction",
        ),
        sa.CheckConstraint(
            "length(trim(reason)) > 0",
            name="ck_stock_movement_reason_not_empty",
        ),
        sa.ForeignKeyConstraint(
            ["variant_id"],
            ["product_variants.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_index(
        "ix_stock_movements_variant_id",
        "stock_movements",
        ["variant_id"],
        unique=False,
    )


def downgrade():
    op.drop_index(
        "ix_stock_movements_variant_id",
        table_name="stock_movements",
    )

    op.drop_table("stock_movements")
    op.drop_table("inventory_balances")
