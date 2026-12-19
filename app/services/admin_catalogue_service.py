import re
from decimal import Decimal, InvalidOperation

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload, selectinload

from app.extensions import db
from app.models import (
    Category,
    InventoryBalance,
    Product,
    ProductVariant,
)
from app.services.inventory_service import (
    InventoryError,
    initialize_inventory_balance,
)


class CatalogueError(Exception):
    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.status_code = status_code


PRODUCT_FIELDS = {
    "name",
    "brand",
    "description",
    "image_url",
    "category_id",
}

VARIANT_FIELDS = {
    "sku",
    "pack_size",
    "unit",
    "selling_price",
    "currency",
    "low_stock_threshold",
}

VARIANT_UPDATE_FIELDS = {
    "sku",
    "selling_price",
    "currency",
    "is_active",
}

CATEGORY_FIELDS = {
    "name",
    "slug",
    "description",
    "is_active",
}


def _get_active_category_for_update(category_id):
    """Read an active category while preventing concurrent deactivation."""
    category = db.session.execute(
        select(Category)
        .where(Category.id == category_id)
        .with_for_update(read=True)
    ).scalar_one_or_none()

    if category is None or not category.is_active:
        raise CatalogueError("An active category is required.", 404)

    return category


def _require_object(payload):
    if not isinstance(payload, dict):
        raise CatalogueError("Request body must be a JSON object.")

    return payload


def _reject_unknown_fields(payload, allowed):
    unknown = set(payload) - allowed

    if unknown:
        names = ", ".join(sorted(unknown))
        raise CatalogueError(f"Unsupported field(s): {names}.")


def _required_text(value, field, max_length):
    if not isinstance(value, str):
        raise CatalogueError(f"{field} must be text.")

    value = value.strip()

    if not value:
        raise CatalogueError(f"{field} is required.")

    if len(value) > max_length:
        raise CatalogueError(
            f"{field} must not exceed {max_length} characters."
        )

    return value


def _optional_text(value, field, max_length):
    if value is None:
        return None

    if not isinstance(value, str):
        raise CatalogueError(f"{field} must be text or null.")

    value = value.strip()

    if len(value) > max_length:
        raise CatalogueError(
            f"{field} must not exceed {max_length} characters."
        )

    return value or None


def _positive_id(value, field):
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise CatalogueError(f"{field} must be a positive integer.")

    return value


def _decimal_value(value, field, scale, maximum):
    if isinstance(value, bool) or value is None:
        raise CatalogueError(f"{field} must be a valid number.")

    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise CatalogueError(f"{field} must be a valid number.") from None

    if not result.is_finite():
        raise CatalogueError(f"{field} must be a finite number.")

    if abs(result) > maximum:
        raise CatalogueError(f"{field} exceeds the supported maximum.")

    if result.as_tuple().exponent < -scale:
        raise CatalogueError(
            f"{field} must not have more than {scale} decimal places."
        )

    return result


def _boolean(value, field):
    if not isinstance(value, bool):
        raise CatalogueError(f"{field} must be true or false.")

    return value


def _category_data(category):
    return {
        "id": category.id,
        "name": category.name,
        "slug": category.slug,
        "description": category.description,
        "is_active": category.is_active,
        "created_at": category.created_at.isoformat(),
        "updated_at": category.updated_at.isoformat(),
    }


def _variant_data(variant, balance=None):
    return {
        "id": variant.id,
        "sku": variant.sku,
        "pack_size": str(variant.pack_size),
        "unit": variant.unit,
        "selling_price": str(variant.selling_price),
        "currency": variant.currency,
        "is_active": variant.is_active,
        "inventory": {
            "quantity_on_hand": (
                str(balance.quantity_on_hand) if balance else "0.000"
            ),
            "low_stock_threshold": (
                str(balance.low_stock_threshold) if balance else "0.000"
            ),
        },
        "created_at": variant.created_at.isoformat(),
        "updated_at": variant.updated_at.isoformat(),
    }


def _product_data(product, balances):
    return {
        "id": product.id,
        "name": product.name,
        "brand": product.brand,
        "description": product.description,
        "image_url": product.image_url,
        "is_active": product.is_active,
        "category": _category_data(product.category),
        "variants": [
            _variant_data(variant, balances.get(variant.id))
            for variant in sorted(product.variants, key=lambda item: item.id)
        ],
        "created_at": product.created_at.isoformat(),
        "updated_at": product.updated_at.isoformat(),
    }


