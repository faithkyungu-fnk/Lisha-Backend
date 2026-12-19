from datetime import UTC, datetime

from app.extensions import db


class InventoryCostLayer(db.Model):
    """A FIFO batch of inventory with an immutable acquisition cost."""

    __tablename__ = "inventory_cost_layers"

    id = db.Column(db.Integer, primary_key=True)

    variant_id = db.Column(
        db.Integer,
        db.ForeignKey("product_variants.id", ondelete="RESTRICT"),
        nullable=False,
    )

    source_movement_id = db.Column(
        db.Integer,
        db.ForeignKey("stock_movements.id", ondelete="RESTRICT"),
        nullable=True,
        unique=True,
    )

    source_type = db.Column(db.String(24), nullable=False)

    original_quantity = db.Column(db.Numeric(12, 3), nullable=False)
    remaining_quantity = db.Column(db.Numeric(12, 3), nullable=False)

    # NULL means the stock is intentionally unvalued.
    unit_cost = db.Column(db.Numeric(12, 2), nullable=True)

    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
    )

    __table_args__ = (
        db.CheckConstraint(
            "source_type IN "
            "('RECEIPT', 'OPENING_BALANCE', 'RETURN', 'ADJUSTMENT')",
            name="ck_inventory_cost_layer_source_type",
        ),
        db.CheckConstraint(
            "original_quantity > 0",
            name="ck_inventory_cost_layer_original_positive",
        ),
        db.CheckConstraint(
            "remaining_quantity >= 0 "
            "AND remaining_quantity <= original_quantity",
            name="ck_inventory_cost_layer_remaining_valid",
        ),
        db.CheckConstraint(
            "unit_cost IS NULL OR unit_cost >= 0",
            name="ck_inventory_cost_layer_unit_cost_positive",
        ),
        db.Index(
            "ix_inventory_cost_layer_fifo",
            "variant_id",
            "created_at",
            "id",
        ),
    )

    def __repr__(self):
        return (
            f"<InventoryCostLayer variant={self.variant_id} "
            f"remaining={self.remaining_quantity}>"
        )


class InventoryCostAllocation(db.Model):
    """An immutable record of stock consumed from a FIFO cost layer."""

    __tablename__ = "inventory_cost_allocations"

    id = db.Column(db.Integer, primary_key=True)

    cost_layer_id = db.Column(
        db.Integer,
        db.ForeignKey("inventory_cost_layers.id", ondelete="RESTRICT"),
        nullable=False,
    )

    stock_movement_id = db.Column(
        db.Integer,
        db.ForeignKey("stock_movements.id", ondelete="RESTRICT"),
        nullable=False,
    )

    quantity = db.Column(db.Numeric(12, 3), nullable=False)

    # Snapshots preserve the assigned cost even if a layer is changed
    # accidentally outside the normal application workflow.
    unit_cost = db.Column(db.Numeric(12, 2), nullable=True)
    total_cost = db.Column(db.Numeric(21, 2), nullable=True)

    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
    )

    __table_args__ = (
        db.CheckConstraint(
            "quantity > 0",
            name="ck_inventory_cost_allocation_quantity_positive",
        ),
        db.CheckConstraint(
            "(unit_cost IS NULL AND total_cost IS NULL) "
            "OR (unit_cost IS NOT NULL AND total_cost IS NOT NULL "
            "AND unit_cost >= 0 AND total_cost >= 0)",
            name="ck_inventory_cost_allocation_cost_valid",
        ),
        db.UniqueConstraint(
            "cost_layer_id",
            "stock_movement_id",
            name="uq_inventory_cost_allocation_layer_movement",
        ),
        db.Index(
            "ix_inventory_cost_allocation_movement",
            "stock_movement_id",
        ),
        db.Index(
            "ix_inventory_cost_allocation_layer",
            "cost_layer_id",
        ),
    )

    def __repr__(self):
        return (
            f"<InventoryCostAllocation movement={self.stock_movement_id} "
            f"quantity={self.quantity}>"
        )
