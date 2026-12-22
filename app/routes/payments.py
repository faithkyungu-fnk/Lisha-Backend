from decimal import Decimal

from flask import Blueprint, current_app, jsonify, request
from sqlalchemy.exc import IntegrityError

from app.extensions import csrf, db
from app.services.payment_service import (
    PaymentError,
    get_customer_payment_status,
    initiate_mpesa_payment,
    process_mpesa_callback,
    record_order_payment,
)
from app.utils.authorization import get_current_user, roles_required

payments_bp = Blueprint("payments", __name__)


def _serialize_payment(payment):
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
        "mpesa_receipt_number": payment.mpesa_receipt_number,
        "created_at": payment.created_at.isoformat(),
        "updated_at": payment.updated_at.isoformat(),
    }


def _active_payment_for_order(order_id):
    from sqlalchemy import select

    from app.models import Payment

    return db.session.execute(
        select(Payment)
        .where(
            Payment.order_id == order_id,
            Payment.status.in_(("PENDING", "PROCESSING")),
        )
        .limit(1)
    ).scalar_one_or_none()


@payments_bp.post("/api/orders/<int:order_id>/payments")
@roles_required("staff", "admin")
def record_payment(order_id):
    if not request.is_json:
        return jsonify({"error": "A valid JSON object is required."}), 400

    payload = request.get_json(silent=True)

    if not isinstance(payload, dict):
        return jsonify({"error": "A valid JSON object is required."}), 400

    try:
        payment, created = record_order_payment(
            order_id=order_id,
            actor=get_current_user(),
            payload=payload,
            idempotency_key=request.headers.get("Idempotency-Key"),
        )

        payment_id = payment.id

        # Save the payment before making an external API request.
        db.session.commit()

        if (
            payment.method == "MPESA"
            and payment.status == "PENDING"
            and not payment.checkout_request_id
            and not payment.merchant_request_id
        ):
            payment = initiate_mpesa_payment(payment_id)

        response_data = _serialize_payment(payment)

    except PaymentError as error:
        db.session.rollback()
        body = {"error": str(error)}
        if error.data is not None:
            body["data"] = error.data
        return jsonify(body), error.status_code

    except IntegrityError:
        db.session.rollback()
        active = _active_payment_for_order(order_id)
        body = {
            "error": (
                "An active payment attempt is already in progress for this order."
                if active is not None
                else "A conflicting payment request was detected. "
                "Retry using the original Idempotency-Key."
            )
        }
        if active is not None:
            body["data"] = _serialize_payment(active)
        return jsonify(body), 409

    except Exception:
        db.session.rollback()
        raise

    if response_data["method"] == "MPESA":
        if created:
            message = (
                "M-Pesa STK Push submitted. Awaiting payment confirmation."
            )
        else:
            message = "Existing M-Pesa payment retrieved successfully."

        status_code = 202

    else:
        message = (
            "Cash payment recorded and order fulfilled."
            if created
            else "Existing payment retrieved successfully."
        )
        status_code = 201 if created else 200

    return jsonify({
        "message": message,
        "data": response_data,
    }), status_code


@payments_bp.post("/api/orders/<int:order_id>/payments/mpesa")
@roles_required("customer")
def customer_initiate_mpesa_payment(order_id):
    if not request.is_json:
        return jsonify({"error": "A valid JSON object is required."}), 400

    payload = request.get_json(silent=True)

    if not isinstance(payload, dict):
        return jsonify({"error": "A valid JSON object is required."}), 400

    # Customers can only initiate M-Pesa payments through this endpoint.
    payment_payload = {
        "method": "MPESA",
        "phone_number": payload.get("phone_number"),
    }

    try:
        payment, created = record_order_payment(
            order_id=order_id,
            actor=get_current_user(),
            payload=payment_payload,
            idempotency_key=request.headers.get("Idempotency-Key"),
            required_channel="ONLINE",
            allowed_methods={"MPESA"},
        )

        payment_id = payment.id

        # Save the payment before contacting Safaricom.
        db.session.commit()

        if (
            payment.status == "PENDING"
            and not payment.checkout_request_id
            and not payment.merchant_request_id
        ):
            payment = initiate_mpesa_payment(payment_id)

        response_data = _serialize_payment(payment)

        return jsonify({
            "message": (
                "M-Pesa STK Push submitted. Awaiting payment confirmation."
                if payment.status in {"PENDING", "PROCESSING"}
                else "Payment request processed."
            ),
            "data": response_data,
        }), 201 if created else 200

    except PaymentError as error:
        db.session.rollback()
        body = {"error": str(error)}
        if error.data is not None:
            body["data"] = error.data
        return jsonify(body), error.status_code

    except IntegrityError:
        db.session.rollback()
        active = _active_payment_for_order(order_id)
        body = {
            "error": (
                "An active payment attempt is already in progress for this order."
                if active is not None
                else "A conflicting payment request was detected. "
                "Retry using the original Idempotency-Key."
            )
        }
        if active is not None:
            body["data"] = _serialize_payment(active)
        return jsonify(body), 409

    except Exception:
        db.session.rollback()
        raise


@payments_bp.get("/api/orders/<int:order_id>/payments/<int:payment_id>")
@roles_required("customer", "staff", "admin")
def customer_get_payment_status(order_id, payment_id):
    reconcile = request.args.get("reconcile", "true").strip().lower() != "false"
    try:
        payment = get_customer_payment_status(
            order_id=order_id,
            payment_id=payment_id,
            actor=get_current_user(),
            reconcile=reconcile,
        )
        return jsonify({"data": _serialize_payment(payment)}), 200
    except PaymentError as error:
        db.session.rollback()
        return jsonify({"error": str(error)}), error.status_code


@payments_bp.post("/api/payments/mpesa/callback")
@csrf.exempt
def mpesa_callback():
    if not request.is_json:
        return jsonify({
            "ResultCode": 1,
            "ResultDesc": "Invalid content type.",
        }), 400

    payload = request.get_json(silent=True)

    if not isinstance(payload, dict):
        return jsonify({
            "ResultCode": 1,
            "ResultDesc": "Invalid callback payload.",
        }), 400

    try:
        process_mpesa_callback(payload)
        db.session.commit()

    except PaymentError as error:
        db.session.rollback()
        return jsonify({
            "ResultCode": 1,
            "ResultDesc": str(error),
        }), error.status_code

    except Exception:
        db.session.rollback()
        current_app.logger.exception(
            "Unexpected error processing M-Pesa callback."
        )
        return jsonify({
            "ResultCode": 1,
            "ResultDesc": "Callback processing failed.",
        }), 500

    return jsonify({
        "ResultCode": 0,
        "ResultDesc": "Accepted",
    }), 200
