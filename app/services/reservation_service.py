from collections import defaultdict
from datetime import UTC, datetime
from numbers import Integral

from sqlalchemy import select

from app.extensions import db
from app.models import (
    InventoryBalance,
    Order,
    OrderItem,
    ProductVariant,
    StockReservation,
)


class ReservationError(Exception):
    """Raised when stock cannot be reserved for an order."""


def reserve_order_stock(order_id, expires_at):
    """Reserve available stock for every item in a pending order.

    The caller owns the transaction and must commit or roll it back.
    """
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

    now = datetime.now(UTC)
    expires_at = expires_at.astimezone(UTC)

    if expires_at <= now:
        raise ReservationError("Reservation expiry must be in the future.")

    order = db.session.execute(
        select(Order)
        .where(Order.id == order_id)
        .with_for_update()
    ).scalar_one_or_none()

    if order is None:
        raise ReservationError("Order not found.")

    if order.status != "PENDING_PAYMENT":
        raise ReservationError("Only pending-payment orders can reserve stock.")

    items = db.session.execute(
        select(OrderItem)
        .where(OrderItem.order_id == order_id)
        .order_by(OrderItem.variant_id)
    ).scalars().all()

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

    variant_ids = sorted(requested)

    balances = db.session.execute(
        select(InventoryBalance)
        .where(InventoryBalance.variant_id.in_(variant_ids))
        .order_by(InventoryBalance.variant_id)
        .with_for_update()
    ).scalars().all()

    balances_by_variant = {
        balance.variant_id: balance for balance in balances
    }

    if len(balances_by_variant) != len(variant_ids):
        raise ReservationError(
            "Inventory balance is missing for one or more order items."
        )

    variants = db.session.execute(
        select(ProductVariant)
        .where(ProductVariant.id.in_(variant_ids))
        .order_by(ProductVariant.id)
    ).scalars().all()

    variants_by_id = {variant.id: variant for variant in variants}

    for variant_id in variant_ids:
        variant = variants_by_id.get(variant_id)

        if (
            variant is None
            or not variant.is_active
            or not variant.product.is_active
        ):
            raise ReservationError(
                "An order item contains an inactive product or variant."
            )

    existing = db.session.execute(
        select(StockReservation.id)
        .where(StockReservation.order_id == order_id)
        .limit(1)
    ).scalar_one_or_none()

    if existing is not None:
        raise ReservationError("Stock has already been reserved for this order.")

    expired = db.session.execute(
        select(StockReservation)
        .where(
            StockReservation.variant_id.in_(variant_ids),
            StockReservation.status == "RESERVED",
            StockReservation.expires_at <= now,
        )
        .with_for_update()
    ).scalars().all()

    for reservation in expired:
        reservation.status = "EXPIRED"

    active_reservations = db.session.execute(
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
    ).scalars().all()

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
