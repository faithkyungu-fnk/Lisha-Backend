from collections import defaultdict
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import func, or_, select
from sqlalchemy.orm import selectinload

from app.extensions import db
from app.models import (
    Category,
    InventoryBalance,
    Product,
    ProductVariant,
    StockReservation,
)


def list_pos_catalogue(
    search=None,
    category_slug=None,
    page=1,
    per_page=20,
):
    """Return the active POS catalogue with currently available stock.

    Availability is informational:
        physical stock - active, unexpired online reservations.

    Payment/fulfilment remains responsible for the authoritative stock check.
    """
    statement = (
        select(Product)
        .join(Category, Product.category_id == Category.id)
        .where(
            Product.is_active.is_(True),
            Category.is_active.is_(True),
            Product.variants.any(ProductVariant.is_active.is_(True)),
        )
        .options(
            selectinload(Product.category),
            selectinload(Product.variants),
        )
    )

    if category_slug:
        statement = statement.where(Category.slug == category_slug)

    if search:
        term = f"%{search}%"
        statement = statement.where(
            or_(
                Product.name.ilike(term),
                Product.brand.ilike(term),
                Product.variants.any(ProductVariant.sku.ilike(term)),
            )
        )

    total = db.session.scalar(
        select(func.count()).select_from(statement.order_by(None).subquery())
    )

    products = (
        db.session.execute(
            statement
            .order_by(Product.name.asc(), Product.id.asc())
            .offset((page - 1) * per_page)
            .limit(per_page)
        )
        .scalars()
        .unique()
        .all()
    )

    variants = [
        variant
        for product in products
        for variant in product.variants
        if variant.is_active
    ]
    variant_ids = [variant.id for variant in variants]

    balances_by_variant = {}
    reserved_by_variant = defaultdict(int)

    if variant_ids:
        balances = (
            db.session.execute(
                select(InventoryBalance).where(
                    InventoryBalance.variant_id.in_(variant_ids)
                )
            )
            .scalars()
            .all()
        )
        balances_by_variant = {
            balance.variant_id: balance for balance in balances
        }

        now = datetime.now(UTC)
        reservations = db.session.execute(
            select(
                StockReservation.variant_id,
                func.sum(StockReservation.quantity),
            )
            .where(
                StockReservation.variant_id.in_(variant_ids),
                StockReservation.status == "RESERVED",
                StockReservation.expires_at > now,
            )
            .group_by(StockReservation.variant_id)
        ).all()

        reserved_by_variant = {
            variant_id: int(quantity or 0)
            for variant_id, quantity in reservations
        }

    data = []

    for product in products:
        product_variants = []

        for variant in product.variants:
            if not variant.is_active:
                continue

            balance = balances_by_variant.get(variant.id)
            physical = (
                Decimal(balance.quantity_on_hand)
                if balance is not None
                else Decimal(0)
            )
            reserved = Decimal(reserved_by_variant.get(variant.id, 0))
            available = max(physical - reserved, Decimal(0))

            product_variants.append(
                {
                    "id": variant.id,
                    "sku": variant.sku,
                    "pack_size": str(variant.pack_size),
                    "unit": variant.unit,
                    "selling_price": str(Decimal(variant.selling_price)),
                    "currency": variant.currency,
                    "available_quantity": str(available),
                    "in_stock": available > 0,
                }
            )

        if not product_variants:
            continue

        data.append(
            {
                "id": product.id,
                "name": product.name,
                "brand": product.brand,
                "description": product.description,
                "image_url": product.image_url,
                "category": {
                    "id": product.category.id,
                    "name": product.category.name,
                    "slug": product.category.slug,
                },
                "variants": product_variants,
            }
        )

    categories = (
        db.session.execute(
            select(Category)
            .where(Category.is_active.is_(True))
            .order_by(Category.name.asc(), Category.id.asc())
        )
        .scalars()
        .all()
    )

    return {
        "data": data,
        "categories": [
            {
                "id": category.id,
                "name": category.name,
                "slug": category.slug,
            }
            for category in categories
        ],
        "pagination": {
            "page": page,
            "per_page": per_page,
            "total": total,
            "total_pages": (total + per_page - 1) // per_page,
        },
    }
