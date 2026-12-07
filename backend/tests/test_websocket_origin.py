import unittest
from unittest.mock import patch

from backend.app.routes.conversations import conversation_websocket


class FakeWebSocket:
    def __init__(self, origin: str) -> None:
        self.headers = {"origin": origin}
        self.accepted = False
        self.close_code: int | None = None
        self.close_reason: str | None = None

    async def accept(self) -> None:
        self.accepted = True

    async def close(self, code: int, reason: str) -> None:
        self.close_code = code
        self.close_reason = reason


class WebSocketOriginTests(unittest.IsolatedAsyncioTestCase):
    async def test_unlisted_browser_origin_is_rejected_before_accept(self) -> None:
        websocket = FakeWebSocket("https://untrusted.example")
        with patch(
            "backend.app.routes.conversations.get_frontend_origins",
            return_value=["https://chat.example"],
        ):
            await conversation_websocket(websocket, conversation_id=1)

        self.assertFalse(websocket.accepted)
        self.assertEqual(websocket.close_code, 1008)
        self.assertEqual(websocket.close_reason, "Origin not allowed")


if __name__ == "__main__":
    unittest.main()
