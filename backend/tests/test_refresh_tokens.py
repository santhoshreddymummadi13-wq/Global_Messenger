import asyncio
import json
import os
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from http.cookies import SimpleCookie
from unittest.mock import patch

import jwt
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.app.database import Base, get_db
from backend.app.main import app
from backend.app.models import RefreshToken, User, UserSession
from backend.app.routes.auth import refresh_rate_limit
from backend.app.routes.auth import router as auth_router
from backend.app.services.auth_service import (
    JWT_ALGORITHM,
    InvalidRefreshTokenError,
    authenticate_access_token,
    create_access_token,
    create_login_session,
    hash_password,
    hash_refresh_token,
    rotate_refresh_token,
)

TEST_JWT_SECRET = "test-secret-key-at-least-32-bytes-long-1234"


def create_test_engine():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _record):
        cursor = connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    Base.metadata.create_all(engine)
    return engine


async def asgi_request(
    method: str,
    path: str,
    *,
    json_body: dict | None = None,
    headers: dict[str, str] | None = None,
    cookies: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], list[tuple[str, str]], dict | list | None]:
    raw_headers: list[tuple[bytes, bytes]] = []
    if json_body is not None:
        body_bytes = json.dumps(json_body).encode("utf-8")
        raw_headers.append((b"content-type", b"application/json"))
    else:
        body_bytes = b""

    if headers:
        for k, v in headers.items():
            raw_headers.append((k.lower().encode("latin-1"), v.encode("latin-1")))
    if cookies:
        cookie_header = "; ".join(f"{k}={v}" for k, v in cookies.items())
        raw_headers.append((b"cookie", cookie_header.encode("latin-1")))

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method.upper(),
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "headers": raw_headers,
        "client": ("203.0.113.55", 50000),
        "server": ("testserver", 80),
    }

    sent = False
    status_code = 500
    response_headers_list: list[tuple[str, str]] = []
    body_chunks: list[bytes] = []

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body_bytes, "more_body": False}
        return {"type": "http.disconnect"}

    async def send(message):
        nonlocal status_code, response_headers_list
        if message["type"] == "http.response.start":
            status_code = message["status"]
            response_headers_list = [
                (k.decode("latin-1").lower(), v.decode("latin-1"))
                for k, v in message.get("headers", [])
            ]
        elif message["type"] == "http.response.body":
            body_chunks.append(message.get("body", b""))

    await app(scope, receive, send)
    raw_body = b"".join(body_chunks)
    parsed = json.loads(raw_body.decode("utf-8")) if raw_body else None
    headers_dict = {k: v for k, v in response_headers_list}
    return status_code, headers_dict, response_headers_list, parsed


def extract_cookie(headers_list: list[tuple[str, str]], name: str) -> str | None:
    for key, value in headers_list:
        if key == "set-cookie":
            cookie = SimpleCookie()
            cookie.load(value)
            if name in cookie:
                return cookie[name].value
    return None


class RefreshTokenRotationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_test_engine()
        self.SessionLocal = sessionmaker(
            bind=self.engine,
            autoflush=False,
            autocommit=False,
        )

        def override_get_db():
            db = self.SessionLocal()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[get_db] = override_get_db
        self.env_patch = patch.dict(
            os.environ,
            {
                "JWT_SECRET_KEY": TEST_JWT_SECRET,
                "REDIS_URL": "",
                "ACCESS_TOKEN_EXPIRE_MINUTES": "15",
                "REFRESH_TOKEN_EXPIRE_DAYS": "7",
            },
        )
        self.env_patch.start()

        with self.SessionLocal() as db:
            self.alice = User(
                username="alice_rt",
                email="alice_rt@example.com",
                hashed_password=hash_password("StrongPass123"),
                is_active=True,
            )
            self.bob = User(
                username="bob_rt",
                email="bob_rt@example.com",
                hashed_password=hash_password("StrongPass123"),
                is_active=True,
            )
            db.add_all([self.alice, self.bob])
            db.commit()
            self.alice_id = self.alice.id
            self.bob_id = self.bob.id

    def tearDown(self) -> None:
        app.dependency_overrides.clear()
        self.env_patch.stop()
        self.engine.dispose()

    def _login(
        self,
        identifier: str = "alice_rt",
        password: str = "StrongPass123",
        user_agent: str = "TestBrowser/1.0",
    ) -> tuple[dict, str]:
        status, _hdrs, raw_hdrs, body = asyncio.run(
            asgi_request(
                "POST",
                "/auth/login",
                json_body={"identifier": identifier, "password": password},
                headers={"User-Agent": user_agent},
            )
        )
        self.assertEqual(status, 200)
        cookie_val = extract_cookie(raw_hdrs, "gm_refresh_token")
        self.assertIsNotNone(cookie_val)
        return body, cookie_val

    def test_successful_login_and_refresh_rotates_hashed_token(self) -> None:
        login_data, cookie1 = self._login()
        self.assertIn("access_token", login_data)
        self.assertIn("refresh_token", login_data)
        self.assertEqual(cookie1, login_data["refresh_token"])

        with self.SessionLocal() as db:
            stored = db.scalars(select(RefreshToken)).all()
            self.assertEqual(len(stored), 1)
            self.assertNotEqual(stored[0].token_hash, cookie1)
            self.assertEqual(stored[0].token_hash, hash_refresh_token(cookie1))

        status, _hdrs, raw_hdrs, refreshed = asyncio.run(
            asgi_request(
                "POST",
                "/auth/refresh",
                cookies={"gm_refresh_token": cookie1},
            )
        )
        self.assertEqual(status, 200)
        cookie2 = extract_cookie(raw_hdrs, "gm_refresh_token")
        self.assertIsNotNone(cookie2)
        self.assertNotEqual(cookie2, cookie1)
        self.assertEqual(cookie2, refreshed["refresh_token"])
        self.assertEqual(refreshed["session_id"], login_data["session_id"])

        with self.SessionLocal() as db:
            rows = db.scalars(select(RefreshToken).order_by(RefreshToken.id)).all()
            self.assertEqual(len(rows), 2)
            self.assertIsNotNone(rows[0].used_at)
            self.assertIsNotNone(rows[0].revoked_at)
            self.assertEqual(rows[0].replaced_by_token_id, rows[1].id)
            self.assertEqual(rows[1].parent_token_id, rows[0].id)
            self.assertIsNone(rows[1].used_at)

    def test_expired_refresh_token_is_rejected(self) -> None:
        now = datetime.now(timezone.utc)
        expired_jwt = jwt.encode(
            {
                "sub": str(self.alice_id),
                "tv": 0,
                "sid": "expired-session",
                "jti": "expired-jti",
                "type": "refresh",
                "iat": now - timedelta(days=10),
                "exp": now - timedelta(seconds=1),
            },
            TEST_JWT_SECRET,
            algorithm=JWT_ALGORITHM,
        )
        status, _hdrs, raw_hdrs, _body = asyncio.run(
            asgi_request(
                "POST",
                "/auth/refresh",
                cookies={"gm_refresh_token": expired_jwt},
            )
        )
        self.assertEqual(status, 401)
        self.assertEqual(extract_cookie(raw_hdrs, "gm_refresh_token"), "")

    def test_invalid_refresh_token_and_access_token_swap_are_rejected(self) -> None:
        status_missing, *_ = asyncio.run(asgi_request("POST", "/auth/refresh"))
        self.assertEqual(status_missing, 401)

        status_bad, *_ = asyncio.run(
            asgi_request(
                "POST",
                "/auth/refresh",
                json_body={"refresh_token": "not-a-valid-jwt"},
            )
        )
        self.assertEqual(status_bad, 401)

        access_only = create_access_token(self.alice_id, 0)
        status_wrong_type, *_ = asyncio.run(
            asgi_request(
                "POST",
                "/auth/refresh",
                json_body={"refresh_token": access_only},
            )
        )
        self.assertEqual(status_wrong_type, 401)

    def test_reuse_of_old_refresh_token_revokes_entire_session_and_access(self) -> None:
        login_data, token1 = self._login()
        status, _hdrs, _raw, refreshed = asyncio.run(
            asgi_request("POST", "/auth/refresh", cookies={"gm_refresh_token": token1})
        )
        self.assertEqual(status, 200)
        token2 = refreshed["refresh_token"]
        access2 = refreshed["access_token"]

        # Replay old token1 -> must fail and revoke the whole session family
        replay_status, *_ = asyncio.run(
            asgi_request("POST", "/auth/refresh", cookies={"gm_refresh_token": token1})
        )
        self.assertEqual(replay_status, 401)

        # Even the newest token2 and access2 for that session are now invalid!
        after_replay_refresh, *_ = asyncio.run(
            asgi_request("POST", "/auth/refresh", cookies={"gm_refresh_token": token2})
        )
        self.assertEqual(after_replay_refresh, 401)

        after_replay_me, *_ = asyncio.run(
            asgi_request(
                "GET", "/auth/me", headers={"Authorization": f"Bearer {access2}"}
            )
        )
        self.assertEqual(after_replay_me, 401)

        with self.SessionLocal() as db:
            session = db.get(UserSession, login_data["session_id"])
            self.assertIsNotNone(session.revoked_at)
            self.assertEqual(session.revoked_reason, "token_reuse")

    def test_revoked_refresh_token_is_rejected(self) -> None:
        login_data, token1 = self._login()
        with self.SessionLocal() as db:
            row = db.scalar(
                select(RefreshToken).where(
                    RefreshToken.token_hash == hash_refresh_token(token1)
                )
            )
            row.revoked_at = datetime.now(timezone.utc)
            db.commit()

        status, *_ = asyncio.run(
            asgi_request("POST", "/auth/refresh", cookies={"gm_refresh_token": token1})
        )
        self.assertEqual(status, 401)

    def test_logout_revokes_only_current_session_and_keeps_other_devices(self) -> None:
        dev1, cookie1 = self._login(user_agent="Laptop")
        dev2, cookie2 = self._login(user_agent="Phone")

        logout_status, _hdrs, raw_hdrs, _body = asyncio.run(
            asgi_request(
                "POST",
                "/auth/logout",
                headers={"Authorization": f"Bearer {dev1['access_token']}"},
                cookies={"gm_refresh_token": cookie1},
            )
        )
        self.assertEqual(logout_status, 200)
        self.assertEqual(extract_cookie(raw_hdrs, "gm_refresh_token"), "")

        # Device 1 access and refresh tokens are invalidated
        dev1_me, *_ = asyncio.run(
            asgi_request(
                "GET",
                "/auth/me",
                headers={"Authorization": f"Bearer {dev1['access_token']}"},
            )
        )
        dev1_refresh, *_ = asyncio.run(
            asgi_request("POST", "/auth/refresh", cookies={"gm_refresh_token": cookie1})
        )
        self.assertEqual(dev1_me, 401)
        self.assertEqual(dev1_refresh, 401)

        # Device 2 remains logged in and can still refresh
        dev2_me, *_ = asyncio.run(
            asgi_request(
                "GET",
                "/auth/me",
                headers={"Authorization": f"Bearer {dev2['access_token']}"},
            )
        )
        dev2_refresh, *_ = asyncio.run(
            asgi_request("POST", "/auth/refresh", cookies={"gm_refresh_token": cookie2})
        )
        self.assertEqual(dev2_me, 200)
        self.assertEqual(dev2_refresh, 200)

    def test_logout_all_revokes_all_sessions_and_bumps_token_version(self) -> None:
        dev1, cookie1 = self._login(user_agent="Laptop")
        dev2, cookie2 = self._login(user_agent="Phone")
        legacy_access = create_access_token(self.alice_id, 0)

        status, _hdrs, raw_hdrs, _body = asyncio.run(
            asgi_request(
                "POST",
                "/auth/logout-all",
                headers={"Authorization": f"Bearer {dev1['access_token']}"},
                cookies={"gm_refresh_token": cookie1},
            )
        )
        self.assertEqual(status, 200)
        self.assertEqual(extract_cookie(raw_hdrs, "gm_refresh_token"), "")

        for token in (dev1["access_token"], dev2["access_token"], legacy_access):
            me_status, *_ = asyncio.run(
                asgi_request(
                    "GET", "/auth/me", headers={"Authorization": f"Bearer {token}"}
                )
            )
            self.assertEqual(me_status, 401)

        for cookie in (cookie1, cookie2):
            ref_status, *_ = asyncio.run(
                asgi_request(
                    "POST", "/auth/refresh", cookies={"gm_refresh_token": cookie}
                )
            )
            self.assertEqual(ref_status, 401)

    def test_session_listing_and_individual_revocation_without_exposing_hashes(
        self,
    ) -> None:
        dev1, _cookie1 = self._login(user_agent="Firefox Linux")
        dev2, cookie2 = self._login(user_agent="Chrome Windows")

        list_status, _hdrs, _raw, sessions = asyncio.run(
            asgi_request(
                "GET",
                "/auth/sessions",
                headers={"Authorization": f"Bearer {dev1['access_token']}"},
            )
        )
        self.assertEqual(list_status, 200)
        self.assertEqual(len(sessions), 2)
        serialized = json.dumps(sessions)
        self.assertNotIn("token_hash", serialized)
        self.assertNotIn("refresh_token", serialized)
        current_flags = {s["id"]: s["is_current"] for s in sessions}
        self.assertTrue(current_flags[dev1["session_id"]])
        self.assertFalse(current_flags[dev2["session_id"]])

        del_status, *_ = asyncio.run(
            asgi_request(
                "DELETE",
                f"/auth/sessions/{dev2['session_id']}",
                headers={"Authorization": f"Bearer {dev1['access_token']}"},
            )
        )
        self.assertEqual(del_status, 200)

        # Revoked session's access & refresh tokens are immediately invalid
        dev2_me, *_ = asyncio.run(
            asgi_request(
                "GET",
                "/auth/me",
                headers={"Authorization": f"Bearer {dev2['access_token']}"},
            )
        )
        dev2_refresh, *_ = asyncio.run(
            asgi_request("POST", "/auth/refresh", cookies={"gm_refresh_token": cookie2})
        )
        self.assertEqual(dev2_me, 401)
        self.assertEqual(dev2_refresh, 401)

        # Current session stays active
        dev1_me, *_ = asyncio.run(
            asgi_request(
                "GET",
                "/auth/me",
                headers={"Authorization": f"Bearer {dev1['access_token']}"},
            )
        )
        self.assertEqual(dev1_me, 200)

    def test_refresh_token_cannot_be_used_as_access_token(self) -> None:
        login_data, _cookie = self._login()
        with self.SessionLocal() as db:
            creds = HTTPAuthorizationCredentials(
                scheme="Bearer",
                credentials=login_data["refresh_token"],
            )
            with self.assertRaises(HTTPException) as raised:
                authenticate_access_token(creds, db)
        self.assertEqual(raised.exception.status_code, 401)

    def test_unauthorized_access_to_another_users_session(self) -> None:
        alice_login, _ = self._login("alice_rt")
        bob_login, bob_cookie = self._login("bob_rt")

        del_status, *_ = asyncio.run(
            asgi_request(
                "DELETE",
                f"/auth/sessions/{bob_login['session_id']}",
                headers={"Authorization": f"Bearer {alice_login['access_token']}"},
            )
        )
        self.assertEqual(del_status, 403)

        # Bob's session remains completely unaffected
        bob_me, *_ = asyncio.run(
            asgi_request(
                "GET",
                "/auth/me",
                headers={"Authorization": f"Bearer {bob_login['access_token']}"},
            )
        )
        bob_ref, *_ = asyncio.run(
            asgi_request(
                "POST", "/auth/refresh", cookies={"gm_refresh_token": bob_cookie}
            )
        )
        self.assertEqual(bob_me, 200)
        self.assertEqual(bob_ref, 200)

    def test_concurrent_refresh_requests_allow_only_one_rotation(self) -> None:
        with self.SessionLocal() as db:
            user = db.get(User, self.alice_id)
            tokens = create_login_session(db, user)
            raw_token = tokens.refresh_token

        def attempt_refresh(_idx: int) -> str:
            with self.SessionLocal() as db:
                try:
                    rotated = rotate_refresh_token(db, raw_token)
                    return f"ok:{rotated.refresh_token}"
                except InvalidRefreshTokenError:
                    return "rejected"

        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(attempt_refresh, range(6)))

        successes = [r for r in results if r.startswith("ok:")]
        rejections = [r for r in results if r == "rejected"]
        self.assertEqual(len(successes), 1)
        self.assertEqual(len(rejections), 5)

    def test_refresh_route_has_rate_limit_dependency(self) -> None:
        route = next(
            item
            for item in auth_router.routes
            if getattr(item, "path", None) == "/auth/refresh"
        )
        deps = [dep.call for dep in route.dependant.dependencies]
        self.assertIn(refresh_rate_limit, deps)

    def test_empty_cookie_env_vars_fall_back_to_defaults(self) -> None:
        with patch.dict(
            os.environ,
            {
                "APP_ENV": "development",
                "REFRESH_COOKIE_SECURE": "",
                "REFRESH_COOKIE_SAMESITE": "",
            },
        ):
            login_data, cookie1 = self._login()
            self.assertIn("access_token", login_data)
            self.assertTrue(cookie1)


if __name__ == "__main__":
    unittest.main()
