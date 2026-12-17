import pytest
from flask import Blueprint, jsonify

from app.extensions import db
from app.models import User
from app.utils.authorization import roles_required


@pytest.fixture
def authorization_client(app, client):
    """Register temporary endpoints protected by the real role decorator."""
    blueprint = Blueprint("authorization_tests", __name__)

    @blueprint.get("/test/customer")
    @roles_required("customer")
    def customer_endpoint():
        return jsonify({"access": "customer"}), 200

    @blueprint.get("/test/staff")
    @roles_required("staff")
    def staff_endpoint():
        return jsonify({"access": "staff"}), 200

    @blueprint.get("/test/admin")
    @roles_required("admin")
    def admin_endpoint():
        return jsonify({"access": "admin"}), 200

    @blueprint.get("/test/staff-or-admin")
    @roles_required("staff", "admin")
    def staff_or_admin_endpoint():
        return jsonify({"access": "staff-or-admin"}), 200

    app.register_blueprint(blueprint)

    return client


def create_authorization_user(app, role, is_active=True):
    """Create a database-backed user for authorization tests."""
    user = User(
        full_name=f"Test {role.title()}",
        email=f"{role}@example.com",
        role=role,
        is_active=is_active,
    )
    user.set_password("SecureTestPassword123!")

    with app.app_context():
        db.session.add(user)
        db.session.commit()
        return user.id


def authenticate_client(client, user_id):
    """Establish the same user_id session key used by the auth system."""
    with client.session_transaction() as current_session:
        current_session["user_id"] = user_id


def test_unauthenticated_user_cannot_access_protected_endpoints(
    authorization_client,
):
    for endpoint in (
        "/test/customer",
        "/test/staff",
        "/test/admin",
        "/test/staff-or-admin",
    ):
        response = authorization_client.get(endpoint)

        assert response.status_code == 401
        assert response.get_json()["error"] == "Authentication required."


@pytest.mark.parametrize(
    ("role", "endpoint", "expected_status"),
    [
        ("customer", "/test/customer", 200),
        ("customer", "/test/staff", 403),
        ("customer", "/test/admin", 403),
        ("customer", "/test/staff-or-admin", 403),
        ("staff", "/test/customer", 403),
        ("staff", "/test/staff", 200),
        ("staff", "/test/admin", 403),
        ("staff", "/test/staff-or-admin", 200),
        ("admin", "/test/customer", 403),
        ("admin", "/test/staff", 403),
        ("admin", "/test/admin", 200),
        ("admin", "/test/staff-or-admin", 200),
    ],
)
def test_role_permissions(
    app,
    authorization_client,
    role,
    endpoint,
    expected_status,
):
    user_id = create_authorization_user(app, role)
    authenticate_client(authorization_client, user_id)

    response = authorization_client.get(endpoint)

    assert response.status_code == expected_status

    if expected_status == 403:
        assert response.get_json()["error"] == (
            "You do not have permission to access this resource."
        )


def test_deactivated_user_loses_access_to_existing_session(
    app,
    authorization_client,
):
    user_id = create_authorization_user(app, "admin")
    authenticate_client(authorization_client, user_id)

    with app.app_context():
        user = db.session.get(User, user_id)
        user.is_active = False
        db.session.commit()

    response = authorization_client.get("/test/admin")

    assert response.status_code == 401
    assert response.get_json()["error"] == "Authentication required."

    # The invalid session must remain unauthenticated.
    second_response = authorization_client.get("/test/admin")
    assert second_response.status_code == 401
