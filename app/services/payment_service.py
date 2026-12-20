from decimal import Decimal, InvalidOperation

from flask import current_app
from sqlalchemy import select

from app.extensions import db
from app.models import Order, Payment, StockReservation
from app.services.fulfillment_service import (
    FulfillmentError,
    fulfill_paid_order,
)

from app.services.mpesa_daraja_service import (
    DarajaError,
    initiate_stk_push,
)


class PaymentError(Exception):
    """Raised when a payment cannot be recorded safely."""

    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.status_code = status_code


def _money(value, field_name):
    if isinstance(value, bool) or value is None:
        raise PaymentError(f"{field_name} must be a valid monetary amount.")

    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise PaymentError(f"{field_name} must be a valid monetary amount.")

    if not amount.is_finite() or amount < 0:
        raise PaymentError(f"{field_name} must be a non-negative amount.")

    if amount.as_tuple().exponent < -2:
        raise PaymentError(
            f"{field_name} cannot have more than two decimal places."
        )

    return amount.quantize(Decimal("0.01"))


def _validate_idempotency_key(value):
    if not isinstance(value, str):
        raise PaymentError("A valid Idempotency-Key header is required.")

    value = value.strip()

    if not 16 <= len(value) <= 100:
        raise PaymentError(
            "Idempotency-Key must contain between 16 and 100 characters."
        )

    return value


def _validate_phone(value):
    if not isinstance(value, str):
        raise PaymentError("A valid M-Pesa phone number is required.")

    phone = value.strip()

    if not phone or len(phone) > 20:
        raise PaymentError("A valid M-Pesa phone number is required.")

    return phone


def _authorize_payment_actor(order, actor):
    if actor is None or actor.role not in {"staff", "admin"}:
        raise PaymentError(
            "You do not have permission to record payments.",
            403,
        )

    if not actor.is_active:
        raise PaymentError("Your account is inactive.", 403)

    if (
        order.channel == "POS"
        and order.cashier_id != actor.id
        and actor.role != "admin"
    ):
        raise PaymentError(
            "You cannot record payment for another cashier's POS order.",
            403,
        )


def _get_existing_payment(order_id, idempotency_key):
    return db.session.execute(
        select(Payment).where(
            Payment.order_id == order_id,
            Payment.idempotency_key == idempotency_key,
        )
    ).scalar_one_or_none()


def _validate_replayed_request(
    payment,
    *,
    method,
    amount_received,
    phone_number,
):
    if payment.method != method:
        raise PaymentError(
            "This Idempotency-Key was already used for a different payment.",
            409,
        )

    if method == "CASH":
        if payment.amount_received != amount_received:
            raise PaymentError(
                "This Idempotency-Key was already used with a different "
                "cash amount.",
                409,
            )
    elif payment.phone_number != phone_number:
        raise PaymentError(
            "This Idempotency-Key was already used with a different "
            "phone number.",
            409,
        )


def initiate_mpesa_payment(payment_id):
    """Submit an existing pending payment to Safaricom."""

    payment = db.session.execute(
        select(Payment)
        .where(Payment.id == payment_id)
        .with_for_update()
    ).scalar_one_or_none()

    if payment is None:
        raise PaymentError("Payment not found.", 404)

    if payment.method != "MPESA" or payment.provider != "MPESA":
        raise PaymentError("This is not an M-Pesa payment.")

    if payment.status != "PENDING":
        raise PaymentError(
            "This payment cannot be initiated.",
            409,
        )

    if payment.checkout_request_id or payment.merchant_request_id:
        raise PaymentError(
            "This payment has already been submitted to Safaricom.",
            409,
        )

    callback_url = current_app.config.get("MPESA_CALLBACK_URL")

    if not callback_url:
        raise PaymentError(
            "M-Pesa callback URL is not configured.",
            500,
        )

    amount = Decimal(str(payment.amount))

    if amount != amount.to_integral_value():
        raise PaymentError(
            "M-Pesa payments must use whole KES amounts.",
        )

    payment.status = "PROCESSING"
    db.session.commit()

    try:
        response = initiate_stk_push(
            phone_number=payment.phone_number,
            amount=int(amount),
            account_reference=f"LISHA-{payment.order_id}",
            transaction_desc=f"Payment for order {payment.order_id}",
            callback_url=callback_url,
        )

    except DarajaError as error:
        # Keep PROCESSING because a network failure does not always establish
        # whether Safaricom received the request.
        raise PaymentError(
            "Unable to confirm M-Pesa request submission. "
            "Payment requires reconciliation.",
            502,
        ) from error

    merchant_request_id = response.get("MerchantRequestID")
    checkout_request_id = response.get("CheckoutRequestID")

    if (
        not isinstance(merchant_request_id, str)
        or not merchant_request_id.strip()
        or not isinstance(checkout_request_id, str)
        or not checkout_request_id.strip()
    ):
        raise PaymentError(
            "Safaricom returned an incomplete payment response.",
            502,
        )

    payment.merchant_request_id = merchant_request_id
    payment.checkout_request_id = checkout_request_id
    payment.status = "PENDING"

    db.session.commit()

    return payment

