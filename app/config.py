import os
from datetime import timedelta
from typing import ClassVar


def _get_bool(name, default=False):
    value = os.getenv(name)

    if value is None:
        return default

    return value.strip().lower() in {"1", "true", "yes", "on"}


def _get_origins():
    raw_origins = os.getenv(
        "CORS_ORIGINS",
        "http://localhost:5173,https://lisha-frontend.vercel.app",
    )

    return [
        origin.strip().rstrip("/")
        for origin in raw_origins.split(",")
        if origin.strip()
    ]


class Config:
    SECRET_KEY = os.getenv("SECRET_KEY")
    SQLALCHEMY_DATABASE_URI = os.getenv("DATABASE_URL")
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    DEBUG = _get_bool("FLASK_DEBUG")
    IS_VERCEL = _get_bool("VERCEL")

    CORS_ORIGINS = _get_origins()

    FRONTEND_URL = os.getenv(
        "FRONTEND_URL",
        "https://lisha-frontend.vercel.app",
    )
    SENDGRID_API_KEY = os.getenv("SENDGRID_API_KEY", "")
    SENDGRID_FROM_EMAIL = os.getenv(
        "SENDGRID_FROM_EMAIL",
        "noreply@lishaagrovet.com",
    )
    GMAIL_USER = os.getenv("GMAIL_USER", "")
    GMAIL_APP_PASSWORD = os.getenv("GMAIL_APP_PASSWORD", "")

    # Safaricom Daraja (M-Pesa)
    MPESA_ENVIRONMENT = os.getenv("MPESA_ENVIRONMENT", "sandbox").strip().lower()
    MPESA_CONSUMER_KEY = os.getenv("MPESA_CONSUMER_KEY")
    MPESA_CONSUMER_SECRET = os.getenv("MPESA_CONSUMER_SECRET")
    MPESA_PASSKEY = os.getenv("MPESA_PASSKEY")
    MPESA_SHORTCODE = os.getenv("MPESA_SHORTCODE")
    MPESA_CALLBACK_URL = os.getenv("MPESA_CALLBACK_URL")

    MPESA_BASE_URLS: ClassVar[dict[str, str]] = {
        "sandbox": "https://sandbox.safaricom.co.ke",
        "production": "https://api.safaricom.co.ke",
    }

    UPSTASH_REDIS_REST_URL = (
        os.getenv("LISHA_RATE_LIMIT_KV_REST_API_URL")
        or os.getenv("KV_REST_API_URL")
    )

    UPSTASH_REDIS_REST_TOKEN = (
        os.getenv("LISHA_RATE_LIMIT_KV_REST_API_TOKEN")
        or os.getenv("KV_REST_API_TOKEN")
    )

    RATE_LIMITER_BACKEND = os.getenv(
        "RATE_LIMITER_BACKEND",
        "upstash",
    ).strip().lower()

    SESSION_PERMANENT = True
    PERMANENT_SESSION_LIFETIME = timedelta(hours=12)

    SESSION_COOKIE_NAME = "lisha_session"
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SECURE = _get_bool(
        "SESSION_COOKIE_SECURE",
        IS_VERCEL,
    )
    SESSION_COOKIE_SAMESITE = os.getenv("SESSION_COOKIE_SAMESITE") or (
        "None" if SESSION_COOKIE_SECURE else "Lax"
    )
    SESSION_COOKIE_PATH = "/"

    WTF_CSRF_ENABLED = True
    WTF_CSRF_CHECK_DEFAULT = True
    WTF_CSRF_SSL_STRICT = False
    WTF_CSRF_HEADERS = ("X-CSRFToken", "X-CSRF-Token")
