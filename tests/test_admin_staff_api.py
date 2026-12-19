from app.extensions import db
from app.models import User

PASSWORD = "SecureTestPassword123!"


def authenticate(client, user):
    with client.session_transaction() as session:
        session["user_id"] = user.id


def csrf_headers(client):
    response = client.get("/api/auth/csrf")
    assert response.status_code == 200
    return {"X-CSRFToken": response.get_json()["csrf_token"]}


def create_user(role, email):
    user = User(
        full_name=f"Test {role.title()}",
        email=email,
        phone=None,
        role=role,
        is_active=True,
    )
    user.set_password(PASSWORD)
    db.session.add(user)
    db.session.commit()
    return user


def test_staff_management_requires_admin(client, app_context):
    staff = create_user("staff", "staff-management@example.com")
    authenticate(client, staff)

    response = client.get("/api/admin/staff")

    assert response.status_code == 403


def test_staff_management_requires_authentication(client):
    response = client.get("/api/admin/staff")

    assert response.status_code == 401


def test_admin_can_list_staff(client, app_context):
    admin = create_user("admin", "staff-list-admin@example.com")
    create_user("staff", "listed-staff@example.com")
    authenticate(client, admin)

    response = client.get("/api/admin/staff")

    assert response.status_code == 200
    assert "listed-staff@example.com" in response.get_data(as_text=True)


def test_admin_can_create_staff(client, app_context):
    admin = create_user("admin", "staff-create-admin@example.com")
    authenticate(client, admin)

    response = client.post(
        "/api/admin/staff",
        json={
            "full_name": "New Shop Staff",
            "email": "new-shop-staff@example.com",
            "password": PASSWORD,
        },
        headers=csrf_headers(client),
    )

    assert response.status_code in (200, 201)

    created = db.session.execute(
        db.select(User).where(
            User.email == "new-shop-staff@example.com"
        )
    ).scalar_one()

    assert created.role == "staff"
    assert created.is_active is True


def test_staff_creation_rejects_role_escalation(client, app_context):
    admin = create_user("admin", "staff-escalation-admin@example.com")
    authenticate(client, admin)

    response = client.post(
        "/api/admin/staff",
        json={
            "full_name": "Attempted Admin",
            "email": "attempted-admin@example.com",
            "password": PASSWORD,
            "role": "admin",
        },
        headers=csrf_headers(client),
    )

    assert response.status_code == 400

    created = db.session.execute(
        db.select(User).where(
            User.email == "attempted-admin@example.com"
        )
    ).scalar_one_or_none()

    assert created is None


def test_admin_can_update_staff_name(client, app_context):
    admin = create_user("admin", "staff-update-admin@example.com")
    staff = create_user("staff", "staff-to-update@example.com")
    authenticate(client, admin)

    response = client.patch(
        f"/api/admin/staff/{staff.id}",
        json={"full_name": "Updated Staff Name"},
        headers=csrf_headers(client),
    )

    assert response.status_code == 200

    db.session.expire_all()
    updated = db.session.get(User, staff.id)
    assert updated.full_name == "Updated Staff Name"


def test_admin_cannot_deactivate_themselves(client, app_context):
    admin = create_user("admin", "self-deactivation@example.com")
    authenticate(client, admin)

    response = client.patch(
        f"/api/admin/staff/{admin.id}",
        json={"is_active": False},
        headers=csrf_headers(client),
    )

    assert response.status_code >= 400

    db.session.expire_all()
    unchanged = db.session.get(User, admin.id)
    assert unchanged.is_active is True


def test_admin_can_deactivate_another_staff_member(client, app_context):
    admin = create_user("admin", "staff-deactivation-admin@example.com")
    staff = create_user("staff", "staff-to-deactivate@example.com")
    authenticate(client, admin)

    response = client.patch(
        f"/api/admin/staff/{staff.id}",
        json={"is_active": False},
        headers=csrf_headers(client),
    )

    assert response.status_code == 200

    db.session.expire_all()
    updated = db.session.get(User, staff.id)
    assert updated.is_active is False


def test_staff_cannot_create_staff_accounts(client, app_context):
    staff = create_user("staff", "staff-create-forbidden@example.com")
    authenticate(client, staff)

    response = client.post(
        "/api/admin/staff",
        json={
            "full_name": "Unauthorized Staff",
            "email": "unauthorized-staff@example.com",
            "password": PASSWORD,
        },
        headers=csrf_headers(client),
    )

    assert response.status_code == 403


def test_staff_update_rejects_role_escalation(client, app_context):
    admin = create_user("admin", "staff-role-update-admin@example.com")
    staff = create_user("staff", "staff-role-update-target@example.com")
    authenticate(client, admin)

    response = client.patch(
        f"/api/admin/staff/{staff.id}",
        json={"role": "admin"},
        headers=csrf_headers(client),
    )

    assert response.status_code == 400

    db.session.expire_all()
    unchanged = db.session.get(User, staff.id)
    assert unchanged.role == "staff"


def test_staff_management_requires_csrf(client, app_context):
    admin = create_user("admin", "staff-csrf-admin@example.com")
    authenticate(client, admin)

    response = client.post(
        "/api/admin/staff",
        json={
            "full_name": "CSRF Test Staff",
            "email": "csrf-test-staff@example.com",
            "password": PASSWORD,
        },
    )

    assert response.status_code == 400