def _balances_for(variants):
    variant_ids = [variant.id for variant in variants]

    if not variant_ids:
        return {}

    rows = db.session.execute(
        select(InventoryBalance).where(
            InventoryBalance.variant_id.in_(variant_ids)
        )
    ).scalars().all()

    return {balance.variant_id: balance for balance in rows}


def list_admin_products(
    search=None,
    category_id=None,
    is_active=None,
    page=1,
    per_page=20,
):
    filters = []

    if search:
        term = f"%{search.strip()}%"
        filters.append(
            or_(
                Product.name.ilike(term),
                Product.brand.ilike(term),
                ProductVariant.sku.ilike(term),
            )
        )

    if category_id is not None:
        filters.append(Product.category_id == category_id)

    if is_active is not None:
        filters.append(Product.is_active.is_(is_active))

    base_query = (
        select(Product)
        .outerjoin(ProductVariant)
        .where(*filters)
        .distinct()
    )

    total = db.session.scalar(
        select(func.count()).select_from(base_query.subquery())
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
    ).unique().scalars().all()

    variants = [
        variant
        for product in products
        for variant in product.variants
    ]
    balances = _balances_for(variants)

    return {
        "data": [_product_data(product, balances) for product in products],
        "pagination": {
            "page": page,
            "per_page": per_page,
            "total": total,
            "total_pages": (total + per_page - 1) // per_page,
        },
    }


def get_admin_product(product_id):
    product = db.session.execute(
        select(Product)
        .where(Product.id == product_id)
        .options(
            joinedload(Product.category),
            selectinload(Product.variants),
        )
    ).unique().scalar_one_or_none()

    if product is None:
        return None

    balances = _balances_for(product.variants)
    return _product_data(product, balances)


def _validated_variant(payload):
    _require_object(payload)
    _reject_unknown_fields(payload, VARIANT_FIELDS)

    missing = {"sku", "pack_size", "unit", "selling_price"} - set(payload)

    if missing:
        raise CatalogueError(
            f"Missing variant field(s): {', '.join(sorted(missing))}."
        )

    sku = _required_text(payload["sku"], "SKU", 50).upper()
    unit = _required_text(payload["unit"], "Unit", 20)

    pack_size = _decimal_value(
        payload["pack_size"],
        "Pack size",
        3,
        Decimal("9999999.999"),
    )
    selling_price = _decimal_value(
        payload["selling_price"],
        "Selling price",
        2,
        Decimal("9999999999.99"),
    )
    threshold = _decimal_value(
        payload.get("low_stock_threshold", 0),
        "Low-stock threshold",
        3,
        Decimal("999999999.999"),
    )

    if pack_size <= 0:
        raise CatalogueError("Pack size must be greater than zero.")

    if selling_price < 0:
        raise CatalogueError("Selling price cannot be negative.")

    if threshold < 0:
        raise CatalogueError("Low-stock threshold cannot be negative.")

    currency = payload.get("currency", "KES")

    if not isinstance(currency, str):
        raise CatalogueError("Currency must be text.")

    currency = currency.strip().upper()

    if not re.fullmatch(r"[A-Z]{3}", currency):
        raise CatalogueError("Currency must be a three-letter code.")

    return {
        "sku": sku,
        "pack_size": pack_size,
        "unit": unit,
        "selling_price": selling_price,
        "currency": currency,
        "low_stock_threshold": threshold,
    }


def _create_variant(product_id, values):
    variant = ProductVariant(
        product_id=product_id,
        sku=values["sku"],
        pack_size=values["pack_size"],
        unit=values["unit"],
        selling_price=values["selling_price"],
        currency=values["currency"],
        is_active=True,
    )
    db.session.add(variant)
    db.session.flush()

    initialize_inventory_balance(
        variant.id,
        low_stock_threshold=values["low_stock_threshold"],
    )

    return variant


