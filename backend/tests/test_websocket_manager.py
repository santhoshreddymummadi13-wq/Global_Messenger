import asyncio
import unittest
from unittest.mock import patch

from backend.app.websocket_manager import ConversationConnectionManager


class FakeWebSocket:
    def __init__(self) -> None:
        self.events: list[dict[str, object]] = []
        self.close_calls: list[tuple[int, str | None]] = []

    async def send_json(self, event: dict[str, object]) -> None:
        self.events.append(event)

    async def close(self, code: int, reason: str | None = None) -> None:
        self.close_calls.append((code, reason))


class ConnectionManagerTests(unittest.IsolatedAsyncioTestCase):
    async def test_online_state_handles_multiple_connections_for_one_user(self) -> None:
        manager = ConversationConnectionManager()
        first = FakeWebSocket()
        second = FakeWebSocket()

        self.assertTrue(manager.connect(1, first, 9, "user"))
        self.assertFalse(manager.connect(2, second, 9, "user"))
        self.assertTrue(manager.is_user_online(9))

        first_disconnect = manager.disconnect(1, first)
        self.assertIsNotNone(first_disconnect)
        self.assertFalse(first_disconnect.is_now_offline)
        self.assertTrue(manager.is_user_online(9))

        last_disconnect = manager.disconnect(2, second)
        self.assertIsNotNone(last_disconnect)
        self.assertTrue(last_disconnect.is_now_offline)
        self.assertFalse(manager.is_user_online(9))

    async def test_broadcast_reports_successful_recipient_users(self) -> None:
        manager = ConversationConnectionManager()
        sender = FakeWebSocket()
        recipient = FakeWebSocket()
        manager.connect(3, sender, 1, "sender")
        manager.connect(3, recipient, 2, "recipient")

        delivered = await manager.broadcast(
            3,
            {"type": "message.created"},
            exclude_user_id=1,
        )

        self.assertEqual(delivered, {2})
        self.assertEqual(recipient.events, [{"type": "message.created"}])
        self.assertEqual(sender.events, [])

    async def test_send_to_user_delivers_to_multiple_sessions(self) -> None:
        manager = ConversationConnectionManager()
        first_session = FakeWebSocket()
        second_session = FakeWebSocket()
        manager.connect(3, first_session, 2, "recipient")
        manager.connect(3, second_session, 2, "recipient")

        sent_count = await manager.send_to_user(
            3,
            2,
            {"type": "message.created"},
        )

        self.assertEqual(sent_count, 2)
        self.assertEqual(first_session.events, [{"type": "message.created"}])
        self.assertEqual(second_session.events, [{"type": "message.created"}])

    async def test_typing_indicator_expires_and_notifies_other_members(self) -> None:
        manager = ConversationConnectionManager()
        typer = FakeWebSocket()
        other_user = FakeWebSocket()
        manager.connect(4, typer, 1, "Alice")
        manager.connect(4, other_user, 2, "Bob")

        with patch(
            "backend.app.websocket_manager.TYPING_TIMEOUT_SECONDS",
            0.01,
        ):
            self.assertTrue(manager.start_typing(4, 1, "Alice"))
            self.assertFalse(manager.start_typing(4, 1, "Alice"))
            await asyncio.sleep(0.05)

        self.assertEqual(
            other_user.events,
            [
                {
                    "type": "typing.stopped",
                    "conversation_id": 4,
                    "user_id": 1,
                    "username": "Alice",
                }
            ],
        )

    async def test_disconnect_clears_the_user_typing_state(self) -> None:
        manager = ConversationConnectionManager()
        websocket = FakeWebSocket()
        manager.connect(5, websocket, 7, "User")
        manager.start_typing(5, 7, "User")

        result = manager.disconnect(5, websocket)

        self.assertIsNotNone(result)
        self.assertTrue(result.typing_stopped)
        await asyncio.sleep(0)

    async def test_removing_group_member_closes_their_room_connections(self) -> None:
        manager = ConversationConnectionManager()
        remaining_member = FakeWebSocket()
        removed_member = FakeWebSocket()
        manager.connect(6, remaining_member, 1, "Owner")
        manager.connect(6, removed_member, 2, "Removed")

        await manager.disconnect_user(6, 2)

        self.assertEqual(
            removed_member.close_calls,
            [(1008, "Conversation membership removed")],
        )
        self.assertEqual(manager.connected_user_ids(6), {1})
        self.assertFalse(manager.is_user_online(2))
        self.assertEqual(
            remaining_member.events,
            [
                {
                    "type": "presence.changed",
                    "user_id": 2,
                    "username": "Removed",
                    "is_online": False,
                }
            ],
        )

    async def test_disconnect_user_everywhere_closes_all_conversation_sockets(
        self,
    ) -> None:
        manager = ConversationConnectionManager()
        first_room = FakeWebSocket()
        second_room = FakeWebSocket()
        other_user = FakeWebSocket()
        manager.connect(7, first_room, 4, "Leaving")
        manager.connect(8, second_room, 4, "Leaving")
        manager.connect(8, other_user, 5, "Remaining")

        await manager.disconnect_user_everywhere(4)

        self.assertEqual(
            first_room.close_calls,
            [(1008, "Conversation membership removed")],
        )
        self.assertEqual(
            second_room.close_calls,
            [(1008, "Conversation membership removed")],
        )
        self.assertFalse(manager.is_user_online(4))
        self.assertEqual(manager.connected_user_ids(8), {5})


if __name__ == "__main__":
    unittest.main()
