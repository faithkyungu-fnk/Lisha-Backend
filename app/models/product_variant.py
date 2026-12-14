from datetime import datetime, timezone

from app.extensions import db


class ProductVariant(db.Model):
    __tablename__ = "product_variants"

    id = db.Column(db.Integer, primary_key=True)

    product_id = db.Column(
        db.Integer,
        db.ForeignKey("products.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )

    # SKU identifies one sellable variant.
    sku = db.Column(db.String(50), nullable=False)

    # Structured packaging information.
    pack_size = db.Column(db.Numeric(10, 3), nullable=False)
    unit = db.Column(db.String(20), nullable=False)

    selling_price = db.Column(db.Numeric(12, 2), nullable=False)
    currency = db.Column(db.String(3), nullable=False, default="KES")

    is_active = db.Column(db.Boolean, nullable=False, default=True)

    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    updated_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    product = db.relationship("Product", back_populates="variants")

    __table_args__ = (
        db.UniqueConstraint(
            "product_id",
            "pack_size",
            "unit",
            name="uq_product_variant_pack",
        ),
        db.Index(
            "uq_product_variants_sku_normalized",
            db.func.lower(db.func.trim(sku)),
            unique=True,
        ),
        db.CheckConstraint(
            "pack_size > 0",
            name="ck_variant_pack_size_positive",
        ),
        db.CheckConstraint(
            "selling_price >= 0",
            name="ck_variant_selling_price_nonnegative",
        ),
        db.CheckConstraint(
            "length(trim(sku)) > 0",
            name="ck_variant_sku_not_empty",
        ),
        db.CheckConstraint(
            "length(trim(unit)) > 0",
            name="ck_variant_unit_not_empty",
        ),
    )

    def __repr__(self):
        return f"<ProductVariant {self.sku}>"
