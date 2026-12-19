from types import SimpleNamespace

import httpx
import pytest
from flask import Flask

from app.services.rate_limiter import (
    InMemoryRateLimiter,
    RateLimitUnavailable,
    UpstashRateLimiter,
    create_rate_limiter,
    enforce_rate_limit,
    get_client_identifier,
)


@pytest.fixture
def request_app():
    app = Flask(__name__)
    app.config.update(
        TESTING=False,
        IS_VERCEL=False,
    )
    return app


@pytest.fixture
def upstash_client():
    return SimpleNamespace(
        _http=SimpleNamespace(
            _client=SimpleNamespace(timeout=None)
        )
    )


def test_local_uses_remote_addr(request_app):
    with request_app.test_request_context(
        "/",
        headers={
            "X-Forwarded-For": "203.0.113.10",
            "X-Real-IP": "203.0.113.20",
        },
        environ_base={"REMOTE_ADDR": "127.0.0.1"},
    ):
        assert get_client_identifier() == "127.0.0.1"


def test_local_ignores_forwarded_headers(request_app):
    with request_app.test_request_context(
        "/",
        headers={
            "X-Forwarded-For": "203.0.113.10",
            "X-Real-IP": "203.0.113.20",
        },
        environ_base={"REMOTE_ADDR": "203.0.113.30"},
    ):
        assert get_client_identifier() == "203.0.113.30"


def test_vercel_uses_real_ip(request_app):
    request_app.config["IS_VERCEL"] = True

    with request_app.test_request_context(
        "/",
        headers={
            "X-Real-IP": "203.0.113.20",
            "X-Forwarded-For": "198.51.100.10",
        },
        environ_base={"REMOTE_ADDR": "127.0.0.1"},
    ):
        assert get_client_identifier() == "203.0.113.20"


def test_vercel_ignores_forwarded_for(request_app):
    request_app.config["IS_VERCEL"] = True

    with request_app.test_request_context(
        "/",
        headers={
            "X-Forwarded-For": "203.0.113.10",
        },
        environ_base={"REMOTE_ADDR": "127.0.0.1"},
    ), pytest.raises(RateLimitUnavailable):
        get_client_identifier()


def test_vercel_rejects_missing_real_ip(request_app):
    request_app.config["IS_VERCEL"] = True

    with (
        request_app.test_request_context(
            "/",
            environ_base={"REMOTE_ADDR": "127.0.0.1"},
        ),
        pytest.raises(RateLimitUnavailable),
    ):
        get_client_identifier()


def test_vercel_rejects_invalid_real_ip(request_app):
    request_app.config["IS_VERCEL"] = True

    with (
        request_app.test_request_context(
            "/",
            headers={"X-Real-IP": "not-an-ip"},
        ),
        pytest.raises(RateLimitUnavailable),
    ):
        get_client_identifier()


def test_local_rejects_missing_remote_ip(request_app):
    with (
        request_app.test_request_context("/"),
        pytest.raises(RateLimitUnavailable),
    ):
        get_client_identifier()


def test_accepts_ipv6_remote_address(request_app):
    with request_app.test_request_context(
        "/",
        environ_base={"REMOTE_ADDR": "2001:db8::1"},
    ):
        assert get_client_identifier() == "2001:db8::1"


def test_testing_uses_remote_addr_and_ignores_forwarded_headers():
    app = Flask(__name__)
    app.config["TESTING"] = True

    with app.test_request_context(
        "/",
        headers={
            "X-Forwarded-For": "203.0.113.10",
            "X-Real-IP": "203.0.113.20",
        },
        environ_base={"REMOTE_ADDR": "127.0.0.1"},
    ):
        assert get_client_identifier() == "127.0.0.1"


def test_memory_limiter_rejects_requests_after_limit():
    limiter = InMemoryRateLimiter()

    results = [
        limiter.check(limiter.login, "203.0.113.10")
        for _ in range(7)
    ]

    assert [result.allowed for result in results] == [
        True,
        True,
        True,
        True,
        True,
        False,
        False,
    ]

    assert results[4].remaining == 0
    assert results[5].remaining == 0
    assert results[5].limit == 5


def test_memory_limiter_resets_after_window(monkeypatch):
    from app.services import rate_limiter

    current_time = [1000.0]
    monkeypatch.setattr(
        rate_limiter.time,
        "time",
        lambda: current_time[0],
    )

    limiter = InMemoryRateLimiter()

    for _ in range(5):
        result = limiter.check(limiter.login, "client")

    assert result.allowed is True

    result = limiter.check(limiter.login, "client")
    assert result.allowed is False

    current_time[0] += 61

    result = limiter.check(limiter.login, "client")
    assert result.allowed is True
    assert result.remaining == 4


def test_memory_limiter_keeps_clients_separate():
    limiter = InMemoryRateLimiter()

    for _ in range(5):
        limiter.check(limiter.login, "client-a")

    assert limiter.check(
        limiter.login,
        "client-a",
    ).allowed is False

    assert limiter.check(
        limiter.login,
        "client-b",
    ).allowed is True


def test_memory_limiter_is_rejected_in_production():
    app = Flask(__name__)
    app.config.update(
        DEBUG=False,
        TESTING=False,
        RATE_LIMITER_BACKEND="memory",
    )

    with pytest.raises(RuntimeError):
        create_rate_limiter(app)


def test_memory_limiter_is_allowed_in_development():
    app = Flask(__name__)
    app.config.update(
        DEBUG=True,
        TESTING=False,
        RATE_LIMITER_BACKEND="memory",
    )

    assert isinstance(create_rate_limiter(app), InMemoryRateLimiter)


