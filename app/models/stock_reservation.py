from datetime import UTC, datetime

from app.extensions import db


class StockReservation(db.Model):
    __tablename__ = "stock_reservations"

    id = db.Column(db.Integer, primary_key=True)

    order_id = db.Column(
        db.Integer,
        db.ForeignKey("orders.id", ondelete="RESTRICT"),
        nullable=False,
    )

    variant_id = db.Column(
        db.Integer,
        db.ForeignKey("product_variants.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )

    # Inventory is measured in saleable packages, not pack weight.
    quantity = db.Column(db.Integer, nullable=False)

    status = db.Column(
        db.String(20),
        nullable=False,
        default="RESERVED",
        server_default="RESERVED",
    )

    expires_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        index=True,
    )

    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
    )

    updated_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )

    order = db.relationship("Order", back_populates="stock_reservations")
    variant = db.relationship("ProductVariant")

    __table_args__ = (
        db.UniqueConstraint(
            "order_id",
            "variant_id",
            name="uq_stock_reservation_order_variant",
        ),
        db.CheckConstraint(
            "quantity > 0",
            name="ck_stock_reservation_quantity_positive",
        ),
        db.CheckConstraint(
            "status IN ('RESERVED', 'CONSUMED', 'RELEASED', 'EXPIRED')",
            name="ck_stock_reservation_status_valid",
        ),
        db.Index(
            "ix_stock_reservation_active_expiry",
            "status",
            "expires_at",
        ),
    )

    def __repr__(self):
        return (
            f"<StockReservation order={self.order_id} "
            f"variant={self.variant_id} status={self.status}>"
        )
