from decimal import Decimal

import pytest

from app.extensions import db
from app.models import Order, User

PASSWORD = "SecureTestPassword123!"


@pytest.fixture
def customer_api_setup(app_context):
    customer = User(
        full_name="Customer One",
        email="customer-one@example.com",
        phone="+254712345671",
        role="customer",
        is_active=True,
    )
    other_customer = User(
        full_name="Customer Two",
        email="customer-two@example.com",
        phone="+254712345672",
        role="customer",
        is_active=True,
    )
    staff = User(
        full_name="Shop Staff",
        email="customer-api-staff@example.com",
        phone="+254712345673",
        role="staff",
        is_active=True,
    )

    for user in (customer, other_customer, staff):
        user.set_password(PASSWORD)

    db.session.add_all([customer, other_customer, staff])
    db.session.flush()

    def make_order(number, owner):
        order = Order(
            order_number=number,
            channel="ONLINE",
            status="PENDING_PAYMENT",
            payment_method="UNSELECTED",
            collection_status="AWAITING_PAYMENT",
            currency="KES",
            subtotal=Decimal("1500.00"),
            customer_id=owner.id,
            delivery_phone=owner.phone,
            idempotency_key=f"customer-api-{number}",
        )
        db.session.add(order)
        db.session.flush()
        return order

    own_order = make_order("CUS-OWN-001", customer)
    other_order = make_order("CUS-OTHER-001", other_customer)

    db.session.commit()

    return {
        "customer": customer,
        "other_customer": other_customer,
        "staff": staff,
        "own_order": own_order,
        "other_order": other_order,
    }


def authenticate(client, user):
    with client.session_transaction() as session:
        session["user_id"] = user.id


def csrf_headers(client):
    response = client.get("/api/auth/csrf")
    assert response.status_code == 200
    token = response.get_json()["csrf_token"]
    return {"X-CSRFToken": token}


def test_customer_orders_require_authentication(client):
    response = client.get("/api/customer/orders")

    assert response.status_code == 401


def test_staff_cannot_access_customer_order_history(
    client,
    customer_api_setup,
):
    authenticate(client, customer_api_setup["staff"])

    response = client.get("/api/customer/orders")

    assert response.status_code == 403


def test_customer_order_history_only_contains_their_orders(
    client,
    customer_api_setup,
):
    authenticate(client, customer_api_setup["customer"])

    response = client.get("/api/customer/orders")

    assert response.status_code == 200

    body = response.get_data(as_text=True)
    assert "CUS-OWN-001" in body
    assert "CUS-OTHER-001" not in body


def test_customer_cannot_view_another_customers_order(
    client,
    customer_api_setup,
):
    authenticate(client, customer_api_setup["customer"])

    response = client.get(
        f"/api/customer/orders/{customer_api_setup['other_order'].id}"
    )

    assert response.status_code == 404


def test_customer_can_view_their_own_order(
    client,
    customer_api_setup,
):
    authenticate(client, customer_api_setup["customer"])

    response = client.get(
        f"/api/customer/orders/{customer_api_setup['own_order'].id}"
    )

    assert response.status_code == 200
    assert "CUS-OWN-001" in response.get_data(as_text=True)


def test_customer_profile_update_requires_authentication(client):
    response = client.patch(
        "/api/customer/profile",
        json={"full_name": "Updated Customer"},
        headers=csrf_headers(client),
    )

    assert response.status_code == 401


def test_customer_can_update_their_profile(
    client,
    customer_api_setup,
):
    customer = customer_api_setup["customer"]
    authenticate(client, customer)

    response = client.patch(
        "/api/customer/profile",
        json={"full_name": "Updated Customer Name"},
        headers=csrf_headers(client),
    )

    assert response.status_code == 200

    db.session.expire_all()
    updated = db.session.get(User, customer.id)

    assert updated.full_name == "Updated Customer Name"


def test_customer_cannot_update_another_users_profile(
    client,
    customer_api_setup,
):
    authenticate(client, customer_api_setup["staff"])

    response = client.patch(
        "/api/customer/profile",
        json={"full_name": "Unauthorized Change"},
        headers=csrf_headers(client),
    )

    assert response.status_code == 403


def test_customer_profile_update_rejects_unknown_fields(
    client,
    customer_api_setup,
):
    customer = customer_api_setup["customer"]
    authenticate(client, customer)

    response = client.patch(
        "/api/customer/profile",
        json={"role": "admin"},
        headers=csrf_headers(client),
    )

    assert response.status_code == 400

    db.session.expire_all()
    updated = db.session.get(User, customer.id)

    assert updated.role == "customer"


def test_customer_profile_update_requires_csrf(client, customer_api_setup):
    authenticate(client, customer_api_setup["customer"])

    response = client.patch(
        "/api/customer/profile",
        json={"full_name": "Updated Without CSRF"},
    )

    assert response.status_code == 400
