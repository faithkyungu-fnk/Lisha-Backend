from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.extensions import db
from app.models import (
    InventoryBalance,
    Order,
    OrderItem,
    ProductVariant,
    StockReservation,
    User,
)
from app.services.inventory_service import (
    initialize_inventory_balance,
    record_stock_movement,
)
from app.services.reservation_service import (
    ReservationError,
    reactivate_order_reservations,
    reserve_order_stock,
)


@pytest.fixture
def inventory_variant(app_context, sample_product):
    """Create a product variant with an initialized inventory balance."""
    variant = ProductVariant(
        product_id=sample_product.id,
        sku="LSH-RES-001",
        pack_size=10,
        unit="kg",
        selling_price=850,
    )
    db.session.add(variant)
    db.session.flush()

    initialize_inventory_balance(
        variant.id,
        low_stock_threshold=Decimal(5),
    )
    db.session.commit()

    return variant


@pytest.fixture
def reservation_order(inventory_variant):
    """Create a customer order with stock available for reservation."""
    customer = User(
        full_name="Reservation Test Customer",
        email="reservation@example.com",
        password_hash="test-password-hash",
    )
    db.session.add(customer)
    db.session.flush()

    record_stock_movement(
        inventory_variant.id,
        "RECEIPT",
        Decimal(10),
        "Reservation test opening stock",
    )

    order = Order(
        order_number="TEST-RESERVATION-001",
        customer_id=customer.id,
        status="PENDING_PAYMENT",
        payment_method="MPESA",
        collection_status="AWAITING_PAYMENT",
        currency="KES",
        subtotal=Decimal("2550.00"),
        delivery_phone="+254712345678",
        idempotency_key="reservation-test-001",
    )
    db.session.add(order)
    db.session.flush()

    item = OrderItem(
        order_id=order.id,
        product_id=inventory_variant.product_id,
        variant_id=inventory_variant.id,
        product_name="Layers Mash",
        sku=inventory_variant.sku,
        pack_size=inventory_variant.pack_size,
        unit=inventory_variant.unit,
        quantity=3,
        unit_price=Decimal("850.00"),
        line_total=Decimal("2550.00"),
    )
    db.session.add(item)
    db.session.commit()

    return order, inventory_variant, customer


def test_reserve_order_stock_creates_reservation_without_deducting_stock(
    app,
    reservation_order,
):
    order, variant, _ = reservation_order
    expires_at = datetime.now(UTC) + timedelta(minutes=10)

    reservations = reserve_order_stock(order.id, expires_at)
    db.session.commit()

    assert len(reservations) == 1
    assert reservations[0].order_id == order.id
    assert reservations[0].variant_id == variant.id
    assert reservations[0].quantity == 3
    assert reservations[0].status == "RESERVED"

    balance = db.session.get(InventoryBalance, variant.id)
    assert balance.quantity_on_hand == Decimal("10.000")


def test_reservation_rejects_insufficient_available_stock(
    app,
    reservation_order,
):
    order, variant, _ = reservation_order

    item = order.items[0]
    item.quantity = 11
    item.line_total = Decimal("9350.00")
    order.subtotal = Decimal("9350.00")
    db.session.commit()

    with pytest.raises(ReservationError, match="Insufficient available stock"):
        reserve_order_stock(
            order.id,
            datetime.now(UTC) + timedelta(minutes=10),
        )

    db.session.rollback()

    balance = db.session.get(InventoryBalance, variant.id)
    reservations = StockReservation.query.filter_by(order_id=order.id).all()

    assert balance.quantity_on_hand == Decimal("10.000")
    assert reservations == []


def test_expired_reservation_does_not_block_new_order(
    app,
    reservation_order,
):
    order, variant, customer = reservation_order

    previous_order = Order(
        order_number="TEST-RESERVATION-002",
        customer_id=customer.id,
        status="EXPIRED",
        currency="KES",
        subtotal=Decimal("6800.00"),
        delivery_phone="+254712345678",
        idempotency_key="reservation-test-002",
    )
    db.session.add(previous_order)
    db.session.flush()

    expired_reservation = StockReservation(
        order_id=previous_order.id,
        variant_id=variant.id,
        quantity=8,
        status="RESERVED",
        expires_at=datetime.now(UTC) - timedelta(minutes=5),
    )
    db.session.add(expired_reservation)
    db.session.commit()

    reservations = reserve_order_stock(
        order.id,
        datetime.now(UTC) + timedelta(minutes=10),
    )
    db.session.commit()

    db.session.refresh(expired_reservation)

    # Reservation creation must not mutate another order's lifecycle.
    # Expired reservations are excluded from availability by expires_at.
    assert expired_reservation.status == "RESERVED"
    assert len(reservations) == 1
    assert reservations[0].quantity == 3


