from decimal import Decimal

from sqlalchemy import select

from app.extensions import db
from app.models import Order, Payment, User
from app.services import mpesa_daraja_service, payment_service


def _csrf_headers(client):
    res = client.get("/api/auth/csrf")
    return {"X-CSRFToken": res.get_json()["csrf_token"]}


def _setup_customer_and_order(app_context, *, subtotal=Decimal("1700.00")):
    customer = User(
        full_name="Test Farmer",
        email="farmer-mpesa@example.com",
        phone="+254712345678",
        role="customer",
    )
    customer.set_password("StrongPassword123!")
    db.session.add(customer)
    db.session.flush()

    order = Order(
        order_number="LIS-2026-MPESA-1",
        channel="ONLINE",
        customer_id=customer.id,
        status="PENDING_PAYMENT",
        payment_method="MPESA",
        collection_status="AWAITING_PAYMENT",
        subtotal=subtotal,
        delivery_phone="+254712345678",
        idempotency_key="checkout-key-000000000001",
    )
    db.session.add(order)
    db.session.commit()
    return customer, order


def _login(client, identifier, password):
    return client.post(
        "/api/auth/login",
        json={"identifier": identifier, "password": password},
        headers=_csrf_headers(client),
    )


def test_same_key_same_request_reuses_payment_without_duplicate_stk(app, client, monkeypatch):
    app.config["MPESA_CALLBACK_URL"] = "https://lisha-backend.vercel.app/api/payments/mpesa/callback"
    stk_calls = []

    def fake_stk(**kwargs):
        stk_calls.append(kwargs)
        return {
            "MerchantRequestID": "MR-100",
            "CheckoutRequestID": "CR-100",
            "ResponseCode": "0",
        }

    monkeypatch.setattr(payment_service, "initiate_stk_push", fake_stk)

    with app.app_context():
        _, order = _setup_customer_and_order(app.app_context())
        order_id = order.id

    assert _login(client, "farmer-mpesa@example.com", "StrongPassword123!").status_code == 200

    headers = {**_csrf_headers(client), "Idempotency-Key": "pay-key-00000000000001"}
    first = client.post(
        f"/api/orders/{order_id}/payments/mpesa",
        json={"phone_number": "254712345678"},
        headers=headers,
    )
    second = client.post(
        f"/api/orders/{order_id}/payments/mpesa",
        json={"phone_number": "254712345678"},
        headers=headers,
    )

    assert first.status_code == 201
    assert second.status_code == 200
    assert first.get_json()["data"]["id"] == second.get_json()["data"]["id"]
    assert len(stk_calls) == 1


def test_same_key_different_phone_rejected_with_409(app, client, monkeypatch):
    app.config["MPESA_CALLBACK_URL"] = "https://lisha-backend.vercel.app/api/payments/mpesa/callback"
    monkeypatch.setattr(
        payment_service,
        "initiate_stk_push",
        lambda **kwargs: {"MerchantRequestID": "MR-101", "CheckoutRequestID": "CR-101"},
    )

    with app.app_context():
        _, order = _setup_customer_and_order(app.app_context())
        order_id = order.id

    assert _login(client, "farmer-mpesa@example.com", "StrongPassword123!").status_code == 200

    headers = {**_csrf_headers(client), "Idempotency-Key": "pay-key-00000000000002"}
    assert client.post(
        f"/api/orders/{order_id}/payments/mpesa",
        json={"phone_number": "254712345678"},
        headers=headers,
    ).status_code == 201

    conflict = client.post(
        f"/api/orders/{order_id}/payments/mpesa",
        json={"phone_number": "254799999999"},
        headers=headers,
    )
    assert conflict.status_code == 409


def test_different_key_while_active_returns_409_with_active_payment_data(app, client, monkeypatch):
    app.config["MPESA_CALLBACK_URL"] = "https://lisha-backend.vercel.app/api/payments/mpesa/callback"
    monkeypatch.setattr(
        payment_service,
        "initiate_stk_push",
        lambda **kwargs: {"MerchantRequestID": "MR-102", "CheckoutRequestID": "CR-102"},
    )

    with app.app_context():
        _, order = _setup_customer_and_order(app.app_context())
        order_id = order.id

    assert _login(client, "farmer-mpesa@example.com", "StrongPassword123!").status_code == 200

    first = client.post(
        f"/api/orders/{order_id}/payments/mpesa",
        json={"phone_number": "254712345678"},
        headers={**_csrf_headers(client), "Idempotency-Key": "tab-one-key-0000000001"},
    )
    assert first.status_code == 201
    active_id = first.get_json()["data"]["id"]

    second_tab = client.post(
        f"/api/orders/{order_id}/payments/mpesa",
        json={"phone_number": "254712345678"},
        headers={**_csrf_headers(client), "Idempotency-Key": "tab-two-key-0000000002"},
    )
    assert second_tab.status_code == 409
    body = second_tab.get_json()
    assert body["data"]["id"] == active_id
    assert body["data"]["status"] == "PENDING"


