from flask import Blueprint, jsonify, request

from app.services.veterinary_bookings_service import (
    VeterinaryBookingError,
    cancel_customer_booking,
    create_customer_booking,
    get_admin_veterinary_booking,
    get_customer_booking,
    list_admin_veterinary_bookings,
    list_customer_bookings,
    schedule_veterinary_booking,
    update_veterinary_booking_notes,
    update_veterinary_booking_status,
)
from app.utils.authorization import get_current_user, roles_required

veterinary_bp = Blueprint(
    "veterinary",
    __name__,
    url_prefix="/api/veterinary",
)


@veterinary_bp.errorhandler(VeterinaryBookingError)
def handle_veterinary_booking_error(error):
    return jsonify({"error": str(error)}), error.status_code


def _json_object():
    payload = request.get_json(silent=True)

    if not isinstance(payload, dict):
        raise VeterinaryBookingError("A JSON object is required.")

    return payload


def _query_integer(name, default):
    raw_value = request.args.get(name)

    if raw_value is None:
        return default

    try:
        value = int(raw_value)
    except (TypeError, ValueError):
        raise VeterinaryBookingError(
            f"Query parameter '{name}' must be an integer."
        ) from None

    if value < 1:
        raise VeterinaryBookingError(
            f"Query parameter '{name}' must be positive."
        )

    return value


# Customer endpoints


@veterinary_bp.post("/bookings")
@roles_required("customer")
def create_booking():
    booking = create_customer_booking(
        get_current_user(),
        _json_object(),
    )
    return jsonify({"data": booking}), 201


@veterinary_bp.get("/bookings")
@roles_required("customer")
def customer_bookings():
    user = get_current_user()

    result = list_customer_bookings(
        customer_id=user.id,
        page=_query_integer("page", 1),
        per_page=_query_integer("per_page", 20),
    )

    return jsonify(result), 200


@veterinary_bp.get("/bookings/<int:booking_id>")
@roles_required("customer")
def customer_booking_detail(booking_id):
    user = get_current_user()

    booking = get_customer_booking(
        customer_id=user.id,
        booking_id=booking_id,
    )

    return jsonify({"data": booking}), 200


@veterinary_bp.patch("/bookings/<int:booking_id>/cancel")
@roles_required("customer")
def customer_cancel_booking(booking_id):
    booking = cancel_customer_booking(
        get_current_user(),
        booking_id,
    )

    return jsonify({"data": booking}), 200


# Staff and admin management endpoints


@veterinary_bp.get("/admin/bookings")
@roles_required("staff", "admin")
def admin_list_bookings():
    assigned_staff_id = request.args.get("assigned_staff_id")

    if assigned_staff_id is not None:
        try:
            assigned_staff_id = int(assigned_staff_id)
        except ValueError:
            raise VeterinaryBookingError(
                "assigned_staff_id must be an integer."
            ) from None

        if assigned_staff_id < 1:
            raise VeterinaryBookingError(
                "assigned_staff_id must be positive."
            )

    result = list_admin_veterinary_bookings(
        status=request.args.get("status"),
        assigned_staff_id=assigned_staff_id,
        search=request.args.get("search"),
        page=_query_integer("page", 1),
        per_page=_query_integer("per_page", 20),
    )

    return jsonify(result), 200


@veterinary_bp.get("/admin/bookings/<int:booking_id>")
@roles_required("staff", "admin")
def admin_booking_detail(booking_id):
    booking = get_admin_veterinary_booking(booking_id)

    return jsonify({"data": booking}), 200


@veterinary_bp.patch("/admin/bookings/<int:booking_id>/schedule")
@roles_required("staff", "admin")
def admin_schedule_booking(booking_id):
    booking = schedule_veterinary_booking(
        actor=get_current_user(),
        booking_id=booking_id,
        payload=_json_object(),
    )

    return jsonify({"data": booking}), 200


@veterinary_bp.patch("/admin/bookings/<int:booking_id>/status")
@roles_required("staff", "admin")
def admin_update_booking_status(booking_id):
    payload = _json_object()

    if set(payload) != {"status"}:
        raise VeterinaryBookingError(
            "The request must contain only the status field."
        )

    booking = update_veterinary_booking_status(
        actor=get_current_user(),
        booking_id=booking_id,
        new_status=payload["status"],
    )

    return jsonify({"data": booking}), 200


@veterinary_bp.patch("/admin/bookings/<int:booking_id>/notes")
@roles_required("staff", "admin")
def admin_update_booking_notes(booking_id):
    booking = update_veterinary_booking_notes(
        actor=get_current_user(),
        booking_id=booking_id,
        payload=_json_object(),
    )

    return jsonify({"data": booking}), 200
