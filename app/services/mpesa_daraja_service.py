import base64
import logging
import re
import threading
import time
from datetime import datetime
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import httpx
from flask import current_app

logger = logging.getLogger(__name__)

HTTP_TIMEOUT = httpx.Timeout(10.0)
TOKEN_EXPIRY_BUFFER = 60

TOKEN_CACHE_LOCK = threading.Lock()

_token_cache = {}


class DarajaError(Exception):
    """Raised when communication with Safaricom Daraja fails."""


def _get_daraja_config():
    """Load and validate the Daraja configuration."""

    environment = current_app.config.get("MPESA_ENVIRONMENT")
    base_urls = current_app.config.get("MPESA_BASE_URLS", {})

    if environment not in base_urls:
        raise DarajaError("Unsupported M-Pesa environment.")

    config = {
        "base_url": base_urls[environment],
        "consumer_key": current_app.config.get("MPESA_CONSUMER_KEY"),
        "consumer_secret": current_app.config.get("MPESA_CONSUMER_SECRET"),
        "passkey": current_app.config.get("MPESA_PASSKEY"),
        "shortcode": current_app.config.get("MPESA_SHORTCODE"),
    }

    if not all(config.values()):
        raise DarajaError("M-Pesa configuration is incomplete.")

    return config


def _fetch_access_token(config, client):
    """Request a new OAuth access token from Safaricom."""

    try:
        response = client.get(
            f"{config['base_url']}/oauth/v1/generate",
            params={"grant_type": "client_credentials"},
            auth=(
                config["consumer_key"],
                config["consumer_secret"],
            ),
        )

        response.raise_for_status()

    except httpx.HTTPError as exc:
        logger.error(
            "Daraja OAuth request failed: %s",
            type(exc).__name__,
        )
        raise DarajaError(
            "Unable to authenticate with Safaricom."
        ) from exc

    try:
        data = response.json()
        access_token = data["access_token"]
        expires_in = int(data.get("expires_in", 3599))

    except (ValueError, KeyError, TypeError) as exc:
        raise DarajaError(
            "Safaricom returned an invalid OAuth response."
        ) from exc

    if not isinstance(access_token, str) or not access_token.strip():
        raise DarajaError("Safaricom returned an empty access token.")

    if expires_in <= 0:
        raise DarajaError("Safaricom returned an invalid token expiry.")

    return access_token, expires_in


def get_access_token(client=None):
    """Obtain and cache a Safaricom OAuth access token."""

    config = _get_daraja_config()

    cache_key = (
        config["base_url"],
        config["consumer_key"],
        config["consumer_secret"],
    )

    with TOKEN_CACHE_LOCK:
        cached = _token_cache.get(cache_key)

        if cached and time.monotonic() < cached["expires_at"]:
            return cached["access_token"]

        if client is None:
            with httpx.Client(timeout=HTTP_TIMEOUT) as managed_client:
                access_token, expires_in = _fetch_access_token(
                    config,
                    managed_client,
                )
        else:
            access_token, expires_in = _fetch_access_token(
                config,
                client,
            )

        _token_cache[cache_key] = {
            "access_token": access_token,
            "expires_at": (
                time.monotonic()
                + max(0, expires_in - TOKEN_EXPIRY_BUFFER)
            ),
        }

        return access_token


def generate_stk_password(shortcode, passkey, timestamp):
    """Generate the Base64 password required by STK Push."""

    raw_password = f"{shortcode}{passkey}{timestamp}"

    return base64.b64encode(
        raw_password.encode("utf-8")
    ).decode("utf-8")


def generate_timestamp():
    """Generate a Daraja timestamp using the Nairobi timezone."""

    return datetime.now(
        ZoneInfo("Africa/Nairobi")
    ).strftime("%Y%m%d%H%M%S")


def _validate_stk_request(
    phone_number,
    amount,
    account_reference,
    transaction_desc,
    callback_url,
):
    """Validate STK Push input before contacting Safaricom."""

    if not isinstance(phone_number, str):
        raise DarajaError("Invalid M-Pesa phone number.")

    phone_number = phone_number.strip()

    if not re.fullmatch(r"\+?254\d{9}", phone_number):
        raise DarajaError(
            "Phone number must be a valid Kenyan international number."
        )

    phone_number = phone_number.lstrip("+")

    if isinstance(amount, bool) or not isinstance(amount, int) or amount <= 0:
        raise DarajaError("Payment amount must be a positive whole number.")

    if not isinstance(account_reference, str) or not account_reference.strip():
        raise DarajaError("Account reference is required.")

    if not isinstance(transaction_desc, str) or not transaction_desc.strip():
        raise DarajaError("Transaction description is required.")

    if not isinstance(callback_url, str):
        raise DarajaError("A valid HTTPS callback URL is required.")

    try:
        parsed_url = urlsplit(callback_url)

        valid_callback_url = (
            parsed_url.scheme == "https"
            and parsed_url.hostname is not None
            and not any(char.isspace() for char in parsed_url.hostname)
            and parsed_url.port != 0
        )

    except ValueError:
        valid_callback_url = False

    if not valid_callback_url:
        raise DarajaError("A valid HTTPS callback URL is required.")

    return phone_number


