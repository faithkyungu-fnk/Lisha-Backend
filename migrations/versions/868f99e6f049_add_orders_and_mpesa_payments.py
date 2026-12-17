"""add orders and mpesa payments

Revision ID: 868f99e6f049
Revises: 02f295aa1cd3
Create Date: 2026-12-16 17:16:50.917460
"""

import sqlalchemy as sa
from alembic import op

revision = "868f99e6f049"
down_revision = "02f295aa1cd3"
branch_labels = None
depends_on = None


def upgrade():
    # Required by the composite foreign key in order_items.
    op.create_unique_constraint(
        "uq_product_variant_id_product",
        "product_variants",
        ["id", "product_id"],
    )

    op.create_table(
        "orders",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("order_number", sa.String(length=40), nullable=False),
        sa.Column(
            "channel",
            sa.String(length=10),
            server_default="ONLINE",
            nullable=False,
        ),
        sa.Column("customer_id", sa.Integer(), nullable=True),
        sa.Column("cashier_id", sa.Integer(), nullable=True),
        sa.Column(
            "status",
            sa.String(length=30),
            server_default="PENDING_PAYMENT",
            nullable=False,
        ),
        sa.Column(
            "currency",
            sa.String(length=3),
            server_default="KES",
            nullable=False,
        ),
        sa.Column("subtotal", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("delivery_phone", sa.String(length=20), nullable=True),
        sa.Column("delivery_address", sa.String(length=500), nullable=True),
        sa.Column("customer_note", sa.String(length=500), nullable=True),
        sa.Column("idempotency_key", sa.String(length=100), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "channel IN ('ONLINE', 'POS')",
            name="ck_order_channel_valid",
        ),
        sa.CheckConstraint(
            "status IN ('PENDING_PAYMENT', 'PAID', 'PAYMENT_FAILED', "
            "'CANCELLED', 'EXPIRED')",
            name="ck_order_status_valid",
        ),
        sa.CheckConstraint(
            "(channel = 'ONLINE' AND customer_id IS NOT NULL "
            "AND cashier_id IS NULL AND delivery_phone IS NOT NULL "
            "AND length(trim(delivery_phone)) > 0) "
            "OR (channel = 'POS' AND cashier_id IS NOT NULL)",
            name="ck_order_channel_parties_valid",
        ),
        sa.CheckConstraint(
            "currency = 'KES'",
            name="ck_order_currency_kes",
        ),
        sa.CheckConstraint(
            "subtotal >= 0",
            name="ck_order_subtotal_nonnegative",
        ),
        sa.CheckConstraint(
            "length(trim(order_number)) > 0",
            name="ck_order_number_not_empty",
        ),
        sa.ForeignKeyConstraint(
            ["customer_id"],
            ["users.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["cashier_id"],
            ["users.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("order_number"),
    )

    op.create_index(
        "ix_orders_customer_id",
        "orders",
        ["customer_id"],
    )
    op.create_index(
        "ix_orders_cashier_id",
        "orders",
        ["cashier_id"],
    )
    op.create_index(
        "uq_order_online_idempotency",
        "orders",
        ["customer_id", "idempotency_key"],
        unique=True,
        postgresql_where=sa.text("channel = 'ONLINE'"),
    )
    op.create_index(
        "uq_order_pos_idempotency",
        "orders",
        ["cashier_id", "idempotency_key"],
        unique=True,
        postgresql_where=sa.text("channel = 'POS'"),
    )

    op.create_table(
        "payments",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("order_id", sa.Integer(), nullable=False),
        sa.Column(
            "method",
            sa.String(length=10),
            server_default="MPESA",
            nullable=False,
        ),
        sa.Column(
            "provider",
            sa.String(length=20),
            server_default="MPESA",
            nullable=True,
        ),
        sa.Column(
            "status",
            sa.String(length=20),
            server_default="PENDING",
            nullable=False,
        ),
        sa.Column("amount", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("phone_number", sa.String(length=20), nullable=True),
        sa.Column(
            "amount_received",
            sa.Numeric(precision=12, scale=2),
            nullable=True,
        ),
        sa.Column(
            "change_given",
            sa.Numeric(precision=12, scale=2),
            nullable=True,
        ),
        sa.Column("merchant_request_id", sa.String(length=100), nullable=True),
        sa.Column("checkout_request_id", sa.String(length=100), nullable=True),
        sa.Column("mpesa_receipt_number", sa.String(length=50), nullable=True),
        sa.Column("result_code", sa.String(length=20), nullable=True),
        sa.Column("result_description", sa.String(length=255), nullable=True),
        sa.Column(
            "transaction_date",
            sa.DateTime(timezone=True),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "method IN ('CASH', 'MPESA')",
            name="ck_payment_method_valid",
        ),
        sa.CheckConstraint(
            "status IN ('PENDING', 'PROCESSING', 'SUCCESS', "
            "'FAILED', 'CANCELLED', 'EXPIRED')",
            name="ck_payment_status_valid",
        ),
        sa.CheckConstraint(
            "amount > 0",
            name="ck_payment_amount_positive",
        ),
        sa.CheckConstraint(
            "(method = 'MPESA' AND provider = 'MPESA' "
            "AND phone_number IS NOT NULL "
            "AND length(trim(phone_number)) > 0 "
            "AND amount_received IS NULL AND change_given IS NULL) "
            "OR (method = 'CASH' AND provider IS NULL "
            "AND phone_number IS NULL "
            "AND amount_received IS NOT NULL "
            "AND change_given IS NOT NULL "
            "AND amount_received >= amount "
            "AND change_given = amount_received - amount "
            "AND status = 'SUCCESS')",
            name="ck_payment_method_details_valid",
        ),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("merchant_request_id"),
        sa.UniqueConstraint("checkout_request_id"),
        sa.UniqueConstraint("mpesa_receipt_number"),
    )

    op.create_index(
        "ix_payments_order_id",
        "payments",
        ["order_id"],
    )
    op.create_index(
        "uq_payment_one_success_per_order",
        "payments",
        ["order_id"],
        unique=True,
        postgresql_where=sa.text("status = 'SUCCESS'"),
    )

    op.create_table(
        "order_items",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("order_id", sa.Integer(), nullable=False),
        sa.Column("product_id", sa.Integer(), nullable=False),
        sa.Column("variant_id", sa.Integer(), nullable=False),
        sa.Column("product_name", sa.String(length=150), nullable=False),
        sa.Column("sku", sa.String(length=50), nullable=False),
        sa.Column("pack_size", sa.Numeric(precision=10, scale=3), nullable=False),
        sa.Column("unit", sa.String(length=20), nullable=False),
        sa.Column("quantity", sa.Integer(), nullable=False),
        sa.Column("unit_price", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("line_total", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.CheckConstraint(
            "quantity > 0",
            name="ck_order_item_quantity_positive",
        ),
        sa.CheckConstraint(
            "unit_price >= 0",
            name="ck_order_item_price_nonnegative",
        ),
        sa.CheckConstraint(
            "line_total >= 0",
            name="ck_order_item_total_nonnegative",
        ),
        sa.CheckConstraint(
            "line_total = unit_price * quantity",
            name="ck_order_item_line_total_matches",
        ),
        sa.CheckConstraint(
            "pack_size > 0",
            name="ck_order_item_pack_size_positive",
        ),
        sa.CheckConstraint(
            "length(trim(product_name)) > 0",
            name="ck_order_item_name_not_empty",
        ),
        sa.CheckConstraint(
            "length(trim(sku)) > 0",
            name="ck_order_item_sku_not_empty",
        ),
        sa.CheckConstraint(
            "length(trim(unit)) > 0",
            name="ck_order_item_unit_not_empty",
        ),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["product_id"],
            ["products.id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["variant_id", "product_id"],
            ["product_variants.id", "product_variants.product_id"],
            name="fk_order_item_variant_product",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_index(
        "ix_order_items_order_id",
        "order_items",
        ["order_id"],
    )

    # Link inventory movements to the order responsible for a sale.
    op.add_column(
        "stock_movements",
        sa.Column("order_id", sa.Integer(), nullable=True),
    )
    op.create_foreign_key(
        None,
        "stock_movements",
        "orders",
        ["order_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_index(
        "ix_stock_movements_order_id",
        "stock_movements",
        ["order_id"],
    )
    op.create_check_constraint(
        "ck_stock_movement_sale_requires_order",
        "stock_movements",
        "movement_type != 'SALE' OR order_id IS NOT NULL",
    )


def downgrade():
    op.drop_constraint(
        "ck_stock_movement_sale_requires_order",
        "stock_movements",
        type_="check",
    )
    op.drop_index(
        "ix_stock_movements_order_id",
        table_name="stock_movements",
    )
    op.drop_constraint(
        "stock_movements_order_id_fkey",
        "stock_movements",
        type_="foreignkey",
    )
    op.drop_column("stock_movements", "order_id")

    op.drop_index("ix_order_items_order_id", table_name="order_items")
    op.drop_table("order_items")

    op.drop_index(
        "uq_payment_one_success_per_order",
        table_name="payments",
    )
    op.drop_index("ix_payments_order_id", table_name="payments")
    op.drop_table("payments")

    op.drop_index("uq_order_pos_idempotency", table_name="orders")
    op.drop_index("uq_order_online_idempotency", table_name="orders")
    op.drop_index("ix_orders_cashier_id", table_name="orders")
    op.drop_index("ix_orders_customer_id", table_name="orders")
    op.drop_table("orders")

    op.drop_constraint(
        "uq_product_variant_id_product",
        "product_variants",
        type_="unique",
    )
