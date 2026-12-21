from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models import (
    Order,
    Payment,
    ProductVariant,
    StockReservation,
    User,
)
from app.services.inventory_service import (
    initialize_inventory_balance,
    record_stock_movement,
)

PASSWORD = "SecureTestPassword123!"
IDEMPOTENCY_KEY = "checkout-api-key-0001"


@pytest.fixture
def api_customer(app_context):
    user = User(
        full_name="API Checkout Customer",
        email="api-checkout@example.com",
        role="customer",
        is_active=True,
    )
    user.set_password(PASSWORD)
    db.session.add(user)
    db.session.commit()
    return user


@pytest.fixture
def api_variant(app_context, sample_product):
    variant = ProductVariant(
        product_id=sample_product.id,
        sku="LSH-API-CHECKOUT-001",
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
        "API checkout test opening stock",
    )
    db.session.commit()
    return variant


@pytest.fixture
def api_checkout_payload(api_variant):
    return {
        "fulfillment_method": "PICKUP",
        "payment_method": "MPESA",
        "phone": "+254712345678",
        "items": [
            {
                "variant_id": api_variant.id,
                "quantity": 2,
            }
        ],
    }


def csrf_headers(client):
    response = client.get("/api/auth/csrf")
    assert response.status_code == 200
    return {"X-CSRFToken": response.get_json()["csrf_token"]}


def authenticate(client, user):
    with client.session_transaction() as session:
        session["user_id"] = user.id


def checkout_request(
    client,
    payload,
    headers=None,
    key=IDEMPOTENCY_KEY,
):
    request_headers = {
        **(headers or {}),
        "Idempotency-Key": key,
    }
    return client.post(
        "/api/checkout",
        json=payload,
        headers=request_headers,
    )


def test_checkout_requires_authentication(
    client,
    api_checkout_payload,
):
    headers = csrf_headers(client)

    response = checkout_request(
        client,
        api_checkout_payload,
        headers,
    )

    assert response.status_code == 401
    assert response.get_json()["error"] == "Authentication required."


def test_checkout_requires_csrf(
    client,
    api_customer,
    api_checkout_payload,
):
    authenticate(client, api_customer)

    response = checkout_request(
        client,
        api_checkout_payload,
    )

    assert response.status_code == 400
    assert response.get_json()["error"] == (
        "CSRF token validation failed."
    )


def test_checkout_rejects_non_customer_role(
    client,
    app_context,
    api_checkout_payload,
):
    staff = User(
        full_name="Checkout Staff",
        email="checkout-staff@example.com",
        role="staff",
        is_active=True,
    )
    staff.set_password(PASSWORD)
    db.session.add(staff)
    db.session.commit()

    authenticate(client, staff)

    response = checkout_request(
        client,
        api_checkout_payload,
        csrf_headers(client),
    )

    assert response.status_code == 403
    assert response.get_json()["error"] == (
        "You do not have permission to access this resource."
    )


def test_checkout_rejects_non_object_json(
    client,
    api_customer,
):
    authenticate(client, api_customer)

    response = client.post(
        "/api/checkout",
        json=["not", "an", "object"],
        headers=csrf_headers(client),
    )

    assert response.status_code == 400
    assert response.get_json()["error"] == (
        "A valid JSON object is required."
    )


def test_checkout_creates_order_and_reservation(
    client,
    app,
    api_customer,
    api_checkout_payload,
    api_variant,
):
    authenticate(client, api_customer)

    response = checkout_request(
        client,
        api_checkout_payload,
        csrf_headers(client),
    )

    assert response.status_code == 201

    data = response.get_json()["data"]
    assert data["status"] == "PENDING_PAYMENT"
    assert isinstance(data["id"], int)
    assert isinstance(data["order_number"], str)
    assert data["order_number"]
    assert data["payment_method"] == "MPESA"
    assert data["collection_status"] == "AWAITING_PAYMENT"
    assert data["currency"] == "KES"
    assert data["subtotal"] == "1700.00"
    assert data["fulfillment_method"] == "PICKUP"
    assert data["phone"] == "+254712345678"
    assert len(data["items"]) == 1
    assert data["items"][0]["variant_id"] == api_variant.id
    assert data["items"][0]["quantity"] == 2
    assert len(data["reservations"]) == 1
    assert data["reservations"][0]["status"] == "RESERVED"

    with app.app_context():
        assert db.session.query(Order).count() == 1
        reservation = db.session.query(StockReservation).one()
        assert reservation.quantity == 2
        assert reservation.status == "RESERVED"