def create_admin_product(payload):
    _require_object(payload)
    _reject_unknown_fields(payload, PRODUCT_FIELDS | {"variants"})

    missing = {"name", "category_id", "variants"} - set(payload)

    if missing:
        raise CatalogueError(
            f"Missing field(s): {', '.join(sorted(missing))}."
        )

    name = _required_text(payload["name"], "Name", 150)
    category_id = _positive_id(payload["category_id"], "Category ID")

    variants_payload = payload["variants"]

    if (
        not isinstance(variants_payload, list)
        or not 1 <= len(variants_payload) <= 20
    ):
        raise CatalogueError(
            "Variants must be an array containing between 1 and 20 items."
        )

    _get_active_category_for_update(category_id)

    values = [
        _validated_variant(variant_payload)
        for variant_payload in variants_payload
    ]

    product = Product(
        name=name,
        brand=_optional_text(payload.get("brand"), "Brand", 100),
        description=_optional_text(
            payload.get("description"),
            "Description",
            10000,
        ),
        image_url=_optional_text(
            payload.get("image_url"),
            "Image URL",
            500,
        ),
        category_id=category_id,
        is_active=True,
    )

    try:
        db.session.add(product)
        db.session.flush()

        for variant_values in values:
            _create_variant(product.id, variant_values)

        db.session.commit()
    except InventoryError as error:
        db.session.rollback()
        raise CatalogueError(str(error)) from None
    except IntegrityError:
        db.session.rollback()
        raise CatalogueError(
            "A product or variant conflicts with existing catalogue data.",
            409,
        ) from None
    except Exception:
        db.session.rollback()
        raise

    return get_admin_product(product.id)


def update_admin_product(product_id, payload):
    _require_object(payload)
    _reject_unknown_fields(payload, PRODUCT_FIELDS)

    if not payload:
        raise CatalogueError("Provide at least one field to update.")

    product = db.session.get(Product, product_id)

    if product is None:
        return None

    updates = {}

    if "name" in payload:
        updates["name"] = _required_text(payload["name"], "Name", 150)

    if "brand" in payload:
        updates["brand"] = _optional_text(payload["brand"], "Brand", 100)

    if "description" in payload:
        updates["description"] = _optional_text(
            payload["description"], "Description", 10000
        )

    if "image_url" in payload:
        updates["image_url"] = _optional_text(
            payload["image_url"], "Image URL", 500
        )

    if "category_id" in payload:
        category_id = _positive_id(payload["category_id"], "Category ID")
        _get_active_category_for_update(category_id)

        updates["category_id"] = category_id

    for field, value in updates.items():
        setattr(product, field, value)

    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        raise CatalogueError(
            "The product update conflicts with existing data.",
            409,
        ) from None
    except Exception:
        db.session.rollback()
        raise

    return get_admin_product(product_id)

def set_product_status(product_id, is_active):
    product = db.session.execute(
        select(Product)
        .where(Product.id == product_id)
        .with_for_update()
    ).scalar_one_or_none()

    if product is None:
        return None

    product.is_active = is_active

    try:
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise

    return get_admin_product(product_id)

def add_admin_variant(product_id, payload):
    product = db.session.execute(
        select(Product)
        .where(Product.id == product_id)
        .with_for_update()
    ).scalar_one_or_none()

    if product is None:
        return None

    if not product.is_active:
        raise CatalogueError(
            "Cannot add a variant to an inactive product."
        )

    values = _validated_variant(payload)

    try:
        variant = _create_variant(product_id, values)
        variant_id = variant.id
        db.session.commit()
    except InventoryError as error:
        db.session.rollback()
        raise CatalogueError(str(error)) from None
    except IntegrityError:
        db.session.rollback()
        raise CatalogueError(
            "The SKU or pack size conflicts with an existing variant.",
            409,
        ) from None
    except Exception:
        db.session.rollback()
        raise

    return get_admin_variant(variant_id)


def get_admin_variant(variant_id):
    variant = db.session.execute(
        select(ProductVariant)
        .where(ProductVariant.id == variant_id)
        .options(joinedload(ProductVariant.product))
    ).scalar_one_or_none()

    if variant is None:
        return None

    balance = db.session.execute(
        select(InventoryBalance).where(
            InventoryBalance.variant_id == variant_id
        )
    ).scalar_one_or_none()

    return {
        "product_id": variant.product_id,
        "product_name": variant.product.name,
        **_variant_data(variant, balance),
    }


