import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from backend.app import celery_app as celery_app_module
from backend.app.models import (
    Attachment,
    Conversation,
    Message,
    MessageOutboxEvent,
    MessageReceipt,
    User,
)
from backend.app.routes import internal_delivery
from backend.app.schemas import MessageResponse, SendMessageRequest
from backend.app.services import attachment_service, message_service
from backend.app.services.message_delivery_service import (
    process_delivery_event,
)
from backend.app.services.outbox_service import publish_pending_events
from backend.app.tasks.message_tasks import (
    TemporaryDeliveryError,
    deliver_message_event,
)


class MessageOutboxPersistenceTests(unittest.TestCase):
    def test_message_and_outbox_event_commit_in_the_same_transaction(self) -> None:
        db = Mock()
        db.scalar.side_effect = [Conversation(id=17), 1]
        db.scalars.return_value.all.return_value = [2, 3]
        added: list[object] = []
        db.add.side_effect = added.append
        db.add_all.side_effect = lambda rows: added.extend(rows)
        created_at = datetime(2026, 12, 9, 6, 0, tzinfo=timezone.utc)

        def flush_message() -> None:
            message = next(row for row in added if isinstance(row, Message))
            message.id = 91
            message.sender_id = 1
            message.created_at = created_at
            message.is_edited = False
            message.is_deleted = False

        db.flush.side_effect = flush_message
        sender = User(
            id=1,
            username="Rahul",
            email="rahul@example.test",
            hashed_password="unused",
        )

        with patch.object(
            message_service, "is_message_delivery_enabled", return_value=True
        ):
            result = message_service.send_message(
                db,
                17,
                sender,
                SendMessageRequest(content="Reliable message"),
            )

        outbox = next(row for row in added if isinstance(row, MessageOutboxEvent))
        receipts = [row for row in added if isinstance(row, MessageReceipt)]
        self.assertEqual(result.id, 91)
        self.assertEqual([receipt.user_id for receipt in receipts], [2, 3])
        self.assertEqual(outbox.message_id, result.id)
        self.assertEqual(outbox.recipient_user_ids, [2, 3])
        self.assertEqual(outbox.payload["type"], "message.created")
        self.assertEqual(outbox.payload["message"]["content"], "Reliable message")
        db.commit.assert_called_once()
        db.rollback.assert_not_called()

    def test_attachment_message_also_writes_outbox_event(self) -> None:
        db = Mock()
        db.scalar.side_effect = [Conversation(id=17), 1]
        db.scalars.return_value.all.return_value = [2]
        added: list[object] = []
        db.add.side_effect = added.append
        db.add_all.side_effect = lambda rows: added.extend(rows)
        created_at = datetime(2026, 12, 9, 6, 0, tzinfo=timezone.utc)

        def flush_rows() -> None:
            for row in added:
                if isinstance(row, Message):
                    row.id = 92
                    row.sender_id = 1
                    row.created_at = created_at
                    row.is_edited = False
                    row.is_deleted = False
                elif isinstance(row, Attachment):
                    row.id = 203
                    row.created_at = created_at

        db.flush.side_effect = flush_rows
        sender = User(
            id=1,
            username="Rahul",
            email="rahul@example.test",
            hashed_password="unused",
        )

        with tempfile.TemporaryDirectory() as directory:
            with (
                patch.object(attachment_service, "FILE_DIRECTORY", Path(directory)),
                patch.object(
                    message_service,
                    "is_message_delivery_enabled",
                    return_value=True,
                ),
            ):
                result = attachment_service.create_attachment_message(
                    db,
                    17,
                    sender,
                    "notes.txt",
                    "text/plain",
                    b"hello",
                )

        outbox = next(row for row in added if isinstance(row, MessageOutboxEvent))
        self.assertEqual(result.id, 92)
        self.assertEqual(outbox.message_id, result.id)
        self.assertEqual(
            outbox.payload["message"]["attachments"][0]["id"],
            203,
        )
        db.commit.assert_called_once()

    def test_legacy_mode_does_not_require_an_outbox_migration(self) -> None:
        db = Mock()
        message = Message(id=5, conversation_id=17)
        result = MessageResponse(
            id=5,
            conversation_id=17,
            sender_id=1,
            sender_username="Rahul",
            content="Legacy mode",
            reply_to_message_id=None,
            reply_to_message=None,
            created_at=datetime.now(timezone.utc),
            is_edited=False,
            is_deleted=False,
            reactions=[],
            attachments=[],
        )

        with patch.object(
            message_service, "is_message_delivery_enabled", return_value=False
        ):
            message_service.create_message_outbox_event(db, message, result, [2])

        db.add.assert_not_called()


