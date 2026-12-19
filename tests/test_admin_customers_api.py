from decimal import Decimal

from app.extensions import db
from app.models import Order, User

PASSWORD = "SecureTestPassword123!"


def authenticate(client, user):
    with client.session_transaction() as session:
        session["user_id"] = user.id


def csrf_headers(client):
    response = client.get("/api/auth/csrf")
    assert response.status_code == 200
    return {"X-CSRFToken": response.get_json()["csrf_token"]}


def create_user(role, email, full_name=None, is_active=True):
    user = User(
        full_name=full_name or f"Test {role.title()}",
        email=email,
        role=role,
        is_active=is_active,
    )
    user.set_password(PASSWORD)
    db.session.add(user)
    db.session.commit()
    return user


def create_online_order(customer, order_number, idempotency_key):
    order = Order(
        order_number=order_number,
        channel="ONLINE",
        customer_id=customer.id,
        status="PENDING_PAYMENT",
        payment_method="MPESA",
        collection_status="AWAITING_PAYMENT",
        currency="KES",
        subtotal=Decimal("1250.00"),
        delivery_phone="0712345678",
        idempotency_key=idempotency_key,
    )
    db.session.add(order)
    db.session.commit()
    return order


def test_customer_directory_requires_authentication(client):
    response = client.get("/api/admin/customers")
    assert response.status_code == 401


def test_customer_directory_rejects_staff(client, app_context):
    staff = create_user("staff", "customer-directory-staff@example.com")
    authenticate(client, staff)

    response = client.get("/api/admin/customers")
    assert response.status_code == 403


def test_admin_customer_directory_lists_customers_only(client, app_context):
    admin = create_user("admin", "customer-directory-admin@example.com")
    customer = create_user(
        "customer",
        "directory-customer@example.com",
        full_name="Directory Customer",
    )
    create_user("staff", "directory-staff@example.com")
    authenticate(client, admin)

    response = client.get("/api/admin/customers")

    assert response.status_code == 200
    body = response.get_json()
    returned_ids = {item["id"] for item in body["data"]}

    assert customer.id in returned_ids
    assert all(item["id"] != admin.id for item in body["data"])
    assert all(item["id"] != admin.id for item in body["data"])
    assert all(item["id"] != 0 for item in body["data"])
    assert all("password_hash" not in item for item in body["data"])


def test_customer_directory_search_and_active_filter(client, app_context):
    admin = create_user("admin", "customer-search-admin@example.com")
    active = create_user(
        "customer",
        "active-farmer@example.com",
        full_name="Active Farmer",
    )
    inactive = create_user(
        "customer",
        "inactive-farmer@example.com",
        full_name="Inactive Farmer",
        is_active=False,
    )
    authenticate(client, admin)

    response = client.get(
        "/api/admin/customers?search=farmer&is_active=false"
    )

    assert response.status_code == 200
    data = response.get_json()["data"]
    assert [item["id"] for item in data] == [inactive.id]
    assert data[0]["is_active"] is False
    assert active.id not in [item["id"] for item in data]


def test_customer_directory_validates_filters_and_pagination(
    client,
    app_context,
):
    admin = create_user("admin", "customer-filter-admin@example.com")
    authenticate(client, admin)

    invalid_filter = client.get("/api/admin/customers?is_active=yes")
    invalid_page = client.get("/api/admin/customers?page=0")
    invalid_size = client.get("/api/admin/customers?per_page=101")

    assert invalid_filter.status_code == 400
    assert invalid_page.status_code == 400
    assert invalid_size.status_code == 400


def test_admin_can_view_customer_details(client, app_context):
    admin = create_user("admin", "customer-detail-admin@example.com")
    customer = create_user("customer", "customer-detail@example.com")
    create_online_order(customer, "CUS-DETAIL-001", "detail-key")
    authenticate(client, admin)

    response = client.get(f"/api/admin/customers/{customer.id}")

    assert response.status_code == 200
    data = response.get_json()["data"]
    assert data["id"] == customer.id
    assert data["online_order_count"] == 1
    assert "password_hash" not in data


def test_customer_details_returns_404_for_non_customer(client, app_context):
    admin = create_user("admin", "customer-not-found-admin@example.com")
    staff = create_user("staff", "customer-not-found-staff@example.com")
    authenticate(client, admin)

    response = client.get(f"/api/admin/customers/{staff.id}")
    assert response.status_code == 404


def test_customer_order_history_is_scoped_and_read_only(client, app_context):
    admin = create_user("admin", "customer-history-admin@example.com")
    customer = create_user("customer", "history-customer@example.com")
    other_customer = create_user(
        "customer",
        "other-history-customer@example.com",
    )

    own_order = create_online_order(
        customer,
        "CUS-HISTORY-001",
        "history-key-1",
    )
    create_online_order(
        other_customer,
        "CUS-HISTORY-002",
        "history-key-2",
    )

    authenticate(client, admin)

    response = client.get(
        f"/api/admin/customers/{customer.id}/orders"
    )

    assert response.status_code == 200
    body = response.get_json()
    assert body["pagination"]["total"] == 1
    assert [item["id"] for item in body["data"]] == [own_order.id]
    assert "payments" not in body["data"][0]
    assert "stock_reservations" not in body["data"][0]


def test_customer_order_history_rejects_non_customer(client, app_context):
    admin = create_user("admin", "customer-history-404-admin@example.com")
    staff = create_user("staff", "customer-history-404-staff@example.com")
    authenticate(client, admin)

    response = client.get(
        f"/api/admin/customers/{staff.id}/orders"
    )
    assert response.status_code == 404


def test_admin_can_deactivate_and_reactivate_customer(client, app_context):
    admin = create_user("admin", "customer-status-admin@example.com")
    customer = create_user("customer", "customer-status@example.com")
    authenticate(client, admin)

    deactivate = client.patch(
        f"/api/admin/customers/{customer.id}/status",
        json={"is_active": False},
        headers=csrf_headers(client),
    )

    assert deactivate.status_code == 200
    assert deactivate.get_json()["data"]["is_active"] is False

    db.session.expire_all()
    assert db.session.get(User, customer.id).is_active is False

    reactivate = client.patch(
        f"/api/admin/customers/{customer.id}/status",
        json={"is_active": True},
        headers=csrf_headers(client),
    )

    assert reactivate.status_code == 200
    assert reactivate.get_json()["data"]["is_active"] is True


def test_customer_status_rejects_extra_fields_and_non_boolean(
    client,
    app_context,
):
    admin = create_user("admin", "customer-status-validation-admin@example.com")
    customer = create_user("customer", "customer-status-validation@example.com")
    authenticate(client, admin)
    headers = csrf_headers(client)

    extra_field = client.patch(
        f"/api/admin/customers/{customer.id}/status",
        json={"is_active": False, "role": "admin"},
        headers=headers,
    )
    non_boolean = client.patch(
        f"/api/admin/customers/{customer.id}/status",
        json={"is_active": "false"},
        headers=headers,
    )

    assert extra_field.status_code == 400
    assert non_boolean.status_code == 400

    db.session.expire_all()
    unchanged = db.session.get(User, customer.id)
    assert unchanged.is_active is True
    assert unchanged.role == "customer"


def test_customer_status_requires_csrf(client, app_context):
    admin = create_user("admin", "customer-status-csrf-admin@example.com")
    customer = create_user("customer", "customer-status-csrf@example.com")
    authenticate(client, admin)

    response = client.patch(
        f"/api/admin/customers/{customer.id}/status",
        json={"is_active": False},
    )

    assert response.status_code == 400
