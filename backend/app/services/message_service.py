from datetime import datetime, timezone
from typing import Any, cast

from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session, joinedload

from ..models import (
    Attachment,
    Conversation,
    ConversationMember,
    Message,
    MessageOutboxEvent,
    MessageReaction,
    MessageReceipt,
    User,
)
from ..schemas import (
    AttachmentResponse,
    EditMessageRequest,
    MessageReactionsResponse,
    MessageReactionSummary,
    MessageReceiptEntry,
    MessageReceiptResponse,
    MessageResponse,
    ReplyMessageDetails,
    SendMessageRequest,
)
from ..settings import is_message_delivery_enabled

DELETED_MESSAGE_PLACEHOLDER = "This message was deleted"


class ConversationNotFoundError(Exception):
    pass


class ConversationMembershipRequiredError(Exception):
    pass


class ReplyMessageNotFoundError(Exception):
    pass


class MessageNotFoundError(Exception):
    pass


class MessageNotOwnedByUserError(Exception):
    pass


class UserReactionNotFoundError(Exception):
    pass


def create_message_receipts(db: Session, message: Message) -> list[int]:
    recipient_ids = db.scalars(
        select(ConversationMember.user_id).where(
            ConversationMember.conversation_id == message.conversation_id,
            ConversationMember.user_id != message.sender_id,
        )
    ).all()
    db.add_all(
        MessageReceipt(message_id=message.id, user_id=user_id)
        for user_id in recipient_ids
    )
    return list(recipient_ids)


def create_message_outbox_event(
    db: Session,
    message: Message,
    response: MessageResponse,
    recipient_ids: list[int],
) -> None:
    if not is_message_delivery_enabled():
        return
    db.add(
        MessageOutboxEvent(
            event_type="message.created",
            message_id=message.id,
            conversation_id=message.conversation_id,
            payload={
                "type": "message.created",
                "message": response.model_dump(mode="json"),
            },
            recipient_user_ids=recipient_ids,
        )
    )


def _reaction_summaries(
    db: Session,
    message_ids: list[int],
    user_id: int,
) -> dict[int, list[MessageReactionSummary]]:
    if not message_ids:
        return {}

    rows = db.execute(
        select(
            MessageReaction.message_id,
            MessageReaction.emoji,
            func.count(MessageReaction.id),
            func.bool_or(MessageReaction.user_id == user_id),
        )
        .where(MessageReaction.message_id.in_(message_ids))
        .group_by(MessageReaction.message_id, MessageReaction.emoji)
        .order_by(MessageReaction.emoji)
    )
    summaries: dict[int, list[MessageReactionSummary]] = {}
    for message_id, emoji, count, reacted_by_me in rows:
        summaries.setdefault(message_id, []).append(
            MessageReactionSummary(
                emoji=emoji,
                count=count,
                reacted_by_me=reacted_by_me,
            )
        )
    return summaries


def _attachment_summaries(
    db: Session,
    message_ids: list[int],
) -> dict[int, list[AttachmentResponse]]:
    if not message_ids:
        return {}

    rows = db.execute(
        select(
            Attachment.id,
            Attachment.message_id,
            Message.conversation_id,
            Attachment.file_name,
            Attachment.file_type,
            Attachment.file_size,
            Attachment.created_at,
        )
        .join(Message, Message.id == Attachment.message_id)
        .where(Attachment.message_id.in_(message_ids))
        .order_by(Attachment.created_at, Attachment.id)
    )
    summaries: dict[int, list[AttachmentResponse]] = {}
    for (
        attachment_id,
        message_id,
        conversation_id,
        file_name,
        file_type,
        file_size,
        created_at,
    ) in rows:
        summaries.setdefault(message_id, []).append(
            AttachmentResponse(
                id=attachment_id,
                file_name=file_name,
                file_type=file_type,
                file_size=file_size,
                download_url=(
                    f"/conversations/{conversation_id}/attachments/{attachment_id}"
                ),
                created_at=created_at,
            )
        )
    return summaries


def _require_member_message(
    db: Session,
    conversation_id: int,
    message_id: int,
    user_id: int | None = None,
) -> Message:
    if (
        db.scalar(select(Conversation.id).where(Conversation.id == conversation_id))
        is None
    ):
        raise ConversationNotFoundError

    if (
        user_id is not None
        and db.scalar(
            select(ConversationMember.id).where(
                ConversationMember.conversation_id == conversation_id,
                ConversationMember.user_id == user_id,
            )
        )
        is None
    ):
        raise ConversationMembershipRequiredError

    message = db.scalar(
        select(Message).where(
            Message.id == message_id,
            Message.conversation_id == conversation_id,
        )
    )
    if message is None:
        raise MessageNotFoundError
    return message


