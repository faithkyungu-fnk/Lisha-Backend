from datetime import UTC
from decimal import Decimal

from flask import Blueprint, jsonify, request
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.services.pos_catalogue_service import list_pos_catalogue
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
        "id": order.id,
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



@pos_bp.get("/api/pos/catalogue")
@roles_required("staff", "admin")
def get_pos_catalogue():
    try:
        search = request.args.get("search", "").strip()
        category = request.args.get("category", "").strip()

        if len(search) > 100:
            return jsonify({"error": "Search cannot exceed 100 characters."}), 400

        if len(category) > 120:
            return jsonify({"error": "Category cannot exceed 120 characters."}), 400

        try:
            page = int(request.args.get("page", "1"))
            per_page = int(request.args.get("per_page", "20"))
        except ValueError:
            return jsonify(
                {"error": "Page and per_page must be integers."}
            ), 400

        if page < 1:
            return jsonify({"error": "Page must be at least 1."}), 400

        if not 1 <= per_page <= 100:
            return jsonify(
                {"error": "per_page must be between 1 and 100."}
            ), 400

        result = list_pos_catalogue(
            search=search or None,
            category_slug=category or None,
            page=page,
            per_page=per_page,
        )

        return jsonify(result), 200

    except Exception:
        db.session.rollback()
        raise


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


from app.services.payment_service import (
    PaymentError,
    record_order_payment,
)


def _serialize_pos_payment(payment):
    return {
        "id": payment.id,
        "order_id": payment.order_id,
        "method": payment.method,
        "provider": payment.provider,
        "status": payment.status,
        "amount": str(Decimal(payment.amount)),
        "amount_received": (
            str(Decimal(payment.amount_received))
            if payment.amount_received is not None
            else None
        ),
        "change_given": (
            str(Decimal(payment.change_given))
            if payment.change_given is not None
            else None
        ),
        "phone_number": payment.phone_number,
        "created_at": _serialize_datetime(payment.created_at),
        "updated_at": _serialize_datetime(payment.updated_at),
    }


@pos_bp.post("/api/pos/orders/<int:order_id>/cash-payment")
@roles_required("staff", "admin")
def record_staff_pos_cash_payment(order_id):
    if not request.is_json:
        return jsonify({"error": "A valid JSON object is required."}), 400

    payload = request.get_json(silent=True)

    if not isinstance(payload, dict):
        return jsonify({"error": "A valid JSON object is required."}), 400

    method = payload.get("method")

    if method == "CASH":
        if set(payload) != {"method", "amount_received"}:
            return jsonify({
                "error": "Cash payments require amount_received only."
            }), 400
    elif method == "MPESA":
        if set(payload) != {"method", "phone_number"}:
            return jsonify({
                "error": "M-Pesa payments require phone_number only."
            }), 400
    else:
        return jsonify({
            "error": "Payment method must be CASH or MPESA."
        }), 400

    try:
        payment, created = record_order_payment(
            order_id=order_id,
            actor=get_current_user(),
            payload=payload,
            idempotency_key=request.headers.get("Idempotency-Key"),
            required_channel="POS",
            allowed_methods={"CASH", "MPESA"},
        )

        response_data = _serialize_pos_payment(payment)
        db.session.commit()

    except PaymentError as error:
        db.session.rollback()
        return jsonify({"error": str(error)}), error.status_code

    except IntegrityError:
        db.session.rollback()
        return jsonify({
            "error": (
                "A conflicting payment request was detected. "
                "Retry using the original Idempotency-Key."
            )
        }), 409

    except Exception:
        db.session.rollback()
        raise

    if response_data["method"] == "MPESA":
        message = (
            "M-Pesa POS payment attempt recorded. "
            "Payment remains pending provider verification."
        )
        status_code = 202
    else:
        message = (
            "Cash POS sale completed successfully."
            if created
            else "Existing POS payment retrieved successfully."
        )
        status_code = 201 if created else 200

    return jsonify({
        "message": message,
        "data": response_data,
    }), status_code
