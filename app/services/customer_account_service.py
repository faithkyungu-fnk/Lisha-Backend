import re

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models import User
from app.utils.phone import normalize_phone_number

MIN_PASSWORD_LENGTH = 12
MAX_PASSWORD_LENGTH = 128
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class CustomerAccountError(Exception):
    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.status_code = status_code


def _validate_email(email):
    if email is None:
        return None

    if not isinstance(email, str):
        raise CustomerAccountError("Invalid email address.")

    email = email.strip().lower()

    if (
        not email
        or len(email) > 254
        or not EMAIL_PATTERN.fullmatch(email)
    ):
        raise CustomerAccountError("Invalid email address.")

    return email


def _validate_phone(phone):
    if phone is None:
        return None

    if not isinstance(phone, str) or not phone.strip():
        raise CustomerAccountError("Invalid phone number.")

    try:
        return normalize_phone_number(phone)
    except (TypeError, ValueError):
        raise CustomerAccountError("Invalid phone number.") from None


def _serialize_customer(customer):
    return {
        "id": customer.id,
        "full_name": customer.full_name,
        "email": customer.email,
        "phone": customer.phone,
        "role": customer.role,
        "is_active": customer.is_active,
        "email_verified": customer.email_verified_at is not None,
        "phone_verified": customer.phone_verified_at is not None,
        "created_at": (
            customer.created_at.isoformat()
            if customer.created_at is not None
            else None
        ),
    }


def update_customer_profile(customer, payload):
    if not isinstance(payload, dict) or not payload:
        raise CustomerAccountError("A non-empty JSON object is required.")

    allowed_fields = {
        "full_name",
        "email",
        "phone",
        "current_password",
        "new_password",
    }

    unknown_fields = set(payload) - allowed_fields

    if unknown_fields:
        raise CustomerAccountError(
            f"Unsupported fields: {', '.join(sorted(unknown_fields))}."
        )

    # Validate the complete payload before changing the database object.
    full_name = None
    if "full_name" in payload:
        full_name = payload["full_name"]

        if not isinstance(full_name, str) or not full_name.strip():
            raise CustomerAccountError("Full name is required.")

        full_name = full_name.strip()

        if len(full_name) > 150:
            raise CustomerAccountError(
                "Full name must not exceed 150 characters."
            )

    email = (
        _validate_email(payload["email"])
        if "email" in payload
        else None
    )

    phone = (
        _validate_phone(payload["phone"])
        if "phone" in payload
        else None
    )

    changing_password = "new_password" in payload

    if changing_password:
        current_password = payload.get("current_password")
        new_password = payload["new_password"]

        if not isinstance(current_password, str) or not current_password:
            raise CustomerAccountError(
                "Current password is required to change your password."
            )

        if (
            not isinstance(new_password, str)
            or not MIN_PASSWORD_LENGTH
            <= len(new_password)
            <= MAX_PASSWORD_LENGTH
        ):
            raise CustomerAccountError(
                f"New password must be between {MIN_PASSWORD_LENGTH} "
                f"and {MAX_PASSWORD_LENGTH} characters."
            )

    elif "current_password" in payload:
        raise CustomerAccountError(
            "Provide a new_password when changing your password."
        )

    try:
        # Lock the current account to serialize concurrent profile updates.
        locked_customer = db.session.execute(
            select(User)
            .where(
                User.id == customer.id,
                User.role == "customer",
                User.is_active.is_(True),
            )
            .with_for_update()
        ).scalar_one_or_none()

        if locked_customer is None:
            raise CustomerAccountError(
                "Customer account is unavailable.",
                401,
            )

        if changing_password and not locked_customer.check_password(
            current_password
        ):
            raise CustomerAccountError(
                "Current password is incorrect.",
                401,
            )

        resulting_email = (
            email if "email" in payload else locked_customer.email
        )
        resulting_phone = (
            phone if "phone" in payload else locked_customer.phone
        )

        if not resulting_email and not resulting_phone:
            raise CustomerAccountError(
                "An account must have an email address or phone number."
            )

        # Apply mutations only after every validation succeeds.
        if full_name is not None:
            locked_customer.full_name = full_name

        if "email" in payload and email != locked_customer.email:
            locked_customer.email = email
            locked_customer.email_verified_at = None

        if "phone" in payload and phone != locked_customer.phone:
            locked_customer.phone = phone
            locked_customer.phone_verified_at = None

        if changing_password:
            locked_customer.set_password(new_password)

        db.session.commit()

        return {
            "data": _serialize_customer(locked_customer),
            "password_changed": changing_password,
        }

    except IntegrityError:
        db.session.rollback()
        raise CustomerAccountError(
            "An account already exists with that email or phone number.",
            409,
        ) from None
    except Exception:
        db.session.rollback()
        raise
