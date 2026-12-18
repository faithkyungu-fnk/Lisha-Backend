from decimal import Decimal

import pytest
from sqlalchemy.exc import IntegrityError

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

PASSWORD = "SecureTestPassword123!"
IDEMPOTENCY_KEY = "pos-api-idempotency-0001"


@pytest.fixture
def api_cashier(app_context):
    user = User(
        full_name="API POS Cashier",
        email="api-pos-cashier@example.com",
        role="staff",
        is_active=True,
    )
    user.set_password(PASSWORD)
    db.session.add(user)
    db.session.commit()
    return user


@pytest.fixture
def api_admin(app_context):
    user = User(
        full_name="API POS Admin",
        email="api-pos-admin@example.com",
        role="admin",
        is_active=True,
    )
    user.set_password(PASSWORD)
    db.session.add(user)
    db.session.commit()
    return user


@pytest.fixture
def api_customer(app_context):
    user = User(
        full_name="API POS Customer",
        email="api-pos-customer@example.com",
        role="customer",
        is_active=True,
    )
    user.set_password(PASSWORD)
    db.session.add(user)
    db.session.commit()
    return user


@pytest.fixture
def api_pos_variant(app_context, sample_product):
    variant = ProductVariant(
        product_id=sample_product.id,
        sku="LSH-API-POS-001",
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
        "API POS test opening stock",
    )
    db.session.commit()
    return variant


@pytest.fixture
def api_pos_payload(api_pos_variant):
    return {
        "items": [
            {
                "variant_id": api_pos_variant.id,
                "quantity": 2,
            }
        ]
    }


def csrf_headers(client):
    response = client.get("/api/auth/csrf")
    assert response.status_code == 200
    return {"X-CSRFToken": response.get_json()["csrf_token"]}


def authenticate(client, user):
    with client.session_transaction() as session:
        session["user_id"] = user.id


def pos_request(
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
        "/api/pos/orders",
        json=payload,
        headers=request_headers,
    )


def test_pos_requires_authentication(
    client,
    api_pos_payload,
):
    response = pos_request(
        client,
        api_pos_payload,
        csrf_headers(client),
    )

    assert response.status_code == 401
    assert response.get_json()["error"] == "Authentication required."


def test_pos_requires_csrf(
    client,
    api_cashier,
    api_pos_payload,
):
    authenticate(client, api_cashier)

    response = pos_request(
        client,
        api_pos_payload,
    )

    assert response.status_code == 400
    assert response.get_json()["error"] == ("CSRF token validation failed.")


def test_pos_rejects_customer_role(
    client,
    api_customer,
    api_pos_payload,
):
    authenticate(client, api_customer)

    response = pos_request(
        client,
        api_pos_payload,
        csrf_headers(client),
    )

    assert response.status_code == 403
    assert response.get_json()["error"] == (
        "You do not have permission to access this resource."
    )


@pytest.mark.parametrize("role_fixture", ["api_cashier", "api_admin"])
def test_pos_allows_staff_and_admin(
    request,
    client,
    api_pos_payload,
    role_fixture,
):
    user = request.getfixturevalue(role_fixture)
    authenticate(client, user)

    response = pos_request(
        client,
        api_pos_payload,
        csrf_headers(client),
        key=f"pos-api-{role_fixture}-key-0001",
    )

    assert response.status_code == 201
    assert response.get_json()["data"]["cashier_id"] == user.id


def test_pos_rejects_non_json_request(
    client,
    api_cashier,
):
    authenticate(client, api_cashier)

    response = client.post(
        "/api/pos/orders",
        data="not-json",
        content_type="text/plain",
        headers=csrf_headers(client),
    )

    assert response.status_code == 400
    assert response.get_json()["error"] == ("A valid JSON object is required.")


def test_pos_rejects_non_object_json(
    client,
    api_cashier,
):
    authenticate(client, api_cashier)

    response = client.post(
        "/api/pos/orders",
        json=["not", "an", "object"],
        headers=csrf_headers(client),
    )

    assert response.status_code == 400
    assert response.get_json()["error"] == ("A valid JSON object is required.")


