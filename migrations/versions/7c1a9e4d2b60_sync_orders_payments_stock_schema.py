"""sync orders, payments and stock schema on drifted databases

Revision ID: 7c1a9e4d2b60
Revises: 923af6241859
Create Date: 2026-12-19 15:20:00.000000

The production database was missing some columns and indexes that are in the
models. Add them only when they are missing so newer databases are unchanged.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision = "7c1a9e4d2b60"
down_revision = "923af6241859"
branch_labels = None
depends_on = None


def _inspector():
    return inspect(op.get_bind())


def _columns(table):
    return {column["name"]: column for column in _inspector().get_columns(table)}


def _indexes(table):
    return {index["name"] for index in _inspector().get_indexes(table)}


def _unique_constraints(table):
    return {
        constraint["name"]
        for constraint in _inspector().get_unique_constraints(table)
    }


def _foreign_keys(table):
    return {
        fk["name"]: fk for fk in _inspector().get_foreign_keys(table)
    }


def upgrade():
    # orders
    columns = _columns("orders")

    if "channel" not in columns:
        op.add_column(
            "orders",
            sa.Column(
                "channel",
                sa.String(length=10),
                server_default="ONLINE",
                nullable=False,
            ),
        )

    if "cashier_id" not in columns:
        op.add_column(
            "orders",
            sa.Column("cashier_id", sa.Integer(), nullable=True),
        )

    columns = _columns("orders")

    if not columns["customer_id"]["nullable"]:
        op.alter_column(
            "orders", "customer_id", existing_type=sa.Integer(), nullable=True
        )

    if not columns["delivery_phone"]["nullable"]:
        op.alter_column(
            "orders",
            "delivery_phone",
            existing_type=sa.String(length=20),
            nullable=True,
        )

    fks = _foreign_keys("orders")

    if "orders_cashier_id_fkey" not in fks and not any(
        "cashier_id" in (fk.get("constrained_columns") or [])
        for fk in fks.values()
    ):
        op.create_foreign_key(
            "orders_cashier_id_fkey",
            "orders",
            "users",
            ["cashier_id"],
            ["id"],
            ondelete="RESTRICT",
        )

    unique_constraints = _unique_constraints("orders")

    if "uq_order_customer_idempotency" in unique_constraints:
        op.drop_constraint(
            "uq_order_customer_idempotency", "orders", type_="unique"
        )

    indexes = _indexes("orders")

    if "ix_orders_cashier_id" not in indexes:
        op.create_index(
            "ix_orders_cashier_id", "orders", ["cashier_id"], unique=False
        )

    if "uq_order_online_idempotency" not in indexes:
        op.create_index(
            "uq_order_online_idempotency",
            "orders",
            ["customer_id", "idempotency_key"],
            unique=True,
            postgresql_where=sa.text("channel = 'ONLINE'"),
        )

    if "uq_order_pos_idempotency" not in indexes:
        op.create_index(
            "uq_order_pos_idempotency",
            "orders",
            ["cashier_id", "idempotency_key"],
            unique=True,
            postgresql_where=sa.text("channel = 'POS'"),
        )

    # payments
    columns = _columns("payments")

    if "method" not in columns:
        op.add_column(
            "payments",
            sa.Column(
                "method",
                sa.String(length=10),
                server_default="MPESA",
                nullable=False,
            ),
        )

    if "amount_received" not in columns:
        op.add_column(
            "payments",
            sa.Column("amount_received", sa.Numeric(12, 2), nullable=True),
        )

    if "change_given" not in columns:
        op.add_column(
            "payments",
            sa.Column("change_given", sa.Numeric(12, 2), nullable=True),
        )

    columns = _columns("payments")

    if not columns["provider"]["nullable"]:
        op.alter_column(
            "payments",
            "provider",
            existing_type=sa.String(length=20),
            nullable=True,
        )

    if not columns["phone_number"]["nullable"]:
        op.alter_column(
            "payments",
            "phone_number",
            existing_type=sa.String(length=20),
            nullable=True,
        )

    indexes = _indexes("payments")

    if "uq_payment_one_success_per_order" not in indexes:
        op.create_index(
            "uq_payment_one_success_per_order",
            "payments",
            ["order_id"],
            unique=True,
            postgresql_where=sa.text("status = 'SUCCESS'"),
        )

    # stock_movements
    columns = _columns("stock_movements")

    if "order_id" not in columns:
        op.add_column(
            "stock_movements",
            sa.Column("order_id", sa.Integer(), nullable=True),
        )

    indexes = _indexes("stock_movements")

    if "ix_stock_movements_order_id" not in indexes:
        op.create_index(
            "ix_stock_movements_order_id",
            "stock_movements",
            ["order_id"],
            unique=False,
        )

    fks = _foreign_keys("stock_movements")

    if not any(
        "order_id" in (fk.get("constrained_columns") or [])
        for fk in fks.values()
    ):
        op.create_foreign_key(
            "stock_movements_order_id_fkey",
            "stock_movements",
            "orders",
            ["order_id"],
            ["id"],
            ondelete="RESTRICT",
        )

    # Foreign key rules
    _sync_foreign_key_delete_rule(
        "order_items",
        "order_items_order_id_fkey",
        "orders",
        "order_id",
    )
    _sync_foreign_key_delete_rule(
        "stock_reservations",
        "stock_reservations_order_id_fkey",
        "orders",
        "order_id",
    )


def _sync_foreign_key_delete_rule(table, name, referred_table, column):
    fks = _foreign_keys(table)
    fk = fks.get(name)

    if fk is None or (fk.get("options") or {}).get("ondelete") == "RESTRICT":
        return

    op.drop_constraint(name, table, type_="foreignkey")
    op.create_foreign_key(
        name,
        table,
        referred_table,
        [column],
        ["id"],
        ondelete="RESTRICT",
    )


def downgrade():
    pass