def _submit_stk_push(config, payload, access_token, client):
    """Send the STK Push request to Safaricom."""

    try:
        response = client.post(
            f"{config['base_url']}/mpesa/stkpush/v1/processrequest",
            json=payload,
            headers={
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "application/json",
            },
        )

        response.raise_for_status()

    except httpx.HTTPError as exc:
        logger.error(
            "Daraja STK Push request failed: %s",
            type(exc).__name__,
        )
        raise DarajaError(
            "Unable to submit M-Pesa payment request."
        ) from exc

    try:
        data = response.json()

    except ValueError as exc:
        raise DarajaError(
            "Safaricom returned an invalid STK Push response."
        ) from exc

    if not isinstance(data, dict):
        raise DarajaError(
            "Safaricom returned an invalid STK Push response."
        )

    if str(data.get("ResponseCode")) != "0":
        logger.warning(
            "Daraja rejected STK Push request: %s",
            data.get("ResponseDescription", "Unknown provider error"),
        )
        raise DarajaError(
            "Safaricom rejected the STK Push request."
        )

    return data


def initiate_stk_push(
    phone_number,
    amount,
    account_reference,
    transaction_desc,
    callback_url,
    client=None,
):
    """Submit an STK Push request to Safaricom."""

    config = _get_daraja_config()

    phone_number = _validate_stk_request(
        phone_number,
        amount,
        account_reference,
        transaction_desc,
        callback_url,
    )

    timestamp = generate_timestamp()

    password = generate_stk_password(
        config["shortcode"],
        config["passkey"],
        timestamp,
    )

    payload = {
        "BusinessShortCode": config["shortcode"],
        "Password": password,
        "Timestamp": timestamp,
        "TransactionType": "CustomerPayBillOnline",
        "Amount": amount,
        "PartyA": phone_number,
        "PartyB": config["shortcode"],
        "PhoneNumber": phone_number,
        "CallBackURL": callback_url,
        "AccountReference": account_reference,
        "TransactionDesc": transaction_desc,
    }

    if client is None:
        with httpx.Client(timeout=HTTP_TIMEOUT) as managed_client:
            access_token = get_access_token(client=managed_client)

            return _submit_stk_push(
                config,
                payload,
                access_token,
                managed_client,
            )

    access_token = get_access_token(client=client)

    return _submit_stk_push(
        config,
        payload,
        access_token,
        client,
    )


def query_stk_push_status(checkout_request_id, client=None):
    """Query Safaricom Daraja for the status of an STK Push request."""

    if not isinstance(checkout_request_id, str) or not checkout_request_id.strip():
        raise DarajaError("A valid CheckoutRequestID is required.")

    config = _get_daraja_config()
    timestamp = generate_timestamp()
    password = generate_stk_password(
        config["shortcode"],
        config["passkey"],
        timestamp,
    )

    payload = {
        "BusinessShortCode": config["shortcode"],
        "Password": password,
        "Timestamp": timestamp,
        "CheckoutRequestID": checkout_request_id.strip(),
    }

    def _send(http_client):
        access_token = get_access_token(client=http_client)
        try:
            response = http_client.post(
                f"{config['base_url']}/mpesa/stkpushquery/v1/query",
                json=payload,
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": "application/json",
                },
            )
            response.raise_for_status()
        except httpx.HTTPError as exc:
            logger.warning(
                "Daraja STK status query failed: %s",
                type(exc).__name__,
            )
            raise DarajaError(
                "Unable to query M-Pesa payment status."
            ) from exc

        try:
            data = response.json()
        except ValueError as exc:
            raise DarajaError(
                "Safaricom returned an invalid STK status response."
            ) from exc

        if not isinstance(data, dict):
            raise DarajaError(
                "Safaricom returned an invalid STK status response."
            )

        return data

    if client is None:
        with httpx.Client(timeout=HTTP_TIMEOUT) as managed_client:
            return _send(managed_client)

    return _send(client)