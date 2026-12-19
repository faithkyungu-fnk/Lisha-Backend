import os
from datetime import timedelta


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
    SESSION_COOKIE_SECURE = _get_bool("SESSION_COOKIE_SECURE")
    SESSION_COOKIE_SAMESITE = os.getenv("SESSION_COOKIE_SAMESITE") or (
        "None" if SESSION_COOKIE_SECURE else "Lax"
    )
    SESSION_COOKIE_PATH = "/"

    WTF_CSRF_ENABLED = True
    WTF_CSRF_CHECK_DEFAULT = True
    WTF_CSRF_SSL_STRICT = False
    WTF_CSRF_HEADERS = ("X-CSRFToken", "X-CSRF-Token")
