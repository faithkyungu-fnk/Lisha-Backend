from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.extensions import db
from app.models import Order, StockReservation


def authenticate(client, user):
    with client.session_transaction() as session:
        session["user_id"] = user.id


def create_online_order(customer, suffix):
    order = Order(
        order_number=f"TEST-POS-CATALOGUE-{suffix}",
        channel="ONLINE",
        customer_id=customer.id,
        status="PENDING_PAYMENT",
        payment_method="MPESA",
        collection_status="AWAITING_PAYMENT",
        currency="KES",
        subtotal=Decimal("850.00"),
        delivery_phone="+254712345678",
        idempotency_key=f"pos-catalogue-test-{suffix}",
    )
    db.session.add(order)
    db.session.flush()
    return order


def get_catalogue(client):
    return client.get("/api/pos/catalogue")


def test_pos_catalogue_requires_authentication(client, api_pos_variant):
    response = get_catalogue(client)

    assert response.status_code == 401
    assert response.get_json()["error"] == "Authentication required."


def test_pos_catalogue_rejects_customer_role(
    client,
    api_customer,
    api_pos_variant,
):
    authenticate(client, api_customer)

    response = get_catalogue(client)

    assert response.status_code == 403


@pytest.mark.parametrize("role_fixture", ["api_cashier", "api_admin"])
def test_pos_catalogue_allows_staff_and_admin(
    request,
    client,
    api_pos_variant,
    role_fixture,
):
    user = request.getfixturevalue(role_fixture)
    authenticate(client, user)

    response = get_catalogue(client)

    assert response.status_code == 200
    payload = response.get_json()
    assert payload["pagination"]["total"] == 1
    assert len(payload["data"]) == 1

    product = payload["data"][0]
    assert product["name"] == "Layers Mash"
    assert product["category"]["slug"] == "poultry-feed"

    variant = product["variants"][0]
    assert variant["id"] == api_pos_variant.id
    assert variant["sku"] == "LSH-API-POS-001"
    assert variant["selling_price"] == "850.00"
    assert variant["available_quantity"] == "10.000"
    assert variant["in_stock"] is True


@pytest.mark.parametrize(
    ("status", "expires_in_minutes", "expected_available"),
    [
        ("RESERVED", 10, "7.000"),
        ("RESERVED", -10, "10.000"),
        ("RELEASED", 10, "10.000"),
        ("CONSUMED", 10, "10.000"),
        ("EXPIRED", 10, "10.000"),
    ],
)
def test_pos_catalogue_subtracts_only_active_unexpired_reservations(
    client,
    api_cashier,
    api_customer,
    api_pos_variant,
    status,
    expires_in_minutes,
    expected_available,
):
    authenticate(client, api_cashier)

    order = create_online_order(api_customer, f"{status}-{expires_in_minutes}")
    reservation = StockReservation(
        order_id=order.id,
        variant_id=api_pos_variant.id,
        quantity=3,
        status=status,
        expires_at=datetime.now(UTC) + timedelta(minutes=expires_in_minutes),
    )
    db.session.add(reservation)
    db.session.commit()

    response = get_catalogue(client)

    assert response.status_code == 200
    variant = response.get_json()["data"][0]["variants"][0]
    assert variant["available_quantity"] == expected_available
    assert variant["in_stock"] is True


def test_pos_catalogue_search_matches_product_name_brand_and_sku(
    client,
    api_cashier,
    api_pos_variant,
):
    authenticate(client, api_cashier)

    for term in ("Layers", "Demo Brand", "LSH-API-POS-001"):
        response = client.get(
            "/api/pos/catalogue",
            query_string={"search": term},
        )
        assert response.status_code == 200
        assert response.get_json()["pagination"]["total"] == 1

    response = client.get(
        "/api/pos/catalogue",
        query_string={"search": "no-such-product"},
    )
    assert response.status_code == 200
    assert response.get_json()["data"] == []
    assert response.get_json()["pagination"]["total"] == 0


def test_pos_catalogue_category_filter(client, api_cashier, api_pos_variant):
    authenticate(client, api_cashier)

    response = client.get(
        "/api/pos/catalogue",
        query_string={"category": "poultry-feed"},
    )

    assert response.status_code == 200
    assert response.get_json()["pagination"]["total"] == 1

    response = client.get(
        "/api/pos/catalogue",
        query_string={"category": "non-existent-category"},
    )

    assert response.status_code == 200
    assert response.get_json()["data"] == []
    assert response.get_json()["pagination"]["total"] == 0


def test_pos_catalogue_excludes_inactive_products_and_variants(
    client,
    api_cashier,
    api_pos_variant,
):
    authenticate(client, api_cashier)

    api_pos_variant.is_active = False
    db.session.commit()

    response = get_catalogue(client)

    assert response.status_code == 200
    assert response.get_json()["data"] == []
    assert response.get_json()["pagination"]["total"] == 0


@pytest.mark.parametrize(
    ("query", "expected_status"),
    [
        ({"page": "0"}, 400),
        ({"page": "abc"}, 400),
        ({"per_page": "0"}, 400),
        ({"per_page": "101"}, 400),
        ({"search": "x" * 101}, 400),
        ({"category": "x" * 121}, 400),
    ],
)
def test_pos_catalogue_validates_query_parameters(
    client,
    api_cashier,
    api_pos_variant,
    query,
    expected_status,
):
    authenticate(client, api_cashier)

    response = client.get(
        "/api/pos/catalogue",
        query_string=query,
    )

    assert response.status_code == expected_status
