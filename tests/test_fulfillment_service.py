from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.extensions import db
from app.models import (
    InventoryBalance,
    Order,
    OrderItem,
    Payment,
    ProductVariant,
    StockMovement,
    StockReservation,
    User,
)
from app.services.fulfillment_service import (
    FulfillmentError,
    fulfill_paid_order,
)
from app.services.inventory_service import (
    initialize_inventory_balance,
    record_stock_movement,
)
from app.services.payment_service import PaymentError, record_order_payment


@pytest.fixture
def fulfilment_setup(app, sample_product):
    cashier = User(
        full_name="Test Cashier",
        email="fulfilment-cashier@example.com",
        password_hash="test-password-hash",
        role="staff",
    )
    customer = User(
        full_name="Test Customer",
        email="fulfilment-customer@example.com",
        password_hash="test-password-hash",
        role="customer",
    )
    db.session.add_all([cashier, customer])
    db.session.flush()

    variants = []
    for index in range(2):
        variant = ProductVariant(
            product_id=sample_product.id,
            sku=f"LSH-FUL-{index + 1:03}",
            pack_size=10 if index == 0 else 5,
            unit="kg",
            selling_price=850,
        )
        db.session.add(variant)
        db.session.flush()

        initialize_inventory_balance(
            variant.id,
            low_stock_threshold=Decimal(5),
        )
        variants.append(variant)

    db.session.flush()

    for variant in variants:
        record_stock_movement(
            variant_id=variant.id,
            movement_type="RECEIPT",
            quantity=Decimal(10),
            reason="Opening stock",
        )

    db.session.flush()

    def create_order(
        *,
        channel="POS",
        method="CASH",
        quantities=None,
        suffix="1",
        status="PAID",
    ):
        quantities = quantities or {variants[0].id: 2}
        subtotal = Decimal(850) * sum(quantities.values())

        order = Order(
            order_number=f"FUL-TEST-{suffix}",
            channel=channel,
            customer_id=customer.id if channel == "ONLINE" else None,
            cashier_id=cashier.id if channel == "POS" else None,
            status=status,
            currency="KES",
            subtotal=subtotal,
            delivery_phone="0712345678" if channel == "ONLINE" else None,
            idempotency_key=f"fulfilment-{suffix}",
        )
        db.session.add(order)
        db.session.flush()

        for variant_id, quantity in quantities.items():
            variant = next(v for v in variants if v.id == variant_id)
            db.session.add(
                OrderItem(
                    order_id=order.id,
                    product_id=variant.product_id,
                    variant_id=variant.id,
                    product_name="Layers Mash",
                    sku=variant.sku,
                    pack_size=Decimal("10.000"),
                    unit="kg",
                    quantity=quantity,
                    unit_price=Decimal("850.00"),
                    line_total=Decimal("850.00") * quantity,
                )
            )

        payment = Payment(
            order_id=order.id,
            method=method,
            provider="MPESA" if method == "MPESA" else None,
            status="SUCCESS",
            amount=subtotal,
            phone_number="254712345678" if method == "MPESA" else None,
            amount_received=subtotal if method == "CASH" else None,
            change_given=Decimal(0) if method == "CASH" else None,
        )
        db.session.add(payment)
        db.session.flush()

        return order

    db.session.commit()

    return {
        "cashier": cashier,
        "variants": variants,
        "create_order": create_order,
    }


def add_reservation(order, variant_id, quantity, *, expires_at=None):
    reservation = StockReservation(
        order_id=order.id,
        variant_id=variant_id,
        quantity=quantity,
        status="RESERVED",
        expires_at=expires_at or datetime.now(UTC) + timedelta(minutes=10),
    )
    db.session.add(reservation)
    db.session.flush()
    return reservation


def test_paid_order_can_be_fulfilled_after_variant_deactivation(
    app,
    fulfilment_setup,
):
    variant = fulfilment_setup["variants"][0]
    order = fulfilment_setup["create_order"]()

    variant.is_active = False
    db.session.commit()

    fulfill_paid_order(order.id)
    db.session.commit()

    balance = db.session.execute(
        db.select(InventoryBalance).where(
            InventoryBalance.variant_id == variant.id
        )
    ).scalar_one()

    assert balance.quantity_on_hand == Decimal("8.000")

    sale = db.session.execute(
        db.select(StockMovement).where(
            StockMovement.order_id == order.id,
            StockMovement.variant_id == variant.id,
            StockMovement.movement_type == "SALE",
        )
    ).scalar_one()

    assert sale.quantity_change == Decimal(-2)


def test_cash_pos_fulfilment_deducts_stock(app, fulfilment_setup):
    variant = fulfilment_setup["variants"][0]
    order = fulfilment_setup["create_order"]()

    fulfill_paid_order(order.id)
    db.session.commit()

    balance = db.session.execute(
        db.select(InventoryBalance).where(InventoryBalance.variant_id == variant.id)
    ).scalar_one()

    assert balance.quantity_on_hand == Decimal("8.000")

    sales = (
        db.session.execute(
            db.select(StockMovement).where(
                StockMovement.order_id == order.id,
                StockMovement.movement_type == "SALE",
            )
        )
        .scalars()
        .all()
    )

    assert len(sales) == 1
    assert sales[0].quantity_change == Decimal("-2.000")


