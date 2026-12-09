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
from .auth_service import hash_password, verify_password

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
        reset_record.used_at = now
        db.commit()
        committed = True
    finally:
        if not committed:
            db.rollback()


def delete_user_account(db: Session, user: User, password: str) -> list[str]:
    if not verify_password(password, user.hashed_password):
        raise InvalidAccountPasswordError

    committed = False
    try:
        deleted_conversation_ids = set(
            db.scalars(
                select(Conversation.id).where(
                    Conversation.conversation_type == "direct",
                    Conversation.members.any(
                        ConversationMember.user_id == user.id
                    ),
                )
            ).all()
        )

        owned_group_ids = db.scalars(
            select(ConversationGroup.conversation_id).where(
                ConversationGroup.created_by == user.id
            )
        ).all()
        for conversation_id in owned_group_ids:
            successor_id = db.scalar(
                select(ConversationMember.user_id)
                .where(
                    ConversationMember.conversation_id == conversation_id,
                    ConversationMember.user_id != user.id,
                )
                .order_by(ConversationMember.user_id)
                .limit(1)
            )
            if successor_id is None:
                deleted_conversation_ids.add(conversation_id)
            else:
                db.execute(
                    update(ConversationGroup)
                    .where(ConversationGroup.conversation_id == conversation_id)
                    .values(created_by=successor_id)
                )

        message_filter = Message.sender_id == user.id
        if deleted_conversation_ids:
            message_filter = or_(
                message_filter,
                Message.conversation_id.in_(deleted_conversation_ids),
            )
        message_ids = db.scalars(
            select(Message.id).where(message_filter)
        ).all()
        storage_keys: list[str] = []
        if message_ids:
            storage_keys = db.scalars(
                select(Attachment.storage_key).where(
                    Attachment.message_id.in_(message_ids)
                )
            ).all()
            db.execute(
                update(Message)
                .where(Message.reply_to_message_id.in_(message_ids))
                .values(reply_to_message_id=None)
            )
            db.execute(
                delete(Attachment).where(Attachment.message_id.in_(message_ids))
            )
            db.execute(
                delete(MessageReaction).where(
                    MessageReaction.message_id.in_(message_ids)
                )
            )
            db.execute(
                delete(MessageReceipt).where(
                    MessageReceipt.message_id.in_(message_ids)
                )
            )
            db.execute(delete(Message).where(Message.id.in_(message_ids)))

        db.execute(
            delete(MessageReaction).where(MessageReaction.user_id == user.id)
        )
        db.execute(
            delete(MessageReceipt).where(MessageReceipt.user_id == user.id)
        )
        db.execute(
            delete(PasswordResetToken).where(
                PasswordResetToken.user_id == user.id
            )
        )
        db.execute(
            delete(ConversationMember).where(
                ConversationMember.user_id == user.id
            )
        )

        if deleted_conversation_ids:
            db.execute(
                delete(ConversationGroup).where(
                    ConversationGroup.conversation_id.in_(deleted_conversation_ids)
                )
            )
            db.execute(
                delete(ConversationMember).where(
                    ConversationMember.conversation_id.in_(
                        deleted_conversation_ids
                    )
                )
            )
            db.execute(
                delete(Conversation).where(
                    Conversation.id.in_(deleted_conversation_ids)
                )
            )

        db.delete(user)
        db.commit()
        committed = True
        return storage_keys
    finally:
        if not committed:
            db.rollback()