def test_second_reservation_attempt_for_same_order_is_rejected(
    app,
    reservation_order,
):
    order, _, _ = reservation_order
    expires_at = datetime.now(UTC) + timedelta(minutes=10)

    reserve_order_stock(order.id, expires_at)
    db.session.commit()

    with pytest.raises(ReservationError, match="already been reserved"):
        reserve_order_stock(order.id, expires_at)

    db.session.rollback()


def test_inactive_product_cannot_be_reserved(
    app,
    reservation_order,
):
    order, variant, _ = reservation_order

    variant.product.is_active = False
    db.session.commit()

    with pytest.raises(ReservationError, match="inactive product or variant"):
        reserve_order_stock(
            order.id,
            datetime.now(UTC) + timedelta(minutes=10),
        )

    db.session.rollback()

    assert StockReservation.query.filter_by(order_id=order.id).count() == 0


def test_non_pending_order_cannot_reserve_stock(
    app,
    reservation_order,
):
    order, _, _ = reservation_order

    order.status = "CANCELLED"
    db.session.commit()

    with pytest.raises(ReservationError, match="Only pending-payment orders"):
        reserve_order_stock(
            order.id,
            datetime.now(UTC) + timedelta(minutes=10),
        )

    db.session.rollback()


def test_empty_order_cannot_reserve_stock(
    app,
    reservation_order,
):
    order, _, _ = reservation_order

    OrderItem.query.filter_by(order_id=order.id).delete()
    db.session.commit()

    with pytest.raises(ReservationError, match="empty order"):
        reserve_order_stock(
            order.id,
            datetime.now(UTC) + timedelta(minutes=10),
        )

    db.session.rollback()


@pytest.mark.parametrize(
    "order_id, expires_at",
    [
        (0, datetime.now(UTC) + timedelta(minutes=10)),
        (-1, datetime.now(UTC) + timedelta(minutes=10)),
        (True, datetime.now(UTC) + timedelta(minutes=10)),
        (1, datetime.now(UTC) - timedelta(minutes=1)),
        (1, datetime.now(UTC).replace(tzinfo=None) + timedelta(minutes=10)),
        (1, "not-a-datetime"),
    ],
)
def test_invalid_reservation_arguments_are_rejected(
    order_id,
    expires_at,
):
    with pytest.raises(ReservationError):
        reserve_order_stock(order_id, expires_at)


@pytest.mark.parametrize("previous_status", ["RELEASED", "EXPIRED"])
def test_failed_order_can_reactivate_inactive_reservation(
    app,
    reservation_order,
    previous_status,
):
    order, _variant, _ = reservation_order
    original_expiry = datetime.now(UTC) + timedelta(minutes=10)

    reservations = reserve_order_stock(order.id, original_expiry)
    db.session.commit()

    reservation = reservations[0]
    order.status = "PAYMENT_FAILED"
    reservation.status = previous_status

    if previous_status == "EXPIRED":
        reservation.expires_at = datetime.now(UTC) - timedelta(minutes=1)

    db.session.commit()

    new_expiry = datetime.now(UTC) + timedelta(minutes=10)
    reactivated = reactivate_order_reservations(order.id, new_expiry)
    db.session.commit()

    db.session.refresh(order)
    db.session.refresh(reservation)

    assert order.status == "PENDING_PAYMENT"
    assert order.payment_method == "MPESA"
    assert order.collection_status == "AWAITING_PAYMENT"
    assert len(reactivated) == 1
    assert reservation.status == "RESERVED"
    assert reservation.quantity == 3
    assert reservation.expires_at == new_expiry.replace(tzinfo=None)