def test_checkout_idempotent_replay_does_not_duplicate_order_or_reservation(
    client,
    app,
    api_customer,
    api_checkout_payload,
):
    authenticate(client, api_customer)
    headers = csrf_headers(client)

    first = checkout_request(
        client,
        api_checkout_payload,
        headers,
    )
    second = checkout_request(
        client,
        api_checkout_payload,
        headers,
    )

    assert first.status_code == 201
    assert second.status_code == 200
    assert (
        first.get_json()["data"]["order_number"]
        == second.get_json()["data"]["order_number"]
    )

    with app.app_context():
        assert db.session.query(Order).count() == 1
        assert db.session.query(StockReservation).count() == 1


def test_checkout_rejects_reused_key_with_different_payload(
    client,
    api_customer,
    api_checkout_payload,
):
    authenticate(client, api_customer)
    headers = csrf_headers(client)

    first = checkout_request(
        client,
        api_checkout_payload,
        headers,
    )
    assert first.status_code == 201

    changed_payload = {
        **api_checkout_payload,
        "phone": "+254722345678",
    }
    second = checkout_request(
        client,
        changed_payload,
        headers,
    )

    assert second.status_code == 409
    assert "different checkout" in second.get_json()["error"]


def test_checkout_rejects_expired_pending_order_replay(
    client,
    app,
    api_customer,
    api_checkout_payload,
):
    authenticate(client, api_customer)
    headers = csrf_headers(client)

    first = checkout_request(
        client,
        api_checkout_payload,
        headers,
    )
    assert first.status_code == 201

    with app.app_context():
        reservation = db.session.query(StockReservation).one()
        reservation.expires_at = datetime.now(UTC) - timedelta(minutes=1)
        db.session.commit()

    replay = checkout_request(
        client,
        api_checkout_payload,
        headers,
    )

    assert replay.status_code == 409
    assert "reservation has expired" in replay.get_json()["error"]

    with app.app_context():
        assert db.session.query(Order).count() == 1
        assert db.session.query(StockReservation).count() == 1


def test_checkout_reraises_unrelated_integrity_error(
    client,
    api_customer,
    api_checkout_payload,
    monkeypatch,
):
    authenticate(client, api_customer)

    original_error = IntegrityError(
        "INSERT INTO orders ...",
        {},
        Exception(
            "UNIQUE constraint failed: orders.order_number"
        ),
    )

    def raise_integrity_error(**kwargs):
        raise original_error

    monkeypatch.setattr(
        "app.routes.checkout.create_pickup_order",
        raise_integrity_error,
    )

    with pytest.raises(IntegrityError) as exc_info:
        checkout_request(
            client,
            api_checkout_payload,
            csrf_headers(client),
        )

    assert exc_info.value is original_error



def test_checkout_rejects_cash_without_creating_order_or_reservation(
    client,
    app,
    api_customer,
    api_checkout_payload,
):
    authenticate(client, api_customer)
    payload = {
        **api_checkout_payload,
        "payment_method": "CASH",
    }

    response = checkout_request(
        client,
        payload,
        csrf_headers(client),
    )

    assert response.status_code == 400
    assert "only supports MPESA" in response.get_json()["error"]

    with app.app_context():
        assert db.session.query(Order).count() == 0
        assert db.session.query(Payment).count() == 0
        assert db.session.query(StockReservation).count() == 0


def test_checkout_rejects_reused_key_with_different_payment_method(
    client,
    api_customer,
    api_checkout_payload,
):
    authenticate(client, api_customer)
    headers = csrf_headers(client)

    first = checkout_request(
        client,
        api_checkout_payload,
        headers,
    )
    assert first.status_code == 201

    changed_payload = {
        **api_checkout_payload,
        "phone": "+254700000001",
    }
    second = checkout_request(
        client,
        changed_payload,
        headers,
    )

    assert second.status_code == 409
    assert "different checkout" in second.get_json()["error"]


def test_checkout_rejects_unsupported_payment_method(
    client,
    api_customer,
    api_checkout_payload,
):
    authenticate(client, api_customer)
    payload = {
        **api_checkout_payload,
        "payment_method": "CASH_ON_DELIVERY",
    }

    response = checkout_request(
        client,
        payload,
        csrf_headers(client),
    )

    assert response.status_code == 400
    assert "payment method" in response.get_json()["error"].lower()
