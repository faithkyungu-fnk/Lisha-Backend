import hashlib
import ipaddress
import logging
import math
import threading
import time
from collections import OrderedDict
from types import SimpleNamespace

import httpx
from flask import current_app, request
from upstash_ratelimit import FixedWindow, Ratelimit
from upstash_redis import Redis
from upstash_redis.errors import UpstashError

logger = logging.getLogger(__name__)

LOGIN_LIMIT = 5
LOGIN_WINDOW_SECONDS = 60

REGISTRATION_LIMIT = 3
REGISTRATION_WINDOW_SECONDS = 3600

PASSWORD_RESET_LIMIT = 5
PASSWORD_RESET_WINDOW_SECONDS = 900

MAX_MEMORY_RATE_LIMIT_ENTRIES = 10_000


class RateLimitUnavailable(Exception):
    """Raised when the configured rate-limit service is unavailable."""


class MemoryPolicy:
    """Configuration for a local in-memory fixed-window policy."""

    def __init__(self, name, max_requests, window_seconds):
        self.name = name
        self.max_requests = max_requests
        self.window_seconds = window_seconds


class InMemoryRateLimiter:
    """
    Thread-safe, bounded in-memory fixed-window rate limiter.

    Intended exclusively for local development and tests.
    Counters are not shared between processes and reset on restart.
    """

    def __init__(self, max_entries=MAX_MEMORY_RATE_LIMIT_ENTRIES):
        self.login = MemoryPolicy(
            "login",
            LOGIN_LIMIT,
            LOGIN_WINDOW_SECONDS,
        )

        self.registration = MemoryPolicy(
            "registration",
            REGISTRATION_LIMIT,
            REGISTRATION_WINDOW_SECONDS,
        )

        self.password_reset = MemoryPolicy(
            "password_reset",
            PASSWORD_RESET_LIMIT,
            PASSWORD_RESET_WINDOW_SECONDS,
        )

        self.max_entries = max_entries
        self._entries = OrderedDict()
        self._lock = threading.Lock()

    def check(self, policy, identifier):
        now = time.time()
        key = (policy.name, identifier)

        with self._lock:
            entry = self._entries.get(key)

            if entry is None or now >= entry["reset"]:
                count = 0
                reset = now + policy.window_seconds
            else:
                count = entry["count"]
                reset = entry["reset"]

            # Always increment, including rejected attempts.
            count += 1

            self._entries[key] = {
                "count": count,
                "reset": reset,
            }

            self._entries.move_to_end(key)

            while len(self._entries) > self.max_entries:
                self._entries.popitem(last=False)

            return SimpleNamespace(
                allowed=count <= policy.max_requests,
                limit=policy.max_requests,
                remaining=max(0, policy.max_requests - count),
                reset=reset,
            )


class UpstashRateLimiter:
    """Shared rate limiter backed by Upstash Redis."""

    def __init__(self, client):
        self.client = client

        self.login = Ratelimit(
            redis=client,
            limiter=FixedWindow(
                max_requests=LOGIN_LIMIT,
                window=LOGIN_WINDOW_SECONDS,
                unit="s",
            ),
            prefix="lisha:auth:login",
        )

        self.registration = Ratelimit(
            redis=client,
            limiter=FixedWindow(
                max_requests=REGISTRATION_LIMIT,
                window=REGISTRATION_WINDOW_SECONDS,
                unit="s",
            ),
            prefix="lisha:auth:registration",
        )

        self.password_reset = Ratelimit(
            redis=client,
            limiter=FixedWindow(
                max_requests=PASSWORD_RESET_LIMIT,
                window=PASSWORD_RESET_WINDOW_SECONDS,
                unit="s",
            ),
            prefix="lisha:auth:password_reset",
        )

    def check(self, policy, identifier):
        try:
            return policy.limit(identifier)
        except (
            httpx.HTTPError,
            UpstashError,
            OSError,
            TimeoutError,
        ) as exc:
            logger.warning(
                "Upstash rate-limit request failed: %s",
                type(exc).__name__,
            )
            raise RateLimitUnavailable from exc


def create_rate_limiter(app):
    backend = app.config.get(
        "RATE_LIMITER_BACKEND",
        "upstash",
    ).strip().lower()

    if backend == "memory":
        if not app.debug and not app.config.get("TESTING"):
            raise RuntimeError(
                "The in-memory rate limiter is only permitted "
                "in development and tests."
            )

        logger.warning(
            "Using the in-memory rate limiter. "
            "This is not suitable for production."
        )
        return InMemoryRateLimiter()

    if backend != "upstash":
        raise RuntimeError(
            f"Unsupported rate-limit backend: {backend}"
        )

    url = app.config.get("UPSTASH_REDIS_REST_URL")
    token = app.config.get("UPSTASH_REDIS_REST_TOKEN")

    if not url or not token:
        logger.error(
            "Upstash rate limiting is selected but credentials are missing."
        )
        return None

    client = Redis(
        url=url,
        token=token,
        rest_retries=0,
        allow_telemetry=False,
    )

    # Apply a finite timeout to authentication rate-limit requests.
    client._http._client.timeout = httpx.Timeout(3.0)

    return UpstashRateLimiter(client)


def _validated_ip(value):
    if not value or not isinstance(value, str):
        return None

    try:
        return str(ipaddress.ip_address(value.strip()))
    except ValueError:
        return None


def get_client_identifier():
    """
    Resolve the client IP using the hosting environment's trust boundary.

    Vercel:
        Trust X-Real-IP, which the platform supplies as the client IP.

    Local development and tests:
        Use the direct remote address. Ignore forwarded headers.

    Other hosting environments:
        Use REMOTE_ADDR. Configure trusted proxy handling at the
        WSGI/server boundary if the application is deployed elsewhere.
    """
    if current_app.config.get("TESTING"):
        identifier = request.remote_addr or "test-client"
        return identifier

    if current_app.config.get("IS_VERCEL"):
        identifier = _validated_ip(
            request.headers.get("X-Real-IP")
        )
    else:
        identifier = _validated_ip(request.remote_addr)

    if not identifier:
        raise RateLimitUnavailable(
            "Client IP could not be determined from a trusted source."
        )

    return identifier


def enforce_rate_limit(policy_name):
    if policy_name not in {"login", "registration", "password_reset"}:
        raise ValueError("Unknown rate-limit policy.")

    limiter = current_app.extensions.get("rate_limiter")

    if limiter is None:
        logger.error("Rate limiting is not configured")
        return {
            "error": "Authentication service temporarily unavailable."
        }, 503

    try:
        identifier = get_client_identifier()

        if current_app.config.get("TESTING"):
            identifier = hashlib.sha256(
                identifier.encode()
            ).hexdigest()

        policy = getattr(limiter, policy_name)
        result = limiter.check(policy, identifier)

    except RateLimitUnavailable:
        return {
            "error": "Authentication service temporarily unavailable."
        }, 503

    if not result.allowed:
        retry_after = max(
            1,
            math.ceil(result.reset - time.time()),
        )

        response = current_app.response_class(
            response=current_app.json.dumps({
                "error": "Too many requests. Please try again later."
            }),
            status=429,
            mimetype="application/json",
        )

        response.headers["Retry-After"] = str(retry_after)
        response.headers["X-RateLimit-Limit"] = str(result.limit)
        response.headers["X-RateLimit-Remaining"] = str(result.remaining)

        return response

    return None
