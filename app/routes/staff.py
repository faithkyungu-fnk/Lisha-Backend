from flask import Blueprint, jsonify, request

from app.extensions import db
from app.services.admin_orders_service import (
    AdminOrderError,
    collect_admin_order,
)
from app.services.staff_orders_service import (
    StaffOrderError,
    get_staff_order,
    list_active_staff_directory,
    list_staff_orders,
    update_staff_order_payment_method,
)
from app.utils.authorization import get_current_user, roles_required

staff_bp = Blueprint("staff", __name__, url_prefix="/api/staff")


@staff_bp.errorhandler(StaffOrderError)
def handle_staff_order_error(error):
    return jsonify({"error": str(error)}), error.status_code


@staff_bp.errorhandler(AdminOrderError)
def handle_staff_collection_error(error):
    return jsonify({"error": str(error)}), error.status_code


@staff_bp.get("/orders")
@roles_required("staff", "admin")
def staff_list_orders():
    try:
        page = int(request.args.get("page", "1"))
        per_page = int(request.args.get("per_page", "20"))
    except ValueError:
        raise StaffOrderError(
            "page and per_page must be integers."
        ) from None

    result = list_staff_orders(
        actor=get_current_user(),
        search=request.args.get("search"),
        status=request.args.get("status"),
        channel=request.args.get("channel"),
        payment_method=request.args.get("payment_method"),
        collection_status=request.args.get("collection_status"),
        page=page,
        per_page=per_page,
    )

    return jsonify(result), 200


@staff_bp.get("/orders/<int:order_id>")
@roles_required("staff", "admin")
def staff_get_order(order_id):
    result = get_staff_order(
        actor=get_current_user(),
        order_id=order_id,
    )
    return jsonify({"data": result}), 200


@staff_bp.patch("/orders/<int:order_id>/collection")
@roles_required("staff", "admin")
def staff_collect_order(order_id):
    result = collect_admin_order(
        order_id=order_id,
        actor=get_current_user(),
    )
    return jsonify(result), 200



@staff_bp.patch("/orders/<int:order_id>")
@roles_required("staff", "admin")
def staff_update_order(order_id):
    if not request.is_json:
        raise StaffOrderError("A valid JSON object is required.")

    payload = request.get_json(silent=True)

    if not isinstance(payload, dict):
        raise StaffOrderError("A valid JSON object is required.")

    if set(payload) != {"payment_method"}:
        raise StaffOrderError(
            "Only payment_method can be updated."
        )

    try:
        result = update_staff_order_payment_method(
            actor=get_current_user(),
            order_id=order_id,
            payment_method=payload["payment_method"],
        )
        db.session.commit()
    except StaffOrderError:
        db.session.rollback()
        raise
    except Exception:
        db.session.rollback()
        raise

    return jsonify({"data": result}), 200


@staff_bp.get("/directory")
@roles_required("staff", "admin")
def staff_directory():
    result = list_active_staff_directory(get_current_user())
    return jsonify(result), 200