def _require_reaction_access(
    db: Session,
    conversation_id: int,
    message_id: int,
    user_id: int,
) -> None:
    if (
        db.scalar(select(Conversation.id).where(Conversation.id == conversation_id))
        is None
    ):
        raise ConversationNotFoundError

    if (
        db.scalar(
            select(ConversationMember.id).where(
                ConversationMember.conversation_id == conversation_id,
                ConversationMember.user_id == user_id,
            )
        )
        is None
    ):
        raise ConversationMembershipRequiredError

    if (
        db.scalar(
            select(Message.id).where(
                Message.id == message_id,
                Message.conversation_id == conversation_id,
            )
        )
        is None
    ):
        raise MessageNotFoundError


def _message_content(message: Message) -> str:
    return DELETED_MESSAGE_PLACEHOLDER if message.is_deleted else message.content


def _reply_details(message: Message | None) -> ReplyMessageDetails | None:
    if message is None:
        return None
    return ReplyMessageDetails(
        id=message.id,
        sender_username=message.sender.username,
        content=_message_content(message),
    )


def send_message(
    db: Session,
    conversation_id: int,
    sender: User,
    data: SendMessageRequest,
) -> MessageResponse:
    committed = False
    try:
        conversation = db.scalar(
            select(Conversation)
            .where(Conversation.id == conversation_id)
            .with_for_update()
        )
        if conversation is None:
            raise ConversationNotFoundError

        membership_id = db.scalar(
            select(ConversationMember.id).where(
                ConversationMember.conversation_id == conversation_id,
                ConversationMember.user_id == sender.id,
            )
        )
        if membership_id is None:
            raise ConversationMembershipRequiredError

        reply_message = None
        if data.reply_to_message_id is not None:
            reply_message = db.scalar(
                select(Message)
                .options(joinedload(Message.sender))
                .where(
                    Message.id == data.reply_to_message_id,
                    Message.conversation_id == conversation_id,
                )
            )
            if reply_message is None:
                raise ReplyMessageNotFoundError

        message = Message(
            conversation_id=conversation_id,
            sender=sender,
            content=data.content,
            reply_to=reply_message,
        )
        db.add(message)
        db.flush()
        db.refresh(message)
        recipient_ids = create_message_receipts(db, message)

        result = MessageResponse(
            id=message.id,
            conversation_id=message.conversation_id,
            sender_id=message.sender_id,
            sender_username=sender.username,
            content=_message_content(message),
            reply_to_message_id=message.reply_to_message_id,
            reply_to_message=_reply_details(reply_message),
            created_at=message.created_at,
            is_edited=message.is_edited,
            is_deleted=message.is_deleted,
            reactions=[],
            attachments=[],
        )
        create_message_outbox_event(db, message, result, recipient_ids)
        db.commit()
        committed = True
        return result
    finally:
        if not committed:
            db.rollback()


def edit_message(
    db: Session,
    conversation_id: int,
    message_id: int,
    editor: User,
    data: EditMessageRequest,
) -> MessageResponse:
    committed = False
    try:
        conversation = db.get(Conversation, conversation_id)
        if conversation is None:
            raise ConversationNotFoundError

        membership_id = db.scalar(
            select(ConversationMember.id).where(
                ConversationMember.conversation_id == conversation_id,
                ConversationMember.user_id == editor.id,
            )
        )
        if membership_id is None:
            raise ConversationMembershipRequiredError

        message = db.scalar(
            select(Message)
            .options(
                joinedload(Message.reply_to).joinedload(Message.sender),
            )
            .where(
                Message.id == message_id,
                Message.conversation_id == conversation_id,
            )
        )
        if message is None:
            raise MessageNotFoundError
        if message.sender_id != editor.id:
            raise MessageNotOwnedByUserError

        message.content = data.content
        message.is_edited = True
        message.updated_at = datetime.now(timezone.utc)
        db.flush()
        db.refresh(message, attribute_names=["updated_at"])

        result = MessageResponse(
            id=message.id,
            conversation_id=message.conversation_id,
            sender_id=message.sender_id,
            sender_username=editor.username,
            content=_message_content(message),
            reply_to_message_id=message.reply_to_message_id,
            reply_to_message=_reply_details(message.reply_to),
            created_at=message.created_at,
            is_edited=message.is_edited,
            is_deleted=message.is_deleted,
            reactions=_reaction_summaries(db, [message.id], editor.id).get(
                message.id, []
            ),
            attachments=_attachment_summaries(db, [message.id]).get(message.id, []),
        )
        db.commit()
        committed = True
        return result
    finally:
        if not committed:
            db.rollback()


