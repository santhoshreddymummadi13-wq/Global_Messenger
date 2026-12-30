from __future__ import annotations

import os
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from urllib.parse import urlsplit


@dataclass(frozen=True)
class EmailSettings:
    host: str
    port: int
    sender: str
    frontend_base_url: str
    username: str | None
    password: str | None
    use_ssl: bool


class EmailConfigurationError(Exception):
    pass


class EmailDeliveryError(Exception):
    pass


def get_email_settings() -> EmailSettings | None:
    host = os.getenv("SMTP_HOST", "").strip()
    sender = os.getenv("SMTP_FROM_EMAIL", "").strip()
    frontend_base_url = os.getenv("FRONTEND_BASE_URL", "").strip().rstrip("/")
    if not host or not sender or not frontend_base_url:
        return None
    try:
        parsed_frontend_url = urlsplit(frontend_base_url)
    except ValueError as exc:
        raise EmailConfigurationError(
            "FRONTEND_BASE_URL must be an absolute web URL"
        ) from exc
    local_hosts = {"localhost", "127.0.0.1", "::1"}
    if (
        parsed_frontend_url.scheme not in {"http", "https"}
        or not parsed_frontend_url.netloc
        or (
            parsed_frontend_url.scheme != "https"
            and parsed_frontend_url.hostname not in local_hosts
        )
        or parsed_frontend_url.username is not None
        or parsed_frontend_url.password is not None
        or parsed_frontend_url.query
        or parsed_frontend_url.fragment
    ):
        raise EmailConfigurationError("FRONTEND_BASE_URL must be an absolute web URL")
    if "\r" in sender or "\n" in sender or "@" not in sender:
        raise EmailConfigurationError("SMTP_FROM_EMAIL must be a valid email address")

    username = os.getenv("SMTP_USERNAME", "").strip() or None
    password = os.getenv("SMTP_PASSWORD", "") or None
    if (username is None) != (password is None):
        raise EmailConfigurationError(
            "SMTP_USERNAME and SMTP_PASSWORD must be configured together"
        )

    use_ssl_value = os.getenv("SMTP_USE_SSL", "false").strip().lower()
    if use_ssl_value not in {"true", "false", "1", "0", "yes", "no"}:
        raise EmailConfigurationError("SMTP_USE_SSL must be true or false")
    try:
        default_port = "465" if use_ssl_value in {"true", "1", "yes"} else "587"
        port = int(os.getenv("SMTP_PORT", default_port))
    except ValueError as exc:
        raise EmailConfigurationError("SMTP_PORT must be a valid port number") from exc
    if not 1 <= port <= 65535:
        raise EmailConfigurationError("SMTP_PORT must be between 1 and 65535")

    return EmailSettings(
        host=host,
        port=port,
        sender=sender,
        frontend_base_url=frontend_base_url,
        username=username,
        password=password,
        use_ssl=use_ssl_value in {"true", "1", "yes"},
    )


def send_password_reset_email(
    settings: EmailSettings,
    recipient: str,
    reset_url: str,
) -> None:
    message = EmailMessage()
    message["Subject"] = "Reset your Global Messenger password"
    message["From"] = settings.sender
    message["To"] = recipient
    message.set_content(
        "We received a request to reset your Global Messenger password.\n\n"
        f"Use this link within 30 minutes:\n{reset_url}\n\n"
        "If you did not request this, you can ignore this email."
    )

    try:
        client: smtplib.SMTP
        if settings.use_ssl:
            client = smtplib.SMTP_SSL(
                settings.host,
                settings.port,
                timeout=20,
                context=ssl.create_default_context(),
            )
        else:
            client = smtplib.SMTP(settings.host, settings.port, timeout=20)
        with client:
            if not settings.use_ssl:
                client.starttls(context=ssl.create_default_context())
            if settings.username and settings.password:
                client.login(settings.username, settings.password)
            client.send_message(message)
    except (OSError, smtplib.SMTPException, ssl.SSLError) as exc:
        raise EmailDeliveryError from exc
