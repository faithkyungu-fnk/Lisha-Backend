from decimal import Decimal

import pytest

from app.extensions import db
from app.models import Order, Payment, User

PASSWORD = "SecureTestPassword123!"


@pytest.fixture
def staff_api_setup(app_context):
    staff = User(
        full_name="Staff API User",
        email="staff-api-orders@example.com",
        role="staff",
        is_active=True,
    )
    other_staff = User(
        full_name="Other Staff API User",
        email="other-staff-api-orders@example.com",
        role="staff",
        is_active=True,
    )
    admin = User(
        full_name="Admin API User",
        email="admin-api-orders@example.com",
        role="admin",
        is_active=True,
    )
    customer = User(
        full_name="Customer API User",
        email="customer-api-orders@example.com",
        role="customer",
        is_active=True,
    )

    for user in (staff, other_staff, admin, customer):
        user.set_password(PASSWORD)

    db.session.add_all([staff, other_staff, admin, customer])
    db.session.flush()

    def make_order(
        number,
        channel,
        status,
        payment_method,
        collection_status,
        cashier=None,
        customer=None,
    ):
        order = Order(
            order_number=number,
            channel=channel,
            status=status,
            payment_method=payment_method,
            collection_status=collection_status,
            currency="KES",
            subtotal=Decimal("1000.00"),
            cashier_id=cashier.id if cashier else None,
            customer_id=customer.id if customer else None,
            delivery_phone="+254712345678" if customer else None,
            idempotency_key=f"staff-api-{number}",
        )
        db.session.add(order)
        db.session.flush()
        return order

    own_pos = make_order(
        "API-STAFF-OWN-POS",
        "POS",
        "PENDING_PAYMENT",
        "UNSELECTED",
        "NOT_APPLICABLE",
        cashier=staff,
    )
    other_pos = make_order(
        "API-STAFF-OTHER-POS",
        "POS",
        "PENDING_PAYMENT",
        "UNSELECTED",
        "NOT_APPLICABLE",
        cashier=other_staff,
    )
    waiting_online = make_order(
        "API-STAFF-WAITING",
        "ONLINE",
        "PENDING_PAYMENT",
        "MPESA",
        "AWAITING_PAYMENT",
        customer=customer,
    )
    ready_online = make_order(
        "API-STAFF-READY",
        "ONLINE",
        "PAID",
        "MPESA",
        "READY_FOR_COLLECTION",
        customer=customer,
    )

    db.session.commit()

    return {
        "staff": staff,
        "other_staff": other_staff,
        "admin": admin,
        "customer": customer,
        "own_pos": own_pos,
        "other_pos": other_pos,
        "waiting_online": waiting_online,
        "ready_online": ready_online,
    }


def authenticate(client, user):
    with client.session_transaction() as session:
        session["user_id"] = user.id


def csrf_headers(client):
    response = client.get("/api/auth/csrf")
    assert response.status_code == 200
    return {"X-CSRFToken": response.get_json()["csrf_token"]}


def test_staff_orders_requires_authentication(client):
    response = client.get("/api/staff/orders")

    assert response.status_code == 401


def test_customer_cannot_access_staff_orders(
    client,
    staff_api_setup,
):
    authenticate(client, staff_api_setup["customer"])

    response = client.get(
        "/api/staff/orders",
        headers=csrf_headers(client),
    )

    assert response.status_code == 403


def test_staff_can_list_only_visible_orders(
    client,
    staff_api_setup,
):
    setup = staff_api_setup
    authenticate(client, setup["staff"])

    response = client.get(
        "/api/staff/orders",
        headers=csrf_headers(client),
    )

    assert response.status_code == 200
    numbers = {
        item["order_number"]
        for item in response.get_json()["data"]
    }

    assert numbers == {
        "API-STAFF-OWN-POS",
        "API-STAFF-READY",
    }


def test_staff_cannot_get_another_cashiers_pos_order(
    client,
    staff_api_setup,
):
    setup = staff_api_setup
    authenticate(client, setup["staff"])

    response = client.get(
        f"/api/staff/orders/{setup['other_pos'].id}",
        headers=csrf_headers(client),
    )

    assert response.status_code == 404


def test_staff_cannot_get_online_order_awaiting_payment(
    client,
    staff_api_setup,
):
    setup = staff_api_setup
    authenticate(client, setup["staff"])

    response = client.get(
        f"/api/staff/orders/{setup['waiting_online'].id}",
        headers=csrf_headers(client),
    )

    assert response.status_code == 404


def test_staff_can_get_ready_online_order(
    client,
    staff_api_setup,
):
    setup = staff_api_setup
    authenticate(client, setup["staff"])

    response = client.get(
        f"/api/staff/orders/{setup['ready_online'].id}",
        headers=csrf_headers(client),
    )

    assert response.status_code == 200
    data = response.get_json()["data"]

    assert data["order_number"] == "API-STAFF-READY"
    assert data["collection_status"] == "READY_FOR_COLLECTION"


