from decimal import Decimal

import pytest

from app.extensions import db
from app.models import (
    InventoryBalance,
    Order,
    ProductVariant,
    StockMovement,
    StockReservation,
    User,
)
from app.services.inventory_service import (
    initialize_inventory_balance,
    record_stock_movement,
)
from app.services.pos_service import POSError, create_pos_order


@pytest.fixture
def pos_setup(app_context, sample_product):
    cashier = User(
        full_name="POS Cashier",
        email="pos-cashier@example.com",
        role="staff",
    )
    cashier.set_password("SecureTestPassword123!")
    db.session.add(cashier)
    db.session.flush()

    variant = ProductVariant(
        product_id=sample_product.id,
        sku="LSH-POS-001",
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
        "POS test opening stock",
    )
    db.session.commit()

    return {
        "cashier": cashier,
        "variant": variant,
        "product": sample_product,
    }


def make_pos_order(pos_setup, payload=None, key="pos-order-key-0001"):
    if payload is None:
        payload = {
            "items": [
                {
                    "variant_id": pos_setup["variant"].id,
                    "quantity": 2,
                }
            ]
        }

    return create_pos_order(
        cashier=pos_setup["cashier"],
        payload=payload,
        idempotency_key=key,
    )


def test_pos_order_creates_order_without_reserving_or_deducting_stock(
    pos_setup,
):
    order, created = make_pos_order(pos_setup)
    db.session.commit()

    assert created is True
    assert order.channel == "POS"
    assert order.customer_id is None
    assert order.cashier_id == pos_setup["cashier"].id
    assert order.status == "PENDING_PAYMENT"
    assert order.payment_method == "UNSELECTED"
    assert order.collection_status == "NOT_APPLICABLE"
    assert order.currency == "KES"
    assert order.subtotal == Decimal("1700.00")
    assert order.delivery_phone is None
    assert len(order.items) == 1

    item = order.items[0]
    assert item.product_name == pos_setup["product"].name
    assert item.sku == "LSH-POS-001"
    assert item.pack_size == Decimal("10.000")
    assert item.unit == "kg"
    assert item.quantity == 2
    assert item.unit_price == Decimal("850.00")
    assert item.line_total == Decimal("1700.00")

    balance = db.session.execute(
        db.select(InventoryBalance).where(
            InventoryBalance.variant_id == pos_setup["variant"].id
        )
    ).scalar_one()

    assert balance.quantity_on_hand == Decimal("10.000")
    assert db.session.query(StockReservation).count() == 0

    movements = (
        db.session.execute(
            db.select(StockMovement).where(
                StockMovement.variant_id == pos_setup["variant"].id,
            )
        )
        .scalars()
        .all()
    )

    assert len(movements) == 1
    assert movements[0].movement_type == "RECEIPT"


def test_same_idempotency_key_and_payload_returns_existing_pos_order(
    pos_setup,
):
    first, created = make_pos_order(pos_setup)
    db.session.commit()

    second, replayed = make_pos_order(pos_setup)

    assert created is True
    assert replayed is False
    assert second.id == first.id
    assert db.session.query(Order).count() == 1


def test_same_idempotency_key_with_changed_cart_returns_conflict(
    pos_setup,
):
    make_pos_order(pos_setup)
    db.session.commit()

    changed_payload = {
        "items": [
            {
                "variant_id": pos_setup["variant"].id,
                "quantity": 3,
            }
        ]
    }

    with pytest.raises(POSError) as error:
        make_pos_order(pos_setup, changed_payload)

    assert error.value.status_code == 409


def test_different_idempotency_keys_create_separate_pos_orders(
    pos_setup,
):
    first, _ = make_pos_order(
        pos_setup,
        key="pos-order-key-0001",
    )
    db.session.commit()

    second, created = make_pos_order(
        pos_setup,
        key="pos-order-key-0002",
    )

    assert created is True
    assert second.id != first.id
    assert db.session.query(Order).count() == 2


def test_pos_rejects_inactive_variant(pos_setup):
    pos_setup["variant"].is_active = False
    db.session.flush()

    with pytest.raises(POSError, match="no longer available"):
        make_pos_order(pos_setup)


def test_pos_rejects_inactive_product(pos_setup):
    pos_setup["product"].is_active = False
    db.session.flush()

    with pytest.raises(POSError, match="no longer available"):
        make_pos_order(pos_setup)


def test_pos_rejects_non_kes_variant(pos_setup):
    pos_setup["variant"].currency = "USD"
    db.session.flush()

    with pytest.raises(POSError, match="Only KES"):
        make_pos_order(pos_setup)


def test_pos_rejects_zero_total(pos_setup):
    pos_setup["variant"].selling_price = Decimal("0.00")
    db.session.flush()

    with pytest.raises(POSError, match="greater than zero"):
        make_pos_order(pos_setup)


@pytest.mark.parametrize(
    "quantity",
    [0, -1, True, 1.5, "2", None],
)
def test_pos_rejects_invalid_quantity(pos_setup, quantity):
    payload = {
        "items": [
            {
                "variant_id": pos_setup["variant"].id,
                "quantity": quantity,
            }
        ]
    }

    with pytest.raises(POSError, match="Quantity"):
        make_pos_order(pos_setup, payload)


def test_pos_rejects_duplicate_variant_lines(pos_setup):
    variant_id = pos_setup["variant"].id
    payload = {
        "items": [
            {"variant_id": variant_id, "quantity": 1},
            {"variant_id": variant_id, "quantity": 2},
        ]
    }

    with pytest.raises(POSError, match="only once"):
        make_pos_order(pos_setup, payload)


@pytest.mark.parametrize(
    "payload",
    [
        None,
        {},
        {"items": []},
        {"items": [{"variant_id": 1, "quantity": 1, "price": 1}]},
        {"items": [], "total": 0},
        {"items": "invalid"},
    ],
)
def test_pos_rejects_invalid_payload(pos_setup, payload):
    with pytest.raises(POSError):
        create_pos_order(
            cashier=pos_setup["cashier"],
            payload=payload,
            idempotency_key="pos-order-key-0001",
        )


@pytest.mark.parametrize(
    "key",
    ["", "short", None, "x" * 101],
)
def test_pos_rejects_invalid_idempotency_key(pos_setup, key):
    with pytest.raises(POSError, match="Idempotency-Key"):
        make_pos_order(pos_setup, key=key)


def test_pos_rejects_customer_as_cashier(pos_setup):
    customer = User(
        full_name="POS Customer",
        email="pos-customer@example.com",
        role="customer",
    )
    customer.set_password("SecureTestPassword123!")
    db.session.add(customer)
    db.session.commit()

    with pytest.raises(POSError, match="active staff account"):
        create_pos_order(
            cashier=customer,
            payload={
                "items": [
                    {
                        "variant_id": pos_setup["variant"].id,
                        "quantity": 1,
                    }
                ]
            },
            idempotency_key="pos-order-key-0002",
        )


def test_pos_rejects_inactive_cashier(pos_setup):
    pos_setup["cashier"].is_active = False
    db.session.flush()

    with pytest.raises(POSError, match="active staff account"):
        make_pos_order(pos_setup)
