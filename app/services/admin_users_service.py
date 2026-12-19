import re

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models import User
from app.services.auth_service import serialize_user
from app.utils.phone import normalize_phone_number

MIN_PASSWORD_LENGTH = 12
MAX_PASSWORD_LENGTH = 128
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class AdminUserError(Exception):
    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.status_code = status_code


def _validate_contact(email, phone):
    if email is not None:
        if not isinstance(email, str):
            raise AdminUserError("Invalid email address.")

        email = email.strip().lower()

        if (
            not email
            or len(email) > 254
            or not EMAIL_PATTERN.fullmatch(email)
        ):
            raise AdminUserError("Invalid email address.")

    if phone is not None:
        if not isinstance(phone, str) or not phone.strip():
            raise AdminUserError("Invalid phone number.")

        try:
            phone = normalize_phone_number(phone)
        except (TypeError, ValueError):
            raise AdminUserError("Invalid phone number.") from None

    if not email and not phone:
        raise AdminUserError(
            "A staff member must have an email address or phone number."
        )

    return email, phone


def _get_staff(staff_id):
    user = db.session.execute(
        select(User)
        .where(User.id == staff_id, User.role == "staff")
        .with_for_update()
    ).scalar_one_or_none()

    if user is None:
        raise AdminUserError("Staff member not found.", 404)

    return user


def list_admin_staff(search=None, page=1, per_page=20):
    if isinstance(page, bool) or not isinstance(page, int) or page < 1:
        raise AdminUserError("page must be a positive integer.")

    if (
        isinstance(per_page, bool)
        or not isinstance(per_page, int)
        or not 1 <= per_page <= 100
    ):
        raise AdminUserError("per_page must be between 1 and 100.")

    query = select(User).where(User.role == "staff")

    if search:
        term = f"%{search.strip()}%"
        query = query.where(
            or_(
                User.full_name.ilike(term),
                User.email.ilike(term),
                User.phone.ilike(term),
            )
        )

    count_query = query.with_only_columns(User.id).order_by(None).subquery()
    total = db.session.scalar(
        select(func.count()).select_from(count_query)
    ) or 0

    users = db.session.execute(
        query.order_by(User.created_at.desc(), User.id.desc())
        .offset((page - 1) * per_page)
        .limit(per_page)
    ).scalars().all()

    return {
        "data": [serialize_user(user) for user in users],
        "pagination": {
            "page": page,
            "per_page": per_page,
            "total": total,
            "total_pages": (total + per_page - 1) // per_page,
        },
    }


def create_admin_staff(payload):
    allowed_fields = {"full_name", "email", "phone", "password"}
    unknown_fields = set(payload) - allowed_fields

    if unknown_fields:
        raise AdminUserError(
            f"Unsupported fields: {', '.join(sorted(unknown_fields))}.",
            400,
        )
    if not isinstance(payload, dict):
        raise AdminUserError("A valid JSON object is required.")

    full_name = payload.get("full_name")
    email = payload.get("email")
    phone = payload.get("phone")
    password = payload.get("password")

    if not isinstance(full_name, str) or not full_name.strip():
        raise AdminUserError("Full name is required.")

    full_name = full_name.strip()

    if len(full_name) > 150:
        raise AdminUserError("Full name must not exceed 150 characters.")

    email, phone = _validate_contact(email, phone)

    if (
        not isinstance(password, str)
        or not MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH
    ):
        raise AdminUserError(
            f"Password must be between {MIN_PASSWORD_LENGTH} "
            f"and {MAX_PASSWORD_LENGTH} characters."
        )

    user = User(
        full_name=full_name,
        email=email,
        phone=phone,
        role="staff",
        is_active=True,
    )
    user.set_password(password)

    try:
        db.session.add(user)
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        raise AdminUserError(
            "An account already exists with that email or phone number.",
            409,
        ) from None

    return serialize_user(user)


def update_admin_staff(staff_id, payload, actor):
    if not isinstance(payload, dict) or not payload:
        raise AdminUserError("A non-empty JSON object is required.")

    allowed_fields = {"full_name", "email", "phone", "is_active", "password"}
    unknown_fields = set(payload) - allowed_fields

    if unknown_fields:
        raise AdminUserError(
            f"Unsupported fields: {', '.join(sorted(unknown_fields))}."
        )

    if "is_active" in payload and not isinstance(payload["is_active"], bool):
        raise AdminUserError("is_active must be a boolean.")

    if "password" in payload:
        password = payload["password"]
        if (
            not isinstance(password, str)
            or not MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH
        ):
            raise AdminUserError(
                f"Password must be between {MIN_PASSWORD_LENGTH} "
                f"and {MAX_PASSWORD_LENGTH} characters."
            )

    try:
        user = _get_staff(staff_id)

        if user.id == actor.id and payload.get("is_active") is False:
            raise AdminUserError("You cannot deactivate your own account.", 409)

        if "full_name" in payload:
            full_name = payload["full_name"]
            if not isinstance(full_name, str) or not full_name.strip():
                raise AdminUserError("Full name is required.")
            if len(full_name.strip()) > 150:
                raise AdminUserError(
                    "Full name must not exceed 150 characters."
                )
            user.full_name = full_name.strip()

        if "email" in payload or "phone" in payload:
            email = payload.get("email", user.email)
            phone = payload.get("phone", user.phone)
            email, phone = _validate_contact(email, phone)
            user.email = email
            user.phone = phone

        if "is_active" in payload:
            user.is_active = payload["is_active"]

        if "password" in payload:
            user.set_password(payload["password"])

        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        raise AdminUserError(
            "An account already exists with that email or phone number.",
            409,
        ) from None
    except Exception:
        db.session.rollback()
        raise

    return serialize_user(user)
