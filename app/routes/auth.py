import re

from flask import Blueprint, current_app, jsonify, request, session
from flask_wtf.csrf import generate_csrf
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.services.auth_service import (
    authenticate_user,
    create_customer,
    serialize_user,
)
from app.services.password_reset_service import (
    PasswordResetError,
    request_password_reset,
    reset_password_with_token,
)
from app.services.rate_limiter import enforce_rate_limit
from app.utils.phone import normalize_phone_number

auth_bp = Blueprint("auth", __name__, url_prefix="/api/auth")

EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

MIN_PASSWORD_LENGTH = 12
MAX_PASSWORD_LENGTH = 128
MAX_PHONE_INPUT_LENGTH = 64


def _json_object():
    if not request.is_json:
        return None

    payload = request.get_json(silent=True)

    if not isinstance(payload, dict):
        return None

    return payload


def _validate_registration(payload):
    full_name = payload.get("full_name")
    email = payload.get("email")
    phone = payload.get("phone")
    password = payload.get("password")

    if not isinstance(full_name, str):
        return None, "Full name is required."

    full_name = full_name.strip()

    if not full_name or len(full_name) > 150:
        return None, "Full name must be between 1 and 150 characters."

    if email is not None:
        if not isinstance(email, str):
            return None, "Invalid email address."

        email = email.strip().lower()

        if not email or len(email) > 254 or not EMAIL_PATTERN.fullmatch(email):
            return None, "Invalid email address."

    if phone is not None:
        if (
            not isinstance(phone, str)
            or not phone.strip()
            or len(phone) > MAX_PHONE_INPUT_LENGTH
        ):
            return None, "Invalid phone number."

        try:
            phone = normalize_phone_number(phone)
        except (TypeError, ValueError):
            return None, "Invalid phone number."

    if not email and not phone:
        return None, "Provide an email address or phone number."

    if not isinstance(password, str):
        return None, "Password is required."

    if not MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH:
        return None, (
            f"Password must be between {MIN_PASSWORD_LENGTH} "
            f"and {MAX_PASSWORD_LENGTH} characters."
        )

    return {
        "full_name": full_name,
        "email": email,
        "phone": phone,
        "password": password,
    }, None


@auth_bp.get("/csrf")
def csrf_token():
    return jsonify({"csrf_token": generate_csrf()}), 200


@auth_bp.post("/register")
def register():
    rate_limit_response = enforce_rate_limit("registration")

    if rate_limit_response is not None:
        return rate_limit_response

    payload = _json_object()

    if payload is None:
        return jsonify({"error": "A valid JSON object is required."}), 400

    values, error = _validate_registration(payload)

    if error:
        return jsonify({"error": error}), 400

    try:
        user = create_customer(**values)
    except IntegrityError:
        db.session.rollback()

        return jsonify({
            "error": "Unable to create an account with those details."
        }), 409

    return jsonify({
        "message": "Account created successfully.",
        "data": serialize_user(user),
    }), 201


@auth_bp.post("/login")
def login():
    rate_limit_response = enforce_rate_limit("login")

    if rate_limit_response is not None:
        return rate_limit_response

    payload = _json_object()

    if payload is None:
        return jsonify({"error": "A valid JSON object is required."}), 400

    identifier = payload.get("identifier")
    password = payload.get("password")

    if (
        not isinstance(identifier, str)
        or not isinstance(password, str)
        or not identifier.strip()
        or not password
        or len(identifier) > 254
        or len(password) > MAX_PASSWORD_LENGTH
    ):
        return jsonify({"error": "Invalid credentials."}), 401

    user = authenticate_user(identifier, password)

    if user is None:
        return jsonify({"error": "Invalid credentials."}), 401

    # Establish a new session and rotate its server-side identifier.
    session.clear()
    session["user_id"] = user.id
    session.permanent = True

    current_app.session_interface.regenerate(session)

    return jsonify({
        "message": "Login successful.",
        "data": serialize_user(user),
    }), 200


@auth_bp.post("/logout")
def logout():
    session.clear()

    return jsonify({"message": "Logout successful."}), 200


@auth_bp.get("/me")
def current_user():
    user_id = session.get("user_id")

    if user_id is None:
        return jsonify({"error": "Authentication required."}), 401

    from app.models import User

    user = db.session.get(User, user_id)

    if user is None or not user.is_active:
        session.clear()
        return jsonify({"error": "Authentication required."}), 401

    return jsonify({"data": serialize_user(user)}), 200


@auth_bp.post("/forgot-password")
def forgot_password():
    rate_limit_response = enforce_rate_limit("password_reset")

    if rate_limit_response is not None:
        return rate_limit_response

    payload = _json_object()

    if payload is None:
        return jsonify({"error": "A valid JSON object is required."}), 400

    email = payload.get("email")

    if (
        not isinstance(email, str)
        or not email.strip()
        or len(email.strip()) > 254
        or not EMAIL_PATTERN.fullmatch(email.strip().lower())
    ):
        return jsonify({"error": "A valid email address is required."}), 400

    request_password_reset(email.strip().lower())

    # Always return the same generic response to prevent account enumeration.
    return jsonify({
        "message": (
            "If an account with that email exists, "
            "a password reset link has been sent."
        )
    }), 200


@auth_bp.post("/reset-password")
def reset_password():
    rate_limit_response = enforce_rate_limit("password_reset")

    if rate_limit_response is not None:
        return rate_limit_response

    payload = _json_object()

    if payload is None:
        return jsonify({"error": "A valid JSON object is required."}), 400

    token = payload.get("token")
    password = payload.get("password")

    try:
        reset_password_with_token(token, password)
    except PasswordResetError as exc:
        return jsonify({"error": exc.status_code and str(exc)}), exc.status_code

    return jsonify({"message": "Password updated successfully."}), 200
