from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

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
    query_stk_push_status,
)


class PaymentError(Exception):
    """Raised when a payment cannot be recorded safely."""

    def __init__(self, message, status_code=400, data=None):
        super().__init__(message)
        self.status_code = status_code
        self.data = data

def _parse_mpesa_callback(payload):
    """Validate and extract the Safaricom STK callback payload."""

    if not isinstance(payload, dict):
        raise PaymentError("Invalid M-Pesa callback payload.")

    body = payload.get("Body")

    if not isinstance(body, dict):
        raise PaymentError("Invalid M-Pesa callback body.")

    callback = body.get("stkCallback")

    if not isinstance(callback, dict):
        raise PaymentError("Invalid STK callback data.")

    merchant_request_id = callback.get("MerchantRequestID")
    checkout_request_id = callback.get("CheckoutRequestID")
    result_code = callback.get("ResultCode")
    result_description = callback.get("ResultDesc")

    if (
        not isinstance(merchant_request_id, str)
        or not merchant_request_id.strip()
        or not isinstance(checkout_request_id, str)
        or not checkout_request_id.strip()
    ):
        raise PaymentError("Invalid Safaricom request identifiers.")

    if isinstance(result_code, bool):
        raise PaymentError("Invalid Safaricom result code.")

    try:
        result_code = int(result_code)
    except (TypeError, ValueError):
        raise PaymentError("Invalid Safaricom result code.")

    if not isinstance(result_description, str):
        raise PaymentError("Invalid Safaricom result description.")

    result = {
        "merchant_request_id": merchant_request_id.strip(),
        "checkout_request_id": checkout_request_id.strip(),
        "result_code": result_code,
        "result_description": result_description.strip(),
    }

    # Failed STK requests may not contain CallbackMetadata.
    if result_code != 0:
        return result

    metadata = callback.get("CallbackMetadata")

    if not isinstance(metadata, dict):
        raise PaymentError("Successful callback is missing metadata.")

    items = metadata.get("Item")

    if not isinstance(items, list):
        raise PaymentError("Invalid M-Pesa callback metadata.")

    values = {}

    for item in items:
        if not isinstance(item, dict):
            raise PaymentError("Invalid M-Pesa metadata item.")

        name = item.get("Name")

        if not isinstance(name, str) or name in values:
            raise PaymentError("Invalid or duplicate M-Pesa metadata field.")

        values[name] = item.get("Value")

    amount = values.get("Amount")
    receipt = values.get("MpesaReceiptNumber")
    transaction_date = values.get("TransactionDate")
    phone_number = values.get("PhoneNumber")

    if (
        isinstance(amount, bool)
        or amount is None
        or not isinstance(receipt, str)
        or not receipt.strip()
        or transaction_date is None
        or isinstance(transaction_date, bool)
        or phone_number is None
        or isinstance(phone_number, bool)
    ):
        raise PaymentError("Successful callback contains incomplete metadata.")

    try:
        amount = Decimal(str(amount))
    except (InvalidOperation, ValueError):
        raise PaymentError("Invalid M-Pesa transaction amount.")

    if not amount.is_finite() or amount <= 0:
        raise PaymentError("Invalid M-Pesa transaction amount.")

    try:
        transaction_date = datetime.strptime(
            str(transaction_date),
            "%Y%m%d%H%M%S",
        ).replace(tzinfo=ZoneInfo("Africa/Nairobi"))
    except (TypeError, ValueError):
        raise PaymentError("Invalid M-Pesa transaction date.")

    return {
        **result,
        "amount": amount.quantize(Decimal("0.01")),
        "receipt": receipt.strip(),
        "transaction_date": transaction_date,
        "phone_number": str(phone_number),
    }


#Helper Function
def _normalize_mpesa_phone(value):
    """Normalize Kenyan M-Pesa phone numbers to 254XXXXXXXXX."""

    if isinstance(value, bool) or value is None:
        raise PaymentError("Invalid M-Pesa phone number.")

    phone = "".join(ch for ch in str(value).strip() if ch.isdigit() or ch == "+")
    phone = phone.removeprefix("+")

    if phone.startswith("0") and len(phone) == 10:
        phone = "254" + phone[1:]
    elif len(phone) == 9 and phone[0] in {"1", "7"}:
        phone = "254" + phone

    if (
        len(phone) == 12
        and phone.startswith("254")
        and phone[3] in {"1", "7"}
        and phone.isdigit()
    ):
        return phone

    raise PaymentError("Invalid M-Pesa phone number.")


