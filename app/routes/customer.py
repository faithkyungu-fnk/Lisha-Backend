from flask import Blueprint, current_app, jsonify, request, session

from app.services.customer_account_service import (
    CustomerAccountError,
    update_customer_profile,
)
from app.services.customer_orders_service import (
    CustomerOrderError,
    get_customer_order,
    list_customer_orders,
)
from app.utils.authorization import get_current_user, roles_required

customer_bp = Blueprint("customer", __name__, url_prefix="/api/customer")


@customer_bp.errorhandler(CustomerOrderError)
def handle_customer_order_error(error):
    return jsonify({"error": str(error)}), error.status_code


@customer_bp.errorhandler(CustomerAccountError)
def handle_customer_account_error(error):
    return jsonify({"error": str(error)}), error.status_code


@customer_bp.get("/orders")
@roles_required("customer")
def customer_list_orders():
    try:
        page = int(request.args.get("page", "1"))
        per_page = int(request.args.get("per_page", "20"))
    except ValueError:
        raise CustomerOrderError(
            "page and per_page must be integers."
        ) from None

    result = list_customer_orders(
        customer_id=get_current_user().id,
        page=page,
        per_page=per_page,
    )
    return jsonify(result), 200


@customer_bp.get("/orders/<int:order_id>")
@roles_required("customer")
def customer_get_order(order_id):
    result = get_customer_order(
        customer_id=get_current_user().id,
        order_id=order_id,
    )
    return jsonify({"data": result}), 200


@customer_bp.patch("/profile")
@roles_required("customer")
def customer_update_profile():
    if not request.is_json:
        raise CustomerAccountError("A valid JSON object is required.")

    payload = request.get_json(silent=True)

    if not isinstance(payload, dict):
        raise CustomerAccountError("A valid JSON object is required.")

    customer = get_current_user()

    result = update_customer_profile(
        customer=customer,
        payload=payload,
    )

    if result["password_changed"]:
        # Invalidate the old session identifier after a password change.
        session.clear()
        session["user_id"] = customer.id
        session.permanent = True
        current_app.session_interface.regenerate(session)

    return jsonify({
        "message": "Profile updated successfully.",
        "data": result["data"],
    }), 200
