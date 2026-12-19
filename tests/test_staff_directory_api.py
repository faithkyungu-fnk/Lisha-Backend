from app.extensions import db
from app.models import User

PASSWORD = "SecureTestPassword123!"


def authenticate(client, user):
    with client.session_transaction() as session:
        session["user_id"] = user.id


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


def test_staff_directory_requires_authentication(client):
    response = client.get("/api/staff/directory")

    assert response.status_code == 401


def test_customer_cannot_access_staff_directory(client, app_context):
    customer = create_user(
        "customer",
        "staff-directory-customer@example.com",
    )
    authenticate(client, customer)

    response = client.get("/api/staff/directory")

    assert response.status_code == 403


def test_staff_can_access_active_staff_directory(client, app_context):
    actor = create_user(
        "staff",
        "staff-directory-actor@example.com",
        full_name="Current Staff",
    )
    other_staff = create_user(
        "staff",
        "staff-directory-other@example.com",
        full_name="Other Staff",
    )
    authenticate(client, actor)

    response = client.get("/api/staff/directory")

    assert response.status_code == 200

    data = response.get_json()["data"]
    returned_ids = {item["id"] for item in data}

    assert actor.id in returned_ids
    assert other_staff.id in returned_ids


def test_admin_can_access_active_staff_directory(client, app_context):
    admin = create_user(
        "admin",
        "staff-directory-admin@example.com",
    )
    staff = create_user(
        "staff",
        "staff-directory-admin-visible@example.com",
    )
    authenticate(client, admin)

    response = client.get("/api/staff/directory")

    assert response.status_code == 200
    returned_ids = {
        item["id"] for item in response.get_json()["data"]
    }

    assert staff.id in returned_ids
    assert admin.id not in returned_ids


def test_directory_excludes_inactive_staff_and_customers(
    client,
    app_context,
):
    actor = create_user(
        "staff",
        "staff-directory-filter-actor@example.com",
    )
    inactive_staff = create_user(
        "staff",
        "staff-directory-inactive@example.com",
        is_active=False,
    )
    customer = create_user(
        "customer",
        "staff-directory-filter-customer@example.com",
    )
    authenticate(client, actor)

    response = client.get("/api/staff/directory")

    assert response.status_code == 200

    returned_ids = {
        item["id"] for item in response.get_json()["data"]
    }

    assert actor.id in returned_ids
    assert inactive_staff.id not in returned_ids
    assert customer.id not in returned_ids


def test_directory_returns_only_assignment_fields(client, app_context):
    staff = create_user(
        "staff",
        "staff-directory-fields@example.com",
        full_name="Directory Fields",
    )
    authenticate(client, staff)

    response = client.get("/api/staff/directory")

    assert response.status_code == 200

    item = next(
        entry
        for entry in response.get_json()["data"]
        if entry["id"] == staff.id
    )

    assert set(item) == {
        "id",
        "full_name",
        "email",
        "phone",
    }
    assert "password_hash" not in item
    assert "is_active" not in item
    assert "role" not in item