def test_mpesa_fulfilment_consumes_own_reservation(
    app,
    fulfilment_setup,
):
    variant = fulfilment_setup["variants"][0]
    order = fulfilment_setup["create_order"](
        channel="ONLINE",
        method="MPESA",
        suffix="2",
    )
    reservation = add_reservation(order, variant.id, 2)

    fulfill_paid_order(order.id)
    db.session.commit()

    balance = db.session.execute(
        db.select(InventoryBalance).where(InventoryBalance.variant_id == variant.id)
    ).scalar_one()

    assert balance.quantity_on_hand == Decimal("8.000")

    db.session.refresh(reservation)
    assert reservation.status == "CONSUMED"


def test_cash_pos_cannot_consume_online_reserved_stock(
    app,
    fulfilment_setup,
):
    variant = fulfilment_setup["variants"][0]

    online_order = fulfilment_setup["create_order"](
        channel="ONLINE",
        method="MPESA",
        quantities={variant.id: 7},
        suffix="3",
    )
    add_reservation(online_order, variant.id, 7)

    pos_order = fulfilment_setup["create_order"](
        quantities={variant.id: 4},
        suffix="4",
    )

    with pytest.raises(FulfillmentError, match="unreserved stock"):
        fulfill_paid_order(pos_order.id)

    db.session.rollback()

    balance = db.session.execute(
        db.select(InventoryBalance).where(InventoryBalance.variant_id == variant.id)
    ).scalar_one()

    assert balance.quantity_on_hand == Decimal("10.000")


def test_mpesa_fulfilment_rejects_missing_reservation(
    app,
    fulfilment_setup,
):
    order = fulfilment_setup["create_order"](
        channel="ONLINE",
        method="MPESA",
        suffix="5",
    )

    with pytest.raises(FulfillmentError, match="complete active"):
        fulfill_paid_order(order.id)

    db.session.rollback()


def test_mpesa_fulfilment_rejects_expired_reservation(
    app,
    fulfilment_setup,
):
    variant = fulfilment_setup["variants"][0]
    order = fulfilment_setup["create_order"](
        channel="ONLINE",
        method="MPESA",
        suffix="6",
    )
    reservation = add_reservation(
        order,
        variant.id,
        2,
        expires_at=datetime.now(UTC) - timedelta(seconds=1),
    )

    db.session.commit()

    with pytest.raises(FulfillmentError, match="complete active"):
        fulfill_paid_order(order.id)

    db.session.rollback()
    db.session.refresh(reservation)
    assert reservation.status == "RESERVED"


def test_fulfilment_rejects_duplicate_sale(
    app,
    fulfilment_setup,
):
    order = fulfilment_setup["create_order"](suffix="7")

    fulfill_paid_order(order.id)
    db.session.commit()

    with pytest.raises(FulfillmentError, match="already been fulfilled"):
        fulfill_paid_order(order.id)

    db.session.rollback()


def test_fulfilment_rejects_payment_amount_mismatch(
    app,
    fulfilment_setup,
):
    order = fulfilment_setup["create_order"](
        method="MPESA",
        suffix="8",
    )
    payment = db.session.execute(
        db.select(Payment).where(Payment.order_id == order.id)
    ).scalar_one()
    payment.amount = Decimal("1.00")
    db.session.flush()

    with pytest.raises(FulfillmentError, match="does not match"):
        fulfill_paid_order(order.id)

    db.session.rollback()


def test_fulfilment_rejects_cash_for_online_order(
    app,
    fulfilment_setup,
):
    order = fulfilment_setup["create_order"](
        channel="ONLINE",
        method="CASH",
        suffix="9",
    )
    add_reservation(
        order,
        fulfilment_setup["variants"][0].id,
        2,
    )

    with pytest.raises(FulfillmentError, match="not allowed"):
        fulfill_paid_order(order.id)

    db.session.rollback()


def test_fulfilment_rejects_unpaid_order(
    app,
    fulfilment_setup,
):
    order = fulfilment_setup["create_order"](
        status="PENDING_PAYMENT",
        suffix="10",
    )

    with pytest.raises(FulfillmentError, match="Only paid"):
        fulfill_paid_order(order.id)

    db.session.rollback()



def test_payment_service_rejects_cash_for_online_order(
    fulfilment_setup,
):
    order = fulfilment_setup["create_order"](
        channel="ONLINE",
        method="MPESA",
        suffix="payment-policy",
    )

    with pytest.raises(PaymentError, match="not allowed"):
        record_order_payment(
            order_id=order.id,
            actor=fulfilment_setup["cashier"],
            payload={
                "method": "CASH",
                "amount_received": "1700.00",
            },
            idempotency_key="online-cash-policy-key-01",
        )

    db.session.rollback()
