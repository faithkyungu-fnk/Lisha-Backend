import hashlib
import ipaddress
import logging
import math
import time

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


class RateLimitUnavailable(Exception):
    """Raised when the shared rate-limit service cannot be reached."""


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

    def check(self, policy, identifier):
        try:
            return policy.limit(identifier)
        except (httpx.HTTPError, UpstashError, OSError, TimeoutError) as exc:
            logger.warning(
                "Upstash rate-limit request failed: %s",
                type(exc).__name__,
            )
            raise RateLimitUnavailable from exc


def create_rate_limiter(app):
    url = app.config.get("UPSTASH_REDIS_REST_URL")
    token = app.config.get("UPSTASH_REDIS_REST_TOKEN")

    if not url or not token:
        return None

    client = Redis(
        url=url,
        token=token,
        rest_retries=0,
        allow_telemetry=False,
    )

    # The current SDK creates its HTTP client with timeout=None.
    # Apply a finite timeout to authentication rate-limit requests.
    client._http._client.timeout = httpx.Timeout(3.0)

    return UpstashRateLimiter(client)


def _validated_ip(value):
    if not value:
        return None

    try:
        return str(ipaddress.ip_address(value.strip()))
    except ValueError:
        return None


def get_client_identifier():
    if current_app.config.get("TESTING"):
        return request.remote_addr or "test-client"

    forwarded_header = request.headers.get("X-Forwarded-For", "")
    real_header = request.headers.get("X-Real-IP", "")

    # Vercel supplies the original client IP in X-Forwarded-For.
    # The first address is the client address documented by Vercel.
    forwarded_ip = _validated_ip(
        forwarded_header.split(",")[0]
    )

    real_ip = _validated_ip(real_header)
    remote_ip = _validated_ip(request.remote_addr)

    identifier = forwarded_ip or real_ip or remote_ip

    if not identifier:
        raise RateLimitUnavailable("Client IP could not be determined.")

    return identifier


def enforce_rate_limit(policy_name):
    if policy_name not in {"login", "registration"}:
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
            identifier = hashlib.sha256(identifier.encode()).hexdigest()

        policy = getattr(limiter, policy_name)
        result = limiter.check(policy, identifier)

    except RateLimitUnavailable:
        return {
            "error": "Authentication service temporarily unavailable."
        }, 503

    if not result.allowed:
        retry_after = max(1, math.ceil(result.reset - time.time()))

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
