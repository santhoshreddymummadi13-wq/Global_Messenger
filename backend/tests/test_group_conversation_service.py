from datetime import datetime, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from backend.app.services.conversation_service import (
    GroupOwnerRequiredError,
    add_group_member,
    get_group_conversation,
)
from backend.app.services.message_service import (
    ConversationMembershipRequiredError,
)


def _sample_group_conversation() -> SimpleNamespace:
    creator = SimpleNamespace(
        id=1,
        name="Project group",
        created_by=1,
    )
    members = [
        SimpleNamespace(
            user_id=1,
            user=SimpleNamespace(username="Alice"),
        ),
        SimpleNamespace(
            user_id=2,
            user=SimpleNamespace(username="Bob"),
        ),
    ]
    return SimpleNamespace(
        id=10,
        conversation_type="group",
        created_at=datetime.now(timezone.utc),
        group_details=creator,
        members=members,
    )


class GroupConversationAuthorizationTests(unittest.TestCase):
    def test_group_details_require_membership(self) -> None:
        db = Mock()
        db.scalar.return_value = _sample_group_conversation()

        with self.assertRaises(ConversationMembershipRequiredError):
            get_group_conversation(db, 10, 99)

    def test_group_details_include_member_roles(self) -> None:
        db = Mock()
        db.scalar.return_value = _sample_group_conversation()

        response = get_group_conversation(db, 10, 2)

        self.assertEqual(response.name, "Project group")
        self.assertEqual(
            [(member.username, member.role) for member in response.members],
            [("Alice", "owner"), ("Bob", "member")],
        )

    def test_only_creator_can_add_members(self) -> None:
        db = Mock()
        db.scalar.return_value = _sample_group_conversation()

        with self.assertRaises(GroupOwnerRequiredError):
            add_group_member(db, 10, 2, 3)

        db.commit.assert_not_called()
        db.rollback.assert_called_once()


if __name__ == "__main__":
    unittest.main()
