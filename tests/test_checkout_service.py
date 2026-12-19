from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.extensions import db
from app.models import (
    InventoryBalance,
    Order,
    ProductVariant,
    StockReservation,
    User,
)
from app.services.checkout_service import (
    CheckoutError,
    create_pickup_order,
)
from app.services.inventory_service import (
    initialize_inventory_balance,
    record_stock_movement,
)


@pytest.fixture
def checkout_customer(app_context):
    user = User(
        full_name="Checkout Customer",
        email="checkout@example.com",
        role="customer",
    )
    user.set_password("SecureTestPassword123!")
    db.session.add(user)
    db.session.commit()
    return user


@pytest.fixture
def checkout_variant(app_context, sample_product):
    variant = ProductVariant(
        product_id=sample_product.id,
        sku="LSH-CHECKOUT-001",
        pack_size=Decimal("10.000"),
        unit="kg",
        selling_price=Decimal("850.00"),
        currency="KES",
        is_active=True,
    )
    db.session.add(variant)
    db.session.flush()

    initialize_inventory_balance(
        variant.id,
        low_stock_threshold=Decimal(5),
    )
    record_stock_movement(
        variant.id,
        "RECEIPT",
        Decimal(10),
        "Checkout test opening stock",
    )
    db.session.commit()

    return variant


@pytest.fixture
def checkout_payload(checkout_variant):
    return {
        "fulfillment_method": "PICKUP",
        "payment_method": "MPESA",
        "phone": "+254712345678",
        "items": [
            {
                "variant_id": checkout_variant.id,
                "quantity": 2,
            }
        ],
    }


def make_checkout(customer, payload, key="checkout-key-0001"):
    return create_pickup_order(customer, payload, key)


def test_checkout_creates_order_and_reserves_stock(
    checkout_customer,
    checkout_payload,
    checkout_variant,
):
    order, created = make_checkout(
        checkout_customer,
        checkout_payload,
    )

    db.session.commit()

    assert created is True
    assert order.status == "PENDING_PAYMENT"
    assert order.payment_method == "MPESA"
    assert order.collection_status == "AWAITING_PAYMENT"
    assert order.payments == []
    assert order.currency == "KES"
    assert order.subtotal == Decimal("1700.00")
    assert order.delivery_phone == "+254712345678"
    assert order.delivery_address is None
    assert len(order.items) == 1

    item = order.items[0]
    assert item.product_name == "Layers Mash"
    assert item.sku == "LSH-CHECKOUT-001"
    assert item.quantity == 2
    assert item.unit_price == Decimal("850.00")
    assert item.line_total == Decimal("1700.00")

    balance = db.session.execute(
        db.select(InventoryBalance).where(
            InventoryBalance.variant_id == checkout_variant.id
        )
    ).scalar_one()

    reservation = db.session.execute(
        db.select(StockReservation).where(StockReservation.order_id == order.id)
    ).scalar_one()

    assert balance.quantity_on_hand == Decimal("10.000")
    assert reservation.quantity == 2
    assert reservation.status == "RESERVED"
    assert reservation.expires_at.replace(tzinfo=UTC) > datetime.now(UTC)


def test_checkout_uses_database_price_not_client_price(
    checkout_customer,
    checkout_payload,
):
    checkout_payload["items"][0]["price"] = 1
    checkout_payload["total"] = 1

    with pytest.raises(CheckoutError, match="unsupported fields"):
        make_checkout(checkout_customer, checkout_payload)


def test_checkout_rejects_insufficient_stock(
    checkout_customer,
    checkout_payload,
):
    checkout_payload["items"][0]["quantity"] = 11

    with pytest.raises(CheckoutError, match="Insufficient available stock"):
        make_checkout(checkout_customer, checkout_payload)

    db.session.rollback()

    assert db.session.query(Order).count() == 0
    assert db.session.query(StockReservation).count() == 0


def test_checkout_rejects_inactive_variant(
    checkout_customer,
    checkout_payload,
    checkout_variant,
):
    checkout_variant.is_active = False
    db.session.flush()

    with pytest.raises(CheckoutError, match="no longer available"):
        make_checkout(checkout_customer, checkout_payload)