def test_missing_upstash_credentials_disable_limiter():
    app = Flask(__name__)
    app.config.update(
        DEBUG=False,
        TESTING=False,
        RATE_LIMITER_BACKEND="upstash",
        UPSTASH_REDIS_REST_URL=None,
        UPSTASH_REDIS_REST_TOKEN=None,
    )

    assert create_rate_limiter(app) is None


def test_configures_finite_upstash_http_timeout(monkeypatch):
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
        RATE_LIMITER_BACKEND="upstash",
    )

    limiter = create_rate_limiter(app)

    assert limiter is not None
    assert limiter.client._http._client.timeout == httpx.Timeout(3.0)


@pytest.mark.parametrize(
    ("policy_name", "expected_limit"),
    [
        ("login", 5),
        ("registration", 3),
    ],
)
def test_upstash_creates_separate_policies(
    upstash_client,
    policy_name,
    expected_limit,
):
    limiter = UpstashRateLimiter(upstash_client)

    policy = getattr(limiter, policy_name)

    assert policy is not None
    assert policy._prefix == f"lisha:auth:{policy_name}"


def test_upstash_check_returns_allowed_response_unchanged(
    upstash_client,
):
    limiter = UpstashRateLimiter(upstash_client)
    response = SimpleNamespace(
        allowed=True,
        limit=5,
        remaining=4,
        reset=2000.0,
    )

    class FakePolicy:
        def limit(self, identifier):
            assert identifier == "203.0.113.10"
            return response

    result = limiter.check(
        FakePolicy(),
        "203.0.113.10",
    )

    assert result is response
    assert result.allowed is True
    assert result.remaining == 4
    assert result.reset == 2000.0


def test_upstash_check_returns_rejected_response_unchanged(
    upstash_client,
):
    limiter = UpstashRateLimiter(upstash_client)
    response = SimpleNamespace(
        allowed=False,
        limit=5,
        remaining=0,
        reset=2000.0,
    )

    class FakePolicy:
        def limit(self, identifier):
            return response

    result = limiter.check(FakePolicy(), "client")

    assert result is response
    assert result.allowed is False
    assert result.remaining == 0


@pytest.mark.parametrize(
    "error",
    [
        httpx.TimeoutException("request timed out"),
        httpx.ConnectError("connection failed"),
        OSError("network unavailable"),
        TimeoutError("operation timed out"),
    ],
)
def test_upstash_network_failures_raise_rate_limit_unavailable(
    upstash_client,
    error,
):
    limiter = UpstashRateLimiter(upstash_client)

    class FakePolicy:
        def limit(self, identifier):
            raise error

    with pytest.raises(RateLimitUnavailable) as exc_info:
        limiter.check(FakePolicy(), "client")

    assert exc_info.value.__cause__ is error


def test_upstash_error_raises_rate_limit_unavailable(upstash_client):
    from upstash_redis.errors import UpstashError

    limiter = UpstashRateLimiter(upstash_client)

    class FakePolicy:
        def limit(self, identifier):
            raise UpstashError("Redis request failed")

    with pytest.raises(RateLimitUnavailable) as exc_info:
        limiter.check(FakePolicy(), "client")

    assert isinstance(exc_info.value.__cause__, UpstashError)


def test_enforce_rate_limit_allows_request(request_app):
    limiter = InMemoryRateLimiter()
    request_app.config["TESTING"] = True
    request_app.extensions["rate_limiter"] = limiter

    with request_app.test_request_context("/"):
        assert enforce_rate_limit("login") is None


def test_enforce_rate_limit_returns_429_with_headers(request_app):
    request_app.config["TESTING"] = True
    request_app.extensions["rate_limiter"] = InMemoryRateLimiter()

    with request_app.test_request_context("/"):
        for _ in range(5):
            assert enforce_rate_limit("login") is None

        response = enforce_rate_limit("login")

        assert response.status_code == 429
        assert response.mimetype == "application/json"
        assert response.get_json() == {
            "error": "Too many requests. Please try again later."
        }
        assert response.headers["Retry-After"] == "60"
        assert response.headers["X-RateLimit-Limit"] == "5"
        assert response.headers["X-RateLimit-Remaining"] == "0"


def test_enforce_rate_limit_returns_503_when_limiter_missing(
    request_app,
):
    request_app.extensions["rate_limiter"] = None

    with request_app.test_request_context("/"):
        result = enforce_rate_limit("login")

        assert result[1] == 503
        assert result[0]["error"] == (
            "Authentication service temporarily unavailable."
        )


def test_enforce_rate_limit_returns_503_when_upstash_fails(
    request_app,
):
    request_app.config["TESTING"] = True

    class FailingLimiter:
        login = object()

        def check(self, policy, identifier):
            raise RateLimitUnavailable

    request_app.extensions["rate_limiter"] = FailingLimiter()

    with request_app.test_request_context("/"):
        result = enforce_rate_limit("login")

        assert result[1] == 503
        assert result[0]["error"] == (
            "Authentication service temporarily unavailable."
        )


def test_enforce_rate_limit_returns_503_for_untrusted_client_ip(
    request_app,
):
    request_app.config["IS_VERCEL"] = True
    request_app.extensions["rate_limiter"] = InMemoryRateLimiter()

    with request_app.test_request_context(
        "/",
        environ_base={"REMOTE_ADDR": "127.0.0.1"},
    ):
        result = enforce_rate_limit("login")

        assert result[1] == 503
        assert result[0]["error"] == (
            "Authentication service temporarily unavailable."
        )


def test_enforce_rate_limit_rejects_unknown_policy(request_app):
    with (
        request_app.test_request_context("/"),
        pytest.raises(ValueError, match="Unknown rate-limit policy"),
    ):
        enforce_rate_limit("password-reset")
