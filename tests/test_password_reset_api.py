from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from sqlalchemy import select

from app.extensions import db
from app.models import PasswordResetToken, User
from app.services.password_reset_service import hash_reset_token


def _csrf_headers(client):
    response = client.get("/api/auth/csrf")
    token = response.get_json()["csrf_token"]
    return {"X-CSRFToken": token}


def _create_user(
    *,
    full_name="Test Customer",
    email="customer@example.com",
    phone=None,
    password="OldPassword123!",
    role="customer",
    is_active=True,
):
    user = User(
        full_name=full_name,
        email=email,
        phone=phone,
        role=role,
        is_active=is_active,
    )
    user.set_password(password)
    db.session.add(user)
    db.session.commit()
    return user


def _login(client, identifier, password):
    headers = _csrf_headers(client)
    return client.post(
        "/api/auth/login",
        json={"identifier": identifier, "password": password},
        headers=headers,
    )


def test_forgot_password_prevents_enumeration_and_hashes_token(app, client):
    sent_emails = []
    app.extensions["email_sender"] = lambda **kwargs: sent_emails.append(kwargs)

    with app.app_context():
        user = _create_user(email="farmer@example.com")
        user_id = user.id

    headers = _csrf_headers(client)
    existing_res = client.post(
        "/api/auth/forgot-password",
        json={"email": "farmer@example.com"},
        headers=headers,
    )
    missing_res = client.post(
        "/api/auth/forgot-password",
        json={"email": "nobody@example.com"},
        headers=headers,
    )

    assert existing_res.status_code == 200
    assert missing_res.status_code == 200
    assert existing_res.get_json() == missing_res.get_json()
    assert len(sent_emails) == 1
    assert sent_emails[0]["to_email"] == "farmer@example.com"

    raw_token = sent_emails[0]["raw_token"]
    with app.app_context():
        stored = db.session.execute(
            select(PasswordResetToken).where(PasswordResetToken.user_id == user_id)
        ).scalar_one()
        assert stored.token_hash != raw_token
        assert stored.token_hash == hash_reset_token(raw_token)
        assert stored.used_at is None


def test_reset_password_succeeds_and_rejects_reuse(app, client):
    sent_emails = []
    app.extensions["email_sender"] = lambda **kwargs: sent_emails.append(kwargs)

    with app.app_context():
        _create_user(email="resetme@example.com", password="OldPassword123!")

    headers = _csrf_headers(client)
    client.post(
        "/api/auth/forgot-password",
        json={"email": "resetme@example.com"},
        headers=headers,
    )
    raw_token = sent_emails[0]["raw_token"]

    reset_res = client.post(
        "/api/auth/reset-password",
        json={"token": raw_token, "password": "NewStrongPassword456!"},
        headers=headers,
    )
    assert reset_res.status_code == 200

    # New password works, old password fails.
    assert _login(client, "resetme@example.com", "NewStrongPassword456!").status_code == 200
    assert _login(client, "resetme@example.com", "OldPassword123!").status_code == 401

    # Reusing the same token must fail.
    reuse_res = client.post(
        "/api/auth/reset-password",
        json={"token": raw_token, "password": "AnotherPassword789!"},
        headers=_csrf_headers(client),
    )
    assert reuse_res.status_code == 400


def test_reset_password_rejects_invalid_and_expired_tokens(app, client):
    sent_emails = []
    app.extensions["email_sender"] = lambda **kwargs: sent_emails.append(kwargs)

    with app.app_context():
        _create_user(email="expired@example.com")

    headers = _csrf_headers(client)
    client.post(
        "/api/auth/forgot-password",
        json={"email": "expired@example.com"},
        headers=headers,
    )
    raw_token = sent_emails[0]["raw_token"]

    with app.app_context():
        record = db.session.execute(
            select(PasswordResetToken).where(
                PasswordResetToken.token_hash == hash_reset_token(raw_token)
            )
        ).scalar_one()
        record.expires_at = datetime.now(UTC) - timedelta(minutes=1)
        db.session.commit()

    expired_res = client.post(
        "/api/auth/reset-password",
        json={"token": raw_token, "password": "NewStrongPassword456!"},
        headers=headers,
    )
    assert expired_res.status_code == 400

    invalid_res = client.post(
        "/api/auth/reset-password",
        json={"token": "not-a-real-token", "password": "NewStrongPassword456!"},
        headers=headers,
    )
    assert invalid_res.status_code == 400


def test_forgot_password_rate_limited(app, client, rate_limiter):
    rate_limiter.result = SimpleNamespace(
        allowed=False,
        limit=5,
        remaining=0,
        reset=9999999999,
    )

    headers = _csrf_headers(client)
    res = client.post(
        "/api/auth/forgot-password",
        json={"email": "farmer@example.com"},
        headers=headers,
    )
    assert res.status_code == 429


def test_admin_can_trigger_customer_password_reset(app, client):
    sent_emails = []
    app.extensions["email_sender"] = lambda **kwargs: sent_emails.append(kwargs)

    with app.app_context():
        _create_user(
            full_name="Admin User",
            email="admin@example.com",
            password="AdminPassword123!",
            role="admin",
        )
        customer = _create_user(
            full_name="Jane Farmer",
            email="jane@example.com",
            password="CustomerPassword123!",
            role="customer",
        )
        phone_only = _create_user(
            full_name="Phone Only",
            email=None,
            phone="+254712345678",
            password="CustomerPassword123!",
            role="customer",
        )
        customer_id = customer.id
        phone_only_id = phone_only.id

    # Unauthenticated request is rejected.
    unauth = client.post(
        f"/api/admin/customers/{customer_id}/reset-password",
        headers=_csrf_headers(client),
    )
    assert unauth.status_code == 401

    assert _login(client, "admin@example.com", "AdminPassword123!").status_code == 200

    ok = client.post(
        f"/api/admin/customers/{customer_id}/reset-password",
        headers=_csrf_headers(client),
    )
    assert ok.status_code == 200
    assert len(sent_emails) == 1
    assert sent_emails[0]["to_email"] == "jane@example.com"

    no_email = client.post(
        f"/api/admin/customers/{phone_only_id}/reset-password",
        headers=_csrf_headers(client),
    )
    assert no_email.status_code == 400

    missing = client.post(
        "/api/admin/customers/99999/reset-password",
        headers=_csrf_headers(client),
    )
    assert missing.status_code == 404


def test_gmail_smtp_sends_reset_link_to_user_email(app, client, monkeypatch):
    sent_messages = []

    class FakeSMTP:
        def __init__(self, host, port, timeout=10):
            self.host = host
            self.port = port

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def login(self, user, password):
            assert user == "lishaagrovet@gmail.com"
            assert password == "abcdabcdabcdabcd"

        def send_message(self, msg):
            sent_messages.append(msg)

    monkeypatch.setattr("app.services.email_service.smtplib.SMTP_SSL", FakeSMTP)
    app.config["GMAIL_USER"] = "lishaagrovet@gmail.com"
    app.config["GMAIL_APP_PASSWORD"] = "abcd abcd abcd abcd"

    with app.app_context():
        _create_user(email="customer-gmail@example.com")

    res = client.post(
        "/api/auth/forgot-password",
        json={"email": "customer-gmail@example.com"},
        headers=_csrf_headers(client),
    )
    assert res.status_code == 200
    assert len(sent_messages) == 1
    assert sent_messages[0]["To"] == "customer-gmail@example.com"
    assert "reset-password?token=" in sent_messages[0].get_body(preferencelist=("plain",)).get_content()
