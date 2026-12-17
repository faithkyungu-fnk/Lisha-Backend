from decimal import Decimal

import pytest

from app.extensions import db
from app.models import (
    InventoryBalance,
    Order,
    OrderItem,
    ProductVariant,
    StockMovement,
    User,
)
from app.services.inventory_service import (
    InventoryError,
    initialize_inventory_balance,
    record_stock_movement,
)


@pytest.fixture
def inventory_variant(app, sample_product):
    variant = ProductVariant(
        product_id=sample_product.id,
        sku="LSH-INV-001",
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
def paid_pos_order(app, inventory_variant):
    def create_order(quantity, *, variant=None, status="PAID", suffix="1"):
        cashier = User(
            full_name="Test Cashier",
            email=f"cashier-{suffix}@example.com",
            password_hash="test-password-hash",
            role="staff",
        )
        db.session.add(cashier)
        db.session.flush()

        unit_price = Decimal("850.00")
        line_total = unit_price * quantity

        order = Order(
            order_number=f"POS-TEST-{suffix}",
            channel="POS",
            cashier_id=cashier.id,
            status=status,
            currency="KES",
            subtotal=line_total,
            idempotency_key=f"test-pos-{suffix}",
        )
        db.session.add(order)
        db.session.flush()

        item = OrderItem(
            order_id=order.id,
            product_id=(variant or inventory_variant).product_id,
            variant_id=(variant or inventory_variant).id,
            product_name="Layers Mash",
            sku=(variant or inventory_variant).sku,
            pack_size=Decimal("10.000"),
            unit="kg",
            quantity=quantity,
            unit_price=unit_price,
            line_total=line_total,
        )
        db.session.add(item)
        db.session.flush()

        return order

    return create_order


def test_initialize_inventory_balance(app, sample_product):
    variant = ProductVariant(
        product_id=sample_product.id,
        sku="LSH-INV-002",
        pack_size=25,
        unit="kg",
        selling_price=1800,
    )
    db.session.add(variant)
    db.session.flush()

    balance = initialize_inventory_balance(
        variant.id,
        low_stock_threshold=Decimal(10),
    )
    db.session.commit()

    assert balance.quantity_on_hand == Decimal("0.000")
    assert balance.low_stock_threshold == Decimal("10.000")


def test_initialize_inventory_balance_rejects_duplicate(
    app,
    inventory_variant,
):
    with pytest.raises(InventoryError, match="already exists"):
        initialize_inventory_balance(inventory_variant.id)

    db.session.rollback()


def test_receipt_increases_stock(app, inventory_variant):
    balance, movement = record_stock_movement(
        inventory_variant.id,
        "RECEIPT",
        Decimal(50),
        "Initial supplier delivery",
    )
    db.session.commit()

    assert balance.quantity_on_hand == Decimal("50.000")
    assert movement.quantity_change == Decimal("50.000")
    assert movement.movement_type == "RECEIPT"


def test_sale_decreases_stock(app, inventory_variant, paid_pos_order):
    record_stock_movement(
        inventory_variant.id,
        "RECEIPT",
        Decimal(50),
        "Supplier delivery",
    )
    db.session.commit()

    order = paid_pos_order(12)

    balance, movement = record_stock_movement(
        inventory_variant.id,
        "SALE",
        Decimal(-12),
        "Customer order",
        order_id=order.id,
    )
    db.session.commit()

    assert balance.quantity_on_hand == Decimal("38.000")
    assert movement.quantity_change == Decimal("-12.000")




def test_sale_requires_order_id(app, inventory_variant):
    with pytest.raises(InventoryError, match="valid order ID"):
        record_stock_movement(
            inventory_variant.id,
            "SALE",
            Decimal(-1),
            "Customer order",
        )

    db.session.rollback()


def test_sale_rejects_nonexistent_order(app, inventory_variant):
    with pytest.raises(InventoryError, match="Order not found"):
        record_stock_movement(
            inventory_variant.id,
            "SALE",
            Decimal(-1),
            "Customer order",
            order_id=99999,
        )

    db.session.rollback()


def test_sale_rejects_order_without_matching_variant(
    app,
    inventory_variant,
    sample_product,
    paid_pos_order,
):
    other_variant = ProductVariant(
        product_id=sample_product.id,
        sku="LSH-INV-OTHER",
        pack_size=5,
        unit="kg",
        selling_price=400,
    )
    db.session.add(other_variant)
    db.session.flush()

    order = paid_pos_order(1, variant=other_variant)

    with pytest.raises(InventoryError, match="does not contain the variant"):
        record_stock_movement(
            inventory_variant.id,
            "SALE",
            Decimal(-1),
            "Customer order",
            order_id=order.id,
        )

    db.session.rollback()


@pytest.mark.parametrize("status", ["CANCELLED", "EXPIRED", "PAYMENT_FAILED"])
def test_sale_rejects_ineligible_order_status(
    app,
    inventory_variant,
    paid_pos_order,
    status,
):
    order = paid_pos_order(1, status=status)

    with pytest.raises(InventoryError, match="not eligible"):
        record_stock_movement(
            inventory_variant.id,
            "SALE",
            Decimal(-1),
            "Customer order",
            order_id=order.id,
        )

    db.session.rollback()

def test_insufficient_stock_is_rejected(
    app,
    inventory_variant,
    paid_pos_order,
):
    order = paid_pos_order(10)

    with pytest.raises(InventoryError, match="Insufficient stock"):
        record_stock_movement(
            inventory_variant.id,
            "SALE",
            Decimal(-10),
            "Customer order",
            order_id=order.id,
        )

    db.session.rollback()

    balance = db.session.get(InventoryBalance, inventory_variant.id)
    assert balance.quantity_on_hand == Decimal("0.000")


@pytest.mark.parametrize(
    "movement_type, quantity",
    [
        ("RECEIPT", Decimal(-5)),
        ("RETURN", Decimal(-5)),
        ("SALE", Decimal(5)),
        ("DAMAGE", Decimal(5)),
        ("EXPIRY", Decimal(5)),
        ("UNKNOWN", Decimal(5)),
        ("SALE", Decimal(0)),
    ],
)
def test_invalid_movements_are_rejected(
    app,
    inventory_variant,
    movement_type,
    quantity,
):
    with pytest.raises(InventoryError):
        record_stock_movement(
            inventory_variant.id,
            movement_type,
            quantity,
            "Test movement",
        )

    db.session.rollback()


def test_adjustment_can_increase_stock(app, inventory_variant):
    balance, movement = record_stock_movement(
        inventory_variant.id,
        "ADJUSTMENT",
        Decimal(8),
        "Physical stock count correction",
    )
    db.session.commit()

    assert balance.quantity_on_hand == Decimal("8.000")
    assert movement.movement_type == "ADJUSTMENT"


def test_adjustment_cannot_make_stock_negative(app, inventory_variant):
    with pytest.raises(InventoryError, match="Insufficient stock"):
        record_stock_movement(
            inventory_variant.id,
            "ADJUSTMENT",
            Decimal(-5),
            "Stock correction",
        )

    db.session.rollback()


def test_movement_and_balance_rollback_together(app, inventory_variant):
    record_stock_movement(
        inventory_variant.id,
        "RECEIPT",
        Decimal(20),
        "Supplier delivery",
    )

    db.session.rollback()

    balance = db.session.get(InventoryBalance, inventory_variant.id)
    movements = StockMovement.query.filter_by(
        variant_id=inventory_variant.id
    ).all()

    assert balance.quantity_on_hand == Decimal("0.000")
    assert movements == []

@pytest.mark.parametrize(
    "quantity",
    [
        Decimal("1.2345"),
        Decimal("-1.2345"),
    ],
)
def test_stock_movement_rejects_more_than_three_decimal_places(
    app,
    inventory_variant,
    quantity,
):
    with pytest.raises(InventoryError, match="3 decimal places"):
        record_stock_movement(
            inventory_variant.id,
            "ADJUSTMENT",
            quantity,
            "Precision validation",
        )

    db.session.rollback()


@pytest.mark.parametrize(
    "quantity",
    [
        Decimal(1000000000),
        Decimal(-1000000000),
    ],
)
def test_stock_movement_rejects_values_exceeding_numeric_limit(
    app,
    inventory_variant,
    quantity,
):
    with pytest.raises(InventoryError, match="maximum allowed"):
        record_stock_movement(
            inventory_variant.id,
            "ADJUSTMENT",
            quantity,
            "Numeric limit validation",
        )

    db.session.rollback()


def test_stock_movement_rejects_reason_longer_than_255_characters(
    app,
    inventory_variant,
):
    with pytest.raises(InventoryError, match="255 characters"):
        record_stock_movement(
            inventory_variant.id,
            "RECEIPT",
            Decimal(10),
            "A" * 256,
        )

    db.session.rollback()


@pytest.mark.parametrize("variant_id", [0, -1, "1", True, None])
def test_stock_movement_rejects_invalid_variant_ids(
    app,
    variant_id,
):
    with pytest.raises(InventoryError, match="positive integer"):
        record_stock_movement(
            variant_id,
            "RECEIPT",
            Decimal(10),
            "Invalid variant ID",
        )


def test_initialize_inventory_rejects_inactive_variant(
    app,
    sample_product,
):
    variant = ProductVariant(
        product_id=sample_product.id,
        sku="LSH-INV-INACTIVE",
        pack_size=5,
        unit="kg",
        selling_price=400,
        is_active=False,
    )
    db.session.add(variant)
    db.session.commit()

    with pytest.raises(InventoryError, match="inactive variant"):
        initialize_inventory_balance(variant.id)

    db.session.rollback()


@pytest.mark.parametrize("threshold", [
    Decimal("1.2345"),
    Decimal(-1),
    Decimal(1000000000),
])
def test_initialize_inventory_rejects_invalid_threshold(
    app,
    sample_product,
    threshold,
):
    variant = ProductVariant(
        product_id=sample_product.id,
        sku="LSH-INV-THRESHOLD",
        pack_size=15,
        unit="kg",
        selling_price=900,
    )
    db.session.add(variant)
    db.session.flush()

    with pytest.raises(InventoryError):
        initialize_inventory_balance(
            variant.id,
            low_stock_threshold=threshold,
        )

    db.session.rollback()

pytestmark = pytest.mark.usefixtures("app_context")


def test_sale_rejects_pending_payment_order(
    app,
    inventory_variant,
    paid_pos_order,
):
    order = paid_pos_order(5, status="PENDING_PAYMENT")

    with pytest.raises(InventoryError, match="not eligible"):
        record_stock_movement(
            inventory_variant.id,
            "SALE",
            Decimal(-1),
            "Customer order",
            order_id=order.id,
        )

    db.session.rollback()


def test_sale_allows_multiple_partial_sales_up_to_ordered_quantity(
    app,
    inventory_variant,
    paid_pos_order,
):
    record_stock_movement(
        inventory_variant.id,
        "RECEIPT",
        Decimal(10),
        "Supplier delivery",
    )
    db.session.commit()

    order = paid_pos_order(5)

    record_stock_movement(
        inventory_variant.id,
        "SALE",
        Decimal(-2),
        "Partial customer order",
        order_id=order.id,
    )
    db.session.commit()

    balance, second_movement = record_stock_movement(
        inventory_variant.id,
        "SALE",
        Decimal(-3),
        "Remaining customer order",
        order_id=order.id,
    )
    db.session.commit()

    assert balance.quantity_on_hand == Decimal("5.000")
    assert second_movement.quantity_change == Decimal("-3.000")

    sales = StockMovement.query.filter_by(
        order_id=order.id,
        variant_id=inventory_variant.id,
        movement_type="SALE",
    ).all()

    total_sold = sum(
        (movement.quantity_change for movement in sales),
        Decimal(0),
    )

    assert total_sold == Decimal("-5.000")


def test_sale_rejects_quantity_exceeding_remaining_order_quantity(
    app,
    inventory_variant,
    paid_pos_order,
):
    record_stock_movement(
        inventory_variant.id,
        "RECEIPT",
        Decimal(10),
        "Supplier delivery",
    )
    db.session.commit()

    order = paid_pos_order(5)

    record_stock_movement(
        inventory_variant.id,
        "SALE",
        Decimal(-3),
        "Partial customer order",
        order_id=order.id,
    )
    db.session.commit()

    with pytest.raises(
        InventoryError,
        match="exceeds the remaining ordered quantity",
    ):
        record_stock_movement(
            inventory_variant.id,
            "SALE",
            Decimal(-3),
            "Excess customer order",
            order_id=order.id,
        )

    db.session.rollback()


@pytest.mark.parametrize(
    "quantity",
    [Decimal("-0.5"), Decimal("-1.25")],
)
def test_sale_rejects_fractional_package_quantity(
    app,
    inventory_variant,
    paid_pos_order,
    quantity,
):
    order = paid_pos_order(5)

    with pytest.raises(InventoryError, match="whole number of packages"):
        record_stock_movement(
            inventory_variant.id,
            "SALE",
            quantity,
            "Fractional package sale",
            order_id=order.id,
        )

    db.session.rollback()
