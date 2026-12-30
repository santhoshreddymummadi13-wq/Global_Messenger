from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

import redis.asyncio as aioredis
from fastapi.concurrency import run_in_threadpool
from redis.exceptions import RedisError
from sqlalchemy import select

from ..database import SessionLocal
from ..models import Conversation, ConversationMember, User
from ..settings import (
    get_rate_limit_redis_timeout,
    get_redis_pubsub_channel_prefix,
    get_redis_pubsub_reconnect_max_seconds,
    get_redis_url,
    is_redis_pubsub_enabled,
)
from ..websocket_manager import ConversationConnectionManager, connection_manager

logger = logging.getLogger(__name__)

PRESENCE_TTL_SECONDS = 3600


def _iso_timestamp(value: datetime | str | None = None) -> str:
    if isinstance(value, str) and value:
        return value
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.isoformat()
    return datetime.now(timezone.utc).isoformat()


def build_message_created_event(message_payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "message.created",
        "conversation_id": message_payload["conversation_id"],
        "sender_id": message_payload["sender_id"],
        "message_id": message_payload["id"],
        "timestamp": _iso_timestamp(message_payload.get("created_at")),
        "message": message_payload,
    }


def build_message_updated_event(message_payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "message.updated",
        "conversation_id": message_payload["conversation_id"],
        "sender_id": message_payload["sender_id"],
        "message_id": message_payload["id"],
        "timestamp": _iso_timestamp(),
        "message": message_payload,
    }


def build_message_deleted_event(message_payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "message.deleted",
        "conversation_id": message_payload["conversation_id"],
        "sender_id": message_payload["sender_id"],
        "message_id": message_payload["id"],
        "timestamp": _iso_timestamp(),
        "message": message_payload,
    }


def build_reactions_updated_event(
    conversation_id: int,
    message_id: int,
    sender_id: int,
    emoji: str | None,
    action: str,
    reactions: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "type": "message.reactions.updated",
        "conversation_id": conversation_id,
        "sender_id": sender_id,
        "message_id": message_id,
        "emoji": emoji,
        "action": action,
        "reactions": reactions,
        "timestamp": _iso_timestamp(),
    }


def build_typing_event(
    conversation_id: int,
    user_id: int,
    username: str,
    *,
    is_typing: bool,
) -> dict[str, Any]:
    return {
        "type": "typing.started" if is_typing else "typing.stopped",
        "conversation_id": conversation_id,
        "sender_id": user_id,
        "user_id": user_id,
        "username": username,
        "timestamp": _iso_timestamp(),
    }


def build_presence_event(
    conversation_id: int,
    user_id: int,
    username: str,
    *,
    is_online: bool,
) -> dict[str, Any]:
    return {
        "type": "presence.changed",
        "conversation_id": conversation_id,
        "sender_id": user_id,
        "user_id": user_id,
        "username": username,
        "is_online": is_online,
        "timestamp": _iso_timestamp(),
    }


def build_receipt_event(
    receipt_type: str,
    conversation_id: int,
    message_id: int,
    sender_id: int,
    actor_user_id: int,
    receipt_at: datetime,
) -> dict[str, Any]:
    iso_at = _iso_timestamp(receipt_at)
    timestamp_field = (
        "delivered_at" if receipt_type == "message.delivered" else "read_at"
    )
    return {
        "type": receipt_type,
        "conversation_id": conversation_id,
        "message_id": message_id,
        "sender_id": sender_id,
        "user_id": actor_user_id,
        timestamp_field: iso_at,
        "timestamp": iso_at,
    }


def _authorized_conversation_users(
    conversation_id: int,
    candidate_user_ids: set[int],
) -> set[int]:
    if not candidate_user_ids:
        return set()
    with SessionLocal() as db:
        conversation_exists = db.scalar(
            select(Conversation.id).where(Conversation.id == conversation_id)
        )
        if conversation_exists is None:
            return set()
        return set(
            db.scalars(
                select(ConversationMember.user_id)
                .join(User, User.id == ConversationMember.user_id)
                .where(
                    ConversationMember.conversation_id == conversation_id,
                    ConversationMember.user_id.in_(candidate_user_ids),
                    User.is_active.is_(True),
                )
            ).all()
        )