class OutboxPublisherTests(unittest.TestCase):
    def test_confirmed_publish_marks_outbox_event_published(self) -> None:
        now = datetime(2026, 12, 9, 6, 0, tzinfo=timezone.utc)
        event = SimpleNamespace(
            id=7,
            conversation_id=17,
            publish_attempts=0,
            available_at=now,
            published_at=None,
            failed_at=None,
            last_error=None,
        )
        db = Mock()
        db.scalars.return_value.all.return_value = [event]
        db.scalar.return_value = None
        publisher = Mock()

        published = publish_pending_events(db, publisher=publisher, now=now)

        self.assertEqual(published, 1)
        self.assertEqual(event.published_at, now)
        self.assertEqual(event.publish_attempts, 1)
        publisher.send_task.assert_called_once_with(
            "backend.app.tasks.message_tasks.deliver_message_event",
            args=[7],
            task_id="message-delivery-7",
            queue="message_delivery",
            delivery_mode=2,
        )
        db.commit.assert_called_once()

    def test_broker_failure_keeps_event_pending_with_backoff(self) -> None:
        now = datetime(2026, 12, 9, 6, 0, tzinfo=timezone.utc)
        event = SimpleNamespace(
            id=8,
            conversation_id=17,
            publish_attempts=0,
            available_at=now,
            published_at=None,
            failed_at=None,
            last_error=None,
        )
        db = Mock()
        db.scalars.return_value.all.return_value = [event]
        db.scalar.return_value = None
        publisher = Mock()
        publisher.send_task.side_effect = OSError("broker unavailable")

        published = publish_pending_events(db, publisher=publisher, now=now)

        self.assertEqual(published, 0)
        self.assertIsNone(event.published_at)
        self.assertEqual(event.publish_attempts, 1)
        self.assertEqual(event.available_at, now.replace(second=2))
        self.assertIn("broker unavailable", event.last_error)
        db.commit.assert_called_once()

    def test_later_conversation_event_waits_for_earlier_delivery(self) -> None:
        now = datetime(2026, 12, 9, 6, 0, tzinfo=timezone.utc)
        event = SimpleNamespace(
            id=9,
            conversation_id=17,
            publish_attempts=0,
            available_at=now,
            published_at=None,
            failed_at=None,
            last_error=None,
        )
        db = Mock()
        db.scalars.return_value.all.return_value = [event]
        db.scalar.return_value = 8
        publisher = Mock()

        published = publish_pending_events(db, publisher=publisher, now=now)

        self.assertEqual(published, 0)
        self.assertEqual(event.publish_attempts, 0)
        publisher.send_task.assert_not_called()
        db.commit.assert_called_once()


