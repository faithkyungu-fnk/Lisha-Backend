import base64
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx
import pytest

from app.services import mpesa_daraja_service as daraja


@pytest.fixture
def daraja_config(app):
    app.config.update(
        MPESA_ENVIRONMENT="sandbox",
        MPESA_BASE_URLS={
            "sandbox": "https://sandbox.safaricom.co.ke",
        },
        MPESA_CONSUMER_KEY="test-consumer-key",
        MPESA_CONSUMER_SECRET="test-consumer-secret",
        MPESA_PASSKEY="test-passkey",
        MPESA_SHORTCODE="174379",
    )

    with app.app_context():
        yield


@pytest.fixture(autouse=True)
def clear_token_cache():
    daraja._token_cache.clear()
    yield
    daraja._token_cache.clear()


class FakeResponse:
    def __init__(self, data, status_code=200):
        self._data = data
        self.status_code = status_code

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            request = httpx.Request("GET", "https://example.com")
            response = httpx.Response(
                self.status_code,
                request=request,
            )
            raise httpx.HTTPStatusError(
                "HTTP error",
                request=request,
                response=response,
            )


class FakeHTTPClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.get_calls = []
        self.post_calls = []

    def get(self, url, **kwargs):
        self.get_calls.append((url, kwargs))
        return self.responses.pop(0)

    def post(self, url, **kwargs):
        self.post_calls.append((url, kwargs))
        return self.responses.pop(0)


def test_generate_stk_password():
    password = daraja.generate_stk_password(
        "174379",
        "test-passkey",
        "20261220120000",
    )

    expected = base64.b64encode(
        b"174379test-passkey20261220120000"
    ).decode("utf-8")

    assert password == expected


def test_generate_timestamp_uses_nairobi_timezone():
    timestamp = daraja.generate_timestamp()

    actual = datetime.strptime(
        timestamp,
        "%Y%m%d%H%M%S",
    ).replace(tzinfo=ZoneInfo("Africa/Nairobi"))

    expected = datetime.now(ZoneInfo("Africa/Nairobi"))

    assert abs((expected - actual).total_seconds()) < 5

def test_get_access_token(daraja_config):
    client = FakeHTTPClient([
        FakeResponse({
            "access_token": "test-access-token",
            "expires_in": "3599",
        })
    ])

    token = daraja.get_access_token(client=client)

    assert token == "test-access-token"
    assert len(client.get_calls) == 1

    url, kwargs = client.get_calls[0]

    assert url == (
        "https://sandbox.safaricom.co.ke/oauth/v1/generate"
    )
    assert kwargs["params"] == {
        "grant_type": "client_credentials",
    }
    assert kwargs["auth"] == (
        "test-consumer-key",
        "test-consumer-secret",
    )


def test_get_access_token_uses_cache(daraja_config):
    client = FakeHTTPClient([
        FakeResponse({
            "access_token": "cached-token",
            "expires_in": "3599",
        })
    ])

    first_token = daraja.get_access_token(client=client)
    second_token = daraja.get_access_token(client=client)

    assert first_token == second_token == "cached-token"
    assert len(client.get_calls) == 1


def test_initiate_stk_push(daraja_config):
    client = FakeHTTPClient([
        FakeResponse({
            "access_token": "test-access-token",
            "expires_in": "3599",
        }),
        FakeResponse({
            "ResponseCode": "0",
            "ResponseDescription": "Success. Request accepted for processing",
            "MerchantRequestID": "merchant-123",
            "CheckoutRequestID": "checkout-123",
        }),
    ])

    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(
            daraja,
            "generate_timestamp",
            lambda: "20261220120000",
        )

        result = daraja.initiate_stk_push(
            phone_number="+254712345678",
            amount=100,
            account_reference="LISHA-ORDER-1",
            transaction_desc="Lisha order payment",
            callback_url="https://example.com/api/payments/callback",
            client=client,
        )

    assert result["ResponseCode"] == "0"
    assert len(client.get_calls) == 1
    assert len(client.post_calls) == 1

    url, kwargs = client.post_calls[0]

    assert url == (
        "https://sandbox.safaricom.co.ke/"
        "mpesa/stkpush/v1/processrequest"
    )

    payload = kwargs["json"]

    assert payload["BusinessShortCode"] == "174379"
    assert payload["Password"] == daraja.generate_stk_password(
        "174379",
        "test-passkey",
        "20261220120000",
    )
    assert payload["Timestamp"] == "20261220120000"
    assert payload["Amount"] == 100
    assert payload["PartyA"] == "254712345678"
    assert payload["PhoneNumber"] == "254712345678"
    assert payload["CallBackURL"] == (
        "https://example.com/api/payments/callback"
    )

    assert kwargs["headers"]["Authorization"] == (
        "Bearer test-access-token"
    )