def test_staff_can_collect_ready_online_order(
    client,
    staff_api_setup,
):
    setup = staff_api_setup
    authenticate(client, setup["staff"])

    response = client.patch(
        f"/api/staff/orders/{setup['ready_online'].id}/collection",
        json={},
        headers=csrf_headers(client),
    )

    assert response.status_code == 200
    data = response.get_json()["data"]

    assert data["collection_status"] == "COLLECTED"
    assert data["collected_by"]["id"] == setup["staff"].id


def test_staff_cannot_collect_unpaid_online_order(
    client,
    staff_api_setup,
):
    setup = staff_api_setup
    authenticate(client, setup["staff"])

    response = client.patch(
        f"/api/staff/orders/{setup['waiting_online'].id}/collection",
        json={},
        headers=csrf_headers(client),
    )

    assert response.status_code == 409


def test_admin_can_list_all_orders_through_staff_api(
    client,
    staff_api_setup,
):
    setup = staff_api_setup
    authenticate(client, setup["admin"])

    response = client.get(
        "/api/staff/orders",
        headers=csrf_headers(client),
    )

    assert response.status_code == 200
    assert response.get_json()["pagination"]["total"] == 4


def test_staff_collection_route_requires_csrf(
    client,
    staff_api_setup,
):
    setup = staff_api_setup
    authenticate(client, setup["staff"])

    response = client.patch(
        f"/api/staff/orders/{setup['ready_online'].id}/collection",
        json={},
    )

    assert response.status_code == 400


def test_staff_cannot_use_admin_collection_route(
    client,
    staff_api_setup,
):
    setup = staff_api_setup
    authenticate(client, setup["staff"])

    response = client.patch(
        f"/api/admin/orders/{setup['ready_online'].id}/collection",
        json={},
        headers=csrf_headers(client),
    )

    assert response.status_code == 403



def test_staff_can_change_unpaid_pos_payment_method(
    client,
    staff_api_setup,
):
    setup = staff_api_setup
    authenticate(client, setup["staff"])

    response = client.patch(
        f"/api/staff/orders/{setup['own_pos'].id}",
        json={"payment_method": "CASH"},
        headers=csrf_headers(client),
    )

    assert response.status_code == 200
    assert response.get_json()["data"]["payment_method"] == "CASH"

    db.session.refresh(setup["own_pos"])
    assert setup["own_pos"].payment_method == "CASH"
    assert db.session.query(Payment).filter_by(
        order_id=setup["own_pos"].id
    ).count() == 0


def test_staff_cannot_change_payment_method_with_existing_payment(
    client,
    staff_api_setup,
):
    setup = staff_api_setup
    order = setup["own_pos"]

    payment = Payment(
        order_id=order.id,
        idempotency_key="failed-attempt-staff-api-test",
        method="MPESA",
        provider="MPESA",
        status="FAILED",
        amount=Decimal("1000.00"),
        phone_number="+254712345678",
    )
    db.session.add(payment)
    db.session.commit()

    authenticate(client, setup["staff"])

    response = client.patch(
        f"/api/staff/orders/{order.id}",
        json={"payment_method": "CASH"},
        headers=csrf_headers(client),
    )

    assert response.status_code == 409

    db.session.refresh(order)
    db.session.refresh(payment)
    assert order.payment_method == "UNSELECTED"
    assert payment.method == "MPESA"
    assert payment.status == "FAILED"


def test_staff_cannot_update_another_cashiers_order(
    client,
    staff_api_setup,
):
    setup = staff_api_setup
    authenticate(client, setup["staff"])

    response = client.patch(
        f"/api/staff/orders/{setup['other_pos'].id}",
        json={"payment_method": "CASH"},
        headers=csrf_headers(client),
    )

    assert response.status_code == 404


def test_staff_cannot_change_online_order_payment_method(
    client,
    staff_api_setup,
):
    setup = staff_api_setup
    authenticate(client, setup["staff"])

    response = client.patch(
        f"/api/staff/orders/{setup['ready_online'].id}",
        json={"payment_method": "CASH"},
        headers=csrf_headers(client),
    )

    assert response.status_code == 409


@pytest.mark.parametrize(
    "payload",
    [
        {"status": "PAID"},
        {"collection_status": "COLLECTED"},
        {"method": "CASH"},
        {"payment_method": "CASH", "status": "PAID"},
        {},
    ],
)
def test_staff_order_update_rejects_protected_or_unknown_fields(
    client,
    staff_api_setup,
    payload,
):
    setup = staff_api_setup
    authenticate(client, setup["staff"])

    response = client.patch(
        f"/api/staff/orders/{setup['own_pos'].id}",
        json=payload,
        headers=csrf_headers(client),
    )

    assert response.status_code == 400


def test_staff_order_update_requires_csrf(
    client,
    staff_api_setup,
):
    setup = staff_api_setup
    authenticate(client, setup["staff"])

    response = client.patch(
        f"/api/staff/orders/{setup['own_pos'].id}",
        json={"payment_method": "CASH"},
    )

    assert response.status_code == 400


def test_customer_cannot_update_staff_order(
    client,
    staff_api_setup,
):
    setup = staff_api_setup
    authenticate(client, setup["customer"])

    response = client.patch(
        f"/api/staff/orders/{setup['own_pos'].id}",
        json={"payment_method": "CASH"},
        headers=csrf_headers(client),
    )

    assert response.status_code == 403