class RedisPubSubManager:
    """Asynchronous Redis Pub/Sub coordinator for multi-instance WebSocket fan-out."""

    def __init__(
        self,
        *,
        manager: ConversationConnectionManager = connection_manager,
        instance_id: str | None = None,
        authorize_users: Callable[[int, set[int]], set[int]] | None = None,
        redis_factory: Callable[[str], Any] | None = None,
    ) -> None:
        self.instance_id = instance_id or uuid4().hex
        self._manager = manager
        self._authorize_users = authorize_users or _authorized_conversation_users
        self._redis_factory = redis_factory
        self._client: Any = None
        self._listener_task: asyncio.Task[None] | None = None
        self._stop_event: asyncio.Event | None = None
        self._subscribed = False
        self._local_presence: dict[int, set[str]] = {}

    @property
    def is_subscribed(self) -> bool:
        return self._subscribed

    def conversation_channel(self, conversation_id: int) -> str:
        prefix = get_redis_pubsub_channel_prefix().rstrip(":")
        return f"{prefix}:conversation:{conversation_id}"

    def conversation_pattern(self) -> str:
        prefix = get_redis_pubsub_channel_prefix().rstrip(":")
        return f"{prefix}:conversation:*"

    def control_channel(self) -> str:
        prefix = get_redis_pubsub_channel_prefix().rstrip(":")
        return f"{prefix}:control"

    def presence_key(self, user_id: int) -> str:
        prefix = get_redis_pubsub_channel_prefix().rstrip(":")
        return f"{prefix}:presence:user:{user_id}"

    def _create_redis_client(self, redis_url: str) -> Any:
        if self._redis_factory is not None:
            return self._redis_factory(redis_url)
        timeout = get_rate_limit_redis_timeout()
        return aioredis.Redis.from_url(
            redis_url,
            decode_responses=True,
            socket_connect_timeout=timeout,
            health_check_interval=30,
        )

    def _ensure_client(self) -> Any:
        if not is_redis_pubsub_enabled():
            return None
        redis_url = get_redis_url()
        if not redis_url:
            return None
        if self._client is None:
            self._client = self._create_redis_client(redis_url)
        return self._client

    async def start(self) -> None:
        if self._listener_task is not None and not self._listener_task.done():
            return
        if not is_redis_pubsub_enabled():
            return
        if self._redis_factory is None and not get_redis_url():
            return

        self._stop_event = asyncio.Event()
        ready_event = asyncio.Event()
        self._ensure_client()
        self._manager.set_typing_expired_handler(self._handle_typing_expired)
        self._listener_task = asyncio.create_task(self._listen_loop(ready_event))
        try:
            await asyncio.wait_for(
                ready_event.wait(),
                timeout=get_rate_limit_redis_timeout(),
            )
        except asyncio.TimeoutError:
            pass

    async def stop(self) -> None:
        self._manager.set_typing_expired_handler(None)
        if self._stop_event is not None:
            self._stop_event.set()
        if self._listener_task is not None:
            self._listener_task.cancel()
            try:
                await self._listener_task
            except asyncio.CancelledError:
                pass
            self._listener_task = None
        self._subscribed = False
        await self._cleanup_local_presence()
        if self._client is not None:
            try:
                await self._client.aclose()
            except (RedisError, OSError, RuntimeError) as exc:
                logger.debug(
                    "Ignoring Redis Pub/Sub client close error (%s)", type(exc).__name__
                )
            self._client = None

    async def _cleanup_local_presence(self) -> None:
        if self._client is None or not self._local_presence:
            self._local_presence.clear()
            return
        for user_id, connection_ids in list(self._local_presence.items()):
            members = [f"{self.instance_id}:{conn_id}" for conn_id in connection_ids]
            if not members:
                continue
            try:
                await self._client.srem(self.presence_key(user_id), *members)
            except (RedisError, OSError, TimeoutError) as exc:
                logger.warning(
                    "Redis presence cleanup failed for user %s (%s)",
                    user_id,
                    type(exc).__name__,
                )
        self._local_presence.clear()

    async def _listen_loop(self, ready_event: asyncio.Event | None = None) -> None:
        if self._stop_event is None:
            return
        backoff_seconds = 1.0
        max_backoff = get_redis_pubsub_reconnect_max_seconds()

        while not self._stop_event.is_set():
            pubsub = None
            try:
                client = self._ensure_client()
                if client is None:
                    if ready_event is not None:
                        ready_event.set()
                    break
                pubsub = client.pubsub()
                await pubsub.psubscribe(self.conversation_pattern())
                await pubsub.subscribe(self.control_channel())
                self._subscribed = True
                if ready_event is not None:
                    ready_event.set()
                backoff_seconds = 1.0

                while not self._stop_event.is_set():
                    message = await pubsub.get_message(
                        ignore_subscribe_messages=True,
                        timeout=1.0,
                    )
                    if message is not None:
                        await self._dispatch_raw_pubsub_message(message)
            except (RedisError, OSError, TimeoutError, RuntimeError) as exc:
                self._subscribed = False
                if ready_event is not None:
                    ready_event.set()
                logger.warning(
                    "Redis Pub/Sub subscriber error (%s); reconnecting",
                    type(exc).__name__,
                )
            finally:
                self._subscribed = False
                if pubsub is not None:
                    try:
                        await pubsub.aclose()
                    except (RedisError, OSError, RuntimeError) as exc:
                        logger.debug(
                            "Ignoring Redis Pub/Sub close error (%s)",
                            type(exc).__name__,
                        )

            if self._stop_event.is_set():
                break
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=backoff_seconds)
            except asyncio.TimeoutError:
                pass
            backoff_seconds = min(backoff_seconds * 2, max_backoff)

    async def _dispatch_raw_pubsub_message(self, message: dict[str, Any]) -> None:
        raw_data = message.get("data")
        if isinstance(raw_data, bytes):
            raw_data = raw_data.decode("utf-8", errors="replace")
        if not isinstance(raw_data, str):
            return

        try:
            envelope = json.loads(raw_data)
        except json.JSONDecodeError:
            logger.warning("Ignoring malformed Redis Pub/Sub payload")
            return
        if not isinstance(envelope, dict):
            return

        channel = message.get("channel")
        if isinstance(channel, bytes):
            channel = channel.decode("utf-8", errors="replace")

        if channel == self.control_channel() or envelope.get("kind") == "control":
            await self._handle_control_envelope(envelope)
            return
        await self._handle_conversation_envelope(envelope)

    async def _handle_control_envelope(self, envelope: dict[str, Any]) -> None:
        if envelope.get("origin_instance_id") == self.instance_id:
            return
        action = envelope.get("action")
        user_id = envelope.get("user_id")
        if type(user_id) is not int or user_id <= 0:
            return

        if action == "disconnect_conversation_user":
            conversation_id = envelope.get("conversation_id")
            if type(conversation_id) is int and conversation_id > 0:
                await self._manager.disconnect_user(
                    conversation_id,
                    user_id,
                    notify_local=False,
                )
        elif action == "disconnect_user_everywhere":
            await self._manager.disconnect_user_everywhere(
                user_id,
                notify_local=False,
            )

    async def _handle_conversation_envelope(self, envelope: dict[str, Any]) -> int:
        conversation_id = envelope.get("conversation_id")
        event = envelope.get("event")
        if (
            type(conversation_id) is not int
            or conversation_id <= 0
            or not isinstance(event, dict)
        ):
            return 0

        if not self._manager.has_conversation_connections(conversation_id):
            return 0

        local_user_ids = self._manager.connected_user_ids(conversation_id)
        if not local_user_ids:
            return 0

        raw_target_ids = envelope.get("target_user_ids")
        exclude_user_id = envelope.get("exclude_user_id")
        exclude_connection_id = envelope.get("exclude_connection_id")

        if isinstance(raw_target_ids, list):
            candidate_ids = local_user_ids & {
                uid for uid in raw_target_ids if type(uid) is int and uid > 0
            }
        else:
            candidate_ids = set(local_user_ids)
            if type(exclude_user_id) is int:
                candidate_ids.discard(exclude_user_id)

        if not candidate_ids:
            return 0

        authorized_ids = await run_in_threadpool(
            self._authorize_users,
            conversation_id,
            candidate_ids,
        )
        unauthorized_ids = candidate_ids - authorized_ids
        for unauthorized_id in sorted(unauthorized_ids):
            await self._manager.disconnect_user(
                conversation_id,
                unauthorized_id,
                notify_local=False,
            )

        delivered_sessions = 0
        for user_id in sorted(authorized_ids):
            delivered_sessions += await self._manager.send_to_user(
                conversation_id,
                user_id,
                event,
                exclude_connection_id=exclude_connection_id,
            )
        return delivered_sessions

    async def _deliver_locally(
        self,
        conversation_id: int,
        event: dict[str, Any],
        *,
        exclude_user_id: int | None = None,
        exclude_connection_id: str | None = None,
        target_user_ids: list[int] | None = None,
    ) -> int:
        if target_user_ids is not None:
            delivered = 0
            for user_id in sorted(set(target_user_ids)):
                delivered += await self._manager.send_to_user(
                    conversation_id,
                    user_id,
                    event,
                    exclude_connection_id=exclude_connection_id,
                )
            return delivered

        delivered_users = await self._manager.broadcast(
            conversation_id,
            event,
            exclude_user_id=exclude_user_id,
            exclude_connection_id=exclude_connection_id,
        )
        return len(delivered_users)

    async def publish_conversation_event(
        self,
        conversation_id: int,
        event: dict[str, Any],
        *,
        exclude_user_id: int | None = None,
        exclude_connection_id: str | None = None,
        target_user_ids: list[int] | None = None,
    ) -> bool:
        client = self._ensure_client()
        if client is None or not self._subscribed:
            return False

        envelope = {
            "kind": "conversation",
            "conversation_id": conversation_id,
            "origin_instance_id": self.instance_id,
            "exclude_user_id": exclude_user_id,
            "exclude_connection_id": exclude_connection_id,
            "target_user_ids": target_user_ids,
            "event": event,
        }
        try:
            await client.publish(
                self.conversation_channel(conversation_id),
                json.dumps(envelope),
            )
            return True
        except (RedisError, OSError, TimeoutError, TypeError) as exc:
            logger.warning(
                "Redis Pub/Sub publish failed (%s); falling back locally",
                type(exc).__name__,
            )
            return False

    async def broadcast_conversation_event(
        self,
        conversation_id: int,
        event: dict[str, Any],
        *,
        exclude_user_id: int | None = None,
        exclude_connection_id: str | None = None,
        target_user_ids: list[int] | None = None,
    ) -> int:
        """Publish to Redis Pub/Sub, falling back locally if unavailable."""
        published = await self.publish_conversation_event(
            conversation_id,
            event,
            exclude_user_id=exclude_user_id,
            exclude_connection_id=exclude_connection_id,
            target_user_ids=target_user_ids,
        )
        if published:
            return len(target_user_ids) if target_user_ids is not None else 1

        return await self._deliver_locally(
            conversation_id,
            event,
            exclude_user_id=exclude_user_id,
            exclude_connection_id=exclude_connection_id,
            target_user_ids=target_user_ids,
        )

    async def publish_control_disconnect(
        self,
        *,
        user_id: int,
        conversation_id: int | None = None,
    ) -> None:
        client = self._ensure_client()
        if client is None:
            return
        payload = {
            "kind": "control",
            "action": (
                "disconnect_conversation_user"
                if conversation_id is not None
                else "disconnect_user_everywhere"
            ),
            "user_id": user_id,
            "conversation_id": conversation_id,
            "origin_instance_id": self.instance_id,
        }
        try:
            await client.publish(self.control_channel(), json.dumps(payload))
        except (RedisError, OSError, TimeoutError) as exc:
            logger.warning("Redis control publish failed (%s)", type(exc).__name__)

    async def _handle_typing_expired(
        self,
        conversation_id: int,
        user_id: int,
        username: str,
    ) -> None:
        event = build_typing_event(
            conversation_id,
            user_id,
            username,
            is_typing=False,
        )
        await self.broadcast_conversation_event(
            conversation_id,
            event,
            exclude_user_id=user_id,
        )

    async def register_presence_connection(
        self,
        user_id: int,
        connection_id: str,
        *,
        local_first_connection: bool,
    ) -> bool:
        self._local_presence.setdefault(user_id, set()).add(connection_id)
        client = self._ensure_client()
        if client is None:
            return local_first_connection

        key = self.presence_key(user_id)
        member = f"{self.instance_id}:{connection_id}"
        try:
            await client.sadd(key, member)
            await client.expire(key, PRESENCE_TTL_SECONDS)
            count = int(await client.scard(key))
            return count <= 1
        except (RedisError, OSError, TimeoutError) as exc:
            logger.warning("Redis presence register failed (%s)", type(exc).__name__)
            return local_first_connection

    async def unregister_presence_connection(
        self,
        user_id: int,
        connection_id: str,
        *,
        local_is_now_offline: bool,
    ) -> bool:
        user_set = self._local_presence.get(user_id)
        if user_set is not None:
            user_set.discard(connection_id)
            if not user_set:
                self._local_presence.pop(user_id, None)

        client = self._ensure_client()
        if client is None:
            return local_is_now_offline

        key = self.presence_key(user_id)
        member = f"{self.instance_id}:{connection_id}"
        try:
            await client.srem(key, member)
            count = int(await client.scard(key))
            return count == 0
        except (RedisError, OSError, TimeoutError) as exc:
            logger.warning("Redis presence unregister failed (%s)", type(exc).__name__)
            return local_is_now_offline

    async def is_user_online(self, user_id: int) -> bool:
        local_online = self._manager.is_user_online(user_id)
        client = self._ensure_client()
        if client is None:
            return local_online
        try:
            count = int(await client.scard(self.presence_key(user_id)))
            return count > 0 or local_online
        except (RedisError, OSError, TimeoutError) as exc:
            logger.warning("Redis presence check failed (%s)", type(exc).__name__)
            return local_online


pubsub_manager = RedisPubSubManager()
