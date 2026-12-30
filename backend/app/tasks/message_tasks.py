import logging

from celery import Task
from sqlalchemy.exc import SQLAlchemyError

from ..celery_app import celery_app
from ..services.message_delivery_service import (
    TemporaryDeliveryError,
    process_delivery_event,
    record_delivery_failure,
)

logger = logging.getLogger(__name__)


class MessageDeliveryTask(Task):  # pylint: disable=abstract-method
    abstract = True

    def on_failure(self, exc, task_id, args, kwargs, einfo):
        if args and isinstance(args[0], int):
            try:
                record_delivery_failure(args[0], exc)
            except SQLAlchemyError:
                logger.exception(
                    "Could not mark message outbox event %s as failed",
                    args[0],
                )
        logger.error(
            "Message delivery task %s failed: %s",
            task_id,
            exc,
            exc_info=(type(exc), exc, exc.__traceback__),
        )
        super().on_failure(exc, task_id, args, kwargs, einfo)


@celery_app.task(
    bind=True,
    base=MessageDeliveryTask,
    name="backend.app.tasks.message_tasks.deliver_message_event",
    autoretry_for=(TemporaryDeliveryError, SQLAlchemyError),
    retry_backoff=2,
    retry_backoff_max=300,
    retry_jitter=True,
    max_retries=8,
)
def deliver_message_event(self, event_id: int) -> int:
    _ = self
    result = process_delivery_event(event_id)
    logger.info("Handled delivery event %s", event_id)
    return result
