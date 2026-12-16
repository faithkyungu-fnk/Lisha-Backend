import pytest
from flask import Flask

from app.services.rate_limiter import (
    RateLimitUnavailable,
    get_client_identifier,
)


@pytest.fixture
def request_app():
    app = Flask(__name__)
    app.config["TESTING"] = False
    return app


def test_uses_first_forwarded_ip(request_app):
    with request_app.test_request_context(
        "/",
        headers={"X-Forwarded-For": "203.0.113.10, 10.0.0.1"},
        environ_base={"REMOTE_ADDR": "127.0.0.1"},
    ):
        assert get_client_identifier() == "203.0.113.10"


def test_uses_real_ip_when_forwarded_header_is_missing(request_app):
    with request_app.test_request_context(
        "/",
        headers={"X-Real-IP": "203.0.113.20"},
        environ_base={"REMOTE_ADDR": "127.0.0.1"},
    ):
        assert get_client_identifier() == "203.0.113.20"


def test_uses_remote_addr_when_proxy_headers_are_missing(request_app):
    with request_app.test_request_context(
        "/",
        environ_base={"REMOTE_ADDR": "203.0.113.30"},
    ):
        assert get_client_identifier() == "203.0.113.30"


def test_rejects_missing_client_ip(request_app):
    with (
        request_app.test_request_context("/"),
        pytest.raises(RateLimitUnavailable),
    ):
        get_client_identifier()


def test_rejects_invalid_forwarded_ip(request_app):
    with (
        request_app.test_request_context(
            "/",
            headers={"X-Forwarded-For": "999.999.999.999"},
        ),
        pytest.raises(RateLimitUnavailable),
    ):
        get_client_identifier()


def test_accepts_valid_ipv6_address(request_app):
    with request_app.test_request_context(
        "/",
        headers={"X-Forwarded-For": "2001:db8::1"},
    ):
        assert get_client_identifier() == "2001:db8::1"


def test_falls_back_to_real_ip_when_forwarded_ip_is_invalid(request_app):
    with request_app.test_request_context(
        "/",
        headers={
            "X-Forwarded-For": "invalid-address",
            "X-Real-IP": "203.0.113.40",
        },
    ):
        assert get_client_identifier() == "203.0.113.40"


def test_configures_finite_upstash_http_timeout(monkeypatch):
    from types import SimpleNamespace

    import httpx

    from app.services import rate_limiter

    class FakeRedis:
        def __init__(self, **kwargs):
            self._http = SimpleNamespace(
                _client=SimpleNamespace(timeout=None)
            )

    monkeypatch.setattr(rate_limiter, "Redis", FakeRedis)

    app = Flask(__name__)
    app.config.update(
        UPSTASH_REDIS_REST_URL="https://example.upstash.io",
        UPSTASH_REDIS_REST_TOKEN="test-token",
    )

    limiter = rate_limiter.create_rate_limiter(app)

    assert limiter is not None
    assert limiter.client._http._client.timeout == httpx.Timeout(3.0)