def test_checkout_rejects_inactive_product(
    checkout_customer,
    checkout_payload,
    sample_product,
):
    sample_product.is_active = False
    db.session.flush()

    with pytest.raises(CheckoutError, match="no longer available"):
        make_checkout(checkout_customer, checkout_payload)


def test_checkout_rejects_zero_total(
    checkout_customer,
    checkout_payload,
    checkout_variant,
):
    checkout_variant.selling_price = Decimal("0.00")
    db.session.flush()

    with pytest.raises(CheckoutError, match="greater than zero"):
        make_checkout(checkout_customer, checkout_payload)


def test_checkout_rejects_non_kes_variant(
    checkout_customer,
    checkout_payload,
    checkout_variant,
):
    checkout_variant.currency = "USD"
    db.session.flush()

    with pytest.raises(CheckoutError, match="Only KES"):
        make_checkout(checkout_customer, checkout_payload)


def test_checkout_rejects_non_pickup_fulfillment(
    checkout_customer,
    checkout_payload,
):
    checkout_payload["fulfillment_method"] = "DELIVERY"

    with pytest.raises(CheckoutError, match="Only pickup"):
        make_checkout(checkout_customer, checkout_payload)


def test_checkout_rejects_invalid_quantity(
    checkout_customer,
    checkout_payload,
):
    checkout_payload["items"][0]["quantity"] = True

    with pytest.raises(CheckoutError, match="Quantity"):
        make_checkout(checkout_customer, checkout_payload)


def test_checkout_rejects_duplicate_variant_lines(
    checkout_customer,
    checkout_payload,
):
    checkout_payload["items"].append(checkout_payload["items"][0].copy())

    with pytest.raises(CheckoutError, match="only once"):
        make_checkout(checkout_customer, checkout_payload)


def test_checkout_rejects_invalid_phone(
    checkout_customer,
    checkout_payload,
):
    checkout_payload["phone"] = "123"

    with pytest.raises(CheckoutError, match="Invalid phone"):
        make_checkout(checkout_customer, checkout_payload)


def test_checkout_rejects_missing_idempotency_key(
    checkout_customer,
    checkout_payload,
):
    with pytest.raises(CheckoutError, match="Idempotency-Key"):
        make_checkout(checkout_customer, checkout_payload, "")


def test_same_idempotency_key_and_payload_returns_existing_order(
    checkout_customer,
    checkout_payload,
):
    first_order, created = make_checkout(
        checkout_customer,
        checkout_payload,
    )
    db.session.commit()

    second_order, created_again = make_checkout(
        checkout_customer,
        checkout_payload,
    )

    assert created is True
    assert created_again is False
    assert second_order.id == first_order.id
    assert db.session.query(Order).count() == 1
    assert db.session.query(StockReservation).count() == 1


def test_same_idempotency_key_with_different_cart_returns_conflict(
    checkout_customer,
    checkout_payload,
):
    make_checkout(checkout_customer, checkout_payload)
    db.session.commit()

    changed_payload = {
        **checkout_payload,
        "items": [
            {
                **checkout_payload["items"][0],
                "quantity": 3,
            }
        ],
    }

    with pytest.raises(CheckoutError) as error:
        make_checkout(
            checkout_customer,
            changed_payload,
        )

    assert error.value.status_code == 409


def test_same_idempotency_key_with_different_phone_returns_conflict(
    checkout_customer,
    checkout_payload,
):
    make_checkout(checkout_customer, checkout_payload)
    db.session.commit()

    changed_payload = {
        **checkout_payload,
        "phone": "+254722345678",
    }

    with pytest.raises(CheckoutError) as error:
        make_checkout(
            checkout_customer,
            changed_payload,
        )

    assert error.value.status_code == 409


def test_different_idempotency_keys_create_separate_orders(
    checkout_customer,
    checkout_payload,
):
    first, _ = make_checkout(
        checkout_customer,
        checkout_payload,
        "checkout-key-0001",
    )
    db.session.commit()

    second, created = make_checkout(
        checkout_customer,
        checkout_payload,
        "checkout-key-0002",
    )

    assert created is True
    assert second.id != first.id
    assert db.session.query(Order).count() == 2
    assert db.session.query(StockReservation).count() == 2


