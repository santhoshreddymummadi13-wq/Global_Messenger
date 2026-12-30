import http.client
import json
import os
from datetime import datetime, timezone
from typing import Callable
from urllib.parse import urlsplit

from sqlalchemy import select

from ..database import SessionLocal
from ..models import MessageOutboxEvent

DELIVERY_TIMEOUT_SECONDS = 8
MAX_ERROR_LENGTH = 2000


class DeliveryError(Exception):
    pass


class TemporaryDeliveryError(DeliveryError):
    pass


class PermanentDeliveryError(DeliveryError):
    pass


def _delivery_endpoint() -> tuple[str, str, int | None, str]:
    base_url = os.getenv("DELIVERY_API_URL", "http://backend:8000").strip().rstrip("/")
    parsed = urlsplit(base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise PermanentDeliveryError(
            "DELIVERY_API_URL must use http or https with a valid host"
        )
    try:
        port = parsed.port
    except ValueError as exc:
        raise PermanentDeliveryError("DELIVERY_API_URL has an invalid port") from exc
    path = f"{parsed.path.rstrip('/')}/internal/message-delivery"
    return parsed.scheme, parsed.hostname, port, path


def deliver_to_api(event: MessageOutboxEvent) -> int:
    token = os.getenv("INTERNAL_DELIVERY_TOKEN", "").strip()
    if not token:
        raise PermanentDeliveryError("INTERNAL_DELIVERY_TOKEN is not configured")

    scheme, host, port, path = _delivery_endpoint()
    payload = {
        "conversation_id": event.conversation_id,
        "message_id": event.message_id,
        "recipient_user_ids": event.recipient_user_ids,
        "event": event.payload,
    }
    body = json.dumps(payload).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "X-Internal-Token": token,
    }
    connection_cls = (
        http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
    )
    connection = connection_cls(host, port=port, timeout=DELIVERY_TIMEOUT_SECONDS)
    try:
        connection.request("POST", path, body=body, headers=headers)
        response = connection.getresponse()
        status_code = response.status
        raw_body = response.read()
    except (TimeoutError, http.client.HTTPException, OSError) as exc:
        raise TemporaryDeliveryError(
            "Could not reach the internal delivery endpoint"
        ) from exc
    finally:
        connection.close()

    if status_code >= 400:
        if status_code in {408, 425, 429} or status_code >= 500:
            raise TemporaryDeliveryError(
                f"Internal delivery endpoint returned HTTP {status_code}"
            )
        raise PermanentDeliveryError(
            f"Internal delivery endpoint returned HTTP {status_code}"
        )

    try:
        result = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise PermanentDeliveryError(
            "Internal delivery endpoint returned invalid JSON"
        ) from exc

    if not isinstance(result, dict):
        raise PermanentDeliveryError(
            "Internal delivery endpoint returned an invalid response"
        )
    session_count = result.get("sessions_notified")
    if type(session_count) is not int or session_count < 0:
        raise PermanentDeliveryError(
            "Internal delivery endpoint returned an invalid session count"
        )
    return session_count


def process_delivery_event(
    event_id: int,
    *,
    session_factory: Callable = SessionLocal,
    deliver: Callable[[MessageOutboxEvent], int] = deliver_to_api,
) -> int:
    with session_factory() as db:
        event = db.scalar(
            select(MessageOutboxEvent)
            .where(MessageOutboxEvent.id == event_id)
            .with_for_update()
        )
        if event is None:
            return 0
        if event.processed_at is not None or event.failed_at is not None:
            return 0

        event.delivery_attempts += 1
        try:
            session_count = deliver(event)
        except DeliveryError as exc:
            event.last_error = str(exc)[:MAX_ERROR_LENGTH]
            db.commit()
            raise

        event.processed_at = datetime.now(timezone.utc)
        event.last_error = None
        db.commit()
        return session_count


def record_delivery_failure(event_id: int, error: Exception) -> None:
    with SessionLocal() as db:
        event = db.scalar(
            select(MessageOutboxEvent)
            .where(MessageOutboxEvent.id == event_id)
            .with_for_update()
        )
        if event is None or event.processed_at is not None:
            return
        event.failed_at = datetime.now(timezone.utc)
        event.last_error = str(error)[:MAX_ERROR_LENGTH]
        db.commit()
