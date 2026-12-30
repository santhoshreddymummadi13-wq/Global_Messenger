import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from uuid import uuid4

from fastapi import WebSocket, WebSocketDisconnect

logger = logging.getLogger(__name__)
TYPING_TIMEOUT_SECONDS = 5


@dataclass
class Connection:
    user_id: int
    username: str
    send_lock: asyncio.Lock
    connection_id: str = field(default_factory=lambda: uuid4().hex)


@dataclass(frozen=True)
class DisconnectInfo:
    user_id: int
    username: str
    connection_id: str
    is_now_offline: bool
    typing_stopped: bool


class ConversationConnectionManager:
    def __init__(self) -> None:
        self._connections: dict[int, dict[WebSocket, Connection]] = {}
        self._user_connections: dict[int, set[WebSocket]] = {}
        self._typing: dict[tuple[int, int], str] = {}
        self._typing_tasks: dict[tuple[int, int], asyncio.Task[None]] = {}
        self._on_typing_expired: Callable[[int, int, str], Awaitable[None]] | None = (
            None
        )

    def set_typing_expired_handler(
        self,
        handler: Callable[[int, int, str], Awaitable[None]] | None,
    ) -> None:
        self._on_typing_expired = handler

    def connect(
        self,
        conversation_id: int,
        websocket: WebSocket,
        user_id: int,
        username: str,
    ) -> bool:
        first_connection = user_id not in self._user_connections
        self._connections.setdefault(conversation_id, {})[websocket] = Connection(
            user_id=user_id,
            username=username,
            send_lock=asyncio.Lock(),
        )
        self._user_connections.setdefault(user_id, set()).add(websocket)
        return first_connection

    def connection_id_for(
        self,
        conversation_id: int,
        websocket: WebSocket,
    ) -> str | None:
        connection = self._connections.get(conversation_id, {}).get(websocket)
        return connection.connection_id if connection is not None else None

    def has_conversation_connections(self, conversation_id: int) -> bool:
        return bool(self._connections.get(conversation_id))

    def is_user_online(self, user_id: int) -> bool:
        return bool(self._user_connections.get(user_id))

    def connected_user_ids(self, conversation_id: int) -> set[int]:
        return {
            connection.user_id
            for connection in self._connections.get(conversation_id, {}).values()
        }

    def disconnect(
        self,
        conversation_id: int,
        websocket: WebSocket,
    ) -> DisconnectInfo | None:
        conversation_connections = self._connections.get(conversation_id)
        connection = (
            conversation_connections.pop(websocket, None)
            if conversation_connections is not None
            else None
        )
        if connection is None:
            return None
        if not conversation_connections:
            self._connections.pop(conversation_id, None)

        user_connections = self._user_connections.get(connection.user_id)
        if user_connections is not None:
            user_connections.discard(websocket)
            if not user_connections:
                self._user_connections.pop(connection.user_id, None)

        other_conversation_connections = self._connections.get(conversation_id, {})
        still_in_conversation = any(
            item.user_id == connection.user_id
            for item in other_conversation_connections.values()
        )
        typing_stopped = False
        if not still_in_conversation:
            typing_stopped = (
                self.stop_typing(
                    conversation_id,
                    connection.user_id,
                )
                is not None
            )

        return DisconnectInfo(
            user_id=connection.user_id,
            username=connection.username,
            connection_id=connection.connection_id,
            is_now_offline=not self.is_user_online(connection.user_id),
            typing_stopped=typing_stopped,
        )

    async def _notify_disconnect(
        self,
        conversation_id: int,
        disconnected: DisconnectInfo,
    ) -> None:
        if disconnected.typing_stopped:
            await self.broadcast(
                conversation_id,
                {
                    "type": "typing.stopped",
                    "conversation_id": conversation_id,
                    "user_id": disconnected.user_id,
                    "username": disconnected.username,
                },
                exclude_user_id=disconnected.user_id,
            )
        if disconnected.is_now_offline:
            await self.broadcast(
                conversation_id,
                {
                    "type": "presence.changed",
                    "user_id": disconnected.user_id,
                    "username": disconnected.username,
                    "is_online": False,
                },
            )

    async def disconnect_user(
        self,
        conversation_id: int,
        user_id: int,
        *,
        notify_local: bool = True,
    ) -> list[DisconnectInfo]:
        connections = self._connections.get(conversation_id, {})
        targets = [
            (websocket, connection)
            for websocket, connection in tuple(connections.items())
            if connection.user_id == user_id
        ]
        results: list[DisconnectInfo] = []
        for websocket, _ in targets:
            result = self.disconnect(conversation_id, websocket)
            if result is not None:
                results.append(result)
                if notify_local:
                    await self._notify_disconnect(conversation_id, result)
            try:
                await websocket.close(
                    code=1008, reason="Conversation membership removed"
                )
            except OSError, RuntimeError, WebSocketDisconnect:
                logger.debug("A removed conversation member was already disconnected")
        return results

    async def disconnect_user_everywhere(
        self,
        user_id: int,
        *,
        notify_local: bool = True,
    ) -> list[tuple[int, DisconnectInfo]]:
        disconnected_items: list[tuple[int, DisconnectInfo]] = []
        for conversation_id in tuple(self._connections):
            results = await self.disconnect_user(
                conversation_id,
                user_id,
                notify_local=notify_local,
            )
            for item in results:
                disconnected_items.append((conversation_id, item))
        return disconnected_items

    async def send_to(
        self,
        conversation_id: int,
        websocket: WebSocket,
        event: dict[str, object],
    ) -> bool:
        connection = self._connections.get(conversation_id, {}).get(websocket)
        if connection is None:
            return False

        async with connection.send_lock:
            try:
                await websocket.send_json(event)
                return True
            except OSError, RuntimeError, WebSocketDisconnect:
                logger.debug("Removing a disconnected WebSocket client")
                disconnected = self.disconnect(conversation_id, websocket)
                if disconnected is not None:
                    await self._notify_disconnect(conversation_id, disconnected)
                return False

    async def send_to_user(
        self,
        conversation_id: int,
        user_id: int,
        event: dict[str, object],
        *,
        exclude_connection_id: str | None = None,
    ) -> int:
        connections = self._connections.get(conversation_id, {})
        recipients = tuple(
            (websocket, connection)
            for websocket, connection in connections.items()
            if connection.user_id == user_id
            and connection.connection_id != exclude_connection_id
        )
        sent_count = 0
        for websocket, connection in recipients:
            async with connection.send_lock:
                try:
                    await websocket.send_json(event)
                    sent_count += 1
                except OSError, RuntimeError, WebSocketDisconnect:
                    logger.debug("Removing a disconnected WebSocket client")
                    disconnected = self.disconnect(conversation_id, websocket)
                    if disconnected is not None:
                        await self._notify_disconnect(conversation_id, disconnected)
        return sent_count

    async def broadcast(
        self,
        conversation_id: int,
        event: dict[str, object],
        *,
        exclude: WebSocket | None = None,
        exclude_user_id: int | None = None,
        exclude_connection_id: str | None = None,
    ) -> set[int]:
        connections = self._connections.get(conversation_id, {})
        recipients = tuple(connections.items())
        delivered_user_ids: set[int] = set()

        for websocket, connection in recipients:
            if (
                websocket is exclude
                or connection.user_id == exclude_user_id
                or connection.connection_id == exclude_connection_id
            ):
                continue
            async with connection.send_lock:
                try:
                    await websocket.send_json(event)
                    delivered_user_ids.add(connection.user_id)
                except OSError, RuntimeError, WebSocketDisconnect:
                    logger.debug("Removing a disconnected WebSocket client")
                    disconnected = self.disconnect(conversation_id, websocket)
                    if disconnected is not None:
                        await self._notify_disconnect(conversation_id, disconnected)
        return delivered_user_ids

    def start_typing(
        self,
        conversation_id: int,
        user_id: int,
        username: str,
    ) -> bool:
        key = (conversation_id, user_id)
        already_typing = key in self._typing
        self._typing[key] = username
        previous_task = self._typing_tasks.pop(key, None)
        if previous_task is not None:
            previous_task.cancel()
        self._typing_tasks[key] = asyncio.create_task(
            self._expire_typing(conversation_id, user_id)
        )
        return not already_typing

    def stop_typing(self, conversation_id: int, user_id: int) -> str | None:
        key = (conversation_id, user_id)
        username = self._typing.pop(key, None)
        task = self._typing_tasks.pop(key, None)
        if task is not None and task is not asyncio.current_task():
            task.cancel()
        return username

    async def _expire_typing(self, conversation_id: int, user_id: int) -> None:
        key = (conversation_id, user_id)
        try:
            await asyncio.sleep(TYPING_TIMEOUT_SECONDS)
        except asyncio.CancelledError:
            return

        username = self._typing.pop(key, None)
        self._typing_tasks.pop(key, None)
        if username is not None:
            if self._on_typing_expired is not None:
                await self._on_typing_expired(conversation_id, user_id, username)
                return
            await self.broadcast(
                conversation_id,
                {
                    "type": "typing.stopped",
                    "conversation_id": conversation_id,
                    "user_id": user_id,
                    "username": username,
                },
                exclude_user_id=user_id,
            )


connection_manager = ConversationConnectionManager()
