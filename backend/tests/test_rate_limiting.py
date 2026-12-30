import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
from unittest.mock import Mock, patch

from fastapi import HTTPException
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import TimeoutError as RedisTimeoutError
from starlette.requests import Request

from backend.app.main import redis_health_check
from backend.app.models import User
from backend.app.routes.auth import (
    forgot_password_rate_limit,
    login_rate_limit,
    register_rate_limit,
    reset_password_rate_limit,
)
from backend.app.routes.auth import router as auth_router
from backend.app.routes.conversations import (
    message_send_rate_limit,
)
from backend.app.routes.conversations import router as conversations_router
from backend.app.routes.users import router as users_router
from backend.app.routes.users import user_search_rate_limit
from backend.app.services import rate_limit_service
from backend.app.settings import get_rate_limit_rule


class FakeAtomicRedis:
    """Thread-safe fake Redis implementing register_script for Lua counters."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._counts: dict[str, int] = {}
        self._ttls: dict[str, int] = {}
        self.registered_scripts: list[str] = []

    def set_raw(self, key: str, value: int, ttl: int = -1) -> None:
        with self._lock:
            self._counts[key] = value
            self._ttls[key] = ttl

    def register_script(self, script_text: str):
        self.registered_scripts.append(script_text)

        def run(*, keys: list[str], args: list[int]) -> list[int]:
            key = keys[0]
            window_seconds = int(args[0])
            with self._lock:
                current = self._counts.get(key, 0) + 1
                self._counts[key] = current
                if current == 1 or self._ttls.get(key, -1) < 0:
                    self._ttls[key] = window_seconds
                return [current, self._ttls[key]]

        return run


def _make_request(path: str, client_ip: str = "203.0.113.10") -> Request:
    scope = {
        "type": "http",
        "method": "POST",
        "path": path,
        "headers": [],
        "client": (client_ip, 54321),
    }
    return Request(scope)


class RateLimitConfigTests(unittest.TestCase):
    def test_rules_are_configurable_through_environment_variables(self) -> None:
        with patch.dict(
            os.environ,
            {
                "RATE_LIMIT_LOGIN_MAX_REQUESTS": "12",
                "RATE_LIMIT_LOGIN_WINDOW_SECONDS": "120",
                "RATE_LIMIT_REGISTER_MAX_REQUESTS": "3",
                "RATE_LIMIT_REGISTER_WINDOW_SECONDS": "300",
                "RATE_LIMIT_PASSWORD_RESET_MAX_REQUESTS": "4",
                "RATE_LIMIT_PASSWORD_RESET_WINDOW_SECONDS": "180",
                "RATE_LIMIT_USER_SEARCH_MAX_REQUESTS": "25",
                "RATE_LIMIT_USER_SEARCH_WINDOW_SECONDS": "45",
                "RATE_LIMIT_MESSAGE_SEND_MAX_REQUESTS": "50",
                "RATE_LIMIT_MESSAGE_SEND_WINDOW_SECONDS": "30",
            },
            clear=False,
        ):
            self.assertEqual(get_rate_limit_rule("login").max_requests, 12)
            self.assertEqual(get_rate_limit_rule("login").window_seconds, 120)
            self.assertEqual(get_rate_limit_rule("register").max_requests, 3)
            self.assertEqual(get_rate_limit_rule("register").window_seconds, 300)
            self.assertEqual(get_rate_limit_rule("password_reset").max_requests, 4)
            self.assertEqual(get_rate_limit_rule("password_reset").window_seconds, 180)
            self.assertEqual(get_rate_limit_rule("user_search").max_requests, 25)
            self.assertEqual(get_rate_limit_rule("user_search").window_seconds, 45)
            self.assertEqual(get_rate_limit_rule("message_send").max_requests, 50)
            self.assertEqual(get_rate_limit_rule("message_send").window_seconds, 30)

    def test_invalid_positive_int_raises_runtime_error(self) -> None:
        with patch.dict(os.environ, {"RATE_LIMIT_LOGIN_MAX_REQUESTS": "0"}):
            with self.assertRaises(RuntimeError):
                get_rate_limit_rule("login")

        with patch.dict(os.environ, {"RATE_LIMIT_LOGIN_WINDOW_SECONDS": "abc"}):
            with self.assertRaises(RuntimeError):
                get_rate_limit_rule("login")


class RedisRateLimiterBehaviorTests(unittest.TestCase):
    def setUp(self) -> None:
        rate_limit_service.close_redis_client()

    def tearDown(self) -> None:
        rate_limit_service.close_redis_client()

    def test_blocks_over_limit_with_429_and_rate_limit_headers(self) -> None:
        fake_redis = FakeAtomicRedis()
        script = fake_redis.register_script(rate_limit_service._FIXED_WINDOW_LUA)

        with (
            patch.dict(
                os.environ,
                {
                    "RATE_LIMIT_LOGIN_MAX_REQUESTS": "2",
                    "RATE_LIMIT_LOGIN_WINDOW_SECONDS": "60",
                },
            ),
            patch.object(
                rate_limit_service,
                "_get_redis_client_and_script",
                return_value=(fake_redis, script),
            ),
        ):
            req = _make_request("/auth/login")
            login_rate_limit(req)
            login_rate_limit(req)

            with self.assertRaises(HTTPException) as raised:
                login_rate_limit(req)

        self.assertEqual(raised.exception.status_code, 429)
        self.assertEqual(raised.exception.headers["Retry-After"], "60")
        self.assertEqual(raised.exception.headers["X-RateLimit-Limit"], "2")
        self.assertEqual(raised.exception.headers["X-RateLimit-Remaining"], "0")

    def test_concurrent_requests_enforce_limit_atomically(self) -> None:
        fake_redis = FakeAtomicRedis()
        script = fake_redis.register_script(rate_limit_service._FIXED_WINDOW_LUA)

        with (
            patch.dict(
                os.environ,
                {
                    "RATE_LIMIT_MESSAGE_SEND_MAX_REQUESTS": "5",
                    "RATE_LIMIT_MESSAGE_SEND_WINDOW_SECONDS": "60",
                },
            ),
            patch.object(
                rate_limit_service,
                "_get_redis_client_and_script",
                return_value=(fake_redis, script),
            ),
        ):
            user = User(
                id=42, username="alice", email="alice@example.test", hashed_password="x"
            )

            def attempt(_index: int) -> int:
                try:
                    message_send_rate_limit(user)
                    return 200
                except HTTPException as exc:
                    return exc.status_code

            with ThreadPoolExecutor(max_workers=12) as pool:
                statuses = list(pool.map(attempt, range(20)))

        self.assertEqual(statuses.count(200), 5)
        self.assertEqual(statuses.count(429), 15)

    def test_register_forgot_reset_and_search_limits_are_enforced(self) -> None:
        fake_redis = FakeAtomicRedis()
        script = fake_redis.register_script(rate_limit_service._FIXED_WINDOW_LUA)
        user = User(id=7, username="bob", email="bob@example.test", hashed_password="x")

        with (
            patch.dict(
                os.environ,
                {
                    "RATE_LIMIT_REGISTER_MAX_REQUESTS": "1",
                    "RATE_LIMIT_PASSWORD_RESET_MAX_REQUESTS": "1",
                    "RATE_LIMIT_USER_SEARCH_MAX_REQUESTS": "1",
                },
            ),
            patch.object(
                rate_limit_service,
                "_get_redis_client_and_script",
                return_value=(fake_redis, script),
            ),
        ):
            register_rate_limit(_make_request("/auth/register"))
            with self.assertRaises(HTTPException) as reg_exc:
                register_rate_limit(_make_request("/auth/register"))
            self.assertEqual(reg_exc.exception.status_code, 429)

            forgot_password_rate_limit(_make_request("/auth/forgot-password"))
            # Reset password uses a separate bucket so forgot-password doesn't block it
            reset_password_rate_limit(_make_request("/auth/reset-password"))
            with self.assertRaises(HTTPException) as forgot_exc:
                forgot_password_rate_limit(_make_request("/auth/forgot-password"))
            with self.assertRaises(HTTPException) as reset_exc:
                reset_password_rate_limit(_make_request("/auth/reset-password"))
            self.assertEqual(forgot_exc.exception.status_code, 429)
            self.assertEqual(reset_exc.exception.status_code, 429)

            user_search_rate_limit(user)
            with self.assertRaises(HTTPException) as search_exc:
                user_search_rate_limit(user)
            self.assertEqual(search_exc.exception.status_code, 429)

    def test_handles_missing_redis_url_safely(self) -> None:
        with patch.dict(os.environ, {"REDIS_URL": ""}):
            decision = rate_limit_service.enforce_rate_limit(
                scope="login",
                identifier="ip:127.0.0.1",
            )
        self.assertIsNone(decision)

    def test_handles_redis_outage_fail_open_without_leaking_credentials(self) -> None:
        failing_script = Mock(side_effect=RedisConnectionError("connection refused"))
        fake_client = Mock()
        secret_url = "redis://:super_secret_password@redis:6379/0"

        with (
            patch.dict(
                os.environ,
                {
                    "REDIS_URL": secret_url,
                    "RATE_LIMIT_FAIL_OPEN": "true",
                },
            ),
            patch.object(
                rate_limit_service,
                "_get_redis_client_and_script",
                return_value=(fake_client, failing_script),
            ),
            self.assertLogs(
                "backend.app.services.rate_limit_service", level="WARNING"
            ) as logs,
        ):
            decision = rate_limit_service.enforce_rate_limit(
                scope="login",
                identifier="ip:127.0.0.1",
            )

        self.assertIsNone(decision)
        combined_logs = "\n".join(logs.output)
        self.assertNotIn("super_secret_password", combined_logs)

    def test_fail_closed_mode_returns_503_when_redis_times_out(self) -> None:
        failing_script = Mock(side_effect=RedisTimeoutError("timed out"))
        fake_client = Mock()

        with (
            patch.dict(
                os.environ,
                {
                    "REDIS_URL": "redis://redis:6379/0",
                    "RATE_LIMIT_FAIL_OPEN": "false",
                },
            ),
            patch.object(
                rate_limit_service,
                "_get_redis_client_and_script",
                return_value=(fake_client, failing_script),
            ),
            self.assertLogs("backend.app.services.rate_limit_service", level="WARNING"),
        ):
            with self.assertRaises(HTTPException) as exc:
                rate_limit_service.enforce_rate_limit(
                    scope="login",
                    identifier="ip:127.0.0.1",
                )
        self.assertEqual(exc.exception.status_code, 503)

    def test_route_dependencies_are_wired(self) -> None:
        def route_deps(router, path: str, method: str) -> list[object]:
            route = next(
                item
                for item in router.routes
                if getattr(item, "path", None) == path
                and method in getattr(item, "methods", set())
            )
            return [dep.call for dep in route.dependant.dependencies]

        self.assertIn(login_rate_limit, route_deps(auth_router, "/auth/login", "POST"))
        self.assertIn(
            register_rate_limit, route_deps(auth_router, "/auth/register", "POST")
        )
        self.assertIn(
            forgot_password_rate_limit,
            route_deps(auth_router, "/auth/forgot-password", "POST"),
        )
        self.assertIn(
            reset_password_rate_limit,
            route_deps(auth_router, "/auth/reset-password", "POST"),
        )
        self.assertIn(
            user_search_rate_limit, route_deps(users_router, "/users/search", "GET")
        )
        self.assertIn(
            message_send_rate_limit,
            route_deps(
                conversations_router,
                "/conversations/{conversation_id}/messages",
                "POST",
            ),
        )
        self.assertIn(
            message_send_rate_limit,
            route_deps(
                conversations_router,
                "/conversations/{conversation_id}/messages/attachments",
                "POST",
            ),
        )

    def test_redis_health_endpoint(self) -> None:
        with patch("backend.app.main.check_redis_health", return_value=True):
            self.assertEqual(redis_health_check(), {"status": "connected"})

        with patch("backend.app.main.check_redis_health", return_value=False):
            with self.assertRaises(HTTPException) as exc:
                redis_health_check()
        self.assertEqual(exc.exception.status_code, 503)


if __name__ == "__main__":
    unittest.main()