def test_reactivation_rejects_stock_reserved_by_another_order(
    app,
    reservation_order,
):
    order, variant, customer = reservation_order

    reservations = reserve_order_stock(
        order.id,
        datetime.now(UTC) + timedelta(minutes=10),
    )
    db.session.commit()

    own_reservation = reservations[0]
    order.status = "PAYMENT_FAILED"
    own_reservation.status = "RELEASED"

    competing_order = Order(
        order_number="TEST-RESERVATION-COMPETING",
        customer_id=customer.id,
        status="PENDING_PAYMENT",
        currency="KES",
        subtotal=Decimal("6800.00"),
        delivery_phone="+254712345678",
        idempotency_key="reservation-competing-001",
    )
    db.session.add(competing_order)
    db.session.flush()

    competing_reservation = StockReservation(
        order_id=competing_order.id,
        variant_id=variant.id,
        quantity=8,
        status="RESERVED",
        expires_at=datetime.now(UTC) + timedelta(minutes=10),
    )
    db.session.add(competing_reservation)
    db.session.commit()

    with pytest.raises(ReservationError, match="Insufficient available stock"):
        reactivate_order_reservations(
            order.id,
            datetime.now(UTC) + timedelta(minutes=10),
        )

    db.session.rollback()
    db.session.refresh(order)
    db.session.refresh(own_reservation)

    assert order.status == "PAYMENT_FAILED"
    assert own_reservation.status == "RELEASED"


@pytest.mark.parametrize(
    "reservation_status, expiry_offset",
    [
        ("CONSUMED", timedelta(minutes=10)),
        ("RESERVED", timedelta(minutes=10)),
    ],
)
def test_reactivation_rejects_consumed_or_already_active_reservation(
    app,
    reservation_order,
    reservation_status,
    expiry_offset,
):
    order, _, _ = reservation_order

    reservations = reserve_order_stock(
        order.id,
        datetime.now(UTC) + timedelta(minutes=10),
    )
    db.session.commit()

    reservation = reservations[0]
    order.status = "PAYMENT_FAILED"
    reservation.status = reservation_status
    reservation.expires_at = datetime.now(UTC) + expiry_offset
    db.session.commit()

    with pytest.raises(ReservationError):
        reactivate_order_reservations(
            order.id,
            datetime.now(UTC) + timedelta(minutes=20),
        )

    db.session.rollback()
    db.session.refresh(order)
    db.session.refresh(reservation)

    assert order.status == "PAYMENT_FAILED"
    assert reservation.status == reservation_status


def test_reactivation_rejects_reservation_quantity_mismatch(
    app,
    reservation_order,
):
    order, _, _ = reservation_order

    reservations = reserve_order_stock(
        order.id,
        datetime.now(UTC) + timedelta(minutes=10),
    )
    db.session.commit()

    reservation = reservations[0]
    order.status = "PAYMENT_FAILED"
    reservation.status = "RELEASED"
    reservation.quantity = 2
    db.session.commit()

    with pytest.raises(ReservationError, match="quantity does not match"):
        reactivate_order_reservations(
            order.id,
            datetime.now(UTC) + timedelta(minutes=20),
        )

    db.session.rollback()
    db.session.refresh(order)
    db.session.refresh(reservation)

    assert order.status == "PAYMENT_FAILED"
    assert reservation.status == "RELEASED"
    assert reservation.quantity == 2



@pytest.mark.parametrize(
    ("channel", "payment_method"),
    [
        ("ONLINE", "CASH"),
        ("ONLINE", "UNSELECTED"),
    ],
)
def test_reactivation_rejects_non_mpesa_online_orders(
    reservation_order,
    channel,
    payment_method,
):
    order, _variant, _customer = reservation_order

    reservations = reserve_order_stock(
        order.id,
        datetime.now(UTC) + timedelta(minutes=10),
    )
    db.session.commit()

    order.status = "PAYMENT_FAILED"
    order.channel = channel
    order.payment_method = payment_method
    db.session.commit()

    with pytest.raises(
        ReservationError,
        match="failed online M-Pesa orders",
    ):
        reactivate_order_reservations(
            order.id,
            datetime.now(UTC) + timedelta(minutes=20),
        )

    db.session.rollback()
    db.session.refresh(order)
    db.session.refresh(reservations[0])

    assert order.status == "PAYMENT_FAILED"
    assert order.payment_method == payment_method
    assert reservations[0].status == "RESERVED"


@pytest.mark.parametrize(
    "payment_method",
    ["CASH", "UNSELECTED"],
)
def test_reservation_rejects_non_mpesa_online_orders(
    reservation_order,
    payment_method,
):
    order, _variant, _customer = reservation_order
    order.payment_method = payment_method
    db.session.commit()

    with pytest.raises(
        ReservationError,
        match="pending online M-Pesa orders",
    ):
        reserve_order_stock(
            order.id,
            datetime.now(UTC) + timedelta(minutes=10),
        )

    db.session.rollback()

    assert StockReservation.query.filter_by(order_id=order.id).count() == 0
