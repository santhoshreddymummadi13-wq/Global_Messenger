import asyncio
import fnmatch
import os
import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

from redis.exceptions import ConnectionError as RedisConnectionError

from backend.app.main import app, lifespan
from backend.app.routes import internal_delivery
from backend.app.services.pubsub_service import (
    RedisPubSubManager,
    build_message_created_event,
    build_message_deleted_event,
    build_message_updated_event,
    build_presence_event,
    build_reactions_updated_event,
    build_receipt_event,
    build_typing_event,
)
from backend.app.websocket_manager import ConversationConnectionManager


class FakeWebSocket:
    def __init__(self) -> None:
        self.events: list[dict[str, object]] = []
        self.close_calls: list[tuple[int, str | None]] = []

    async def send_json(self, event: dict[str, object]) -> None:
        self.events.append(event)

    async def close(self, code: int, reason: str | None = None) -> None:
        self.close_calls.append((code, reason))


class FakeAsyncPubSub:
    def __init__(self, broker: "FakeAsyncRedisBroker") -> None:
        self._broker = broker
        self._channels: set[str] = set()
        self._patterns: set[str] = set()
        self._queue: asyncio.Queue[dict[str, object]] = asyncio.Queue()
        self._closed = False
        self.fail_next_get = False

    async def subscribe(self, *channels: str) -> None:
        self._channels.update(channels)
        self._broker._subscribers.add(self)

    async def psubscribe(self, *patterns: str) -> None:
        self._patterns.update(patterns)
        self._broker._subscribers.add(self)

    def matches(self, channel: str) -> bool:
        if channel in self._channels:
            return True
        return any(fnmatch.fnmatchcase(channel, pattern) for pattern in self._patterns)

    async def get_message(
        self,
        *,
        ignore_subscribe_messages: bool = True,
        timeout: float = 1.0,
    ) -> dict[str, object] | None:
        del ignore_subscribe_messages
        if self.fail_next_get:
            self.fail_next_get = False
            raise RedisConnectionError("Simulated Redis disconnect")
        try:
            return await asyncio.wait_for(self._queue.get(), timeout=min(timeout, 0.05))
        except asyncio.TimeoutError:
            return None

    async def aclose(self) -> None:
        self._closed = True
        self._broker._subscribers.discard(self)


class FakeAsyncRedisClient:
    def __init__(self, broker: "FakeAsyncRedisBroker") -> None:
        self._broker = broker
        self.fail_publish = False

    def pubsub(self) -> FakeAsyncPubSub:
        sub = FakeAsyncPubSub(self._broker)
        self._broker.created_pubsubs.append(sub)
        return sub

    async def publish(self, channel: str, message: str) -> int:
        if self.fail_publish:
            raise RedisConnectionError("Simulated Redis publish failure")
        return await self._broker.publish(channel, message)

    async def sadd(self, key: str, *members: str) -> int:
        target = self._broker.sets.setdefault(key, set())
        before = len(target)
        target.update(members)
        return len(target) - before

    async def srem(self, key: str, *members: str) -> int:
        target = self._broker.sets.get(key)
        if not target:
            return 0
        removed = 0
        for member in members:
            if member in target:
                target.remove(member)
                removed += 1
        return removed

    async def scard(self, key: str) -> int:
        return len(self._broker.sets.get(key, set()))

    async def expire(self, key: str, seconds: int) -> bool:
        del key, seconds
        return True

    async def aclose(self) -> None:
        return None


class FakeAsyncRedisBroker:
    def __init__(self) -> None:
        self._subscribers: set[FakeAsyncPubSub] = set()
        self.created_pubsubs: list[FakeAsyncPubSub] = []
        self.sets: dict[str, set[str]] = {}
        self.clients: list[FakeAsyncRedisClient] = []

    def client_factory(self, _url: str) -> FakeAsyncRedisClient:
        client = FakeAsyncRedisClient(self)
        self.clients.append(client)
        return client

    async def publish(self, channel: str, message: str) -> int:
        delivered = 0
        for subscriber in list(self._subscribers):
            if subscriber.matches(channel):
                await subscriber._queue.put(
                    {"type": "pmessage", "channel": channel, "data": message}
                )
                delivered += 1
        return delivered


class RedisPubSubMultiInstanceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.env_patch = patch.dict(
            os.environ,
            {
                "REDIS_URL": "redis://localhost:6379/0",
                "REDIS_PUBSUB_ENABLED": "true",
                "REDIS_PUBSUB_CHANNEL_PREFIX": "test_gm:pubsub",
            },
        )
        self.env_patch.start()
        self.broker = FakeAsyncRedisBroker()
        self.members: dict[int, set[int]] = {17: {1, 2}}

        def authorize(conversation_id: int, candidates: set[int]) -> set[int]:
            return candidates & self.members.get(conversation_id, set())

        self.manager1 = ConversationConnectionManager()
        self.manager2 = ConversationConnectionManager()
        self.server1 = RedisPubSubManager(
            manager=self.manager1,
            instance_id="server-1",
            authorize_users=authorize,
            redis_factory=self.broker.client_factory,
        )
        self.server2 = RedisPubSubManager(
            manager=self.manager2,
            instance_id="server-2",
            authorize_users=authorize,
            redis_factory=self.broker.client_factory,
        )
        await self.server1.start()
        await self.server2.start()
        for _ in range(40):
            if self.server1.is_subscribed and self.server2.is_subscribed:
                break
            await asyncio.sleep(0.01)
        self.assertTrue(self.server1.is_subscribed)
        self.assertTrue(self.server2.is_subscribed)

    async def asyncTearDown(self) -> None:
        await self.server1.stop()
        await self.server2.stop()
        self.env_patch.stop()

    async def _wait_until(self, predicate, timeout: float = 2.0) -> None:
        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            if predicate():
                return
            await asyncio.sleep(0.01)
        self.fail("Timed out waiting for async Pub/Sub delivery")

    async def test_cross_instance_new_message_avoids_duplicate_to_origin_client(
        self,
    ) -> None:
        ws_alice_s1 = FakeWebSocket()
        ws_alice_s2 = FakeWebSocket()
        ws_bob_s2 = FakeWebSocket()

        self.manager1.connect(17, ws_alice_s1, 1, "Alice")
        self.manager2.connect(17, ws_alice_s2, 1, "Alice")
        self.manager2.connect(17, ws_bob_s2, 2, "Bob")
        alice_conn_id = self.manager1.connection_id_for(17, ws_alice_s1)

        event = build_message_created_event(
            {
                "id": 91,
                "conversation_id": 17,
                "sender_id": 1,
                "sender_username": "Alice",
                "content": "Hello across instances",
                "created_at": "2026-12-15T06:00:00+00:00",
            }
        )
        await self.manager1.send_to(17, ws_alice_s1, event)
        await self.server1.broadcast_conversation_event(
            17,
            event,
            exclude_connection_id=alice_conn_id,
        )
        await self._wait_until(
            lambda: len(ws_alice_s2.events) == 1 and len(ws_bob_s2.events) == 1
        )

        self.assertEqual(len(ws_alice_s1.events), 1)
        self.assertEqual(len(ws_alice_s2.events), 1)
        self.assertEqual(len(ws_bob_s2.events), 1)
        self.assertEqual(ws_bob_s2.events[0]["type"], "message.created")
        self.assertEqual(ws_bob_s2.events[0]["message_id"], 91)

    async def test_edit_delete_reaction_typing_and_receipt_events_cross_instances(
        self,
    ) -> None:
        ws_alice_s1 = FakeWebSocket()
        ws_bob_s2 = FakeWebSocket()
        self.manager1.connect(17, ws_alice_s1, 1, "Alice")
        self.manager2.connect(17, ws_bob_s2, 2, "Bob")

        # Edit, delete, reaction, and typing from Server 1 -> Bob on Server 2
        await self.server1.broadcast_conversation_event(
            17,
            build_message_updated_event(
                {
                    "id": 50,
                    "conversation_id": 17,
                    "sender_id": 1,
                    "content": "Edited text",
                    "is_edited": True,
                }
            ),
        )
        await self.server1.broadcast_conversation_event(
            17,
            build_message_deleted_event(
                {
                    "id": 50,
                    "conversation_id": 17,
                    "sender_id": 1,
                    "content": "This message was deleted",
                    "is_deleted": True,
                }
            ),
        )
        await self.server1.broadcast_conversation_event(
            17,
            build_reactions_updated_event(
                17,
                50,
                1,
                "🔥",
                "set",
                [{"emoji": "🔥", "count": 1, "reacted_by_me": True}],
            ),
        )
        await self.server1.broadcast_conversation_event(
            17,
            build_typing_event(17, 1, "Alice", is_typing=True),
            exclude_user_id=1,
        )
        # Receipt from Bob on Server 2 -> targeted to Alice (sender_id=1) on Server 1
        await self.server2.broadcast_conversation_event(
            17,
            build_receipt_event(
                "message.read",
                17,
                50,
                1,
                2,
                datetime(2026, 12, 15, 6, 5, tzinfo=timezone.utc),
            ),
            target_user_ids=[1],
        )
        await self._wait_until(
            lambda: len(ws_bob_s2.events) == 4 and len(ws_alice_s1.events) == 4
        )

        self.assertEqual(
            [e["type"] for e in ws_bob_s2.events],
            [
                "message.updated",
                "message.deleted",
                "message.reactions.updated",
                "typing.started",
            ],
        )
        self.assertEqual(
            [e["type"] for e in ws_alice_s1.events],
            [
                "message.updated",
                "message.deleted",
                "message.reactions.updated",
                "message.read",
            ],
        )
        self.assertEqual(ws_alice_s1.events[3]["user_id"], 2)

    async def test_multi_instance_presence_tracks_across_servers(self) -> None:
        ws_alice_s1 = FakeWebSocket()
        ws_alice_s2 = FakeWebSocket()
        ws_bob_s2 = FakeWebSocket()

        first1 = self.manager1.connect(17, ws_alice_s1, 1, "Alice")
        conn1 = self.manager1.connection_id_for(17, ws_alice_s1)
        is_first_global = await self.server1.register_presence_connection(
            1, conn1, local_first_connection=first1
        )
        self.assertTrue(is_first_global)

        first2 = self.manager2.connect(17, ws_alice_s2, 1, "Alice")
        conn2 = self.manager2.connection_id_for(17, ws_alice_s2)
        is_second_global = await self.server2.register_presence_connection(
            1, conn2, local_first_connection=first2
        )
        self.assertFalse(is_second_global)
        self.assertTrue(await self.server1.is_user_online(1))
        self.assertTrue(await self.server2.is_user_online(1))

        self.manager2.connect(17, ws_bob_s2, 2, "Bob")
        await self.server1.broadcast_conversation_event(
            17,
            build_presence_event(17, 1, "Alice", is_online=True),
            exclude_connection_id=conn1,
        )
        await self._wait_until(lambda: len(ws_bob_s2.events) == 1)
        self.assertEqual(ws_bob_s2.events[0]["is_online"], True)

        # Disconnect Alice on Server 1 -> still online via Server 2!
        disc1 = self.manager1.disconnect(17, ws_alice_s1)
        offline_after_s1 = await self.server1.unregister_presence_connection(
            1, disc1.connection_id, local_is_now_offline=disc1.is_now_offline
        )
        self.assertFalse(offline_after_s1)
        self.assertTrue(await self.server1.is_user_online(1))

        # Disconnect Alice's last socket on Server 2 -> globally offline
        disc2 = self.manager2.disconnect(17, ws_alice_s2)
        offline_after_s2 = await self.server2.unregister_presence_connection(
            1, disc2.connection_id, local_is_now_offline=disc2.is_now_offline
        )
        self.assertTrue(offline_after_s2)
        self.assertFalse(await self.server1.is_user_online(1))

    async def test_authorization_check_blocks_and_disconnects_unauthorized_local_user(
        self,
    ) -> None:
        ws_bob_s2 = FakeWebSocket()
        ws_intruder_s2 = FakeWebSocket()
        self.manager2.connect(17, ws_bob_s2, 2, "Bob")
        self.manager2.connect(17, ws_intruder_s2, 99, "Intruder")

        await self.server1.broadcast_conversation_event(
            17,
            build_message_created_event(
                {
                    "id": 77,
                    "conversation_id": 17,
                    "sender_id": 1,
                    "content": "Authorized only",
                }
            ),
        )
        await self._wait_until(
            lambda: len(ws_bob_s2.events) == 1 and len(ws_intruder_s2.close_calls) == 1
        )

        self.assertEqual(len(ws_bob_s2.events), 1)
        self.assertEqual(ws_intruder_s2.events, [])
        self.assertEqual(
            ws_intruder_s2.close_calls,
            [(1008, "Conversation membership removed")],
        )

    async def test_control_disconnect_closes_user_on_other_instance(self) -> None:
        ws_bob_s2 = FakeWebSocket()
        self.manager2.connect(17, ws_bob_s2, 2, "Bob")

        await self.server1.publish_control_disconnect(user_id=2, conversation_id=17)
        await self._wait_until(lambda: len(ws_bob_s2.close_calls) == 1)

        self.assertEqual(
            ws_bob_s2.close_calls,
            [(1008, "Conversation membership removed")],
        )
        self.assertFalse(self.manager2.is_user_online(2))

    async def test_publish_failure_falls_back_to_local_delivery(self) -> None:
        ws_bob_s1 = FakeWebSocket()
        self.manager1.connect(17, ws_bob_s1, 2, "Bob")
        self.broker.clients[0].fail_publish = True

        with self.assertLogs("backend.app.services.pubsub_service", level="WARNING"):
            await self.server1.broadcast_conversation_event(
                17,
                build_message_created_event(
                    {
                        "id": 88,
                        "conversation_id": 17,
                        "sender_id": 1,
                        "content": "Fallback delivery",
                    }
                ),
            )

        self.assertEqual(len(ws_bob_s1.events), 1)
        self.assertEqual(ws_bob_s1.events[0]["message_id"], 88)

    async def test_subscriber_reconnects_after_redis_connection_error(self) -> None:
        ws_bob_s2 = FakeWebSocket()
        self.manager2.connect(17, ws_bob_s2, 2, "Bob")

        # Trigger a connection failure on Server 2's active pubsub subscriber
        sub2 = self.broker.created_pubsubs[1]
        with self.assertLogs("backend.app.services.pubsub_service", level="WARNING"):
            sub2.fail_next_get = True
            for _ in range(40):
                if self.server2.is_subscribed and len(self.broker.created_pubsubs) > 2:
                    break
                await asyncio.sleep(0.05)

        self.assertTrue(self.server2.is_subscribed)

        await self.server1.broadcast_conversation_event(
            17,
            build_message_created_event(
                {
                    "id": 99,
                    "conversation_id": 17,
                    "sender_id": 1,
                    "content": "After reconnect",
                }
            ),
        )
        await self._wait_until(lambda: len(ws_bob_s2.events) == 1)
        self.assertEqual(len(ws_bob_s2.events), 1)
        self.assertEqual(ws_bob_s2.events[0]["message_id"], 99)

    async def test_internal_delivery_publishes_via_pubsub_across_instances(
        self,
    ) -> None:
        ws_bob_s2 = FakeWebSocket()
        self.manager2.connect(17, ws_bob_s2, 2, "Bob")

        delivery = internal_delivery.MessageDeliveryRequest(
            conversation_id=17,
            message_id=101,
            recipient_user_ids=[2],
            event={
                "type": "message.created",
                "message": {
                    "id": 101,
                    "conversation_id": 17,
                    "sender_id": 1,
                    "created_at": "2026-12-15T06:10:00+00:00",
                },
            },
        )
        with (
            patch.dict(os.environ, {"INTERNAL_DELIVERY_TOKEN": "tok-123"}),
            patch.object(internal_delivery, "_active_member_ids", return_value={2}),
            patch.object(internal_delivery, "pubsub_manager", self.server1),
        ):
            result = await internal_delivery.deliver_message_to_active_sessions(
                delivery,
                internal_token="tok-123",
            )

        await self._wait_until(lambda: len(ws_bob_s2.events) == 1)
        self.assertEqual(result.sessions_notified, 1)
        self.assertEqual(len(ws_bob_s2.events), 1)
        self.assertEqual(ws_bob_s2.events[0]["message_id"], 101)

    async def test_lifespan_starts_and_stops_pubsub_manager(self) -> None:
        with (
            patch("backend.app.main.DATABASE_AUTO_CREATE", False),
            patch(
                "backend.app.main.pubsub_manager.start", new_callable=AsyncMock
            ) as start_mock,
            patch(
                "backend.app.main.pubsub_manager.stop", new_callable=AsyncMock
            ) as stop_mock,
        ):
            async with lifespan(app):
                start_mock.assert_awaited_once()
                stop_mock.assert_not_awaited()
            stop_mock.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
