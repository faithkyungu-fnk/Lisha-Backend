import time
from types import SimpleNamespace

from app.extensions import db
from app.models import User

PASSWORD = "SecureTestPassword123!"


def get_csrf_headers(client):
    response = client.get("/api/auth/csrf")

    assert response.status_code == 200
    token = response.get_json()["csrf_token"]

    return {"X-CSRFToken": token}


def register_customer(client, **overrides):
    payload = {
        "full_name": "Test Customer",
        "email": "customer@example.com",
        "password": PASSWORD,
    }
    payload.update(overrides)

    return client.post(
        "/api/auth/register",
        json=payload,
        headers=get_csrf_headers(client),
    )


def create_user(app, **overrides):
    values = {
        "full_name": "Test Customer",
        "email": "customer@example.com",
        "role": "customer",
        "is_active": True,
    }
    values.update(overrides)

    user = User(**values)
    user.set_password(PASSWORD)

    with app.app_context():
        db.session.add(user)
        db.session.commit()
        user_id = user.id

    return user_id


def test_csrf_endpoint_returns_token(client):
    response = client.get("/api/auth/csrf")

    assert response.status_code == 200
    assert isinstance(response.get_json()["csrf_token"], str)
    assert response.get_json()["csrf_token"]


def test_registration_requires_csrf(client):
    response = client.post(
        "/api/auth/register",
        json={
            "full_name": "Test Customer",
            "email": "customer@example.com",
            "password": PASSWORD,
        },
    )

    assert response.status_code == 400
    assert response.is_json
    assert response.get_json()["error"] == (
        "CSRF token validation failed."
    )


def test_registration_rejects_invalid_csrf_token(client):
    response = client.post(
        "/api/auth/register",
        json={
            "full_name": "Test Customer",
            "email": "customer@example.com",
            "password": PASSWORD,
        },
        headers={"X-CSRFToken": "invalid-token"},
    )

    assert response.status_code == 400
    assert response.is_json
    assert response.get_json()["error"] == (
        "CSRF token validation failed."
    )


def test_registration_accepts_valid_csrf_from_frontend_referrer(client):
    backend_url = "https://lisha-backend.vercel.app"
    frontend_origin = (
        "https://lisha-frontend-f88mbag99-faith-f765.vercel.app"
    )

    csrf_response = client.get(
        "/api/auth/csrf",
        base_url=backend_url,
    )
    assert csrf_response.status_code == 200

    token = csrf_response.get_json()["csrf_token"]

    response = client.post(
        "/api/auth/register",
        base_url=backend_url,
        json={
            "full_name": "Cross Origin Customer",
            "email": "cross-origin@example.com",
            "password": PASSWORD,
        },
        headers={
            "X-CSRFToken": token,
            "Referer": f"{frontend_origin}/signup",
        },
    )

    assert response.status_code == 201


def test_registration_creates_customer(client, app):
    response = register_customer(client)

    assert response.status_code == 201

    data = response.get_json()["data"]

    assert data["full_name"] == "Test Customer"
    assert data["email"] == "customer@example.com"
    assert data["role"] == "customer"
    assert data["is_active"] is True
    assert "password_hash" not in data

    with app.app_context():
        user = db.session.query(User).filter_by(
            email="customer@example.com"
        ).one()

        assert user.check_password(PASSWORD)


def test_registration_cannot_assign_admin_role(client, app):
    response = register_customer(client, role="admin")

    assert response.status_code == 201
    assert response.get_json()["data"]["role"] == "customer"

    with app.app_context():
        user = db.session.query(User).filter_by(
            email="customer@example.com"
        ).one()

        assert user.role == "customer"


def test_registration_normalizes_email(client):
    response = register_customer(
        client,
        email="  CUSTOMER@EXAMPLE.COM  ",
    )

    assert response.status_code == 201
    assert response.get_json()["data"]["email"] == "customer@example.com"


def test_registration_normalizes_international_phone(client):
    response = register_customer(
        client,
        email=None,
        phone="+1 415 555 2671",
    )

    assert response.status_code == 201
    assert response.get_json()["data"]["phone"] == "+14155552671"


def test_registration_normalizes_kenyan_local_phone(client):
    response = register_customer(
        client,
        email=None,
        phone="0712 345 678",
    )

    assert response.status_code == 201
    assert response.get_json()["data"]["phone"] == "+254712345678"