class DeliveryTaskTests(unittest.TestCase):
    def _session_factory(self, db: Mock) -> Mock:
        context = MagicMock()
        context.__enter__.return_value = db
        factory = Mock(return_value=context)
        return factory

    def test_online_delivery_marks_event_processed_but_not_delivered_receipts(
        self,
    ) -> None:
        event = SimpleNamespace(
            id=11,
            processed_at=None,
            failed_at=None,
            delivery_attempts=0,
            last_error=None,
        )
        db = Mock()
        db.scalar.return_value = event
        deliver = Mock(return_value=2)

        result = process_delivery_event(
            11,
            session_factory=self._session_factory(db),
            deliver=deliver,
        )

        self.assertEqual(result, 2)
        self.assertIsNotNone(event.processed_at)
        self.assertEqual(event.delivery_attempts, 1)
        self.assertIsNone(event.last_error)
        deliver.assert_called_once_with(event)
        db.commit.assert_called_once()

    def test_offline_recipient_keeps_message_in_history_without_delivery_status(
        self,
    ) -> None:
        event = SimpleNamespace(
            id=12,
            processed_at=None,
            failed_at=None,
            delivery_attempts=0,
            last_error=None,
        )
        db = Mock()
        db.scalar.return_value = event

        result = process_delivery_event(
            12,
            session_factory=self._session_factory(db),
            deliver=Mock(return_value=0),
        )

        self.assertEqual(result, 0)
        self.assertIsNotNone(event.processed_at)
        db.add.assert_not_called()

    def test_duplicate_task_skips_already_processed_event(self) -> None:
        event = SimpleNamespace(
            id=13,
            processed_at=datetime.now(timezone.utc),
            failed_at=None,
            delivery_attempts=1,
            last_error=None,
        )
        db = Mock()
        db.scalar.return_value = event
        deliver = Mock()

        result = process_delivery_event(
            13,
            session_factory=self._session_factory(db),
            deliver=deliver,
        )

        self.assertEqual(result, 0)
        deliver.assert_not_called()
        db.commit.assert_not_called()

    def test_temporary_delivery_failure_is_recorded_and_retried(self) -> None:
        event = SimpleNamespace(
            id=14,
            processed_at=None,
            failed_at=None,
            delivery_attempts=0,
            last_error=None,
        )
        db = Mock()
        db.scalar.return_value = event

        with self.assertRaises(TemporaryDeliveryError):
            process_delivery_event(
                14,
                session_factory=self._session_factory(db),
                deliver=Mock(
                    side_effect=TemporaryDeliveryError("API temporarily unavailable")
                ),
            )

        self.assertEqual(event.delivery_attempts, 1)
        self.assertEqual(event.last_error, "API temporarily unavailable")
        self.assertIsNone(event.processed_at)
        db.commit.assert_called_once()

    def test_celery_task_retries_temporary_delivery_failures(self) -> None:
        with (
            patch(
                "backend.app.tasks.message_tasks.process_delivery_event",
                side_effect=TemporaryDeliveryError("temporary"),
            ),
            patch.object(
                deliver_message_event,
                "retry",
                side_effect=RuntimeError("retry requested"),
            ) as retry,
        ):
            with self.assertRaisesRegex(RuntimeError, "retry requested"):
                deliver_message_event.run(15)

        retry.assert_called_once()
        self.assertEqual(deliver_message_event.max_retries, 8)

    def test_worker_ack_and_dead_letter_configuration_is_reliable(self) -> None:
        app = celery_app_module.celery_app
        queue = next(
            item for item in app.conf.task_queues if item.name == "message_delivery"
        )
        dead_letter_queue = next(
            item
            for item in app.conf.task_queues
            if item.name == "message_delivery.dead"
        )

        self.assertTrue(app.conf.task_acks_late)
        self.assertFalse(app.conf.task_acks_on_failure_or_timeout)
        self.assertTrue(app.conf.task_reject_on_worker_lost)
        self.assertTrue(queue.durable)
        self.assertTrue(dead_letter_queue.durable)
        self.assertTrue(app.conf.broker_transport_options["confirm_publish"])
        self.assertEqual(
            queue.queue_arguments["x-dead-letter-routing-key"],
            "message_delivery.dead",
        )

    def test_control_and_reply_queues_are_transient_and_exclusive(self) -> None:
        mailbox = celery_app_module.celery_app.control.mailbox
        control_queue = mailbox.get_queue("celery@test")
        reply_queue = mailbox.get_reply_queue()

        self.assertIsInstance(mailbox, celery_app_module.RabbitMQ4Mailbox)
        for queue in (control_queue, reply_queue):
            self.assertFalse(queue.durable)
            self.assertTrue(queue.auto_delete)
            self.assertTrue(queue.exclusive)

    def test_event_receiver_queue_is_transient_and_exclusive(self) -> None:
        app = celery_app_module.celery_app
        with patch(
            "celery.events.receiver.get_exchange",
            return_value=celery_app_module.Exchange("celeryev", type="topic"),
        ):
            receiver = celery_app_module.RabbitMQ4EventReceiver(None, app=app)

        self.assertFalse(receiver.queue.durable)
        self.assertTrue(receiver.queue.auto_delete)
        self.assertTrue(receiver.queue.exclusive)


class InternalWebSocketDeliveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_internal_delivery_fans_out_to_active_member_sessions(self) -> None:
        event = {
            "type": "message.created",
            "message": {
                "id": 31,
                "conversation_id": 17,
                "sender_id": 1,
            },
        }
        delivery = internal_delivery.MessageDeliveryRequest(
            conversation_id=17,
            message_id=31,
            recipient_user_ids=[2, 3],
            event=event,
        )

        with (
            patch.dict(os.environ, {"INTERNAL_DELIVERY_TOKEN": "test-internal-token"}),
            patch.object(
                internal_delivery,
                "_active_member_ids",
                return_value={2, 3},
            ),
            patch.object(
                internal_delivery.connection_manager,
                "send_to_user",
                new_callable=AsyncMock,
                side_effect=[2, 1],
            ) as send_to_user,
        ):
            result = await internal_delivery.deliver_message_to_active_sessions(
                delivery,
                internal_token="test-internal-token",
            )

        self.assertEqual(result.sessions_notified, 3)
        self.assertEqual(send_to_user.await_count, 2)
        send_to_user.assert_any_await(17, 2, event)
        send_to_user.assert_any_await(17, 3, event)


if __name__ == "__main__":
    unittest.main()
