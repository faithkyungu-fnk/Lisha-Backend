from datetime import UTC, datetime

from app.extensions import db


class InventoryBalance(db.Model):
    __tablename__ = "inventory_balances"

    id = db.Column(db.Integer, primary_key=True)

    variant_id = db.Column(
        db.Integer,
        db.ForeignKey("product_variants.id", ondelete="RESTRICT"),
        nullable=False,
        unique=True,
    )

    quantity_on_hand = db.Column(
        db.Numeric(12, 3),
        nullable=False,
        default=0,
    )

    low_stock_threshold = db.Column(
        db.Numeric(12, 3),
        nullable=False,
        default=0,
    )

    updated_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )

    variant = db.relationship("ProductVariant")

    __table_args__ = (
        db.CheckConstraint(
            "quantity_on_hand >= 0",
            name="ck_inventory_quantity_nonnegative",
        ),
        db.CheckConstraint(
            "low_stock_threshold >= 0",
            name="ck_inventory_threshold_nonnegative",
        ),
    )

    def __repr__(self):
        return f"<InventoryBalance variant={self.variant_id}>"


class StockMovement(db.Model):
    __tablename__ = "stock_movements"

    id = db.Column(db.Integer, primary_key=True)

    variant_id = db.Column(
        db.Integer,
        db.ForeignKey("product_variants.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )

    movement_type = db.Column(db.String(20), nullable=False)

    quantity_change = db.Column(
        db.Numeric(12, 3),
        nullable=False,
    )

    reason = db.Column(db.String(255), nullable=False)

    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
    )

    order_id = db.Column(
        db.Integer,
        db.ForeignKey("orders.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )

    variant = db.relationship("ProductVariant")
    order = db.relationship("Order")

    __table_args__ = (
        db.CheckConstraint(
            "movement_type != 'SALE' OR order_id IS NOT NULL",
            name="ck_stock_movement_sale_requires_order",
        ),
        db.CheckConstraint(
            "movement_type IN "
            "('RECEIPT', 'SALE', 'RETURN', 'DAMAGE', 'EXPIRY', 'ADJUSTMENT')",
            name="ck_stock_movement_type_valid",
        ),
        db.CheckConstraint(
            "quantity_change != 0",
            name="ck_stock_movement_quantity_nonzero",
        ),
        db.CheckConstraint(
            "(movement_type IN ('RECEIPT', 'RETURN') AND quantity_change > 0) "
            "OR (movement_type IN ('SALE', 'DAMAGE', 'EXPIRY') "
            "AND quantity_change < 0) "
            "OR movement_type = 'ADJUSTMENT'",
            name="ck_stock_movement_quantity_direction",
        ),
        db.CheckConstraint(
            "length(trim(reason)) > 0",
            name="ck_stock_movement_reason_not_empty",
        ),
    )

    def __repr__(self):
        return (
            f"<StockMovement variant={self.variant_id} "
            f"type={self.movement_type}>"
        )
