from sqlalchemy import func, select
from werkzeug.security import check_password_hash, generate_password_hash

from app.extensions import db
from app.models import User
from app.utils.phone import normalize_phone_number

# Generate one dummy hash per application worker. Its password is never used
# for authentication; it makes unknown-account attempts perform hash work.
_DUMMY_PASSWORD_HASH = generate_password_hash(
    "Lisha-Dummy-Authentication-Password-Not-For-Login"
)


def serialize_user(user):
    """Return public user data without exposing sensitive fields."""
    return {
        "id": user.id,
        "full_name": user.full_name,
        "email": user.email,
        "phone": user.phone,
        "role": user.role,
        "is_active": user.is_active,
        "email_verified": user.email_verified_at is not None,
        "phone_verified": user.phone_verified_at is not None,
        "created_at": user.created_at.isoformat() if user.created_at else None,
    }


def get_user_by_identifier(identifier):
    """Find a user by normalized email address or E.164 phone number."""
    if not isinstance(identifier, str):
        return None

    identifier = identifier.strip()

    if not identifier:
        return None

    if "@" in identifier:
        statement = select(User).where(
            func.lower(User.email) == identifier.lower()
        )
    else:
        try:
            phone = normalize_phone_number(identifier)
        except (TypeError, ValueError):
            return None

        statement = select(User).where(User.phone == phone)

    return db.session.execute(statement).scalar_one_or_none()


def authenticate_user(identifier, password):
    """Authenticate credentials without revealing account existence."""
    if (
        not isinstance(identifier, str)
        or not isinstance(password, str)
        or not identifier.strip()
        or not password
    ):
        return None

    user = get_user_by_identifier(identifier)

    if user is None:
        check_password_hash(_DUMMY_PASSWORD_HASH, password)
        return None

    # Always verify the password, including for inactive accounts.
    password_valid = user.check_password(password)

    if not user.is_active or not password_valid:
        return None

    return user


def create_customer(
    *,
    full_name,
    email,
    phone,
    password,
):
    """Create a customer account. Public registration cannot assign roles."""
    user = User(
        full_name=full_name,
        email=email,
        phone=phone,
        role="customer",
    )
    user.set_password(password)

    db.session.add(user)
    db.session.commit()

    return user
