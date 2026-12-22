from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.extensions import db
from app.models import Order, OrderItem, Payment, StockReservation
from app.services.payment_service import (
    PaymentError,
    process_mpesa_callback,
)


@pytest.fixture
def mpesa_callback_setup(app_context, api_customer, api_pos_variant):
    order = Order(
        order_number="MPESA-CALLBACK-001",
        channel="ONLINE",
        customer_id=api_customer.id,
        status="PENDING_PAYMENT",
        payment_method="MPESA",
        currency="KES",
        subtotal=Decimal("1700.00"),
        delivery_phone="0712345678",
        idempotency_key="mpesa-callback-order-001",
    )
    db.session.add(order)
    db.session.flush()

    item = OrderItem(
        order_id=order.id,
        product_id=api_pos_variant.product_id,
        variant_id=api_pos_variant.id,
        product_name="Layers Mash",
        sku=api_pos_variant.sku,
        pack_size=Decimal("10.000"),
        unit="kg",
        quantity=2,
        unit_price=Decimal("850.00"),
        line_total=Decimal("1700.00"),
    )
    db.session.add(item)

    payment = Payment(
        order_id=order.id,
        method="MPESA",
        provider="MPESA",
        status="PENDING",
        amount=Decimal("1700.00"),
        phone_number="254712345678",
        checkout_request_id="ws_CO_CALLBACK_001",
        merchant_request_id="12345-67890",
    )
    db.session.add(payment)

    reservation = StockReservation(
        order_id=order.id,
        variant_id=api_pos_variant.id,
        quantity=2,
        status="RESERVED",
        expires_at=datetime.now(UTC) + timedelta(minutes=10),
    )
    db.session.add(reservation)

    db.session.commit()

    return {
        "order": order,
        "payment": payment,
        "reservation": reservation,
    }


def successful_callback():
    return {
        "Body": {
            "stkCallback": {
                "MerchantRequestID": "12345-67890",
                "CheckoutRequestID": "ws_CO_CALLBACK_001",
                "ResultCode": 0,
                "ResultDesc": "The service request is successful.",
                "CallbackMetadata": {
                    "Item": [
                        {"Name": "Amount", "Value": 1700},
                        {
                            "Name": "MpesaReceiptNumber",
                            "Value": "QGH1234567",
                        },
                        {
                            "Name": "TransactionDate",
                            "Value": 20261221120000,
                        },
                        {
                            "Name": "PhoneNumber",
                            "Value": 254712345678,
                        },
                    ]
                },
            }
        }
    }


def test_successful_callback_marks_payment_paid_and_fulfils_order(
    app_context,
    mpesa_callback_setup,
):
    setup = mpesa_callback_setup

    payment = process_mpesa_callback(successful_callback())

    db.session.refresh(setup["order"])
    db.session.refresh(setup["reservation"])

    assert payment.status == "SUCCESS"
    assert payment.result_code == "0"
    assert payment.mpesa_receipt_number == "QGH1234567"

    assert setup["order"].status == "PAID"
    assert setup["order"].collection_status == "READY_FOR_COLLECTION"

    assert setup["reservation"].status == "CONSUMED"


def test_failed_callback_marks_payment_failed_and_releases_reservation(
    app_context,
    mpesa_callback_setup,
):
    setup = mpesa_callback_setup
    payload = successful_callback()

    callback = payload["Body"]["stkCallback"]
    callback["ResultCode"] = 1032
    callback["ResultDesc"] = "Request cancelled by user."
    callback.pop("CallbackMetadata")

    payment = process_mpesa_callback(payload)

    db.session.refresh(setup["order"])
    db.session.refresh(setup["reservation"])

    assert payment.status == "CANCELLED"
    assert payment.result_code == "1032"

    assert setup["order"].status == "PAYMENT_FAILED"
    assert setup["reservation"].status == "RELEASED"


def test_duplicate_successful_callback_does_not_fulfil_order_twice(
    app_context,
    mpesa_callback_setup,
):
    setup = mpesa_callback_setup
    payload = successful_callback()

    # Process the original callback.
    first_payment = process_mpesa_callback(payload)

    # Process the exact same callback again.
    second_payment = process_mpesa_callback(payload)

    db.session.refresh(setup["order"])
    db.session.refresh(setup["reservation"])

    assert first_payment.id == second_payment.id
    assert second_payment.status == "SUCCESS"
    assert setup["order"].status == "PAID"
    assert setup["reservation"].status == "CONSUMED"


def test_mpesa_callback_route_accepts_successful_callback(
    client,
    app_context,
    mpesa_callback_setup,
):
    response = client.post(
        "/api/payments/mpesa/callback",
        json=successful_callback(),
    )

    assert response.status_code == 200
    assert response.get_json() == {
        "ResultCode": 0,
        "ResultDesc": "Accepted",
    }

    db.session.refresh(mpesa_callback_setup["payment"])
    db.session.refresh(mpesa_callback_setup["order"])

    assert mpesa_callback_setup["payment"].status == "SUCCESS"
    assert mpesa_callback_setup["order"].status == "PAID"


def test_mpesa_callback_route_rejects_non_json_request(client):
    response = client.post(
        "/api/payments/mpesa/callback",
        data="This is not JSON",
        content_type="text/plain",
    )

    assert response.status_code == 400
    assert response.get_json() == {
        "ResultCode": 1,
        "ResultDesc": "Invalid content type.",
    }


def test_mpesa_callback_route_rejects_non_object_json(client):
    response = client.post(
        "/api/payments/mpesa/callback",
        json=["invalid", "callback", "structure"],
    )

    assert response.status_code == 400
    assert response.get_json() == {
        "ResultCode": 1,
        "ResultDesc": "Invalid callback payload.",
    }