def test_registration_rejects_invalid_phone(client):
    response = register_customer(
        client,
        email=None,
        phone="123",
    )

    assert response.status_code == 400
    assert response.get_json()["error"] == "Invalid phone number."


def test_registration_rejects_missing_contact_details(client):
    response = client.post(
        "/api/auth/register",
        json={
            "full_name": "Test Customer",
            "password": PASSWORD,
        },
        headers=get_csrf_headers(client),
    )

    assert response.status_code == 400


def test_registration_rejects_short_password(client):
    response = client.post(
        "/api/auth/register",
        json={
            "full_name": "Test Customer",
            "email": "customer@example.com",
            "password": "short",
        },
        headers=get_csrf_headers(client),
    )

    assert response.status_code == 400


def test_duplicate_registration_returns_conflict(client):
    first_response = register_customer(client)

    assert first_response.status_code == 201

    second_response = register_customer(client)

    assert second_response.status_code == 409
    assert "password_hash" not in second_response.get_json()


def test_login_requires_csrf(client):
    response = client.post(
        "/api/auth/login",
        json={
            "identifier": "customer@example.com",
            "password": PASSWORD,
        },
    )

    assert response.status_code == 400


def test_login_rejects_invalid_password(client, app):
    create_user(app)

    response = client.post(
        "/api/auth/login",
        json={
            "identifier": "customer@example.com",
            "password": "IncorrectPassword123!",
        },
        headers=get_csrf_headers(client),
    )

    assert response.status_code == 401
    assert response.get_json()["error"] == "Invalid credentials."


def test_login_rejects_unknown_user(client):
    response = client.post(
        "/api/auth/login",
        json={
            "identifier": "unknown@example.com",
            "password": PASSWORD,
        },
        headers=get_csrf_headers(client),
    )

    assert response.status_code == 401
    assert response.get_json()["error"] == "Invalid credentials."


def test_unknown_user_performs_dummy_password_verification(
    client,
    monkeypatch,
):
    from app.services import auth_service

    calls = []
    original_check = auth_service.check_password_hash

    def tracked_check(password_hash, password):
        calls.append(password_hash)
        return original_check(password_hash, password)

    monkeypatch.setattr(
        auth_service,
        "check_password_hash",
        tracked_check,
    )

    response = client.post(
        "/api/auth/login",
        json={
            "identifier": "unknown@example.com",
            "password": PASSWORD,
        },
        headers=get_csrf_headers(client),
    )

    assert response.status_code == 401
    assert len(calls) == 1
    assert calls[0] == auth_service._DUMMY_PASSWORD_HASH


def test_login_rejects_inactive_user(client, app):
    create_user(app, is_active=False)

    response = client.post(
        "/api/auth/login",
        json={
            "identifier": "customer@example.com",
            "password": PASSWORD,
        },
        headers=get_csrf_headers(client),
    )

    assert response.status_code == 401


def test_inactive_user_still_verifies_password(
    client,
    app,
    monkeypatch,
):
    create_user(app, is_active=False)

    calls = []
    original_check = User.check_password

    def tracked_check(user, password):
        calls.append(user.id)
        return original_check(user, password)

    monkeypatch.setattr(User, "check_password", tracked_check)

    response = client.post(
        "/api/auth/login",
        json={
            "identifier": "customer@example.com",
            "password": PASSWORD,
        },
        headers=get_csrf_headers(client),
    )

    assert response.status_code == 401
    assert len(calls) == 1


def test_successful_login_rotates_session_id(client, app):
    create_user(app)

    get_csrf_headers(client)

    with client.session_transaction() as current_session:
        old_sid = current_session.sid

    response = client.post(
        "/api/auth/login",
        json={
            "identifier": "customer@example.com",
            "password": PASSWORD,
        },
        headers=get_csrf_headers(client),
    )

    assert response.status_code == 200

    with client.session_transaction() as current_session:
        new_sid = current_session.sid

    assert new_sid != old_sid
    assert client.get("/api/auth/me").status_code == 200


