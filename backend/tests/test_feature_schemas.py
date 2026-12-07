import unittest

from pydantic import ValidationError

from backend.app.schemas import CreateGroupConversationRequest


class GroupConversationSchemaTests(unittest.TestCase):
    def test_group_members_must_be_unique(self) -> None:
        with self.assertRaises(ValidationError):
            CreateGroupConversationRequest(
                name="Team",
                member_ids=[2, 2],
            )

    def test_group_name_cannot_be_blank(self) -> None:
        with self.assertRaises(ValidationError):
            CreateGroupConversationRequest(
                name="  ",
                member_ids=[2],
            )

    def test_group_name_is_trimmed(self) -> None:
        request = CreateGroupConversationRequest(
            name="  Team  ",
            member_ids=[2],
        )

        self.assertEqual(request.name, "Team")


if __name__ == "__main__":
    unittest.main()
