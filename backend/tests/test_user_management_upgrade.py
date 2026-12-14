import unittest

from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend.app.database import Base
from backend.app.models import User
from backend.app.schemas import UpdateUserRequest, UserRegistration
from backend.app.services.auth_service import (
    authenticate_user,
    hash_password,
    LoginRequest,
    register_user,
    username_available,
)
from backend.app.services.user_service import deactivate_user, update_user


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


class UserManagementUpgradeTestCase(unittest.TestCase):
    def setUp(self):
        self.engine = create_test_engine()

    def tearDown(self):
        self.engine.dispose()

    def test_argon2_registration_and_login(self):
        with Session(self.engine) as session:
            user = register_user(
                session,
                UserRegistration(
                    first_name="Google",
                    last_name="Style",
                    username="Google_User",
                    email="google@example.com",
                    password="SecurePass123",
                    confirm_password="SecurePass123",
                ),
            )
            self.assertTrue(user.hashed_password.startswith("$argon2"))
            authenticated = authenticate_user(
                session,
                LoginRequest(
                    identifier="google@example.com",
                    password="SecurePass123",
                ),
            )
            self.assertEqual(authenticated.id, user.id)

    def test_profile_update_and_username_availability(self):
        with Session(self.engine) as session:
            user = User(
                first_name="Old",
                last_name="Name",
                username="Old_User",
                email="old@example.com",
                hashed_password=hash_password("SecurePass123"),
            )
            session.add(user)
            session.commit()

            self.assertTrue(username_available(session, "Available_1"))
            self.assertFalse(username_available(session, "old_user"))

            updated = update_user(
                session,
                user,
                UpdateUserRequest(
                    first_name="New",
                    last_name="Person",
                    username="New_User",
                    email="new@example.com",
                ),
            )
            self.assertEqual(updated.first_name, "New")
            self.assertEqual(updated.last_name, "Person")
            self.assertEqual(updated.username, "New_User")

    def test_admin_deactivation_preserves_user_and_invalidates_tokens(self):
        with Session(self.engine) as session:
            user = User(
                username="Deactivate_User",
                email="deactivate@example.com",
                hashed_password=hash_password("SecurePass123"),
                is_admin=True,
            )
            session.add(user)
            session.commit()
            old_version = user.token_version

            updated = deactivate_user(session, user)
            self.assertFalse(updated.is_active)
            self.assertIsNotNone(updated.deactivated_at)
            self.assertEqual(updated.token_version, old_version + 1)
            self.assertIsNotNone(session.get(User, user.id))


if __name__ == "__main__":
    unittest.main()