def test_login_response_does_not_expose_password_hash(client, app):
    create_user(app)

    response = client.post(
        "/api/auth/login",
        json={
            "identifier": "customer@example.com",
            "password": PASSWORD,
        },
        headers=get_csrf_headers(client),
    )

    assert response.status_code == 200
    assert "password_hash" not in response.get_json()["data"]


def test_me_requires_authentication(client):
    response = client.get("/api/auth/me")

    assert response.status_code == 401


def test_me_returns_authenticated_user(client, app):
    create_user(app)

    login_response = client.post(
        "/api/auth/login",
        json={
            "identifier": "customer@example.com",
            "password": PASSWORD,
        },
        headers=get_csrf_headers(client),
    )

    assert login_response.status_code == 200

    response = client.get("/api/auth/me")

    assert response.status_code == 200
    assert response.get_json()["data"]["email"] == "customer@example.com"


def test_inactive_user_loses_access_to_existing_session(client, app):
    user_id = create_user(app)

    login_response = client.post(
        "/api/auth/login",
        json={
            "identifier": "customer@example.com",
            "password": PASSWORD,
        },
        headers=get_csrf_headers(client),
    )

    assert login_response.status_code == 200

    with app.app_context():
        user = db.session.get(User, user_id)
        user.is_active = False
        db.session.commit()

    response = client.get("/api/auth/me")

    assert response.status_code == 401
    assert client.get("/api/auth/me").status_code == 401


def test_logout_requires_csrf(client):
    response = client.post("/api/auth/logout")

    assert response.status_code == 400


def test_logout_invalidates_session(client, app):
    create_user(app)

    login_response = client.post(
        "/api/auth/login",
        json={
            "identifier": "customer@example.com",
            "password": PASSWORD,
        },
        headers=get_csrf_headers(client),
    )

    assert login_response.status_code == 200
    assert client.get("/api/auth/me").status_code == 200

    logout_response = client.post(
        "/api/auth/logout",
        headers=get_csrf_headers(client),
    )

    assert logout_response.status_code == 200, (
        logout_response.get_data(as_text=True)
    )
    assert client.get("/api/auth/me").status_code == 401


def test_login_accepts_phone_number(client, app):
    user = User(
        full_name="Phone Customer",
        phone="+254712345678",
    )
    user.set_password(PASSWORD)

    with app.app_context():
        db.session.add(user)
        db.session.commit()

    response = client.post(
        "/api/auth/login",
        json={
            "identifier": "+254712345678",
            "password": PASSWORD,
        },
        headers=get_csrf_headers(client),
    )

    assert response.status_code == 200
    assert response.get_json()["data"]["phone"] == "+254712345678"


def test_login_accepts_kenyan_local_phone_format(client, app):
    user = User(
        full_name="Phone Customer",
        phone="+254712345678",
    )
    user.set_password(PASSWORD)

    with app.app_context():
        db.session.add(user)
        db.session.commit()

    response = client.post(
        "/api/auth/login",
        json={
            "identifier": "0712 345 678",
            "password": PASSWORD,
        },
        headers=get_csrf_headers(client),
    )

    assert response.status_code == 200
    assert response.get_json()["data"]["phone"] == "+254712345678"


def test_login_rate_limit_returns_429(client, rate_limiter):
    rate_limiter.result = SimpleNamespace(
        allowed=False,
        limit=5,
        remaining=0,
        reset=time.time() + 45,
    )

    response = client.post(
        "/api/auth/login",
        json={
            "identifier": "customer@example.com",
            "password": PASSWORD,
        },
        headers=get_csrf_headers(client),
    )

    assert response.status_code == 429
    assert response.get_json()["error"] == (
        "Too many requests. Please try again later."
    )
    assert response.headers["Retry-After"]
    assert response.headers["X-RateLimit-Limit"] == "5"
    assert response.headers["X-RateLimit-Remaining"] == "0"
    assert rate_limiter.calls[0]["policy"] is rate_limiter.login


def test_registration_rate_limit_returns_429(client, rate_limiter):
    rate_limiter.result = SimpleNamespace(
        allowed=False,
        limit=3,
        remaining=0,
        reset=time.time() + 300,
    )

    response = register_customer(client)

    assert response.status_code == 429
    assert response.get_json()["error"] == (
        "Too many requests. Please try again later."
    )
    assert response.headers["Retry-After"]
    assert rate_limiter.calls[0]["policy"] is rate_limiter.registration
