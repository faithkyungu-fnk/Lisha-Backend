from datetime import UTC, datetime
from decimal import Decimal

from flask import Blueprint, jsonify, request
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.services.checkout_service import (
    CheckoutError,
    create_pickup_order,
)
from app.utils.authorization import get_current_user, roles_required

checkout_bp = Blueprint("checkout", __name__)

CHECKOUT_IDEMPOTENCY_CONSTRAINT = "uq_order_online_idempotency"
SQLITE_CHECKOUT_IDEMPOTENCY_ERROR = (
    "UNIQUE constraint failed: orders.customer_id, orders.idempotency_key"
)


def _is_checkout_idempotency_conflict(error):
    original_error = error.orig
    diagnostic = getattr(original_error, "diag", None)
    constraint_name = getattr(diagnostic, "constraint_name", None)

    if constraint_name is not None:
        return constraint_name == CHECKOUT_IDEMPOTENCY_CONSTRAINT

    return SQLITE_CHECKOUT_IDEMPOTENCY_ERROR in str(original_error)


def _serialize_datetime(value):
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)

    return value.astimezone(UTC).isoformat()


def _serialize_order(order):
    reservations = sorted(
        order.stock_reservations,
        key=lambda reservation: reservation.variant_id,
    )

    return {
        "id": order.id,
        "order_number": order.order_number,
        "status": order.status,
        "payment_method": order.payment_method,
        "collection_status": order.collection_status,
        "currency": order.currency,
        "subtotal": str(Decimal(order.subtotal)),
        "fulfillment_method": "PICKUP",
        "phone": order.delivery_phone,
        "customer_note": order.customer_note,
        "items": [
            {
                "product_id": item.product_id,
                "variant_id": item.variant_id,
                "product_name": item.product_name,
                "sku": item.sku,
                "pack_size": str(item.pack_size),
                "unit": item.unit,
                "quantity": item.quantity,
                "unit_price": str(Decimal(item.unit_price)),
                "line_total": str(Decimal(item.line_total)),
            }
            for item in order.items
        ],
        "reservations": [
            {
                "variant_id": reservation.variant_id,
                "quantity": reservation.quantity,
                "status": (
                    "EXPIRED"
                    if (
                        reservation.status == "RESERVED"
                        and (
                            reservation.expires_at.replace(tzinfo=UTC)
                            if reservation.expires_at.tzinfo is None
                            else reservation.expires_at
                        ) <= datetime.now(UTC)
                    )
                    else reservation.status
                ),
                "expires_at": _serialize_datetime(reservation.expires_at),
            }
            for reservation in reservations
        ],
        "created_at": _serialize_datetime(order.created_at),
    }


@checkout_bp.post("/api/checkout")
@roles_required("customer")
def create_checkout():
    if not request.is_json:
        return jsonify({"error": "A valid JSON object is required."}), 400

    payload = request.get_json(silent=True)

    if not isinstance(payload, dict):
        return jsonify({"error": "A valid JSON object is required."}), 400

    idempotency_key = request.headers.get("Idempotency-Key")

    try:
        order, created = create_pickup_order(
            customer=get_current_user(),
            payload=payload,
            idempotency_key=idempotency_key,
        )

        # A replay must not make an expired pending checkout look payable.
        if order.status == "PENDING_PAYMENT":
            now = datetime.now(UTC)
            reservations = order.stock_reservations

            active_by_variant = {}

            for reservation in reservations:
                expiry = reservation.expires_at

                if expiry.tzinfo is None:
                    expiry = expiry.replace(tzinfo=UTC)

                if (
                    reservation.status == "RESERVED"
                    and expiry > now
                ):
                    active_by_variant[reservation.variant_id] = (
                        active_by_variant.get(reservation.variant_id, 0)
                        + reservation.quantity
                    )

            expected_by_variant = {
                item.variant_id: item.quantity
                for item in order.items
            }

            if active_by_variant != expected_by_variant:
                db.session.rollback()
                return jsonify({
                    "error": (
                        "This checkout's stock reservation has expired. "
                        "Start a new checkout."
                    )
                }), 409

        response_data = _serialize_order(order)
        db.session.commit()

    except CheckoutError as error:
        db.session.rollback()
        return jsonify({"error": str(error)}), error.status_code

    except IntegrityError as error:
        db.session.rollback()

        if not _is_checkout_idempotency_conflict(error):
            raise

        return jsonify({
            "error": (
                "Checkout could not be completed because of a conflicting "
                "request. Retry using the same Idempotency-Key. Do not "
                "generate a new key for this checkout."
            )
        }), 409

    except Exception:
        db.session.rollback()
        raise

    return jsonify({
        "message": (
            "Checkout created successfully."
            if created
            else "Existing checkout retrieved successfully."
        ),
        "data": response_data,
    }), 201 if created else 200
