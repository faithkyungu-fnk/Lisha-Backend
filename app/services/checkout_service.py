from datetime import UTC, datetime, timedelta
from decimal import Decimal
from numbers import Integral
from uuid import uuid4

from sqlalchemy import select

from app.extensions import db
from app.models import Order, OrderItem, ProductVariant, User
from app.services.reservation_service import (
    ReservationError,
    reserve_order_stock,
)
from app.utils.phone import normalize_phone_number

RESERVATION_MINUTES = 10
MAX_CART_ITEMS = 20
CENT = Decimal("0.01")
SUPPORTED_PAYMENT_METHODS = {"MPESA"}


class CheckoutError(Exception):
    """Raised when a checkout request cannot be completed."""

    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.status_code = status_code


def _validate_positive_integer(value, field_name):
    if isinstance(value, bool) or not isinstance(value, Integral) or value <= 0:
        raise CheckoutError(
            f"{field_name.capitalize()} must be a positive integer."
        )

    return int(value)


def _prepare_checkout(payload, idempotency_key, account_phone):
    if not isinstance(payload, dict):
        raise CheckoutError("A valid JSON object is required.")

    allowed_fields = {
        "items",
        "fulfillment_method",
        "payment_method",
        "phone",
        "customer_note",
    }

    if set(payload) - allowed_fields:
        raise CheckoutError(
            "The checkout request contains unsupported fields."
        )

    fulfillment_method = payload.get("fulfillment_method", "PICKUP")

    if (
        not isinstance(fulfillment_method, str)
        or fulfillment_method.strip().upper() != "PICKUP"
    ):
        raise CheckoutError("Only pickup checkout is currently supported.")

    payment_method = payload.get("payment_method")

    if not isinstance(payment_method, str):
        raise CheckoutError("A valid payment method is required.")

    payment_method = payment_method.strip().upper()

    if payment_method not in SUPPORTED_PAYMENT_METHODS:
        raise CheckoutError("Online checkout payment method only supports MPESA.")

    if not isinstance(idempotency_key, str):
        raise CheckoutError(
            "A valid Idempotency-Key header is required."
        )

    idempotency_key = idempotency_key.strip()

    if not 16 <= len(idempotency_key) <= 100:
        raise CheckoutError(
            "Idempotency-Key must contain between 16 and 100 characters."
        )

    items = payload.get("items")

    if not isinstance(items, list) or not 1 <= len(items) <= MAX_CART_ITEMS:
        raise CheckoutError(
            f"Checkout must contain between 1 and {MAX_CART_ITEMS} items."
        )

    requested = {}

    for item in items:
        if not isinstance(item, dict) or set(item) != {
            "variant_id",
            "quantity",
        }:
            raise CheckoutError(
                "Each item must contain only variant_id and quantity."
            )

        variant_id = _validate_positive_integer(
            item["variant_id"],
            "variant_id",
        )
        quantity = _validate_positive_integer(
            item["quantity"],
            "quantity",
        )

        if variant_id in requested:
            raise CheckoutError(
                "Each product variant may appear only once in checkout."
            )

        requested[variant_id] = quantity

    raw_phone = payload.get("phone", account_phone)

    if not isinstance(raw_phone, str) or not raw_phone.strip():
        raise CheckoutError(
            "A valid checkout phone number is required."
        )

    try:
        phone = normalize_phone_number(raw_phone)
    except (TypeError, ValueError) as exc:
        raise CheckoutError("Invalid phone number.") from exc

    customer_note = payload.get("customer_note")

    if customer_note is not None:
        if not isinstance(customer_note, str):
            raise CheckoutError("Customer note must be text.")

        customer_note = customer_note.strip()

        if len(customer_note) > 500:
            raise CheckoutError(
                "Customer note cannot exceed 500 characters."
            )

        if not customer_note:
            customer_note = None

    return {
        "items": requested,
        "payment_method": payment_method,
        "phone": phone,
        "customer_note": customer_note,
        "idempotency_key": idempotency_key,
    }