def test_mpesa_callback_route_rejects_unknown_checkout_request_id(
    client,
    mpesa_callback_setup,
):
    payload = successful_callback()

    payload["Body"]["stkCallback"]["CheckoutRequestID"] = (
        "unknown_checkout_request"
    )

    response = client.post(
        "/api/payments/mpesa/callback",
        json=payload,
    )

    assert response.status_code == 404
    assert response.get_json() == {
        "ResultCode": 1,
        "ResultDesc": "No matching M-Pesa payment was found.",
    }


def test_mpesa_callback_route_rejects_mismatched_merchant_request_id(
    client,
    mpesa_callback_setup,
):
    payload = successful_callback()

    payload["Body"]["stkCallback"]["MerchantRequestID"] = (
        "incorrect-merchant-request-id"
    )

    response = client.post(
        "/api/payments/mpesa/callback",
        json=payload,
    )

    assert response.status_code == 409
    assert response.get_json() == {
        "ResultCode": 1,
        "ResultDesc": "Safaricom request identifiers do not match.",
    }


def test_mpesa_callback_rejects_amount_mismatch(
    app_context,
    mpesa_callback_setup,
):
    payload = successful_callback()

    items = payload["Body"]["stkCallback"]["CallbackMetadata"]["Item"]

    amount_item = next(
        item for item in items
        if item["Name"] == "Amount"
    )

    amount_item["Value"] = 1000

    with pytest.raises(
        PaymentError,
        match="M-Pesa payment amount does not match the order",
    ):
        process_mpesa_callback(payload)

    db.session.refresh(mpesa_callback_setup["payment"])
    db.session.refresh(mpesa_callback_setup["order"])

    assert mpesa_callback_setup["payment"].status == "PENDING"
    assert mpesa_callback_setup["order"].status == "PENDING_PAYMENT"


def test_mpesa_callback_rejects_phone_number_mismatch(
    mpesa_callback_setup,
):
    order = mpesa_callback_setup["order"]
    payment = mpesa_callback_setup["payment"]
    reservation = mpesa_callback_setup["reservation"]

    callback = successful_callback()

    for item in callback["Body"]["stkCallback"]["CallbackMetadata"]["Item"]:
        if item["Name"] == "PhoneNumber":
            item["Value"] = 254722345678

    with pytest.raises(
        PaymentError,
        match="M-Pesa phone number does not match the payment",
    ):
        process_mpesa_callback(callback)

    db.session.refresh(payment)
    db.session.refresh(order)
    db.session.refresh(reservation)

    assert payment.status == "PENDING"
    assert order.status == "PENDING_PAYMENT"
    assert reservation.status == "RESERVED"


def test_duplicate_failed_callback_does_not_release_reservation_twice(
    app_context,
    mpesa_callback_setup,
):
    setup = mpesa_callback_setup
    payload = successful_callback()

    callback = payload["Body"]["stkCallback"]
    callback["ResultCode"] = 1032
    callback["ResultDesc"] = "Request cancelled by user."
    callback.pop("CallbackMetadata")

    # Process the original failure callback.
    first_payment = process_mpesa_callback(payload)

    # Process the exact same callback again.
    second_payment = process_mpesa_callback(payload)

    db.session.refresh(setup["order"])
    db.session.refresh(setup["reservation"])

    assert first_payment.id == second_payment.id
    assert second_payment.status == "CANCELLED"
    assert second_payment.result_code == "1032"

    assert setup["order"].status == "PAYMENT_FAILED"
    assert setup["reservation"].status == "RELEASED"


def test_conflicting_duplicate_failed_callback_is_rejected(
    app_context,
    mpesa_callback_setup,
):
    setup = mpesa_callback_setup
    payload = successful_callback()

    callback = payload["Body"]["stkCallback"]
    callback["ResultCode"] = 1032
    callback["ResultDesc"] = "Request cancelled by user."
    callback.pop("CallbackMetadata")

    # Process the original failure.
    first_payment = process_mpesa_callback(payload)

    # Change the result code to simulate a conflicting callback.
    callback["ResultCode"] = 1
    callback["ResultDesc"] = "A different failure."

    with pytest.raises(PaymentError) as error:
        process_mpesa_callback(payload)

    db.session.refresh(setup["payment"])
    db.session.refresh(setup["reservation"])

    assert error.value.status_code == 409
    assert first_payment.status == "CANCELLED"
    assert setup["payment"].result_code == "1032"
    assert setup["reservation"].status == "RELEASED"


def test_successful_callback_without_metadata_is_rejected(
    app_context,
    mpesa_callback_setup,
):
    payload = successful_callback()

    callback = payload["Body"]["stkCallback"]
    callback.pop("CallbackMetadata")

    with pytest.raises(PaymentError):
        process_mpesa_callback(payload)


def test_successful_callback_with_invalid_amount_is_rejected(
    app_context,
    mpesa_callback_setup,
):
    payload = successful_callback()

    items = payload["Body"]["stkCallback"]["CallbackMetadata"]["Item"]

    for item in items:
        if item["Name"] == "Amount":
            item["Value"] = "not-a-number"
            break

    with pytest.raises(PaymentError):
        process_mpesa_callback(payload)


def test_successful_callback_with_duplicate_metadata_fields_is_rejected(
    app_context,
    mpesa_callback_setup,
):
    payload = successful_callback()

    items = payload["Body"]["stkCallback"]["CallbackMetadata"]["Item"]

    # Add a second Amount field with a conflicting value.
    items.append({
        "Name": "Amount",
        "Value": 2000,
    })

    with pytest.raises(PaymentError):
        process_mpesa_callback(payload)

    payment = mpesa_callback_setup["payment"]
    db.session.refresh(payment)

    assert payment.status == "PENDING"