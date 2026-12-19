"""add FIFO inventory cost layers

Revision ID: 923af6241859
Revises: e24b6bed127e
Create Date: 2026-12-19 09:48:17.053279
"""

from alembic import op
import sqlalchemy as sa


revision = "923af6241859"
down_revision = "e24b6bed127e"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "inventory_cost_layers",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("variant_id", sa.Integer(), nullable=False),
        sa.Column("source_movement_id", sa.Integer(), nullable=True),
        sa.Column("source_type", sa.String(length=24), nullable=False),
        sa.Column("original_quantity", sa.Numeric(12, 3), nullable=False),
        sa.Column("remaining_quantity", sa.Numeric(12, 3), nullable=False),
        sa.Column("unit_cost", sa.Numeric(12, 2), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "source_type IN "
            "('RECEIPT', 'OPENING_BALANCE', 'RETURN', 'ADJUSTMENT')",
            name="ck_inventory_cost_layer_source_type",
        ),
        sa.CheckConstraint(
            "original_quantity > 0",
            name="ck_inventory_cost_layer_original_positive",
        ),
        sa.CheckConstraint(
            "remaining_quantity >= 0 "
            "AND remaining_quantity <= original_quantity",
            name="ck_inventory_cost_layer_remaining_valid",
        ),
        sa.CheckConstraint(
            "unit_cost IS NULL OR unit_cost >= 0",
            name="ck_inventory_cost_layer_unit_cost_positive",
        ),
        sa.ForeignKeyConstraint(
            ["source_movement_id"],
            ["stock_movements.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["variant_id"],
            ["product_variants.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("source_movement_id"),
    )

    op.create_index(
        "ix_inventory_cost_layer_fifo",
        "inventory_cost_layers",
        ["variant_id", "created_at", "id"],
        unique=False,
    )

    op.create_table(
        "inventory_cost_allocations",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("cost_layer_id", sa.Integer(), nullable=False),
        sa.Column("stock_movement_id", sa.Integer(), nullable=False),
        sa.Column("quantity", sa.Numeric(12, 3), nullable=False),
        sa.Column("unit_cost", sa.Numeric(12, 2), nullable=True),
        sa.Column("total_cost", sa.Numeric(21, 2), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "quantity > 0",
            name="ck_inventory_cost_allocation_quantity_positive",
        ),
        sa.CheckConstraint(
            "(unit_cost IS NULL AND total_cost IS NULL) "
            "OR (unit_cost IS NOT NULL AND total_cost IS NOT NULL "
            "AND unit_cost >= 0 AND total_cost >= 0)",
            name="ck_inventory_cost_allocation_cost_valid",
        ),
        sa.ForeignKeyConstraint(
            ["cost_layer_id"],
            ["inventory_cost_layers.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["stock_movement_id"],
            ["stock_movements.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "cost_layer_id",
            "stock_movement_id",
            name="uq_inventory_cost_allocation_layer_movement",
        ),
    )

    op.create_index(
        "ix_inventory_cost_allocation_layer",
        "inventory_cost_allocations",
        ["cost_layer_id"],
        unique=False,
    )
    op.create_index(
        "ix_inventory_cost_allocation_movement",
        "inventory_cost_allocations",
        ["stock_movement_id"],
        unique=False,
    )

    # Existing on-hand stock becomes an unvalued opening layer.
    # No historical purchase or sale costs are inferred.
    op.execute(
        sa.text(
            """
            INSERT INTO inventory_cost_layers (
                variant_id,
                source_movement_id,
                source_type,
                original_quantity,
                remaining_quantity,
                unit_cost,
                created_at
            )
            SELECT
                variant_id,
                NULL,
                'OPENING_BALANCE',
                quantity_on_hand,
                quantity_on_hand,
                NULL,
                TIMESTAMPTZ '1970-01-01 00:00:00+00'
            FROM inventory_balances
            WHERE quantity_on_hand > 0
            """
        )
    )


def downgrade():
    op.drop_index(
        "ix_inventory_cost_allocation_movement",
        table_name="inventory_cost_allocations",
    )
    op.drop_index(
        "ix_inventory_cost_allocation_layer",
        table_name="inventory_cost_allocations",
    )
    op.drop_table("inventory_cost_allocations")

    op.drop_index(
        "ix_inventory_cost_layer_fifo",
        table_name="inventory_cost_layers",
    )
    op.drop_table("inventory_cost_layers")
