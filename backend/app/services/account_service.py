from __future__ import annotations

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import secrets

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.orm import Session

from ..models import (
    Attachment,
    Conversation,
    ConversationGroup,
    ConversationMember,
    Message,
    MessageReaction,
    MessageReceipt,
    PasswordResetToken,
    User,
)
from .attachment_service import AttachmentCleanupError
from .auth_service import (
    hash_password,
    revoke_all_user_sessions,
    verify_password,
)

PASSWORD_RESET_LIFETIME = timedelta(minutes=30)


class InvalidPasswordResetTokenError(Exception):
    pass


class InvalidAccountPasswordError(Exception):
    pass


def _token_digest(token: str) -> str:
    return sha256(token.encode("utf-8")).hexdigest()


def request_password_reset(db: Session, email: str) -> tuple[str, str] | None:
    normalized_email = email.strip().lower()
    user = db.scalar(
        select(User).where(func.lower(User.email) == normalized_email)
    )
    if user is None or not user.is_active:
        return None

    token = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    committed = False
    try:
        db.execute(
            delete(PasswordResetToken).where(
                PasswordResetToken.user_id == user.id
            )
        )
        db.add(
            PasswordResetToken(
                user_id=user.id,
                token_hash=_token_digest(token),
                expires_at=now + PASSWORD_RESET_LIFETIME,
            )
        )
        db.commit()
        committed = True
        return token, user.email
    finally:
        if not committed:
            db.rollback()


def revoke_password_reset(db: Session, token: str) -> None:
    db.execute(
        delete(PasswordResetToken).where(
            PasswordResetToken.token_hash == _token_digest(token)
        )
    )
    db.commit()


def reset_password(db: Session, token: str, new_password: str) -> None:
    now = datetime.now(timezone.utc)
    reset_record = db.scalar(
        select(PasswordResetToken)
        .where(PasswordResetToken.token_hash == _token_digest(token))
        .with_for_update()
    )
    expires_at = reset_record.expires_at if reset_record is not None else None
    if expires_at is not None and expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if (
        reset_record is None
        or reset_record.used_at is not None
        or expires_at is None
        or expires_at <= now
    ):
        raise InvalidPasswordResetTokenError

    user = db.get(User, reset_record.user_id)
    if user is None or not user.is_active:
        raise InvalidPasswordResetTokenError

    committed = False
    try:
        user.hashed_password = hash_password(new_password)
        user.token_version += 1
        reset_record.used_at = now
        revoke_all_user_sessions(
            db,
            user.id,
            reason="password_reset",
            now=now,
        )
        db.commit()
        committed = True
    finally:
        if not committed:
            db.rollback()


def change_password(
    db: Session,
    user: User,
    current_password: str,
    new_password: str,
) -> None:
    if not verify_password(current_password, user.hashed_password):
        raise InvalidAccountPasswordError
    user.hashed_password = hash_password(new_password)
    user.token_version += 1
    revoke_all_user_sessions(db, user.id, reason="password_changed")
    db.execute(
        delete(PasswordResetToken).where(
            PasswordResetToken.user_id == user.id
        )
    )
    db.commit()


def invalidate_user_sessions(
    db: Session,
    user: User,
    *,
    reason: str = "logout_all",
) -> None:
    user.token_version += 1
    revoke_all_user_sessions(db, user.id, reason=reason)
    db.execute(
        delete(PasswordResetToken).where(
            PasswordResetToken.user_id == user.id
        )
    )
    db.commit()


def deactivate_user_account(
    db: Session,
    user: User,
    password: str,
) -> None:
    if not verify_password(password, user.hashed_password):
        raise InvalidAccountPasswordError
    now = datetime.now(timezone.utc)
    user.is_active = False
    user.deactivated_at = now
    user.token_version += 1
    revoke_all_user_sessions(
        db,
        user.id,
        reason="account_deactivated",
        now=now,
    )
    db.execute(
        delete(PasswordResetToken).where(
            PasswordResetToken.user_id == user.id
        )
    )
    db.commit()


def delete_user_account(db: Session, user: User, password: str) -> list[str]:
    deactivate_user_account(db, user, password)
    return []
