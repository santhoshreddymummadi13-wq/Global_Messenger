import os

from celery import Celery
from celery.app.events import Events
from celery.app.control import Control
from celery.events.receiver import EventReceiver
from celery.signals import worker_init
from kombu import Exchange, Queue
from kombu.pidbox import Mailbox

broker_url = os.getenv(
    "CELERY_BROKER_URL",
    "amqp://guest:guest@rabbitmq:5672//",
).strip()
result_backend = os.getenv("CELERY_RESULT_BACKEND", "").strip() or None


class RabbitMQ4Mailbox(Mailbox):
    def get_queue(self, hostname):
        queue = super().get_queue(hostname)
        queue.exclusive = True
        return queue

    def get_reply_queue(self):
        queue = super().get_reply_queue()
        queue.exclusive = True
        return queue


class RabbitMQ4Control(Control):
    Mailbox = RabbitMQ4Mailbox


class RabbitMQ4EventReceiver(EventReceiver):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.queue.exclusive = True


class RabbitMQ4Events(Events):
    receiver_cls = RabbitMQ4EventReceiver


delivery_exchange = Exchange("global_messenger", type="direct", durable=True)
dead_letter_exchange = Exchange(
    "global_messenger.dead",
    type="direct",
    durable=True,
)

celery_app = Celery(
    "global_messenger",
    broker=broker_url,
    backend=result_backend,
    include=["backend.app.tasks.message_tasks"],
    control=RabbitMQ4Control,
    events=RabbitMQ4Events,
)
celery_app.conf.update(
    accept_content=["json"],
    task_serializer="json",
    result_serializer="json",
    task_ignore_result=True,
    task_acks_late=True,
    task_acks_on_failure_or_timeout=False,
    task_reject_on_worker_lost=True,
    task_default_queue="message_delivery",
    task_default_exchange=delivery_exchange.name,
    task_default_exchange_type="direct",
    task_default_routing_key="message_delivery",
    task_default_delivery_mode=2,
    task_queues=(
        Queue(
            "message_delivery",
            exchange=delivery_exchange,
            routing_key="message_delivery",
            durable=True,
            queue_arguments={
                "x-dead-letter-exchange": dead_letter_exchange.name,
                "x-dead-letter-routing-key": "message_delivery.dead",
            },
        ),
        Queue(
            "message_delivery.dead",
            exchange=dead_letter_exchange,
            routing_key="message_delivery.dead",
            durable=True,
        ),
    ),
    task_publish_retry=True,
    task_publish_retry_policy={
        "max_retries": 3,
        "interval_start": 0,
        "interval_step": 0.2,
        "interval_max": 1,
    },
    broker_transport_options={"confirm_publish": True},
    broker_connection_retry_on_startup=True,
    worker_prefetch_multiplier=1,
    worker_cancel_long_running_tasks_on_connection_loss=True,
    task_time_limit=30,
    task_soft_time_limit=25,
)


def declare_delivery_queues() -> None:
    with celery_app.connection_for_write() as connection:
        channel = connection.channel()
        try:
            for queue in celery_app.conf.task_queues:
                queue(channel).declare()
        finally:
            channel.close()


@worker_init.connect
def _declare_worker_queues(**_kwargs) -> None:
    declare_delivery_queues()
