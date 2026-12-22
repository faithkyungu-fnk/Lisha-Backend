import html
import logging
import os
from urllib.parse import urlencode

import httpx
from flask import current_app

logger = logging.getLogger(__name__)


class EmailDeliveryError(Exception):
    """Raised when an email cannot be delivered."""


def build_reset_link(raw_token):
    frontend_url = (
        current_app.config.get("FRONTEND_URL")
        or os.getenv("FRONTEND_URL")
        or "https://lisha-frontend.vercel.app"
    ).strip().rstrip("/")
    query = urlencode({"token": raw_token})
    return f"{frontend_url}/reset-password?{query}"


def send_password_reset_email(*, to_email, full_name, raw_token):
    reset_link = build_reset_link(raw_token)
    subject = "Reset your Lisha Agrovita Agrovet password"
    safe_name = html.escape(full_name or "Customer")
    safe_link = html.escape(reset_link, quote=True)

    plain_text = (
        f"Hello {full_name or 'Customer'},\n\n"
        "We received a request to reset your Lisha Agrovita Agrovet password.\n"
        f"Use the link below within 30 minutes to choose a new password:\n{reset_link}\n\n"
        "If you did not request this, you can safely ignore this email."
    )
    html_body = (
        f"<p>Hello {safe_name},</p>"
        "<p>We received a request to reset your Lisha Agrovita Agrovet password.</p>"
        f'<p><a href="{safe_link}">Reset your password</a> (expires in 30 minutes).</p>'
        "<p>If you did not request this, you can safely ignore this email.</p>"
    )

    custom_sender = current_app.extensions.get("email_sender")
    if callable(custom_sender):
        custom_sender(
            to_email=to_email,
            subject=subject,
            plain_text=plain_text,
            html_body=html_body,
            reset_link=reset_link,
            raw_token=raw_token,
        )
        return

    api_key = (
        current_app.config.get("SENDGRID_API_KEY")
        or os.getenv("SENDGRID_API_KEY")
        or ""
    ).strip()
    from_email = (
        current_app.config.get("SENDGRID_FROM_EMAIL")
        or os.getenv("SENDGRID_FROM_EMAIL")
        or "noreply@lishaagrovet.com"
    ).strip()

    if not api_key:
        if current_app.config.get("TESTING") or current_app.debug:
            logger.warning(
                "SENDGRID_API_KEY not configured; skipping email send in dev/test."
            )
            return
        raise EmailDeliveryError("Email delivery is not configured.")

    try:
        response = httpx.post(
            "https://api.sendgrid.com/v3/mail/send",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "personalizations": [{"to": [{"email": to_email}]}],
                "from": {"email": from_email},
                "subject": subject,
                "content": [
                    {"type": "text/plain", "value": plain_text},
                    {"type": "text/html", "value": html_body},
                ],
            },
            timeout=10.0,
        )
        if not 200 <= response.status_code < 300:
            raise EmailDeliveryError(
                f"SendGrid rejected the email with status {response.status_code}."
            )
    except EmailDeliveryError:
        raise
    except Exception as exc:
        logger.warning("SendGrid delivery failed: %s", type(exc).__name__)
        raise EmailDeliveryError("Could not send password reset email.") from exc