def _find_idempotent_order(customer_id, checkout):
    existing = db.session.execute(
        select(Order).where(
            Order.customer_id == customer_id,
            Order.idempotency_key == checkout["idempotency_key"],
        )
    ).scalar_one_or_none()

    if existing is None:
        return None

    existing_items = {
        item.variant_id: item.quantity
        for item in existing.items
    }

    if (
        existing_items != checkout["items"]
        or existing.payment_method != checkout["payment_method"]
        or existing.delivery_phone != checkout["phone"]
        or existing.customer_note != checkout["customer_note"]
    ):
        raise CheckoutError(
            "This idempotency key was already used for a different checkout.",
            409,
        )

    return existing


def create_pickup_order(customer, payload, idempotency_key):
    """
    Create a pickup order and reserve its stock.

    The customer selects CASH or MPESA at checkout.
    Selecting a method does not itself record a payment.

    Cash on Collection is recorded later by an authorized staff
    operation when the customer pays and collects the order.

    The caller owns the database transaction and must commit on success
    or roll back on every exception.
    """
    locked_customer = db.session.execute(
        select(User)
        .where(
            User.id == customer.id,
            User.is_active.is_(True),
            User.role == "customer",
        )
        .with_for_update()
    ).scalar_one_or_none()

    if locked_customer is None:
        raise CheckoutError(
            "An active customer account is required.",
            401,
        )

    checkout = _prepare_checkout(
        payload,
        idempotency_key,
        locked_customer.phone,
    )

    existing = _find_idempotent_order(
        locked_customer.id,
        checkout,
    )

    if existing is not None:
        return existing, False

    variant_ids = sorted(checkout["items"])

    variants = db.session.execute(
        select(ProductVariant)
        .where(ProductVariant.id.in_(variant_ids))
        .order_by(ProductVariant.id)
        .with_for_update()
    ).scalars().all()

    variants_by_id = {
        variant.id: variant
        for variant in variants
    }

    if len(variants_by_id) != len(variant_ids):
        raise CheckoutError(
            "One or more selected products are unavailable."
        )

    order_items = []
    subtotal = Decimal("0.00")

    for variant_id in variant_ids:
        variant = variants_by_id[variant_id]

        if not variant.is_active or not variant.product.is_active:
            raise CheckoutError(
                f"{variant.product.name} is no longer available."
            )

        if variant.currency != "KES":
            raise CheckoutError(
                "Only KES checkout is currently supported."
            )

        price = Decimal(variant.selling_price)

        if not price.is_finite() or price < 0:
            raise CheckoutError(
                "A product has an invalid selling price."
            )

        quantity = checkout["items"][variant_id]
        line_total = (price * quantity).quantize(CENT)

        subtotal += line_total

        order_items.append(
            OrderItem(
                product_id=variant.product_id,
                variant_id=variant.id,
                product_name=variant.product.name,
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
        raise CheckoutError(
            "The order total must be greater than zero."
        )

    order = Order(
        order_number=f"LIS-{uuid4().hex[:12].upper()}",
        customer_id=locked_customer.id,
        status="PENDING_PAYMENT",
        payment_method=checkout["payment_method"],
        collection_status="AWAITING_PAYMENT",
        currency="KES",
        subtotal=subtotal,
        delivery_phone=checkout["phone"],
        delivery_address=None,
        customer_note=checkout["customer_note"],
        idempotency_key=checkout["idempotency_key"],
        items=order_items,
    )

    db.session.add(order)
    db.session.flush()

    try:
        reserve_order_stock(
            order.id,
            datetime.now(UTC)
            + timedelta(minutes=RESERVATION_MINUTES),
        )
    except ReservationError as exc:
        raise CheckoutError(str(exc), 409) from exc

    return order, True