def _terminal_status_for_result_code(result_code):
    if int(result_code) == 1032:
        return "CANCELLED"
    if int(result_code) == 1037:
        return "EXPIRED"
    return "FAILED"


def _release_order_reservations(order):
    now = datetime.now(UTC)

    reservations = db.session.execute(
        select(StockReservation)
        .where(
            StockReservation.order_id == order.id,
            StockReservation.status == "RESERVED",
        )
        .with_for_update()
    ).scalars().all()

    for reservation in reservations:
        expires_at = reservation.expires_at

        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=UTC)
        else:
            expires_at = expires_at.astimezone(UTC)

        reservation.status = (
            "EXPIRED"
            if expires_at <= now
            else "RELEASED"
        )


def _payment_summary(payment):
    return {
        "id": payment.id,
        "order_id": payment.order_id,
        "method": payment.method,
        "provider": payment.provider,
        "status": payment.status,
        "amount": str(Decimal(payment.amount)),
        "phone_number": payment.phone_number,
        "mpesa_receipt_number": payment.mpesa_receipt_number,
        "created_at": payment.created_at.isoformat(),
        "updated_at": payment.updated_at.isoformat(),
    }


def process_mpesa_callback(payload):
    """Process a Safaricom STK Push callback safely."""

    callback = _parse_mpesa_callback(payload)

    payment = db.session.execute(
        select(Payment).where(
            Payment.checkout_request_id
            == callback["checkout_request_id"]
        )
    ).scalar_one_or_none()

    if payment is None:
        raise PaymentError(
            "No matching M-Pesa payment was found.",
            404,
        )

    # Lock the order first, maintaining the order-before-payment
    # locking convention used by the existing payment service.
    order = db.session.execute(
        select(Order)
        .where(Order.id == payment.order_id)
        .with_for_update()
    ).scalar_one_or_none()

    if order is None:
        raise PaymentError("Associated order was not found.", 404)

    payment = db.session.execute(
        select(Payment)
        .where(Payment.id == payment.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()

    if payment is None:
        raise PaymentError("Payment was not found.", 404)

    if (
        payment.checkout_request_id
        != callback["checkout_request_id"]
        or payment.merchant_request_id
        != callback["merchant_request_id"]
    ):
        raise PaymentError(
            "Safaricom request identifiers do not match.",
            409,
        )

    # Safely acknowledge an identical duplicate callback.
    if payment.status in {"SUCCESS", "FAILED", "CANCELLED", "EXPIRED"}:
        if (
            payment.result_code == str(callback["result_code"])
            and (
                callback["result_code"] != 0
                or payment.mpesa_receipt_number
                == callback["receipt"]
            )
        ):
            return payment

        raise PaymentError(
            "Conflicting callback received for a completed payment.",
            409,
        )

    if payment.status not in {"PENDING", "PROCESSING"}:
        raise PaymentError(
            "Payment is not awaiting callback processing.",
            409,
        )

    if callback["result_code"] != 0:
        payment.status = _terminal_status_for_result_code(
            callback["result_code"]
        )
        payment.result_code = str(callback["result_code"])
        payment.result_description = callback["result_description"]

        order.status = "PAYMENT_FAILED"
        order.collection_status = "AWAITING_PAYMENT"

        # Release reservations belonging to this failed/cancelled/expired payment.
        _release_order_reservations(order)

        db.session.commit()
        return payment

    # Verify the successful transaction details.
    if callback["amount"] != Decimal(str(payment.amount)):
        raise PaymentError(
            "M-Pesa payment amount does not match the order.",
            409,
        )

    if (
        _normalize_mpesa_phone(callback["phone_number"])
        != _normalize_mpesa_phone(payment.phone_number)
    ):
        raise PaymentError(
            "M-Pesa phone number does not match the payment.",
            409,
        )

    payment.status = "SUCCESS"
    payment.result_code = "0"
    payment.result_description = callback["result_description"]
    payment.mpesa_receipt_number = callback["receipt"]
    payment.transaction_date = callback["transaction_date"]

    order.status = "PAID"

    try:
        # Fulfilment gets its own savepoint. If stock validation fails,
        # payment success must still be committed.
        with db.session.begin_nested():
            fulfill_paid_order(order.id)

    except FulfillmentError as error:
        current_app.logger.error(
            "M-Pesa payment %s succeeded, but order %s "
            "requires fulfilment reconciliation: %s",
            payment.id,
            order.id,
            error,
        )

    else:
        if order.channel == "ONLINE":
            order.collection_status = "READY_FOR_COLLECTION"

    db.session.commit()

    return payment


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

    if not phone or len(phone) > 25:
        raise PaymentError("A valid M-Pesa phone number is required.")

    return _normalize_mpesa_phone(phone)


def _authorize_payment_actor(order, actor):
    if actor is None or actor.role not in {"customer", "staff", "admin"}:
        raise PaymentError(
            "You do not have permission to record payments.",
            403,
        )

    if not actor.is_active:
        raise PaymentError("Your account is inactive.", 403)

    # Customers can only pay for their own online orders.
    if actor.role == "customer":
        if (
            order.channel != "ONLINE"
            or order.customer_id != actor.id
        ):
            raise PaymentError("Order not found.", 404)

        return

    # Preserve the existing POS restriction for staff.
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

    active_payment = db.session.execute(
        select(Payment)
        .where(
            Payment.order_id == order.id,
            Payment.status.in_(("PENDING", "PROCESSING")),
        )
        .limit(1)
    ).scalar_one_or_none()

    if active_payment is not None:
        raise PaymentError(
            "An active payment attempt is already in progress for this order.",
            409,
            data=_payment_summary(active_payment),
        )

    if order.status == "PAYMENT_FAILED":
        order.status = "PENDING_PAYMENT"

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


def get_customer_payment_status(*, order_id, payment_id, actor, reconcile=True):
    """Retrieve a customer's payment and optionally confirm status via STK Query."""

    order = db.session.execute(
        select(Order).where(Order.id == order_id)
    ).scalar_one_or_none()

    if order is None:
        raise PaymentError("Order not found.", 404)

    _authorize_payment_actor(order, actor)

    payment = db.session.execute(
        select(Payment).where(
            Payment.id == payment_id,
            Payment.order_id == order.id,
        )
    ).scalar_one_or_none()

    if payment is None:
        raise PaymentError("Payment not found.", 404)

    if (
        reconcile
        and payment.method == "MPESA"
        and payment.status in {"PENDING", "PROCESSING"}
        and payment.checkout_request_id
    ):
        try:
            query_response = query_stk_push_status(
                payment.checkout_request_id
            )
        except DarajaError:
            # Timeouts / network failures leave status as PENDING/PROCESSING (unknown).
            return payment

        raw_code = query_response.get("ResultCode")
        if raw_code is not None and not isinstance(raw_code, bool):
            try:
                result_code = int(raw_code)
            except (TypeError, ValueError):
                return payment

            order = db.session.execute(
                select(Order)
                .where(Order.id == order_id)
                .with_for_update()
            ).scalar_one()
            payment = db.session.execute(
                select(Payment)
                .where(Payment.id == payment_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            ).scalar_one()

            if payment.status not in {"PENDING", "PROCESSING"}:
                return payment

            result_desc = str(
                query_response.get("ResultDesc") or ""
            ).strip()[:255]

            if result_code == 0:
                payment.status = "SUCCESS"
                payment.result_code = "0"
                payment.result_description = result_desc or "Payment confirmed."
                order.status = "PAID"
                try:
                    with db.session.begin_nested():
                        fulfill_paid_order(order.id)
                except FulfillmentError as error:
                    current_app.logger.error(
                        "M-Pesa payment %s confirmed via query, but order %s "
                        "requires fulfilment reconciliation: %s",
                        payment.id,
                        order.id,
                        error,
                    )
                else:
                    if order.channel == "ONLINE":
                        order.collection_status = "READY_FOR_COLLECTION"
                db.session.commit()
            else:
                payment.status = _terminal_status_for_result_code(result_code)
                payment.result_code = str(result_code)
                payment.result_description = (
                    result_desc or "Payment was not completed."
                )
                order.status = "PAYMENT_FAILED"
                order.collection_status = "AWAITING_PAYMENT"
                _release_order_reservations(order)
                db.session.commit()

    return payment
