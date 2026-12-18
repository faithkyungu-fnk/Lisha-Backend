from datetime import UTC
from decimal import Decimal

from flask import Blueprint, jsonify, request
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.services.pos_service import POSError, create_pos_order
from app.utils.authorization import get_current_user, roles_required

pos_bp = Blueprint("pos", __name__)

POS_IDEMPOTENCY_CONSTRAINT = "uq_order_pos_idempotency"
SQLITE_POS_IDEMPOTENCY_ERROR = (
    "UNIQUE constraint failed: orders.cashier_id, orders.idempotency_key"
)


def _serialize_datetime(value):
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)

    return value.astimezone(UTC).isoformat()


def _serialize_pos_order(order):
    return {
        "order_number": order.order_number,
        "channel": order.channel,
        "status": order.status,
        "currency": order.currency,
        "subtotal": str(Decimal(order.subtotal)),
        "cashier_id": order.cashier_id,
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
        "created_at": _serialize_datetime(order.created_at),
    }


def _is_pos_idempotency_conflict(error):
    original_error = error.orig

    diagnostic = getattr(original_error, "diag", None)
    constraint_name = getattr(diagnostic, "constraint_name", None)

    if constraint_name is not None:
        return constraint_name == POS_IDEMPOTENCY_CONSTRAINT

    # SQLite does not expose PostgreSQL-style constraint diagnostics.
    return SQLITE_POS_IDEMPOTENCY_ERROR in str(original_error)


@pos_bp.post("/api/pos/orders")
@roles_required("staff", "admin")
def create_pos_order_endpoint():
    if not request.is_json:
        return jsonify({"error": "A valid JSON object is required."}), 400

    payload = request.get_json(silent=True)

    if not isinstance(payload, dict):
        return jsonify({"error": "A valid JSON object is required."}), 400

    try:
        order, created = create_pos_order(
            cashier=get_current_user(),
            payload=payload,
            idempotency_key=request.headers.get("Idempotency-Key"),
        )

        response_data = _serialize_pos_order(order)
        db.session.commit()

    except POSError as error:
        db.session.rollback()
        return jsonify({"error": str(error)}), error.status_code

    except IntegrityError as error:
        db.session.rollback()

        if not _is_pos_idempotency_conflict(error):
            raise

        return jsonify(
            {
                "error": (
                    "A POS order already exists for this cashier and "
                    "Idempotency-Key. Retry with the original request "
                    "or use a new key for a different order."
                )
            }
        ), 409

    except Exception:
        db.session.rollback()
        raise

    return jsonify(
        {
            "message": (
                "POS order created successfully."
                if created
                else "Existing POS order retrieved successfully."
            ),
            "data": response_data,
        }
    ), 201 if created else 200
