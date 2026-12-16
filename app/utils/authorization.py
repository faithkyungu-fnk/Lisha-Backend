from functools import wraps

from flask import jsonify, session

from app.extensions import db
from app.models import User


def get_current_user():
    """Resolve the active authenticated user from the server-side session."""
    user_id = session.get("user_id")

    if user_id is None:
        return None

    user = db.session.get(User, user_id)

    if user is None or not user.is_active:
        session.clear()
        return None

    return user


def roles_required(*allowed_roles):
    """Restrict an endpoint to authenticated users with an allowed role."""
    if not allowed_roles:
        raise ValueError("At least one allowed role must be specified.")

    valid_roles = {"customer", "staff", "admin"}

    if not set(allowed_roles).issubset(valid_roles):
        raise ValueError("One or more allowed roles are invalid.")

    def decorator(view_function):
        @wraps(view_function)
        def wrapped_view(*args, **kwargs):
            user = get_current_user()

            if user is None:
                return jsonify({
                    "error": "Authentication required."
                }), 401

            if user.role not in allowed_roles:
                return jsonify({
                    "error": "You do not have permission to access this resource."
                }), 403

            return view_function(*args, **kwargs)

        return wrapped_view

    return decorator