def delete_message(
    db: Session,
    conversation_id: int,
    message_id: int,
    deleter: User,
) -> MessageResponse:
    committed = False
    try:
        conversation = db.get(Conversation, conversation_id)
        if conversation is None:
            raise ConversationNotFoundError

        membership_id = db.scalar(
            select(ConversationMember.id).where(
                ConversationMember.conversation_id == conversation_id,
                ConversationMember.user_id == deleter.id,
            )
        )
        if membership_id is None:
            raise ConversationMembershipRequiredError

        message = db.scalar(
            select(Message)
            .options(joinedload(Message.reply_to).joinedload(Message.sender))
            .where(
                Message.id == message_id,
                Message.conversation_id == conversation_id,
            )
        )
        if message is None:
            raise MessageNotFoundError
        if message.sender_id != deleter.id:
            raise MessageNotOwnedByUserError

        if not message.is_deleted:
            message.is_deleted = True
            message.updated_at = datetime.now(timezone.utc)
            db.flush()
            db.refresh(message, attribute_names=["is_deleted", "updated_at"])

        result = MessageResponse(
            id=message.id,
            conversation_id=message.conversation_id,
            sender_id=message.sender_id,
            sender_username=deleter.username,
            content=DELETED_MESSAGE_PLACEHOLDER,
            reply_to_message_id=message.reply_to_message_id,
            reply_to_message=_reply_details(message.reply_to),
            created_at=message.created_at,
            is_edited=message.is_edited,
            is_deleted=message.is_deleted,
            reactions=_reaction_summaries(db, [message.id], deleter.id).get(
                message.id, []
            ),
            attachments=_attachment_summaries(db, [message.id]).get(message.id, []),
        )
        db.commit()
        committed = True
        return result
    finally:
        if not committed:
            db.rollback()


def get_message_history(
    db: Session,
    conversation_id: int,
    user_id: int,
    limit: int,
    offset: int,
) -> list[MessageResponse]:
    conversation_id_exists = db.scalar(
        select(Conversation.id).where(Conversation.id == conversation_id)
    )
    if conversation_id_exists is None:
        raise ConversationNotFoundError

    membership_id = db.scalar(
        select(ConversationMember.id).where(
            ConversationMember.conversation_id == conversation_id,
            ConversationMember.user_id == user_id,
        )
    )
    if membership_id is None:
        raise ConversationMembershipRequiredError

    messages = db.scalars(
        select(Message)
        .options(
            joinedload(Message.sender),
            joinedload(Message.reply_to).joinedload(Message.sender),
        )
        .where(Message.conversation_id == conversation_id)
        .order_by(Message.created_at.asc(), Message.id.asc())
        .limit(limit)
        .offset(offset)
    ).all()
    reactions_by_message = _reaction_summaries(
        db,
        [message.id for message in messages],
        user_id,
    )
    attachments_by_message = _attachment_summaries(
        db,
        [message.id for message in messages],
    )

    return [
        MessageResponse(
            id=message.id,
            conversation_id=message.conversation_id,
            sender_id=message.sender_id,
            sender_username=message.sender.username,
            content=_message_content(message),
            reply_to_message_id=message.reply_to_message_id,
            reply_to_message=_reply_details(message.reply_to),
            created_at=message.created_at,
            is_edited=message.is_edited,
            is_deleted=message.is_deleted,
            reactions=reactions_by_message.get(message.id, []),
            attachments=attachments_by_message.get(message.id, []),
        )
        for message in messages
    ]


def set_message_reaction(
    db: Session,
    conversation_id: int,
    message_id: int,
    user: User,
    emoji: str,
) -> MessageReactionsResponse:
    committed = False
    try:
        _require_reaction_access(db, conversation_id, message_id, user.id)
        statement = postgresql_insert(MessageReaction).values(
            message_id=message_id,
            user_id=user.id,
            emoji=emoji,
        )
        statement = statement.on_conflict_do_update(
            index_elements=[
                MessageReaction.message_id,
                MessageReaction.user_id,
            ],
            set_={"emoji": emoji, "created_at": func.now()},
        )
        db.execute(statement)

        result = MessageReactionsResponse(
            message_id=message_id,
            reactions=_reaction_summaries(db, [message_id], user.id).get(
                message_id, []
            ),
        )
        db.commit()
        committed = True
        return result
    finally:
        if not committed:
            db.rollback()


def remove_message_reaction(
    db: Session,
    conversation_id: int,
    message_id: int,
    user: User,
) -> MessageReactionsResponse:
    committed = False
    try:
        _require_reaction_access(db, conversation_id, message_id, user.id)
        result = cast(
            CursorResult[Any],
            db.execute(
                delete(MessageReaction).where(
                    MessageReaction.message_id == message_id,
                    MessageReaction.user_id == user.id,
                )
            ),
        )
        if result.rowcount == 0:
            raise UserReactionNotFoundError

        response = MessageReactionsResponse(
            message_id=message_id,
            reactions=_reaction_summaries(db, [message_id], user.id).get(
                message_id, []
            ),
        )
        db.commit()
        committed = True
        return response
    finally:
        if not committed:
            db.rollback()


