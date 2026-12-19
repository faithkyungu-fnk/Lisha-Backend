from decimal import Decimal
from numbers import Integral
from uuid import uuid4

from sqlalchemy import select

from app.extensions import db
from app.models import Order, OrderItem, Product, ProductVariant, User

MAX_POS_ITEMS = 20
CENT = Decimal("0.01")


class POSError(Exception):
    """Raised when a POS order cannot be created."""

    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.status_code = status_code


def _validate_positive_integer(value, field_name):
    if isinstance(value, bool) or not isinstance(value, Integral) or value <= 0:
        raise POSError(f"{field_name.capitalize()} must be a positive integer.")

    return int(value)


def _prepare_pos_order(payload, idempotency_key):
    if not isinstance(payload, dict):
        raise POSError("A valid JSON object is required.")

    if set(payload) != {"items"}:
        raise POSError("The POS order request must contain only items.")

    if not isinstance(idempotency_key, str):
        raise POSError("A valid Idempotency-Key header is required.")

    idempotency_key = idempotency_key.strip()

    if not 16 <= len(idempotency_key) <= 100:
        raise POSError("Idempotency-Key must contain between 16 and 100 characters.")

    items = payload["items"]

    if not isinstance(items, list) or not 1 <= len(items) <= MAX_POS_ITEMS:
        raise POSError(f"A POS order must contain between 1 and {MAX_POS_ITEMS} items.")

    requested = {}

    for item in items:
        if not isinstance(item, dict) or set(item) != {
            "variant_id",
            "quantity",
        }:
            raise POSError("Each item must contain only variant_id and quantity.")

        variant_id = _validate_positive_integer(
            item["variant_id"],
            "variant_id",
        )
        quantity = _validate_positive_integer(
            item["quantity"],
            "quantity",
        )

        if variant_id in requested:
            raise POSError("Each product variant may appear only once in a POS order.")

        requested[variant_id] = quantity

    return {
        "items": requested,
        "idempotency_key": idempotency_key,
    }


def _find_idempotent_pos_order(cashier_id, pos_request):
    existing = db.session.execute(
        select(Order).where(
            Order.channel == "POS",
            Order.cashier_id == cashier_id,
            Order.idempotency_key == pos_request["idempotency_key"],
        )
    ).scalar_one_or_none()

    if existing is None:
        return None

    existing_items = {item.variant_id: item.quantity for item in existing.items}

    if existing_items != pos_request["items"]:
        raise POSError(
            "This idempotency key was already used for a different POS order.",
            409,
        )

    return existing


def create_pos_order(cashier, payload, idempotency_key):
    """
    Create an unpaid POS order without reserving or deducting stock.

    The caller owns the database transaction and must commit on success
    or roll back on every exception.
    """
    if cashier is None or not getattr(cashier, "id", None):
        raise POSError("An active staff account is required.", 401)

    locked_cashier = db.session.execute(
        select(User)
        .where(
            User.id == cashier.id,
            User.is_active.is_(True),
            User.role.in_(("staff", "admin")),
        )
        .with_for_update()
    ).scalar_one_or_none()

    if locked_cashier is None:
        raise POSError("An active staff account is required.", 401)

    pos_request = _prepare_pos_order(payload, idempotency_key)

    existing = _find_idempotent_pos_order(
        locked_cashier.id,
        pos_request,
    )

    if existing is not None:
        return existing, False

    variant_ids = sorted(pos_request["items"])

    # Discover parent IDs without locking. All catalogue operations that
    # acquire both locks use the parent-product-before-variant order.
    variant_rows = db.session.execute(
        select(ProductVariant.id, ProductVariant.product_id)
        .where(ProductVariant.id.in_(variant_ids))
        .order_by(ProductVariant.id)
    ).all()

    if {row.id for row in variant_rows} != set(variant_ids):
        raise POSError("One or more selected products are unavailable.")

    product_ids = sorted({row.product_id for row in variant_rows})

    products = (
        db.session.execute(
            select(Product)
            .where(Product.id.in_(product_ids))
            .order_by(Product.id)
            .with_for_update()
        )
        .scalars()
        .all()
    )

    products_by_id = {product.id: product for product in products}

    if len(products_by_id) != len(product_ids):
        raise POSError("One or more selected products are unavailable.")

    variants = (
        db.session.execute(
            select(ProductVariant)
            .where(ProductVariant.id.in_(variant_ids))
            .order_by(ProductVariant.id)
            .with_for_update()
        )
        .scalars()
        .all()
    )

    variants_by_id = {variant.id: variant for variant in variants}

    if len(variants_by_id) != len(variant_ids):
        raise POSError("One or more selected products are unavailable.")

    if len(products_by_id) != len(product_ids):
        raise POSError("One or more selected products are unavailable.")

    order_items = []
    subtotal = Decimal("0.00")

    for variant_id in variant_ids:
        variant = variants_by_id[variant_id]
        product = products_by_id[variant.product_id]

        if not variant.is_active or not product.is_active:
            raise POSError(f"{product.name} is no longer available.")

        if variant.currency != "KES":
            raise POSError("Only KES POS orders are currently supported.")

        price = Decimal(variant.selling_price)

        if not price.is_finite() or price < 0:
            raise POSError("A product has an invalid selling price.")

        quantity = pos_request["items"][variant_id]
        line_total = (price * quantity).quantize(CENT)
        subtotal += line_total

        order_items.append(
            OrderItem(
                product_id=product.id,
                variant_id=variant.id,
                product_name=product.name,
                sku=variant.sku,
                pack_size=variant.pack_size,
                unit=variant.unit,
                quantity=quantity,
                unit_price=price,
                line_total=line_total,
            )
        )

    subtotal = subtotal.quantize(CENT)

    if subtotal <= 0:
        raise POSError("The order total must be greater than zero.")

    order = Order(
        order_number=f"LIS-{uuid4().hex[:12].upper()}",
        channel="POS",
        customer_id=None,
        cashier_id=locked_cashier.id,
        status="PENDING_PAYMENT",
        payment_method="UNSELECTED",
        collection_status="NOT_APPLICABLE",
        currency="KES",
        subtotal=subtotal,
        delivery_phone=None,
        delivery_address=None,
        customer_note=None,
        idempotency_key=pos_request["idempotency_key"],
        items=order_items,
    )

    db.session.add(order)
    db.session.flush()

    return order, True
