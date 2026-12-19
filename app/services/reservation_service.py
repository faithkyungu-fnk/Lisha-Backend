from collections import defaultdict
from datetime import UTC, datetime
from numbers import Integral

from sqlalchemy import select

from app.extensions import db
from app.models import (
    InventoryBalance,
    Order,
    OrderItem,
    Product,
    ProductVariant,
    StockReservation,
)


class ReservationError(Exception):
    """Raised when stock cannot be reserved for an order."""


def _as_utc(value):
    """Interpret database-naive timestamps as UTC and normalize aware ones."""
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)

    return value.astimezone(UTC)


def _validate_reservation_arguments(order_id, expires_at):
    """Validate and normalize reservation arguments."""
    if (
        isinstance(order_id, bool)
        or not isinstance(order_id, Integral)
        or order_id <= 0
    ):
        raise ReservationError("Order ID must be a positive integer.")

    if not isinstance(expires_at, datetime):
        raise ReservationError("Reservation expiry must be a datetime.")

    if expires_at.tzinfo is None or expires_at.utcoffset() is None:
        raise ReservationError("Reservation expiry must include a timezone.")

    expires_at = expires_at.astimezone(UTC)

    if expires_at <= datetime.now(UTC):
        raise ReservationError("Reservation expiry must be in the future.")

    return expires_at


def _get_order_items(order_id):
    """Load order items and aggregate requested quantities by variant."""
    items = (
        db.session.execute(
            select(OrderItem)
            .where(OrderItem.order_id == order_id)
            .order_by(OrderItem.variant_id)
        )
        .scalars()
        .all()
    )

    if not items:
        raise ReservationError("Cannot reserve stock for an empty order.")

    requested = defaultdict(int)

    for item in items:
        if (
            isinstance(item.quantity, bool)
            or not isinstance(item.quantity, Integral)
            or item.quantity <= 0
        ):
            raise ReservationError("Order contains an invalid quantity.")

        requested[item.variant_id] += item.quantity

    return requested


def _lock_and_validate_inventory(variant_ids):
    """Lock balances, products and variants before validating availability."""
    balances = (
        db.session.execute(
            select(InventoryBalance)
            .where(InventoryBalance.variant_id.in_(variant_ids))
            .order_by(InventoryBalance.variant_id)
            .with_for_update()
        )
        .scalars()
        .all()
    )

    balances_by_variant = {balance.variant_id: balance for balance in balances}

    if set(balances_by_variant) != set(variant_ids):
        raise ReservationError(
            "Inventory balance is missing for one or more order items."
        )

    # Read the parent IDs first, then lock parents before child variants.
    variant_rows = db.session.execute(
        select(ProductVariant.id, ProductVariant.product_id)
        .where(ProductVariant.id.in_(variant_ids))
        .order_by(ProductVariant.id)
    ).all()

    if {row.id for row in variant_rows} != set(variant_ids):
        raise ReservationError(
            "An order item contains an inactive product or variant."
        )

    product_ids = sorted({row.product_id for row in variant_rows})

    products = (
        db.session.execute(
            select(Product)
            .where(Product.id.in_(product_ids))
            .order_by(Product.id)
            .with_for_update(read=True)
        )
        .scalars()
        .all()
    )

    products_by_id = {product.id: product for product in products}

    variants = (
        db.session.execute(
            select(ProductVariant)
            .where(ProductVariant.id.in_(variant_ids))
            .order_by(ProductVariant.id)
            .with_for_update(read=True)
        )
        .scalars()
        .all()
    )

    variants_by_id = {variant.id: variant for variant in variants}

    if set(variants_by_id) != set(variant_ids):
        raise ReservationError(
            "An order item contains an inactive product or variant."
        )

    for variant_id in variant_ids:
        variant = variants_by_id[variant_id]
        product = products_by_id.get(variant.product_id)

        if product is None or not product.is_active or not variant.is_active:
            raise ReservationError(
                "An order item contains an inactive product or variant."
            )

    return balances_by_variant