def update_admin_variant(variant_id, payload):
    _require_object(payload)
    _reject_unknown_fields(payload, VARIANT_UPDATE_FIELDS)

    if not payload:
        raise CatalogueError("Provide at least one field to update.")

    product_id = db.session.execute(
        select(ProductVariant.product_id).where(
            ProductVariant.id == variant_id
        )
    ).scalar_one_or_none()

    if product_id is None:
        return None

    # Always acquire the parent lock before the child variant lock.
    product = db.session.execute(
        select(Product)
        .where(Product.id == product_id)
        .with_for_update()
    ).scalar_one_or_none()

    if product is None:
        return None

    variant = db.session.execute(
        select(ProductVariant)
        .where(ProductVariant.id == variant_id)
        .with_for_update()
    ).scalar_one_or_none()

    if variant is None:
        return None

    # Validate every field before mutating the ORM object.
    updates = {}

    if "sku" in payload:
        updates["sku"] = _required_text(
            payload["sku"], "SKU", 50
        ).upper()

    if "selling_price" in payload:
        selling_price = _decimal_value(
            payload["selling_price"],
            "Selling price",
            2,
            Decimal("9999999999.99"),
        )

        if selling_price < 0:
            raise CatalogueError("Selling price cannot be negative.")

        updates["selling_price"] = selling_price

    if "currency" in payload:
        currency = payload["currency"]

        if not isinstance(currency, str):
            raise CatalogueError("Currency must be text.")

        currency = currency.strip().upper()

        if not re.fullmatch(r"[A-Z]{3}", currency):
            raise CatalogueError("Currency must be a three-letter code.")

        updates["currency"] = currency

    if "is_active" in payload:
        updates["is_active"] = _boolean(
            payload["is_active"], "is_active"
        )

    for field, value in updates.items():
        setattr(variant, field, value)

    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        raise CatalogueError(
            "The SKU or variant update conflicts with existing data.",
            409,
        ) from None
    except Exception:
        db.session.rollback()
        raise

    return get_admin_variant(variant_id)

def list_admin_categories():
    categories = db.session.execute(
        select(Category).order_by(Category.name.asc(), Category.id.asc())
    ).scalars().all()

    return [_category_data(category) for category in categories]


def _slugify(value):
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    slug = slug[:120].rstrip("-")

    if not slug:
        raise CatalogueError("A valid category slug could not be generated.")

    return slug

def create_admin_category(payload):
    _require_object(payload)
    _reject_unknown_fields(payload, {"name", "slug", "description"})

    name = _required_text(payload.get("name"), "Name", 100)
    slug = payload.get("slug")

    if slug is None:
        slug = _slugify(name)
    else:
        slug = _required_text(slug, "Slug", 120).lower()

        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug):
            raise CatalogueError(
                "Slug must contain lowercase letters, numbers and hyphens."
            )

    category = Category(
        name=name,
        slug=slug,
        description=_optional_text(
            payload.get("description"),
            "Description",
            10000,
        ),
        is_active=True,
    )

    try:
        db.session.add(category)
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        raise CatalogueError(
            "A category with that name or slug already exists.",
            409,
        ) from None

    return _category_data(category)


def update_admin_category(category_id, payload):
    _require_object(payload)
    _reject_unknown_fields(payload, CATEGORY_FIELDS)

    if not payload:
        raise CatalogueError("Provide at least one field to update.")

    category = db.session.execute(
        select(Category)
        .where(Category.id == category_id)
        .with_for_update()
    ).scalar_one_or_none()

    if category is None:
        return None

    # Validate the complete update before changing the ORM object.
    updates = {}

    if "name" in payload:
        updates["name"] = _required_text(
            payload["name"], "Name", 100
        )

    if "slug" in payload:
        slug = _required_text(payload["slug"], "Slug", 120).lower()

        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug):
            raise CatalogueError(
                "Slug must contain lowercase letters, numbers and hyphens."
            )

        updates["slug"] = slug

    if "description" in payload:
        updates["description"] = _optional_text(
            payload["description"],
            "Description",
            10000,
        )

    if "is_active" in payload:
        updates["is_active"] = _boolean(
            payload["is_active"], "is_active"
        )

    for field, value in updates.items():
        setattr(category, field, value)

    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        raise CatalogueError(
            "The category name or slug is already in use.",
            409,
        ) from None
    except Exception:
        db.session.rollback()
        raise

    return _category_data(category)
