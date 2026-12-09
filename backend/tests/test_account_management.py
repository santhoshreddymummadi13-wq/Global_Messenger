import asyncio
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import tempfile
import unittest
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from fastapi import HTTPException
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend.app.database import Base
from backend.app.models import (
    Attachment,
    Conversation,
    ConversationGroup,
    ConversationMember,
    Message,
    MessageReaction,
    PasswordResetToken,
    User,
)
from backend.app.routes.auth import router as auth_router
from backend.app.routes.auth import complete_password_reset, delete_current_account, forgot_password
from backend.app.schemas import (
    DeleteAccountRequest,
    ForgotPasswordRequest,
    ResetPasswordRequest,
    UserRegistration,
)
from backend.app.services.account_service import (
    InvalidAccountPasswordError,
    InvalidPasswordResetTokenError,
    delete_user_account,
    request_password_reset,
    reset_password,
)
from backend.app.services.attachment_service import remove_stored_files
from backend.app.services.email_service import EmailDeliveryError
from backend.app.services.auth_service import (
    DuplicateEmailError,
    DuplicateUsernameError,
    hash_password,
    register_user,
    get_current_user,
    verify_password,
)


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


class AccountManagementTestCase(unittest.TestCase):
    def setUp(self):
        self.engine = create_test_engine()

    def tearDown(self):
        self.engine.dispose()

    def create_user(self, username, email, password="StrongPass123"):
        user = User(
            username=username,
            email=email,
            hashed_password=hash_password(password),
            is_active=True,
        )
        return user

    def test_registration_validates_username_email_and_password(self):
        for username in ("SivaNithin", "siva_123", "A1_"):
            request = UserRegistration(
                username=username,
                email=f"{username.lower()}@example.com",
                password="SecurePass123",
            )
            self.assertEqual(request.username, username)

        for username in ("ab", "a" * 21, "Siva Nithin", "siva@123", "siva-name"):
            with self.subTest(username=username):
                with self.assertRaisesRegex(ValueError, "Username must be"):
                    UserRegistration(
                        username=username,
                        email="valid@example.com",
                        password="SecurePass123",
                    )

        for email in ("not-an-email", "bad@"):
            with self.subTest(email=email):
                with self.assertRaises(ValueError):
                    UserRegistration(
                        username="Valid_User",
                        email=email,
                        password="SecurePass123",
                    )

        for password in ("short1", "lettersOnly", "12345678"):
            with self.subTest(password=password):
                with self.assertRaises(ValueError):
                    UserRegistration(
                        username="Valid_User",
                        email="valid@example.com",
                        password=password,
                    )

    def test_registration_rejects_duplicate_username_and_email(self):
        with Session(self.engine) as session:
            register_user(
                session,
                UserRegistration(
                    username="SivaNithin",
                    email="siva@example.com",
                    password="SecurePass123",
                ),
            )
            with self.assertRaises(DuplicateUsernameError):
                register_user(
                    session,
                    UserRegistration(
                        username="sivanithin",
                        email="another@example.com",
                        password="SecurePass123",
                    ),
                )
            with self.assertRaises(DuplicateEmailError):
                register_user(
                    session,
                    UserRegistration(
                        username="Different_User",
                        email="SIVA@example.com",
                        password="SecurePass123",
                    ),
                )

    def test_password_reset_hashes_token_and_consumes_it_once(self):
        with Session(self.engine) as session:
            user = self.create_user("Reset_User", "reset@example.com", "OldPass123")
            session.add(user)
            session.commit()

            token, email = request_password_reset(session, user.email)
            stored = session.scalar(select(PasswordResetToken))
            self.assertEqual(email, user.email)
            self.assertNotEqual(stored.token_hash, token)
            self.assertIsNone(stored.used_at)

            reset_password(session, token, "NewPass123")
            session.refresh(user)
            self.assertTrue(verify_password("NewPass123", user.hashed_password))
            self.assertIsNotNone(stored.used_at)
            with self.assertRaises(InvalidPasswordResetTokenError):
                reset_password(session, token, "AnotherPass123")

    def test_password_reset_rejects_expired_token(self):
        with Session(self.engine) as session:
            user = self.create_user("Expired_User", "expired@example.com")
            session.add(user)
            session.commit()
            token, _ = request_password_reset(session, user.email)
            stored = session.scalar(select(PasswordResetToken))
            stored.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            session.commit()

            with self.assertRaises(InvalidPasswordResetTokenError):
                reset_password(session, token, "NewPass123")

    def test_forgot_and_reset_password_api_flow(self):
        with Session(self.engine) as session:
            user = self.create_user("Api_Reset", "api-reset@example.com", "OldPass123")
            session.add(user)
            session.commit()

        captured = {}
        with patch.dict(
            os.environ,
            {
                "FRONTEND_BASE_URL": "https://chat.example",
                "SMTP_HOST": "smtp.example",
                "SMTP_FROM_EMAIL": "no-reply@example.com",
                "SMTP_PORT": "587",
                "SMTP_USE_SSL": "false",
            },
        ), patch(
            "backend.app.routes.auth.send_password_reset_email",
            side_effect=lambda _settings, _recipient, url: captured.update(url=url),
        ):
            with Session(self.engine) as session:
                forgot = forgot_password(
                    ForgotPasswordRequest(email="API-RESET@example.com"),
                    session,
                )
                self.assertIn("If an account exists", forgot.message)
                token = parse_qs(urlsplit(captured["url"]).fragment.partition("?")[2])[
                    "token"
                ][0]

                reset = complete_password_reset(
                    ResetPasswordRequest(
                        token=token,
                        new_password="ApiNewPass123",
                    ),
                    session,
                )
                self.assertEqual(reset.message, "Your password has been reset.")

        with Session(self.engine) as session:
            user = session.scalar(select(User).where(User.email == "api-reset@example.com"))
            self.assertTrue(verify_password("ApiNewPass123", user.hashed_password))

    def test_forgot_password_requires_email_configuration(self):
        with patch.dict(os.environ, {}, clear=True), Session(self.engine) as session:
            with self.assertRaises(HTTPException) as raised:
                forgot_password(
                    ForgotPasswordRequest(email="nobody@example.com"),
                    session,
                )
        self.assertEqual(raised.exception.status_code, 503)
        self.assertIn("email delivery", raised.exception.detail)

    def test_failed_reset_email_does_not_leave_a_usable_token(self):
        with Session(self.engine) as session:
            user = self.create_user("Mail_Failure", "mail-failure@example.com")
            session.add(user)
            session.commit()
            with patch.dict(
                os.environ,
                {
                    "FRONTEND_BASE_URL": "https://chat.example",
                    "SMTP_HOST": "smtp.example",
                    "SMTP_FROM_EMAIL": "no-reply@example.com",
                },
            ), patch(
                "backend.app.routes.auth.send_password_reset_email",
                side_effect=EmailDeliveryError(),
            ), self.assertLogs("backend.app.routes.auth", level="ERROR"):
                response = forgot_password(
                    ForgotPasswordRequest(email=user.email),
                    session,
                )

            self.assertIn("If an account exists", response.message)
            self.assertEqual(
                session.scalars(select(PasswordResetToken)).all(),
                [],
            )

    def test_delete_account_removes_related_records_and_transfers_group(self):
        with Session(self.engine) as session, tempfile.TemporaryDirectory() as directory:
            owner = self.create_user("Delete_Owner", "owner@example.com")
            friend = self.create_user("Delete_Friend", "friend@example.com")
            third = self.create_user("Delete_Third", "third@example.com")
            session.add_all([owner, friend, third])
            session.commit()

            direct = Conversation(
                conversation_type="direct",
                members=[
                    ConversationMember(user_id=owner.id),
                    ConversationMember(user_id=friend.id),
                ],
            )
            group = Conversation(
                conversation_type="group",
                members=[
                    ConversationMember(user_id=owner.id),
                    ConversationMember(user_id=friend.id),
                    ConversationMember(user_id=third.id),
                ],
                group_details=ConversationGroup(name="Team", created_by=owner.id),
            )
            orphan_group = Conversation(
                conversation_type="group",
                members=[ConversationMember(user_id=owner.id)],
                group_details=ConversationGroup(
                    name="Solo", created_by=owner.id
                ),
            )
            session.add_all([direct, group, orphan_group])
            session.flush()
            direct_id = direct.id
            group_id = group.id
            orphan_group_id = orphan_group.id

            direct_owner_message = Message(
                conversation_id=direct.id,
                sender_id=owner.id,
                content="Private thread",
            )
            direct_friend_message = Message(
                conversation_id=direct.id,
                sender_id=friend.id,
                content="Also removed with the direct thread",
            )
            owner_group_message = Message(
                conversation_id=group.id,
                sender_id=owner.id,
                content="Group message",
            )
            friend_group_message = Message(
                conversation_id=group.id,
                sender_id=friend.id,
                content="Keep this group message",
            )
            session.add_all(
                [
                    direct_owner_message,
                    direct_friend_message,
                    owner_group_message,
                    friend_group_message,
                ]
            )
            session.flush()
            session.add(
                Attachment(
                    message_id=owner_group_message.id,
                    file_name="shared.txt",
                    file_type="text/plain",
                    file_size=4,
                    storage_key="account-delete.txt",
                )
            )
            session.add(
                MessageReaction(
                    message_id=friend_group_message.id,
                    user_id=owner.id,
                    emoji="👍",
                )
            )
            session.commit()

            stored_file = Path(directory) / "account-delete.txt"
            stored_file.write_text("test", encoding="utf-8")
            storage_keys = delete_user_account(session, owner, "StrongPass123")
            self.assertEqual(storage_keys, ["account-delete.txt"])
            with patch(
                "backend.app.services.attachment_service.FILE_DIRECTORY",
                Path(directory),
            ):
                remove_stored_files(storage_keys)
            self.assertFalse(stored_file.exists())
            self.assertIsNone(session.get(User, owner.id))
            self.assertIsNone(session.get(Conversation, direct_id))
            self.assertIsNone(session.get(Conversation, orphan_group_id))
            self.assertEqual(
                session.scalar(
                    select(ConversationGroup.created_by).where(
                        ConversationGroup.conversation_id == group_id
                    )
                ),
                friend.id,
            )
            remaining_messages = session.scalars(
                select(Message).where(Message.conversation_id == group_id)
            ).all()
            self.assertEqual([message.content for message in remaining_messages], [
                "Keep this group message",
            ])
            self.assertEqual(
                session.scalars(
                    select(ConversationMember.user_id).where(
                        ConversationMember.conversation_id == group_id
                    )
                ).all(),
                [friend.id, third.id],
            )
            self.assertEqual(
                session.scalars(select(MessageReaction)).all(),
                [],
            )

    def test_account_deletion_requires_the_current_users_password(self):
        with Session(self.engine) as session:
            current_user = self.create_user("Current_User", "current@example.com")
            other_user = self.create_user(
                "Other_User",
                "other@example.com",
                "OtherPass123",
            )
            session.add_all([current_user, other_user])
            session.commit()
            with self.assertRaises(InvalidAccountPasswordError):
                delete_user_account(session, current_user, "OtherPass123")
            self.assertIsNotNone(session.get(User, current_user.id))
            self.assertIsNotNone(session.get(User, other_user.id))

    def test_delete_account_api_requires_auth_and_only_deletes_the_current_user(self):
        delete_route = next(
            route for route in auth_router.routes
            if getattr(route, "path", None) == "/auth/account"
        )
        self.assertIn(
            get_current_user,
            [dependency.call for dependency in delete_route.dependant.dependencies],
        )

        with Session(self.engine) as session:
            current_user = self.create_user("Token_User", "token@example.com")
            other_user = self.create_user("Target_User", "target@example.com")
            session.add_all([current_user, other_user])
            session.commit()
            current_user_id = current_user.id
            other_user_id = other_user.id

            with self.assertRaises(HTTPException) as unauthorized:
                get_current_user(None, session)
            self.assertEqual(unauthorized.exception.status_code, 401)

            with self.assertRaises(HTTPException) as wrong_password:
                asyncio.run(
                    delete_current_account(
                        DeleteAccountRequest(password="OtherPass123"),
                        session,
                        current_user,
                    )
                )
            self.assertEqual(wrong_password.exception.status_code, 403)

            deleted = asyncio.run(
                delete_current_account(
                    DeleteAccountRequest(password="StrongPass123"),
                    session,
                    current_user,
                )
            )
            self.assertTrue(deleted.account_deleted)
            self.assertIsNone(session.get(User, current_user_id))
            self.assertIsNotNone(session.get(User, other_user_id))

        with Session(self.engine) as session:
            self.assertIsNone(session.get(User, current_user_id))
            self.assertIsNotNone(session.get(User, other_user_id))


if __name__ == "__main__":
    unittest.main()
