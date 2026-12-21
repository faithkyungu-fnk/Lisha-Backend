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
    User,
)
from app.services.fulfillment_service import FulfillmentError
from app.services.inventory_service import (
    initialize_inventory_balance,
    record_stock_movement,
)

PASSWORD = "SecureTestPassword123!"
CASH_KEY = "payment-api-cash-key-0001"
MPESA_KEY = "payment-api-mpesa-key-01"


@pytest.fixture
def payment_api_setup(app_context, sample_product):
    cashier = User(
        full_name="Payment API Cashier",
        email="payment-api-cashier@example.com",
        role="staff",
        is_active=True,
    )
    cashier.set_password(PASSWORD)

    customer = User(
        full_name="Payment API Customer",
        email="payment-api-customer@example.com",
        role="customer",
        is_active=True,
    )
    customer.set_password(PASSWORD)

    db.session.add_all([cashier, customer])
    db.session.flush()

    variant = ProductVariant(
        product_id=sample_product.id,
        sku="LSH-API-PAY-001",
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
        "Payment API test opening stock",
    )

    def create_order(*, channel="POS", suffix="001"):
        order = Order(
            order_number=f"PAY-API-{suffix}",
            channel=channel,
            customer_id=customer.id if channel == "ONLINE" else None,
            cashier_id=cashier.id if channel == "POS" else None,
            status="PENDING_PAYMENT",
            payment_method="UNSELECTED",
            currency="KES",
            subtotal=Decimal("1700.00"),
            delivery_phone="0712345678" if channel == "ONLINE" else None,
            idempotency_key=f"payment-api-order-{suffix}",
        )
        db.session.add(order)
        db.session.flush()

        db.session.add(
            OrderItem(
                order_id=order.id,
                product_id=variant.product_id,
                variant_id=variant.id,
                product_name=sample_product.name,
                sku=variant.sku,
                pack_size=Decimal("10.000"),
                unit="kg",
                quantity=2,
                unit_price=Decimal("850.00"),
                line_total=Decimal("1700.00"),
            )
        )
        db.session.flush()

        return order.id

    pos_order_id = create_order(suffix="pos-001")
    online_order_id = create_order(
        channel="ONLINE",
        suffix="online-001",
    )

    db.session.commit()

    return {
        "cashier_id": cashier.id,
        "customer_id": customer.id,
        "variant_id": variant.id,
        "pos_order_id": pos_order_id,
        "online_order_id": online_order_id,
    }


def csrf_headers(client):
    response = client.get("/api/auth/csrf")
    assert response.status_code == 200
    return {"X-CSRFToken": response.get_json()["csrf_token"]}


def authenticate(client, user_id):
    with client.session_transaction() as session:
        session["user_id"] = user_id


def payment_request(
    client,
    order_id,
    payload,
    *,
    key,
    headers=None,
):
    request_headers = {
        **(headers or {}),
        "Idempotency-Key": key,
    }
    return client.post(
        f"/api/orders/{order_id}/payments",
        json=payload,
        headers=request_headers,
    )


def customer_payment_request(
    client,
    order_id,
    payload,
    *,
    key,
    headers=None,
):
    request_headers = {
        **(headers or {}),
        "Idempotency-Key": key,
    }

    return client.post(
        f"/api/orders/{order_id}/payments/mpesa",
        json=payload,
        headers=request_headers,
    )

def test_pos_cash_payment_fulfils_order_and_deducts_stock(
    client,
    app,
    payment_api_setup,
):
    authenticate(client, payment_api_setup["cashier_id"])

    response = payment_request(
        client,
        payment_api_setup["pos_order_id"],
        {
            "method": "CASH",
            "amount_received": "2000.00",
        },
        key=CASH_KEY,
        headers=csrf_headers(client),
    )

    assert response.status_code == 201

    data = response.get_json()["data"]
    assert data["method"] == "CASH"
    assert data["status"] == "SUCCESS"
    assert data["amount"] == "1700.00"
    assert data["amount_received"] == "2000.00"
    assert data["change_given"] == "300.00"

    with app.app_context():
        order = db.session.get(
            Order,
            payment_api_setup["pos_order_id"],
        )
        assert order.status == "PAID"
        assert order.payment_method == "CASH"

        payment = db.session.get(Payment, data["id"])
        assert payment is not None
        assert payment.status == "SUCCESS"

        balance = db.session.execute(
            db.select(InventoryBalance).where(
                InventoryBalance.variant_id
                == payment_api_setup["variant_id"]
            )
        ).scalar_one()
        assert balance.quantity_on_hand == Decimal("8.000")

        sales = db.session.execute(
            db.select(StockMovement).where(
                StockMovement.variant_id
                == payment_api_setup["variant_id"],
                StockMovement.movement_type == "SALE",
                StockMovement.order_id == order.id,
            )
        ).scalars().all()
        assert len(sales) == 1
        assert sales[0].quantity_change == Decimal("-2.000")