def test_checkout_does_not_create_order_when_stock_is_reserved(
    checkout_customer,
    checkout_payload,
):
    checkout_payload["items"][0]["quantity"] = 10

    _first, _ = make_checkout(
        checkout_customer,
        checkout_payload,
        "checkout-key-0001",
    )
    db.session.commit()

    second_customer = User(
        full_name="Second Customer",
        email="second-checkout@example.com",
        role="customer",
    )
    second_customer.set_password("SecureTestPassword123!")
    db.session.add(second_customer)
    db.session.commit()

    with pytest.raises(CheckoutError, match="Insufficient available stock"):
        make_checkout(
            second_customer,
            checkout_payload,
            "checkout-key-0002",
        )

    db.session.rollback()

    assert db.session.query(Order).count() == 1
    assert db.session.query(StockReservation).count() == 1


def test_expired_reservation_does_not_block_new_checkout(
    checkout_customer,
    checkout_payload,
):
    first, _ = make_checkout(
        checkout_customer,
        checkout_payload,
        "checkout-key-0001",
    )
    db.session.commit()

    reservation = db.session.query(StockReservation).filter_by(order_id=first.id).one()
    reservation.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    db.session.commit()

    second_customer = User(
        full_name="Second Customer",
        email="second-expired@example.com",
        role="customer",
    )
    second_customer.set_password("SecureTestPassword123!")
    db.session.add(second_customer)
    db.session.commit()

    second, created = make_checkout(
        second_customer,
        checkout_payload,
        "checkout-key-0002",
    )
    db.session.commit()

    db.session.refresh(reservation)

    assert created is True
    assert second.id != first.id
    # Checkout must not mutate another order's reservation lifecycle.
    assert reservation.status == "RESERVED"
    assert (
        db.session.query(StockReservation)
        .filter_by(
            order_id=second.id,
            status="RESERVED",
        )
        .count()
        == 1
    )

def test_checkout_rejects_cash_without_creating_order_or_reservation(
    checkout_customer,
    checkout_payload,
):
    checkout_payload["payment_method"] = "CASH"

    with pytest.raises(CheckoutError, match="(?i)only supports MPESA"):
        make_checkout(checkout_customer, checkout_payload)

    assert db.session.query(Order).count() == 0
    assert db.session.query(StockReservation).count() == 0


def test_checkout_accepts_mpesa(
    checkout_customer,
    checkout_payload,
):
    checkout_payload["payment_method"] = "MPESA"

    order, created = make_checkout(
        checkout_customer,
        checkout_payload,
    )

    assert created is True
    assert order.payment_method == "MPESA"
    assert order.status == "PENDING_PAYMENT"
    assert order.payments == []


@pytest.mark.parametrize(
    "payment_method",
    ["CARD", "BANK", "CASH_ON_DELIVERY", "", None, 123],
)
def test_checkout_rejects_unsupported_payment_methods(
    checkout_customer,
    checkout_payload,
    payment_method,
):
    checkout_payload["payment_method"] = payment_method

    with pytest.raises(CheckoutError, match="(?i)payment method"):
        make_checkout(checkout_customer, checkout_payload)


def test_checkout_rejects_missing_payment_method(
    checkout_customer,
    checkout_payload,
):
    checkout_payload.pop("payment_method")

    with pytest.raises(CheckoutError, match="(?i)payment method"):
        make_checkout(checkout_customer, checkout_payload)


def test_same_idempotency_key_with_different_payment_method_returns_conflict(
    checkout_customer,
    checkout_payload,
):
    make_checkout(checkout_customer, checkout_payload)
    db.session.commit()

    changed_payload = {
        **checkout_payload,
        "phone": "+254700000001",
    }

    with pytest.raises(CheckoutError) as error:
        make_checkout(checkout_customer, changed_payload)

    assert error.value.status_code == 409
