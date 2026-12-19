from collections import defaultdict
from datetime import UTC, datetime
from decimal import Decimal
from numbers import Integral

from sqlalchemy import select

from app.extensions import db
from app.models import (
    InventoryBalance,
    Order,
    OrderItem,
    Payment,
    StockMovement,
    StockReservation,
)
from app.services.inventory_service import _record_sale_stock_movement


class FulfillmentError(Exception):
    """Raised when an order cannot be fulfilled safely."""


def fulfill_paid_order(order_id):
    """Fulfil a paid order atomically within the caller's transaction.

    ONLINE orders consume their own active stock reservations.
    POS orders consume available unreserved stock.

    Payment verification and order status transitions belong to the
    payment service, not this function.

    The caller must commit or roll back the transaction.
    """
    if (
        isinstance(order_id, bool)
        or not isinstance(order_id, Integral)
        or order_id <= 0
    ):
        raise FulfillmentError("Invalid order ID.")

    order = db.session.execute(
        select(Order).where(Order.id == order_id).with_for_update()
    ).scalar_one_or_none()

    if order is None:
        raise FulfillmentError("Order not found.")

    if order.status != "PAID":
        raise FulfillmentError("Only paid orders can be fulfilled.")

    if order.channel not in {"ONLINE", "POS"}:
        raise FulfillmentError("Unsupported order channel.")

    payments = (
        db.session.execute(
            select(Payment)
            .where(Payment.order_id == order.id)
            .order_by(Payment.id)
            .with_for_update()
        )
        .scalars()
        .all()
    )

    successful_payments = [
        payment for payment in payments if payment.status == "SUCCESS"
    ]

    if len(successful_payments) != 1:
        raise FulfillmentError(
            "Order must have exactly one successful payment."
        )

    payment = successful_payments[0]

    if Decimal(str(payment.amount)) != Decimal(str(order.subtotal)):
        raise FulfillmentError(
            "Payment amount does not match order subtotal."
        )

    if payment.method not in {"CASH", "MPESA"}:
        raise FulfillmentError("Unsupported payment method.")

    if order.channel == "ONLINE" and payment.method != "MPESA":
        raise FulfillmentError("Cash payment is not allowed for online orders.")

    items = (
        db.session.execute(
            select(OrderItem)
            .where(OrderItem.order_id == order.id)
            .order_by(OrderItem.variant_id)
        )
        .scalars()
        .all()
    )

    requested = defaultdict(int)

    for item in items:
        if (
            isinstance(item.quantity, bool)
            or not isinstance(item.quantity, Integral)
            or item.quantity <= 0
            or isinstance(item.variant_id, bool)
            or not isinstance(item.variant_id, Integral)
            or item.variant_id <= 0
        ):
            raise FulfillmentError("Order contains an invalid item.")

        requested[item.variant_id] += item.quantity

    if not requested:
        raise FulfillmentError("Cannot fulfil an empty order.")

    variant_ids = sorted(requested)

    existing_sale = db.session.execute(
        select(StockMovement.id)
        .where(
            StockMovement.order_id == order.id,
            StockMovement.movement_type == "SALE",
        )
        .limit(1)
    ).scalar_one_or_none()

    if existing_sale is not None:
        raise FulfillmentError("Order has already been fulfilled.")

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

    balances_by_variant = {
        balance.variant_id: balance for balance in balances
    }

    if set(balances_by_variant) != set(variant_ids):
        raise FulfillmentError(
            "Inventory balance is missing for an order item."
        )

    # Capture time after acquiring inventory locks. A reservation may
    # expire while this transaction waits for those locks.
    now = datetime.now(UTC)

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
        reserved_by_variant[reservation.variant_id] += (
            reservation.quantity
        )

    if order.channel == "ONLINE":
        # Online M-Pesa orders reserve stock at checkout. Fulfilment
        # must consume this order's own reservation.
        own_reservations = {
            reservation.variant_id: reservation
            for reservation in active_reservations
            if reservation.order_id == order.id
        }

        if set(own_reservations) != set(variant_ids):
            raise FulfillmentError(
                "Order does not have a complete active stock reservation."
            )

        for variant_id, quantity in requested.items():
            reservation = own_reservations[variant_id]

            if reservation.quantity != quantity:
                raise FulfillmentError(
                    "Reserved quantity does not match the order."
                )

            if (
                balances_by_variant[variant_id].quantity_on_hand
                < reserved_by_variant[variant_id]
            ):
                raise FulfillmentError(
                    "Physical stock no longer covers active reservations."
                )

    else:
        # POS orders do not reserve stock at creation. They must not consume
        # stock already reserved for online customer orders.
        if any(
            reservation.order_id == order.id
            for reservation in active_reservations
        ):
            raise FulfillmentError(
                "POS orders must not have active stock reservations."
            )

        for variant_id, quantity in requested.items():
            available = (
                balances_by_variant[variant_id].quantity_on_hand
                - reserved_by_variant[variant_id]
            )

            if available < quantity:
                raise FulfillmentError(
                    "Insufficient unreserved stock to fulfil POS order."
                )

    # Record every sale in this transaction. Any failure must be rolled
    # back by the caller, including earlier movements in this loop.
    for variant_id, quantity in requested.items():
        _record_sale_stock_movement(
            variant_id=variant_id,
            quantity=-quantity,
            reason=f"Order {order.id} fulfilment",
            order_id=order.id,
        )

    if order.channel == "ONLINE":
        for reservation in active_reservations:
            if reservation.order_id == order.id:
                reservation.status = "CONSUMED"

    db.session.flush()

    return order