def test_pos_mpesa_payment_remains_pending_without_deducting_stock(
    client,
    app,
    payment_api_setup,
):
    authenticate(client, payment_api_setup["cashier_id"])

    response = payment_request(
        client,
        payment_api_setup["pos_order_id"],
        {
            "method": "MPESA",
            "phone_number": "254712345678",
        },
        key=MPESA_KEY,
        headers=csrf_headers(client),
    )

    assert response.status_code == 202

    data = response.get_json()["data"]
    assert data["method"] == "MPESA"
    assert data["provider"] == "MPESA"
    assert data["status"] == "PENDING"
    assert data["amount"] == "1700.00"
    assert data["phone_number"] == "254712345678"

    with app.app_context():
        order = db.session.get(
            Order,
            payment_api_setup["pos_order_id"],
        )
        assert order.status == "PENDING_PAYMENT"
        assert order.payment_method == "MPESA"

        payment = db.session.get(Payment, data["id"])
        assert payment is not None
        assert payment.status == "PENDING"

        balance = db.session.execute(
            db.select(InventoryBalance).where(
                InventoryBalance.variant_id
                == payment_api_setup["variant_id"]
            )
        ).scalar_one()
        assert balance.quantity_on_hand == Decimal("10.000")

        sales_count = db.session.query(StockMovement).filter_by(
            variant_id=payment_api_setup["variant_id"],
            movement_type="SALE",
        ).count()
        assert sales_count == 0


def test_online_order_rejects_cash_payment_without_mutation(
    client,
    app,
    payment_api_setup,
):
    authenticate(client, payment_api_setup["cashier_id"])

    response = payment_request(
        client,
        payment_api_setup["online_order_id"],
        {
            "method": "CASH",
            "amount_received": "2000.00",
        },
        key="payment-api-online-cash-01",
        headers=csrf_headers(client),
    )

    assert response.status_code == 400
    assert "not allowed for online orders" in response.get_json()["error"]

    with app.app_context():
        order = db.session.get(
            Order,
            payment_api_setup["online_order_id"],
        )
        assert order.status == "PENDING_PAYMENT"
        assert order.payment_method == "UNSELECTED"

        payment_count = db.session.query(Payment).filter_by(
            order_id=order.id,
        ).count()
        assert payment_count == 0

        balance = db.session.execute(
            db.select(InventoryBalance).where(
                InventoryBalance.variant_id
                == payment_api_setup["variant_id"]
            )
        ).scalar_one()
        assert balance.quantity_on_hand == Decimal("10.000")


def test_cash_payment_rolls_back_when_fulfilment_fails(
    client,
    app,
    payment_api_setup,
    monkeypatch,
):
    authenticate(client, payment_api_setup["cashier_id"])

    def fail_fulfilment(order_id):
        raise FulfillmentError("Forced fulfilment failure for rollback test.")

    monkeypatch.setattr(
        "app.services.payment_service.fulfill_paid_order",
        fail_fulfilment,
    )

    response = payment_request(
        client,
        payment_api_setup["pos_order_id"],
        {
            "method": "CASH",
            "amount_received": "2000.00",
        },
        key="payment-api-rollback-01",
        headers=csrf_headers(client),
    )

    assert response.status_code == 409
    assert "Forced fulfilment failure" in response.get_json()["error"]

    with app.app_context():
        order = db.session.get(
            Order,
            payment_api_setup["pos_order_id"],
        )
        assert order.status == "PENDING_PAYMENT"
        assert order.payment_method == "UNSELECTED"

        payment_count = db.session.query(Payment).filter_by(
            order_id=order.id,
        ).count()
        assert payment_count == 0

        balance = db.session.execute(
            db.select(InventoryBalance).where(
                InventoryBalance.variant_id
                == payment_api_setup["variant_id"]
            )
        ).scalar_one()
        assert balance.quantity_on_hand == Decimal("10.000")

        sales_count = db.session.query(StockMovement).filter_by(
            variant_id=payment_api_setup["variant_id"],
            movement_type="SALE",
        ).count()
        assert sales_count == 0


