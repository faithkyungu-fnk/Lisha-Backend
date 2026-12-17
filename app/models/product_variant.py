from datetime import UTC, datetime

from sqlalchemy import String
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import validates
from sqlalchemy.sql.functions import FunctionElement

from app.extensions import db


class TrimBoth(FunctionElement):
    """Portable SQL expression for trimming both sides of a string."""

    type = String()
    inherit_cache = True


@compiles(TrimBoth)
def compile_trim_both(element, compiler, **kwargs):
    expression = compiler.process(
        next(iter(element.clauses)),
        **kwargs,
    )
    return f"trim({expression})"


@compiles(TrimBoth, "postgresql")
def compile_trim_both_postgresql(element, compiler, **kwargs):
    expression = compiler.process(
        next(iter(element.clauses)),
        **kwargs,
    )
    return f"TRIM(BOTH FROM {expression})"


class ProductVariant(db.Model):
    __tablename__ = "product_variants"

    id = db.Column(db.Integer, primary_key=True)

    product_id = db.Column(
        db.Integer,
        db.ForeignKey("products.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )

    sku = db.Column(db.String(50), nullable=False)

    pack_size = db.Column(db.Numeric(10, 3), nullable=False)
    unit = db.Column(db.String(20), nullable=False)

    selling_price = db.Column(db.Numeric(12, 2), nullable=False)
    currency = db.Column(db.String(3), nullable=False, default="KES")

    is_active = db.Column(db.Boolean, nullable=False, default=True)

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

    product = db.relationship("Product", back_populates="variants")

    __table_args__ = (
        db.UniqueConstraint(
            "id",
            "product_id",
            name="uq_product_variant_id_product",
        ),
        db.UniqueConstraint(
            "product_id",
            "pack_size",
            "unit",
            name="uq_product_variant_pack",
        ),
        db.Index(
            "uq_product_variants_sku_normalized",
            db.func.lower(TrimBoth(sku)),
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

    @validates("sku")
    def normalize_sku(self, key, value):
        if not isinstance(value, str):
            raise TypeError("SKU must be text.")

        return value.strip().upper()

    def __repr__(self):
        return f"<ProductVariant {self.sku}>"