def _receipt_upsert(
    message_id: int,
    user_id: int,
    *,
    mark_read: bool,
):
    values: dict[str, Any] = {"message_id": message_id, "user_id": user_id}
    if mark_read:
        values["delivered_at"] = func.now()
        values["read_at"] = func.now()
        condition = MessageReceipt.read_at.is_(None)
        updates = {
            "delivered_at": func.coalesce(
                MessageReceipt.delivered_at,
                func.now(),
            ),
            "read_at": func.now(),
        }
        returning = MessageReceipt.read_at
    else:
        values["delivered_at"] = func.now()
        condition = MessageReceipt.delivered_at.is_(None)
        updates = {
            "delivered_at": func.coalesce(
                MessageReceipt.delivered_at,
                func.now(),
            )
        }
        returning = MessageReceipt.delivered_at

    statement = postgresql_insert(MessageReceipt).values(**values)
    statement = statement.on_conflict_do_update(
        index_elements=[
            MessageReceipt.message_id,
            MessageReceipt.user_id,
        ],
        set_=updates,
        where=condition,
    )
    return statement.returning(returning)


def mark_messages_delivered(
    db: Session,
    conversation_id: int,
    message_id: int,
    user_ids: set[int],
) -> tuple[int, dict[int, datetime]]:
    committed = False
    try:
        message = _require_member_message(
            db,
            conversation_id,
            message_id,
        )
        recipient_ids = set(
            db.scalars(
                select(ConversationMember.user_id).where(
                    ConversationMember.conversation_id == conversation_id,
                    ConversationMember.user_id.in_(user_ids),
                    ConversationMember.user_id != message.sender_id,
                )
            ).all()
        )
        delivered_at: dict[int, datetime] = {}
        for user_id in recipient_ids:
            timestamp = db.scalar(_receipt_upsert(message_id, user_id, mark_read=False))
            if timestamp is not None:
                delivered_at[user_id] = timestamp
        db.commit()
        committed = True
        return message.sender_id, delivered_at
    finally:
        if not committed:
            db.rollback()


def mark_message_delivered(
    db: Session,
    conversation_id: int,
    message_id: int,
    user_id: int,
) -> tuple[int, datetime | None]:
    committed = False
    try:
        message = _require_member_message(
            db,
            conversation_id,
            message_id,
            user_id,
        )
        if message.sender_id == user_id:
            return message.sender_id, None

        timestamp = db.scalar(_receipt_upsert(message_id, user_id, mark_read=False))
        db.commit()
        committed = True
        return message.sender_id, timestamp
    finally:
        if not committed:
            db.rollback()


def mark_message_read(
    db: Session,
    conversation_id: int,
    message_id: int,
    user_id: int,
) -> tuple[int, datetime | None]:
    committed = False
    try:
        message = _require_member_message(
            db,
            conversation_id,
            message_id,
            user_id,
        )
        if message.sender_id == user_id:
            return message.sender_id, None

        timestamp = db.scalar(_receipt_upsert(message_id, user_id, mark_read=True))
        db.commit()
        committed = True
        return message.sender_id, timestamp
    finally:
        if not committed:
            db.rollback()


def get_message_receipts(
    db: Session,
    conversation_id: int,
    message_id: int,
    user_id: int,
) -> MessageReceiptResponse:
    message = _require_member_message(
        db,
        conversation_id,
        message_id,
        user_id,
    )
    rows = db.execute(
        select(
            User.id,
            User.username,
            MessageReceipt.delivered_at,
            MessageReceipt.read_at,
        )
        .outerjoin(
            ConversationMember,
            and_(
                ConversationMember.user_id == User.id,
                ConversationMember.conversation_id == conversation_id,
                ConversationMember.joined_at <= message.created_at,
            ),
        )
        .outerjoin(
            MessageReceipt,
            and_(
                MessageReceipt.message_id == message_id,
                MessageReceipt.user_id == User.id,
            ),
        )
        .where(
            User.id != message.sender_id,
            or_(
                MessageReceipt.id.is_not(None),
                ConversationMember.id.is_not(None),
            ),
        )
        .order_by(User.id)
    )
    recipients = [
        MessageReceiptEntry(
            user_id=recipient_id,
            username=username,
            delivered_at=delivered_at,
            read_at=read_at,
        )
        for recipient_id, username, delivered_at, read_at in rows
    ]
    return MessageReceiptResponse(
        message_id=message.id,
        conversation_id=conversation_id,
        sent_at=message.created_at,
        recipients=recipients,
    )