def test_customer_can_initiate_mpesa_for_own_online_order(
    client,
    app,
    payment_api_setup,
    monkeypatch,
):
    authenticate(client, payment_api_setup["customer_id"])

    def mock_initiate_mpesa_payment(payment_id):
        payment = db.session.get(Payment, payment_id)
        payment.status = "PENDING"
        payment.merchant_request_id = "test-merchant-request"
        payment.checkout_request_id = "test-checkout-request"
        db.session.commit()
        return payment

    monkeypatch.setattr(
        "app.routes.payments.initiate_mpesa_payment",
        mock_initiate_mpesa_payment,
    )

    response = customer_payment_request(
        client,
        payment_api_setup["online_order_id"],
        {"phone_number": "254712345678"},
        key="customer-mpesa-online-001",
        headers=csrf_headers(client),
    )

    assert response.status_code == 201

    data = response.get_json()["data"]

    assert data["method"] == "MPESA"
    assert data["provider"] == "MPESA"
    assert data["status"] == "PENDING"
    assert data["phone_number"] == "254712345678"
    assert data["order_id"] == payment_api_setup["online_order_id"]

    with app.app_context():
        order = db.session.get(
            Order,
            payment_api_setup["online_order_id"],
        )

        assert order.status == "PENDING_PAYMENT"
        assert order.payment_method == "MPESA"

        payment = db.session.get(Payment, data["id"])

        assert payment is not None
        assert payment.status == "PENDING"
        assert payment.checkout_request_id == "test-checkout-request"


def test_customer_cannot_pay_another_customers_order(
    client,
    payment_api_setup,
):
    # Create a second customer.
    other_customer = User(
        full_name="Another Payment Customer",
        email="another-payment-customer@example.com",
        role="customer",
        is_active=True,
    )
    other_customer.set_password(PASSWORD)

    db.session.add(other_customer)
    db.session.flush()

    # Create an online order belonging to the second customer.
    other_order = Order(
        order_number="PAY-API-OTHER-CUSTOMER",
        channel="ONLINE",
        customer_id=other_customer.id,
        status="PENDING_PAYMENT",
        payment_method="UNSELECTED",
        currency="KES",
        subtotal=Decimal("1700.00"),
        delivery_phone="0712345678",
        idempotency_key="payment-api-other-customer-order",
    )

    db.session.add(other_order)
    db.session.commit()

    # Authenticate as the original customer, not the order owner.
    authenticate(client, payment_api_setup["customer_id"])

    response = customer_payment_request(
        client,
        other_order.id,
        {"phone_number": "254712345678"},
        key="customer-mpesa-ownership-001",
        headers=csrf_headers(client),
    )

    assert response.status_code == 404
    assert response.get_json()["error"] == "Order not found."

    # Confirm no payment was created.
    payment_count = db.session.query(Payment).filter_by(
        order_id=other_order.id,
    ).count()

    assert payment_count == 0


def test_customer_cannot_initiate_mpesa_for_pos_order(
    client,
    app,
    payment_api_setup,
):
    authenticate(client, payment_api_setup["customer_id"])

    response = customer_payment_request(
        client,
        payment_api_setup["pos_order_id"],
        {"phone_number": "254712345678"},
        key="customer-mpesa-pos-001",
        headers=csrf_headers(client),
    )

    assert response.status_code == 404
    assert response.get_json()["error"] == "Order not found."

    with app.app_context():
        payment_count = db.session.query(Payment).filter_by(
            order_id=payment_api_setup["pos_order_id"],
        ).count()

        assert payment_count == 0


def test_customer_mpesa_request_is_idempotent(
    client,
    app,
    payment_api_setup,
    monkeypatch,
):
    authenticate(client, payment_api_setup["customer_id"])

    initiation_calls = []

    def mock_initiate_mpesa_payment(payment_id):
        initiation_calls.append(payment_id)

        payment = db.session.get(Payment, payment_id)
        payment.status = "PENDING"
        payment.merchant_request_id = "test-merchant-idempotent"
        payment.checkout_request_id = "test-checkout-idempotent"
        db.session.commit()

        return payment

    monkeypatch.setattr(
        "app.routes.payments.initiate_mpesa_payment",
        mock_initiate_mpesa_payment,
    )

    key = "customer-mpesa-idempotent-001"
    payload = {"phone_number": "254712345678"}

    first_response = customer_payment_request(
        client,
        payment_api_setup["online_order_id"],
        payload,
        key=key,
        headers=csrf_headers(client),
    )

    second_response = customer_payment_request(
        client,
        payment_api_setup["online_order_id"],
        payload,
        key=key,
        headers=csrf_headers(client),
    )

    assert first_response.status_code == 201
    assert second_response.status_code == 200

    assert first_response.get_json()["data"]["id"] == (
        second_response.get_json()["data"]["id"]
    )

    # Only one STK Push initiation should occur.
    assert len(initiation_calls) == 1

    with app.app_context():
        payment_count = db.session.query(Payment).filter_by(
            order_id=payment_api_setup["online_order_id"],
        ).count()

        assert payment_count == 1
