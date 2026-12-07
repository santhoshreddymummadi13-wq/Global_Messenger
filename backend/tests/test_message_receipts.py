from datetime import datetime, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from backend.app.services.message_service import (
    ConversationMembershipRequiredError,
    mark_message_read,
)


class MessageReceiptAuthorizationTests(unittest.TestCase):
    def test_non_member_cannot_mark_message_as_read(self) -> None:
        db = Mock()
        db.scalar.side_effect = [
            1,
            None,
        ]

        with self.assertRaises(ConversationMembershipRequiredError):
            mark_message_read(db, 1, 12, 8)

        db.commit.assert_not_called()
        db.rollback.assert_called_once()

    def test_member_read_sets_read_timestamp(self) -> None:
        timestamp = datetime.now(timezone.utc)
        db = Mock()
        db.scalar.side_effect = [
            1,
            8,
            SimpleNamespace(id=12, sender_id=3),
            timestamp,
        ]

        sender_id, read_at = mark_message_read(db, 1, 12, 8)

        self.assertEqual(sender_id, 3)
        self.assertEqual(read_at, timestamp)
        db.commit.assert_called_once()


if __name__ == "__main__":
    unittest.main()