def test_pos_creates_order_without_reserving_or_deducting_stock(
    client,
    app,
    api_cashier,
    api_pos_payload,
    api_pos_variant,
):
    authenticate(client, api_cashier)

    response = pos_request(
        client,
        api_pos_payload,
        csrf_headers(client),
    )

    assert response.status_code == 201

    data = response.get_json()["data"]
    assert data["channel"] == "POS"
    assert data["status"] == "PENDING_PAYMENT"
    assert data["currency"] == "KES"
    assert data["subtotal"] == "1700.00"
    assert data["cashier_id"] == api_cashier.id
    assert len(data["items"]) == 1

    item = data["items"][0]
    assert item["product_name"] == "Layers Mash"
    assert item["variant_id"] == api_pos_variant.id
    assert item["sku"] == "LSH-API-POS-001"
    assert item["pack_size"] == "10.000"
    assert item["unit"] == "kg"
    assert item["quantity"] == 2
    assert item["unit_price"] == "850.00"
    assert item["line_total"] == "1700.00"
    assert data["created_at"]

    with app.app_context():
        assert db.session.query(Order).count() == 1

        balance = db.session.execute(
            db.select(InventoryBalance).where(
                InventoryBalance.variant_id == api_pos_variant.id
            )
        ).scalar_one()

        assert balance.quantity_on_hand == Decimal("10.000")
        assert db.session.query(StockReservation).count() == 0

        movements = (
            db.session.execute(
                db.select(StockMovement).where(
                    StockMovement.variant_id == api_pos_variant.id
                )
            )
            .scalars()
            .all()
        )

        assert len(movements) == 1
        assert movements[0].movement_type == "RECEIPT"


def test_pos_idempotent_replay_returns_existing_order(
    client,
    app,
    api_cashier,
    api_pos_payload,
):
    authenticate(client, api_cashier)
    headers = csrf_headers(client)

    first = pos_request(
        client,
        api_pos_payload,
        headers,
    )
    second = pos_request(
        client,
        api_pos_payload,
        headers,
    )

    assert first.status_code == 201
    assert second.status_code == 200

    first_data = first.get_json()["data"]
    second_data = second.get_json()["data"]

    assert first_data["order_number"] == second_data["order_number"]

    with app.app_context():
        assert db.session.query(Order).count() == 1


def test_pos_same_idempotency_key_with_changed_cart_returns_conflict(
    client,
    api_cashier,
    api_pos_payload,
):
    authenticate(client, api_cashier)
    headers = csrf_headers(client)

    first = pos_request(
        client,
        api_pos_payload,
        headers,
    )
    assert first.status_code == 201

    changed_payload = {
        "items": [
            {
                "variant_id": api_pos_payload["items"][0]["variant_id"],
                "quantity": 3,
            }
        ]
    }

    response = pos_request(
        client,
        changed_payload,
        headers,
    )

    assert response.status_code == 409
    assert "different POS order" in response.get_json()["error"]


def test_pos_rejects_invalid_idempotency_key(
    client,
    api_cashier,
    api_pos_payload,
):
    authenticate(client, api_cashier)

    response = pos_request(
        client,
        api_pos_payload,
        csrf_headers(client),
        key="short",
    )

    assert response.status_code == 400
    assert "Idempotency-Key" in response.get_json()["error"]


def test_pos_rejects_caller_supplied_cashier_id(
    client,
    api_cashier,
    api_pos_payload,
):
    authenticate(client, api_cashier)

    payload = {
        **api_pos_payload,
        "cashier_id": 999999,
    }

    response = pos_request(
        client,
        payload,
        csrf_headers(client),
    )

    assert response.status_code == 400
    assert "only items" in response.get_json()["error"]


def test_pos_reraises_unrelated_integrity_error(
    client,
    api_cashier,
    api_pos_payload,
    monkeypatch,
):
    authenticate(client, api_cashier)

    original_error = IntegrityError(
        "INSERT INTO orders ...",
        {},
        Exception("UNIQUE constraint failed: orders.order_number"),
    )

    def raise_integrity_error(**kwargs):
        raise original_error

    monkeypatch.setattr(
        "app.routes.pos.create_pos_order",
        raise_integrity_error,
    )

    with pytest.raises(IntegrityError) as exc_info:
        pos_request(
            client,
            api_pos_payload,
            csrf_headers(client),
        )

    assert exc_info.value is original_error