def test_stk_timeout_stays_processing_and_reconciles_via_status_query(app, client, monkeypatch):
    app.config["MPESA_CALLBACK_URL"] = "https://lisha-backend.vercel.app/api/payments/mpesa/callback"

    def timeout_stk(**kwargs):
        raise mpesa_daraja_service.DarajaError("Timeout")

    monkeypatch.setattr(payment_service, "initiate_stk_push", timeout_stk)

    with app.app_context():
        _, order = _setup_customer_and_order(app.app_context())
        order_id = order.id

    assert _login(client, "farmer-mpesa@example.com", "StrongPassword123!").status_code == 200

    res = client.post(
        f"/api/orders/{order_id}/payments/mpesa",
        json={"phone_number": "254712345678"},
        headers={**_csrf_headers(client), "Idempotency-Key": "timeout-key-0000000001"},
    )
    assert res.status_code == 502

    with app.app_context():
        payment = db.session.execute(
            select(Payment).where(Payment.order_id == order_id)
        ).scalar_one()
        assert payment.status == "PROCESSING"
        payment.checkout_request_id = "CR-TIMEOUT-1"
        payment.merchant_request_id = "MR-TIMEOUT-1"
        db.session.commit()
        payment_id = payment.id

    # Query timeout leaves it PROCESSING (unknown).
    monkeypatch.setattr(
        payment_service,
        "query_stk_push_status",
        lambda cr_id: (_ for _ in ()).throw(mpesa_daraja_service.DarajaError("Still timing out")),
    )
    still_pending = client.get(f"/api/orders/{order_id}/payments/{payment_id}")
    assert still_pending.status_code == 200
    assert still_pending.get_json()["data"]["status"] == "PROCESSING"

    # Query returning ResultCode=0 marks it SUCCESS.
    monkeypatch.setattr(
        payment_service,
        "query_stk_push_status",
        lambda cr_id: {"ResultCode": "0", "ResultDesc": "The service request is processed successfully."},
    )
    confirmed = client.get(f"/api/orders/{order_id}/payments/{payment_id}")
    assert confirmed.status_code == 200
    assert confirmed.get_json()["data"]["status"] == "SUCCESS"


def test_duplicate_callback_is_idempotent_and_retry_after_cancellation_works(app, client, monkeypatch):
    app.config["MPESA_CALLBACK_URL"] = "https://lisha-backend.vercel.app/api/payments/mpesa/callback"
    counter = {"n": 0}

    def fake_stk(**kwargs):
        counter["n"] += 1
        return {
            "MerchantRequestID": f"MR-RETRY-{counter['n']}",
            "CheckoutRequestID": f"CR-RETRY-{counter['n']}",
        }

    monkeypatch.setattr(payment_service, "initiate_stk_push", fake_stk)

    with app.app_context():
        _, order = _setup_customer_and_order(app.app_context())
        order_id = order.id

    assert _login(client, "farmer-mpesa@example.com", "StrongPassword123!").status_code == 200

    first = client.post(
        f"/api/orders/{order_id}/payments/mpesa",
        json={"phone_number": "254712345678"},
        headers={**_csrf_headers(client), "Idempotency-Key": "cancel-key-00000000001"},
    )
    assert first.status_code == 201

    cancel_cb = {
        "Body": {
            "stkCallback": {
                "MerchantRequestID": "MR-RETRY-1",
                "CheckoutRequestID": "CR-RETRY-1",
                "ResultCode": 1032,
                "ResultDesc": "Request cancelled by user",
            }
        }
    }
    assert client.post("/api/payments/mpesa/callback", json=cancel_cb).status_code == 200
    # Duplicate callback must also succeed idempotently.
    assert client.post("/api/payments/mpesa/callback", json=cancel_cb).status_code == 200

    # Retry with a new Idempotency-Key is now allowed after confirmed CANCELLED.
    retry = client.post(
        f"/api/orders/{order_id}/payments/mpesa",
        json={"phone_number": "254712345678"},
        headers={**_csrf_headers(client), "Idempotency-Key": "retry-key-000000000002"},
    )
    assert retry.status_code == 201
    assert retry.get_json()["data"]["status"] == "PENDING"


def test_already_paid_order_rejects_new_payment(app, client, monkeypatch):
    app.config["MPESA_CALLBACK_URL"] = "https://lisha-backend.vercel.app/api/payments/mpesa/callback"

    with app.app_context():
        _, order = _setup_customer_and_order(app.app_context())
        order.status = "PAID"
        db.session.add(
            Payment(
                order_id=order.id,
                idempotency_key="paid-key-0000000000001",
                method="MPESA",
                provider="MPESA",
                status="SUCCESS",
                amount=Decimal("1700.00"),
                phone_number="254712345678",
                mpesa_receipt_number="RCPT12345",
            )
        )
        db.session.commit()
        order_id = order.id

    assert _login(client, "farmer-mpesa@example.com", "StrongPassword123!").status_code == 200

    res = client.post(
        f"/api/orders/{order_id}/payments/mpesa",
        json={"phone_number": "254712345678"},
        headers={**_csrf_headers(client), "Idempotency-Key": "new-paid-key-000000002"},
    )
    assert res.status_code == 409


def test_local_07_and_01_numbers_normalize_to_254_for_stk_push(app, client, monkeypatch):
    app.config["MPESA_CALLBACK_URL"] = "https://lisha-backend.vercel.app/api/payments/mpesa/callback"
    stk_calls = []

    def fake_stk(**kwargs):
        stk_calls.append(kwargs)
        return {
            "MerchantRequestID": "MR-LOCAL-1",
            "CheckoutRequestID": "CR-LOCAL-1",
        }

    monkeypatch.setattr(payment_service, "initiate_stk_push", fake_stk)

    with app.app_context():
        _, order = _setup_customer_and_order(app.app_context())
        order_id = order.id

    assert _login(client, "farmer-mpesa@example.com", "StrongPassword123!").status_code == 200

    res = client.post(
        f"/api/orders/{order_id}/payments/mpesa",
        json={"phone_number": "0746 761 041"},
        headers={**_csrf_headers(client), "Idempotency-Key": "local-phone-key-000001"},
    )
    assert res.status_code == 201
    assert stk_calls[0]["phone_number"] == "254746761041"
    assert res.get_json()["data"]["phone_number"] == "254746761041"
