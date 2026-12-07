from datetime import datetime, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from backend.app.services.conversation_service import list_user_conversations


class ConversationListTests(unittest.TestCase):
    def test_list_response_includes_direct_and_group_details(self) -> None:
        created_at = datetime.now(timezone.utc)
        conversations = [
            SimpleNamespace(
                id=2,
                conversation_type="group",
                created_at=created_at,
                group_details=SimpleNamespace(name="Project", created_by=1),
                members=[
                    SimpleNamespace(
                        user_id=1,
                        user=SimpleNamespace(username="Alice"),
                    ),
                    SimpleNamespace(
                        user_id=3,
                        user=SimpleNamespace(username="Casey"),
                    ),
                ],
            ),
            SimpleNamespace(
                id=1,
                conversation_type="direct",
                created_at=created_at,
                group_details=None,
                members=[
                    SimpleNamespace(
                        user_id=1,
                        user=SimpleNamespace(username="Alice"),
                    ),
                    SimpleNamespace(
                        user_id=2,
                        user=SimpleNamespace(username="Bob"),
                    ),
                ],
            ),
        ]
        db = Mock()
        db.scalars.return_value.all.return_value = conversations

        result = list_user_conversations(db, 1)

        self.assertEqual([item.id for item in result], [2, 1])
        self.assertEqual(result[0].name, "Project")
        self.assertEqual(
            [(member.username, member.role) for member in result[0].members],
            [("Alice", "owner"), ("Casey", "member")],
        )
        self.assertIsNone(result[1].name)
        self.assertEqual(
            [member.username for member in result[1].members],
            ["Alice", "Bob"],
        )


if __name__ == "__main__":
    unittest.main()