def reserve_order_stock(order_id, expires_at):
    """Reserve available stock for every item in a pending order.

    The caller owns the transaction and must commit or roll it back.
    """
    expires_at = _validate_reservation_arguments(order_id, expires_at)

    order = db.session.execute(
        select(Order).where(Order.id == order_id).with_for_update()
    ).scalar_one_or_none()

    if order is None:
        raise ReservationError("Order not found.")

    if order.status != "PENDING_PAYMENT":
        raise ReservationError("Only pending-payment orders can reserve stock.")

    if order.channel != "ONLINE" or order.payment_method != "MPESA":
        raise ReservationError(
            "Only pending online M-Pesa orders can reserve stock."
        )

    requested = _get_order_items(order_id)
    variant_ids = sorted(requested)

    balances_by_variant = _lock_and_validate_inventory(variant_ids)

    existing = db.session.execute(
        select(StockReservation.id)
        .where(StockReservation.order_id == order_id)
        .limit(1)
    ).scalar_one_or_none()

    if existing is not None:
        raise ReservationError("Stock has already been reserved for this order.")

    # Capture time after acquiring inventory locks. A reservation may
    # expire while this transaction waits for those locks.
    now = datetime.now(UTC)

    if expires_at <= now:
        raise ReservationError("Reservation expiry must be in the future.")

    active_reservations = (
        db.session.execute(
            select(StockReservation)
            .where(
                StockReservation.variant_id.in_(variant_ids),
                StockReservation.status == "RESERVED",
                StockReservation.expires_at > now,
            )
            .order_by(
                StockReservation.variant_id,
                StockReservation.id,
            )
        )
        .scalars()
        .all()
    )

    reserved_by_variant = defaultdict(int)

    for reservation in active_reservations:
        reserved_by_variant[reservation.variant_id] += reservation.quantity

    for variant_id, quantity in requested.items():
        physical = balances_by_variant[variant_id].quantity_on_hand
        already_reserved = reserved_by_variant[variant_id]
        available = physical - already_reserved

        if available < quantity:
            raise ReservationError(
                f"Insufficient available stock for variant {variant_id}."
            )

    reservations = []

    for variant_id in variant_ids:
        reservation = StockReservation(
            order_id=order_id,
            variant_id=variant_id,
            quantity=requested[variant_id],
            status="RESERVED",
            expires_at=expires_at,
        )
        db.session.add(reservation)
        reservations.append(reservation)

    db.session.flush()

    return reservations


def reactivate_order_reservations(order_id, expires_at):
    """Reactivate a failed order's previous reservations for a payment retry.

    Existing reservation rows are reused to preserve the unique
    (order_id, variant_id) constraint and reservation history.

    The caller owns the transaction and must commit or roll it back.
    """
    expires_at = _validate_reservation_arguments(order_id, expires_at)

    order = db.session.execute(
        select(Order).where(Order.id == order_id).with_for_update()
    ).scalar_one_or_none()

    if order is None:
        raise ReservationError("Order not found.")

    if order.status != "PAYMENT_FAILED":
        raise ReservationError(
            "Only payment-failed orders can reactivate reservations."
        )

    if order.channel != "ONLINE" or order.payment_method != "MPESA":
        raise ReservationError(
            "Only failed online M-Pesa orders can reactivate reservations."
        )

    requested = _get_order_items(order_id)
    variant_ids = sorted(requested)

    balances_by_variant = _lock_and_validate_inventory(variant_ids)

    # Lock existing rows after balances, matching the inventory lock order.
    existing = (
        db.session.execute(
            select(StockReservation)
            .where(StockReservation.order_id == order_id)
            .order_by(
                StockReservation.variant_id,
                StockReservation.id,
            )
            .with_for_update()
        )
        .scalars()
        .all()
    )

    existing_by_variant = {
        reservation.variant_id: reservation for reservation in existing
    }

    if len(existing_by_variant) != len(existing) or set(existing_by_variant) != set(
        variant_ids
    ):
        raise ReservationError("Existing reservations do not match the order items.")

    now = datetime.now(UTC)

    if expires_at <= now:
        raise ReservationError("Reservation expiry must be in the future.")

    for variant_id, quantity in requested.items():
        reservation = existing_by_variant[variant_id]

        if reservation.quantity != quantity:
            raise ReservationError("Reserved quantity does not match the order.")

        if reservation.status == "CONSUMED":
            raise ReservationError("Consumed reservations cannot be reactivated.")

        if reservation.status == "RESERVED" and _as_utc(reservation.expires_at) > now:
            raise ReservationError("Order already has an active stock reservation.")

        if reservation.status not in {"RESERVED", "RELEASED", "EXPIRED"}:
            raise ReservationError("Reservation cannot be reactivated.")

    # Lock active reservations for affected variants. The failed order's
    # previous reservations are inactive and must not consume availability.
    active_reservations = (
        db.session.execute(
            select(StockReservation)
            .where(
                StockReservation.variant_id.in_(variant_ids),
                StockReservation.status == "RESERVED",
                StockReservation.expires_at > now,
            )
            .order_by(
                StockReservation.variant_id,
                StockReservation.id,
            )
            .with_for_update()
        )
        .scalars()
        .all()
    )

    reserved_by_variant = defaultdict(int)

    for reservation in active_reservations:
        if reservation.order_id != order_id:
            reserved_by_variant[reservation.variant_id] += reservation.quantity

    for variant_id, quantity in requested.items():
        available = (
            balances_by_variant[variant_id].quantity_on_hand
            - reserved_by_variant[variant_id]
        )

        if available < quantity:
            raise ReservationError(
                f"Insufficient available stock for variant {variant_id}."
            )

    for reservation in existing:
        reservation.status = "RESERVED"
        reservation.expires_at = expires_at

    order.status = "PENDING_PAYMENT"
    order.collection_status = "AWAITING_PAYMENT"

    db.session.flush()

    return existing
