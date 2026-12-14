from datetime import datetime, timedelta, timezone
import logging
import signal
import threading

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from kombu.exceptions import OperationalError

from ..celery_app import celery_app, declare_delivery_queues
from ..database import SessionLocal
from ..models import MessageOutboxEvent

logger = logging.getLogger(__name__)
DELIVERY_TASK_NAME = "backend.app.tasks.message_tasks.deliver_message_event"
OUTBOX_BATCH_SIZE = 50
POLL_INTERVAL_SECONDS = 1
MAX_PUBLISH_BACKOFF_SECONDS = 300


def publish_pending_events(
    db: Session,
    *,
    publisher=celery_app,
    now: datetime | None = None,
    limit: int = OUTBOX_BATCH_SIZE,
) -> int:
    current_time = now or datetime.now(timezone.utc)
    events = db.scalars(
        select(MessageOutboxEvent)
        .where(
            MessageOutboxEvent.published_at.is_(None),
            MessageOutboxEvent.available_at <= current_time,
            MessageOutboxEvent.failed_at.is_(None),
        )
        .order_by(MessageOutboxEvent.id)
        .limit(limit)
        .with_for_update(skip_locked=True)
    ).all()

    published_count = 0
    for event in events:
        prior_event_id = db.scalar(
            select(MessageOutboxEvent.id)
            .where(
                MessageOutboxEvent.conversation_id == event.conversation_id,
                MessageOutboxEvent.id < event.id,
                MessageOutboxEvent.processed_at.is_(None),
                MessageOutboxEvent.failed_at.is_(None),
            )
            .limit(1)
        )
        if prior_event_id is not None:
            continue

        event.publish_attempts += 1
        try:
            publisher.send_task(
                DELIVERY_TASK_NAME,
                args=[event.id],
                task_id=f"message-delivery-{event.id}",
                queue="message_delivery",
                delivery_mode=2,
            )
        except (OperationalError, OSError, TimeoutError) as exc:
            delay = min(
                2 ** min(event.publish_attempts, 8),
                MAX_PUBLISH_BACKOFF_SECONDS,
            )
            event.available_at = current_time + timedelta(seconds=delay)
            event.last_error = str(exc)[:2000]
            logger.exception(
                "Could not publish message outbox event %s; retrying in %s seconds",
                event.id,
                delay,
            )
            continue

        event.published_at = current_time
        event.last_error = None
        published_count += 1

    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise
    return published_count


def run_dispatcher() -> None:
    stop_event = threading.Event()

    def request_shutdown(signum, _frame) -> None:
        logger.info("Outbox dispatcher received signal %s; stopping", signum)
        stop_event.set()

    signal.signal(signal.SIGTERM, request_shutdown)
    signal.signal(signal.SIGINT, request_shutdown)
    logger.info("Starting message outbox dispatcher")
    declare_delivery_queues()

    while not stop_event.is_set():
        try:
            with SessionLocal() as db:
                publish_pending_events(db)
        except SQLAlchemyError:
            logger.exception("Could not read or update message outbox events")
        stop_event.wait(POLL_INTERVAL_SECONDS)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    run_dispatcher()
