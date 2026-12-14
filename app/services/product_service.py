from sqlalchemy import func, select
from sqlalchemy.orm import joinedload, selectinload

from app.extensions import db
from app.models import Category, InventoryBalance, Product


def _get_stock_availability(variants):
    """Return stock availability for variants using one database query."""
    variant_ids = [variant.id for variant in variants]

    if not variant_ids:
        return {}

    rows = db.session.execute(
        select(
            InventoryBalance.variant_id,
            InventoryBalance.quantity_on_hand,
        ).where(InventoryBalance.variant_id.in_(variant_ids))
    ).all()

    return {
        variant_id: quantity > 0
        for variant_id, quantity in rows
    }


def _serialize_category(category):
    return {
        "id": category.id,
        "name": category.name,
        "slug": category.slug,
        "description": category.description,
    }


def _serialize_variant(variant, availability):
    return {
        "id": variant.id,
        "sku": variant.sku,
        "pack_size": str(variant.pack_size),
        "unit": variant.unit,
        "selling_price": str(variant.selling_price),
        "currency": variant.currency,
        "in_stock": availability.get(variant.id, False),
    }


def _serialize_product(product, availability):
    active_variants = [
        variant
        for variant in product.variants
        if variant.is_active
    ]

    return {
        "id": product.id,
        "name": product.name,
        "brand": product.brand,
        "description": product.description,
        "image_url": product.image_url,
        "category": _serialize_category(product.category),
        "variants": [
            _serialize_variant(variant, availability)
            for variant in active_variants
        ],
    }


def get_products(search=None, category_slug=None, page=1, per_page=12):
    """Return active products with filtering and pagination."""
    filters = [
        Product.is_active.is_(True),
        Category.is_active.is_(True),
    ]

    if search:
        search_term = f"%{search.strip()}%"
        filters.append(
            Product.name.ilike(search_term)
            | Product.brand.ilike(search_term)
        )

    if category_slug:
        filters.append(Category.slug == category_slug.strip().lower())

    base_query = (
        select(Product)
        .join(Category)
        .where(*filters)
    )

    total = db.session.scalar(
        select(func.count()).select_from(
            base_query.subquery()
        )
    )

    products = db.session.execute(
        base_query
        .options(
            joinedload(Product.category),
            selectinload(Product.variants),
        )
        .order_by(Product.name.asc(), Product.id.asc())
        .offset((page - 1) * per_page)
        .limit(per_page)
    ).scalars().all()

    variants = [
        variant
        for product in products
        for variant in product.variants
        if variant.is_active
    ]

    availability = _get_stock_availability(variants)

    total_pages = (total + per_page - 1) // per_page

    return {
        "data": [
            _serialize_product(product, availability)
            for product in products
        ],
        "pagination": {
            "page": page,
            "per_page": per_page,
            "total": total,
            "total_pages": total_pages,
        },
    }


def get_product_by_id(product_id):
    """Return one active product with its active variants."""
    product = db.session.execute(
        select(Product)
        .join(Category)
        .where(
            Product.id == product_id,
            Product.is_active.is_(True),
            Category.is_active.is_(True),
        )
        .options(
            joinedload(Product.category),
            selectinload(Product.variants),
        )
    ).scalar_one_or_none()

    if product is None:
        return None

    active_variants = [
        variant
        for variant in product.variants
        if variant.is_active
    ]

    availability = _get_stock_availability(active_variants)

    return _serialize_product(product, availability)


def get_categories():
    """Return all active categories."""
    categories = db.session.execute(
        select(Category)
        .where(Category.is_active.is_(True))
        .order_by(Category.name.asc())
    ).scalars().all()

    return [
        _serialize_category(category)
        for category in categories
    ]