def record_order_payment(
    *,
    order_id,
    actor,
    payload,
    idempotency_key,
    required_channel=None,
    allowed_methods=None,
):
    """Record a payment under a locked order transaction.

    Optional restrictions support specialised workflows such as Cash-only
    POS checkout. The caller owns the transaction and must commit or roll
    back.
    """
    if (
        isinstance(order_id, bool)
        or not isinstance(order_id, int)
        or order_id <= 0
    ):
        raise PaymentError("Invalid order ID.")

    if not isinstance(payload, dict):
        raise PaymentError("A valid JSON object is required.")

    idempotency_key = _validate_idempotency_key(idempotency_key)

    order = db.session.execute(
        select(Order)
        .where(Order.id == order_id)
        .with_for_update()
    ).scalar_one_or_none()

    if order is None:
        raise PaymentError("Order not found.", 404)

    _authorize_payment_actor(order, actor)

    if required_channel is not None and order.channel != required_channel:
        raise PaymentError(
            f"This payment workflow only supports {required_channel} orders.",
            403,
        )

    method = payload.get("method")

    if method not in {"CASH", "MPESA"}:
        raise PaymentError("Payment method must be CASH or MPESA.")

    if allowed_methods is not None and method not in allowed_methods:
        raise PaymentError(
            "This payment workflow does not support that payment method.",
            403,
        )

    if order.channel == "ONLINE" and method != "MPESA":
        raise PaymentError("Cash payments are not allowed for online orders.")

    if actor.role == "staff" and order.channel != "POS":
        raise PaymentError(
            "Staff can only record payments for POS orders.",
            403,
        )

    order_amount = _money(order.subtotal, "Order subtotal")

    if order_amount <= 0:
        raise PaymentError("Cannot record payment for a zero-value order.")

    amount_received = None
    phone_number = None

    if method == "CASH":
        amount_received = _money(
            payload.get("amount_received"),
            "Amount received",
        )

        if amount_received < order_amount:
            raise PaymentError(
                "Amount received is less than the order total."
            )
    else:
        phone_number = _validate_phone(payload.get("phone_number"))

    existing = _get_existing_payment(order.id, idempotency_key)

    if existing is not None:
        _validate_replayed_request(
            existing,
            method=method,
            amount_received=amount_received,
            phone_number=phone_number,
        )
        return existing, False

    if order.status != "PENDING_PAYMENT":
        raise PaymentError(
            "Only orders awaiting payment can receive a new payment.",
            409,
        )

    if order.payment_method not in {"UNSELECTED", method}:
        raise PaymentError(
            "Payment method does not match the method selected for this order.",
            409,
        )

    existing_success = db.session.execute(
        select(Payment.id)
        .where(
            Payment.order_id == order.id,
            Payment.status == "SUCCESS",
        )
        .limit(1)
    ).scalar_one_or_none()

    if existing_success is not None:
        raise PaymentError(
            "This order already has a successful payment.",
            409,
        )

    if method == "MPESA":
        payment = Payment(
            order_id=order.id,
            idempotency_key=idempotency_key,
            method="MPESA",
            provider="MPESA",
            status="PENDING",
            amount=order_amount,
            phone_number=phone_number,
        )

        order.payment_method = "MPESA"
        db.session.add(payment)
        db.session.flush()

        return payment, True

    payment = Payment(
        order_id=order.id,
        idempotency_key=idempotency_key,
        method="CASH",
        provider=None,
        status="SUCCESS",
        amount=order_amount,
        amount_received=amount_received,
        change_given=amount_received - order_amount,
    )

    order.payment_method = "CASH"
    order.status = "PAID"

    db.session.add(payment)
    db.session.flush()

    try:
        fulfill_paid_order(order.id)
    except FulfillmentError as error:
        raise PaymentError(
            f"Payment could not complete order fulfilment: {error}",
            409,
        ) from error

    if order.channel == "ONLINE":
        order.collection_status = "READY_FOR_COLLECTION"

    db.session.flush()

    return payment, True
