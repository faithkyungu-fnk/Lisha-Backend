from decimal import Decimal

import pytest
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models.order import Order, Payment
from app.models.user import User


def create_pos_order(order_number="TEST-POS-001"):
    cashier = User(
        full_name="Test Cashier",
        email=f"{order_number.lower()}@example.com",
        password_hash="test-password-hash",
        role="staff",
    )
    db.session.add(cashier)
    db.session.flush()

    order = Order(
        order_number=order_number,
        channel="POS",
        cashier_id=cashier.id,
        status="PENDING_PAYMENT",
        currency="KES",
        subtotal=Decimal("100.00"),
        idempotency_key=f"ORDER-{order_number}",
    )
    db.session.add(order)
    db.session.flush()

    return order


def create_mpesa_payment(order, status, idempotency_key=None):
    return Payment(
        order_id=order.id,
        method="MPESA",
        provider="MPESA",
        status=status,
        amount=Decimal("100.00"),
        phone_number="254712345678",
        idempotency_key=idempotency_key,
    )


def test_multiple_failed_payment_attempts_are_allowed(app_context):
    order = create_pos_order()

    db.session.add_all(
        [
            create_mpesa_payment(order, "FAILED", "ATTEMPT-001"),
            create_mpesa_payment(order, "FAILED", "ATTEMPT-002"),
        ]
    )

    db.session.flush()

    assert Payment.query.filter_by(order_id=order.id).count() == 2


def test_failed_payment_can_be_followed_by_pending_retry(app_context):
    order = create_pos_order()

    db.session.add(create_mpesa_payment(order, "FAILED", "ATTEMPT-001"))
    db.session.flush()

    db.session.add(create_mpesa_payment(order, "PENDING", "ATTEMPT-002"))
    db.session.flush()

    assert Payment.query.filter_by(order_id=order.id).count() == 2


def test_only_one_active_payment_attempt_is_allowed(app_context):
    order = create_pos_order()

    db.session.add(create_mpesa_payment(order, "PENDING", "ATTEMPT-001"))
    db.session.flush()

    db.session.add(create_mpesa_payment(order, "PROCESSING", "ATTEMPT-002"))

    with pytest.raises(IntegrityError):
        db.session.flush()

    db.session.rollback()


def test_only_one_successful_payment_is_allowed_per_order(app_context):
    order = create_pos_order()

    db.session.add(create_mpesa_payment(order, "SUCCESS", "ATTEMPT-001"))
    db.session.flush()

    db.session.add(create_mpesa_payment(order, "SUCCESS", "ATTEMPT-002"))

    with pytest.raises(IntegrityError):
        db.session.flush()

    db.session.rollback()


def test_payment_idempotency_key_must_be_unique_per_order(app_context):
    order = create_pos_order()

    db.session.add(create_mpesa_payment(order, "FAILED", "DUPLICATE-KEY"))
    db.session.flush()

    db.session.add(create_mpesa_payment(order, "FAILED", "DUPLICATE-KEY"))

    with pytest.raises(IntegrityError):
        db.session.flush()

    db.session.rollback()


def test_same_payment_idempotency_key_can_be_used_for_different_orders(
    app_context,
):
    first_order = create_pos_order("TEST-POS-001")
    second_order = create_pos_order("TEST-POS-002")

    db.session.add_all(
        [
            create_mpesa_payment(first_order, "FAILED", "SHARED-KEY"),
            create_mpesa_payment(second_order, "FAILED", "SHARED-KEY"),
        ]
    )

    db.session.flush()

    assert Payment.query.filter_by(idempotency_key="SHARED-KEY").count() == 2
