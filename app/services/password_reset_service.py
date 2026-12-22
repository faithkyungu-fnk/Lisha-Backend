import hashlib
import logging
import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update

from app.extensions import db
from app.models import PasswordResetToken, User
from app.services.email_service import EmailDeliveryError, send_password_reset_email

logger = logging.getLogger(__name__)

RESET_TOKEN_TTL_MINUTES = 30
MIN_RESET_PASSWORD_LENGTH = 8
MAX_RESET_PASSWORD_LENGTH = 128


class PasswordResetError(Exception):
    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.status_code = status_code


def hash_reset_token(raw_token):
    if not isinstance(raw_token, str) or not raw_token.strip():
        return ""
    return hashlib.sha256(raw_token.strip().encode("utf-8")).hexdigest()


def issue_password_reset_token(user, *, ttl_minutes=RESET_TOKEN_TTL_MINUTES):
    if user is None or not user.is_active or not user.email:
        return None

    now = datetime.now(UTC)

    # Invalidate any prior unused reset tokens for this user.
    db.session.execute(
        update(PasswordResetToken)
        .where(
            PasswordResetToken.user_id == user.id,
            PasswordResetToken.used_at.is_(None),
        )
        .values(used_at=now)
    )

    raw_token = secrets.token_urlsafe(32)
    token_record = PasswordResetToken(
        user_id=user.id,
        token_hash=hash_reset_token(raw_token),
        expires_at=now + timedelta(minutes=ttl_minutes),
    )
    db.session.add(token_record)
    db.session.commit()
    return raw_token


def request_password_reset(email):
    """
    Initiate a password reset for the given email without revealing whether
    the account exists or is active.
    """
    if not isinstance(email, str) or not email.strip():
        return

    normalized = email.strip().lower()
    user = db.session.execute(
        select(User).where(func.lower(User.email) == normalized)
    ).scalar_one_or_none()

    if user is None or not user.is_active or not user.email:
        return

    raw_token = issue_password_reset_token(user)
    if not raw_token:
        return

    try:
        send_password_reset_email(
            to_email=user.email,
            full_name=user.full_name,
            raw_token=raw_token,
        )
    except EmailDeliveryError:
        # Never expose account existence or delivery internals on public forgot-password.
        logger.warning("Password reset email delivery failed for user_id=%s", user.id)


def admin_trigger_customer_password_reset(customer_id):
    customer = db.session.execute(
        select(User).where(
            User.id == customer_id,
            User.role == "customer",
        )
    ).scalar_one_or_none()

    if customer is None:
        raise PasswordResetError("Customer not found.", status_code=404)

    if not customer.is_active:
        raise PasswordResetError(
            "Cannot reset password for an inactive customer account.",
            status_code=400,
        )

    if not customer.email:
        raise PasswordResetError(
            "This customer does not have an email address on file.",
            status_code=400,
        )

    raw_token = issue_password_reset_token(customer)
    send_password_reset_email(
        to_email=customer.email,
        full_name=customer.full_name,
        raw_token=raw_token,
    )
    return customer


def reset_password_with_token(raw_token, new_password):
    if not isinstance(raw_token, str) or not raw_token.strip():
        raise PasswordResetError("A valid reset token is required.", status_code=400)

    if (
        not isinstance(new_password, str)
        or not MIN_RESET_PASSWORD_LENGTH <= len(new_password) <= MAX_RESET_PASSWORD_LENGTH
    ):
        raise PasswordResetError(
            f"Password must be between {MIN_RESET_PASSWORD_LENGTH} "
            f"and {MAX_RESET_PASSWORD_LENGTH} characters.",
            status_code=400,
        )

    token_hash = hash_reset_token(raw_token)
    token_record = db.session.execute(
        select(PasswordResetToken).where(PasswordResetToken.token_hash == token_hash)
    ).scalar_one_or_none()

    now = datetime.now(UTC)

    if token_record is None or token_record.is_used() or token_record.is_expired(now):
        raise PasswordResetError(
            "This reset link is invalid, expired, or has already been used.",
            status_code=400,
        )

    user = db.session.get(User, token_record.user_id)
    if user is None or not user.is_active:
        raise PasswordResetError(
            "This reset link is invalid, expired, or has already been used.",
            status_code=400,
        )

    user.set_password(new_password)
    db.session.execute(
        update(PasswordResetToken)
        .where(
            PasswordResetToken.user_id == user.id,
            PasswordResetToken.used_at.is_(None),
        )
        .values(used_at=now)
    )
    db.session.commit()
    return user
