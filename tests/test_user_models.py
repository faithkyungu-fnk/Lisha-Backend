import pytest
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models import User


def create_user(**overrides):
    values = {
        "full_name": "Test Customer",
        "email": "customer@example.com",
    }
    values.update(overrides)

    user = User(**values)
    user.set_password("correct-horse-battery-staple")
    return user


def test_create_customer_with_email(app):
    user = create_user()
    db.session.add(user)
    db.session.commit()

    saved = db.session.get(User, user.id)

    assert saved.email == "customer@example.com"
    assert saved.role == "customer"
    assert saved.is_active is True
    assert saved.email_verified_at is None
    assert saved.phone_verified_at is None


def test_create_customer_with_phone_only(app):
    user = create_user(email=None, phone="+254712345678")
    db.session.add(user)
    db.session.commit()

    assert user.email is None
    assert user.phone == "+254712345678"


def test_email_is_normalized(app):
    user = create_user(email="  CUSTOMER@Example.COM  ")

    assert user.email == "customer@example.com"


def test_full_name_and_phone_are_trimmed(app):
    user = create_user(
        full_name="  Test Customer  ",
        phone="  +254712345678  ",
    )

    assert user.full_name == "Test Customer"
    assert user.phone == "+254712345678"


@pytest.mark.parametrize(
    ("phone", "expected"),
    [
        ("0712 345 678", "+254712345678"),
        ("+254 712 345 678", "+254712345678"),
        ("+1 415 555 2671", "+14155552671"),
    ],
)
def test_phone_is_normalized_to_e164(app, phone, expected):
    user = create_user(phone=phone)

    assert user.phone == expected


@pytest.mark.parametrize(
    "phone",
    [
        "123",
        "not-a-phone-number",
        "+999123456789",
        "+254712345678 ext 123",
    ],
)
def test_invalid_phone_numbers_are_rejected(app, phone):
    with pytest.raises(ValueError):
        create_user(phone=phone)


def test_phone_is_unique_after_normalization(app):
    db.session.add(create_user(email=None, phone="+254712345678"))
    db.session.commit()

    db.session.add(
        create_user(email=None, phone="0712 345 678")
    )

    with pytest.raises(IntegrityError):
        db.session.commit()

    db.session.rollback()


def test_password_is_hashed_and_verified(app):
    user = create_user()

    assert user.password_hash != "correct-horse-battery-staple"
    assert user.check_password("correct-horse-battery-staple") is True
    assert user.check_password("wrong-password") is False
    assert user.check_password("") is False


@pytest.mark.parametrize("password", ["", None, 123])
def test_set_password_rejects_invalid_values(app, password):
    user = User(full_name="Test Customer", email="customer@example.com")

    with pytest.raises(ValueError):
        user.set_password(password)


def test_email_is_case_insensitive_unique(app):
    db.session.add(create_user(email="customer@example.com"))
    db.session.commit()

    db.session.add(create_user(email="CUSTOMER@example.com"))

    with pytest.raises(IntegrityError):
        db.session.commit()

    db.session.rollback()


@pytest.mark.parametrize(
    "overrides",
    [
        {"email": None, "phone": None},
        {"email": "", "phone": None},
        {"email": None, "phone": ""},
        {"email": "   ", "phone": None},
        {"email": None, "phone": "   "},
    ],
)
def test_user_requires_nonblank_contact(app, overrides):
    user = create_user(**overrides)
    db.session.add(user)

    with pytest.raises(IntegrityError):
        db.session.commit()

    db.session.rollback()


def test_role_must_be_valid(app):
    user = create_user(role="superuser")
    db.session.add(user)

    with pytest.raises(IntegrityError):
        db.session.commit()

    db.session.rollback()


def test_full_name_cannot_be_blank(app):
    user = create_user(full_name="   ")
    db.session.add(user)

    with pytest.raises(IntegrityError):
        db.session.commit()

    db.session.rollback()


pytestmark = pytest.mark.usefixtures("app_context")