@pytest.mark.parametrize(
    "phone_number",
    [
        "0712345678",
        "2547123456789",
        "invalid",
        "",
    ],
)
def test_initiate_stk_push_rejects_invalid_phone(
    daraja_config,
    phone_number,
):
    with pytest.raises(daraja.DarajaError):
        daraja.initiate_stk_push(
            phone_number=phone_number,
            amount=100,
            account_reference="LISHA-ORDER-1",
            transaction_desc="Lisha order payment",
            callback_url="https://example.com/callback",
            client=FakeHTTPClient([]),
        )


@pytest.mark.parametrize("amount", [0, -1, 1.5, True, "100"])
def test_initiate_stk_push_rejects_invalid_amount(
    daraja_config,
    amount,
):
    with pytest.raises(daraja.DarajaError):
        daraja.initiate_stk_push(
            phone_number="+254712345678",
            amount=amount,
            account_reference="LISHA-ORDER-1",
            transaction_desc="Lisha order payment",
            callback_url="https://example.com/callback",
            client=FakeHTTPClient([]),
        )


def test_oauth_http_error_becomes_daraja_error(daraja_config):
    client = FakeHTTPClient([
        FakeResponse({}, status_code=401),
    ])

    with pytest.raises(daraja.DarajaError):
        daraja.get_access_token(client=client)


def test_oauth_timeout_becomes_daraja_error(daraja_config):
    class TimeoutClient:
        def get(self, url, **kwargs):
            raise httpx.TimeoutException("Request timed out")

    with pytest.raises(daraja.DarajaError):
        daraja.get_access_token(client=TimeoutClient())


def test_incomplete_configuration_raises_error(app):
    app.config["MPESA_CONSUMER_KEY"] = None

    with app.app_context():
        with pytest.raises(daraja.DarajaError):
            daraja.get_access_token(client=FakeHTTPClient([]))


def test_stk_push_rejection_becomes_daraja_error(daraja_config):
    client = FakeHTTPClient([
        FakeResponse({
            "access_token": "test-access-token",
            "expires_in": "3599",
        }),
        FakeResponse({
            "ResponseCode": "1",
            "ResponseDescription": "Rejected",
        }),
    ])

    with pytest.raises(daraja.DarajaError):
        daraja.initiate_stk_push(
            phone_number="+254712345678",
            amount=100,
            account_reference="LISHA-ORDER-1",
            transaction_desc="Lisha order payment",
            callback_url="https://example.com/callback",
            client=client,
        )


def test_stk_push_timeout_becomes_daraja_error(daraja_config):
    class TimeoutClient:
        def get(self, url, **kwargs):
            return FakeResponse({
                "access_token": "test-access-token",
                "expires_in": "3599",
            })

        def post(self, url, **kwargs):
            raise httpx.TimeoutException("Request timed out")

    with pytest.raises(daraja.DarajaError):
        daraja.initiate_stk_push(
            phone_number="+254712345678",
            amount=100,
            account_reference="LISHA-ORDER-1",
            transaction_desc="Lisha order payment",
            callback_url="https://example.com/callback",
            client=TimeoutClient(),
        )


def test_stk_push_invalid_json_becomes_daraja_error(daraja_config):
    class InvalidJSONResponse:
        def raise_for_status(self):
            pass

        def json(self):
            raise ValueError("Invalid JSON")

    client = FakeHTTPClient([
        FakeResponse({
            "access_token": "test-access-token",
            "expires_in": "3599",
        }),
        InvalidJSONResponse(),
    ])

    with pytest.raises(daraja.DarajaError):
        daraja.initiate_stk_push(
            phone_number="+254712345678",
            amount=100,
            account_reference="LISHA-ORDER-1",
            transaction_desc="Lisha order payment",
            callback_url="https://example.com/callback",
            client=client,
        )


@pytest.mark.parametrize(
    "callback_url",
    [
        "http://example.com/callback",
        "https://",
        "https:// ",
        "https://example.com:invalid/callback",
        "",
        None,
    ],
)
def test_initiate_stk_push_rejects_invalid_callback_url(
    daraja_config,
    callback_url,
):
    client = FakeHTTPClient([])

    with pytest.raises(daraja.DarajaError):
        daraja.initiate_stk_push(
            phone_number="+254712345678",
            amount=100,
            account_reference="LISHA-ORDER-1",
            transaction_desc="Lisha order payment",
            callback_url=callback_url,
            client=client,
        )

    assert client.get_calls == []
    assert client.post_calls == []