from __future__ import annotations

from io import BytesIO
import os
from pathlib import Path
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Attachment, Conversation, ConversationMember, Message, User
from ..schemas import AttachmentResponse, MessageResponse
from .message_service import (
    ConversationMembershipRequiredError,
    ConversationNotFoundError,
    MessageNotFoundError,
    create_message_outbox_event,
    create_message_receipts,
)

MAX_FILE_SIZE_BYTES = 10 * 1024 * 1024
_DEFAULT_FILE_DIRECTORY = Path(__file__).resolve().parents[3] / "received_files"
FILE_DIRECTORY = Path(
    os.getenv("ATTACHMENTS_DIRECTORY", str(_DEFAULT_FILE_DIRECTORY))
).expanduser()

_ALLOWED_TYPES = {
    ".jpg": ("image/jpeg", "image/jpeg"),
    ".jpeg": ("image/jpeg", "image/jpeg"),
    ".png": ("image/png", "image/png"),
    ".pdf": ("application/pdf", "application/pdf"),
    ".txt": ("text/plain", "text/plain"),
    ".docx": (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ),
}
_GENERIC_MIME_TYPES = {"", "application/octet-stream"}


class FileTooLargeError(Exception):
    pass


class UnsupportedFileTypeError(Exception):
    pass


class StoredFileNotFoundError(Exception):
    pass


class AttachmentCleanupError(Exception):
    def __init__(self, failed_count: int) -> None:
        self.failed_count = failed_count
        super().__init__(f"Could not remove {failed_count} stored attachment(s)")


def remove_stored_files(storage_keys: list[str]) -> None:
    root = FILE_DIRECTORY.resolve()
    failed_count = 0
    for storage_key in storage_keys:
        storage_path = (root / storage_key).resolve()
        if storage_path.parent != root:
            failed_count += 1
            continue
        try:
            storage_path.unlink(missing_ok=True)
        except OSError:
            failed_count += 1
    if failed_count:
        raise AttachmentCleanupError(failed_count)


def _safe_file_name(original_name: str) -> str:
    file_name = original_name.replace("\\", "/").rsplit("/", 1)[-1].strip()
    file_name = "".join(
        character
        for character in file_name
        if character.isprintable() and character not in "/\\"
    )
    if not file_name or len(file_name) > 255:
        raise UnsupportedFileTypeError
    return file_name


def validate_file_payload(
    original_name: str,
    content_type: str | None,
    content: bytes,
) -> tuple[str, str, str]:
    if len(content) > MAX_FILE_SIZE_BYTES:
        raise FileTooLargeError
    if not content:
        raise UnsupportedFileTypeError

    file_name = _safe_file_name(original_name)
    extension = Path(file_name).suffix.lower()
    accepted_type = _ALLOWED_TYPES.get(extension)
    if accepted_type is None:
        raise UnsupportedFileTypeError

    detected_type, stored_type = accepted_type
    supplied_type = (content_type or "").split(";", 1)[0].strip().lower()
    if supplied_type not in _GENERIC_MIME_TYPES and supplied_type != detected_type:
        raise UnsupportedFileTypeError

    if extension in {".jpg", ".jpeg"} and not content.startswith(b"\xff\xd8\xff"):
        raise UnsupportedFileTypeError
    if extension == ".png" and not content.startswith(b"\x89PNG\r\n\x1a\n"):
        raise UnsupportedFileTypeError
    if extension == ".pdf" and not content.startswith(b"%PDF-"):
        raise UnsupportedFileTypeError
    if extension == ".txt":
        if b"\x00" in content:
            raise UnsupportedFileTypeError
        try:
            content.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise UnsupportedFileTypeError from exc
    if extension == ".docx":
        try:
            with ZipFile(BytesIO(content)) as archive:
                names = set(archive.namelist())
                if (
                    "[Content_Types].xml" not in names
                    or "word/document.xml" not in names
                    or archive.getinfo("[Content_Types].xml").file_size > 1024 * 1024
                ):
                    raise UnsupportedFileTypeError
        except (BadZipFile, KeyError) as exc:
            raise UnsupportedFileTypeError from exc

    return file_name, stored_type, extension


def create_attachment_message(
    db: Session,
    conversation_id: int,
    sender: User,
    original_name: str,
    content_type: str | None,
    content: bytes,
    caption: str = "",
) -> MessageResponse:
    committed = False
    storage_path: Path | None = None
    temporary_path: Path | None = None
    try:
        conversation = db.scalar(
            select(Conversation)
            .where(Conversation.id == conversation_id)
            .with_for_update()
        )
        if conversation is None:
            raise ConversationNotFoundError
        is_member = db.scalar(
            select(ConversationMember.id).where(
                ConversationMember.conversation_id == conversation_id,
                ConversationMember.user_id == sender.id,
            )
        )
        if is_member is None:
            raise ConversationMembershipRequiredError

        file_name, file_type, extension = validate_file_payload(
            original_name,
            content_type,
            content,
        )
        FILE_DIRECTORY.mkdir(parents=True, exist_ok=True)
        storage_key = f"{uuid4().hex}{extension}"
        storage_path = FILE_DIRECTORY / storage_key
        temporary_path = FILE_DIRECTORY / f"{storage_key}.upload"
        with temporary_path.open("xb") as stored_file:
            stored_file.write(content)
        os.replace(temporary_path, storage_path)

        message = Message(
            conversation_id=conversation_id,
            sender=sender,
            content=caption.strip() or f"Shared a file: {file_name}",
        )
        db.add(message)
        db.flush()
        recipient_ids = create_message_receipts(db, message)

        attachment = Attachment(
            message_id=message.id,
            file_name=file_name,
            file_type=file_type,
            file_size=len(content),
            storage_key=storage_key,
        )
        db.add(attachment)
        db.flush()
        db.refresh(attachment)

        result = MessageResponse(
            id=message.id,
            conversation_id=message.conversation_id,
            sender_id=message.sender_id,
            sender_username=sender.username,
            content=message.content,
            reply_to_message_id=message.reply_to_message_id,
            reply_to_message=None,
            created_at=message.created_at,
            is_edited=message.is_edited,
            is_deleted=message.is_deleted,
            reactions=[],
            attachments=[
                AttachmentResponse(
                    id=attachment.id,
                    file_name=attachment.file_name,
                    file_type=attachment.file_type,
                    file_size=attachment.file_size,
                    download_url=(
                        f"/conversations/{conversation_id}/attachments/{attachment.id}"
                    ),
                    created_at=attachment.created_at,
                )
            ],
        )
        create_message_outbox_event(db, message, result, recipient_ids)
        db.commit()
        committed = True
        return result
    finally:
        if not committed:
            db.rollback()
            if storage_path is not None:
                storage_path.unlink(missing_ok=True)
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)


def get_attachment_for_member(
    db: Session,
    conversation_id: int,
    attachment_id: int,
    user_id: int,
) -> tuple[Attachment, Path]:
    conversation_exists = db.scalar(
        select(Conversation.id).where(Conversation.id == conversation_id)
    )
    if conversation_exists is None:
        raise ConversationNotFoundError

    is_member = db.scalar(
        select(ConversationMember.id).where(
            ConversationMember.conversation_id == conversation_id,
            ConversationMember.user_id == user_id,
        )
    )
    if is_member is None:
        raise ConversationMembershipRequiredError

    attachment = db.scalar(
        select(Attachment)
        .join(Message, Message.id == Attachment.message_id)
        .where(
            Attachment.id == attachment_id,
            Message.conversation_id == conversation_id,
        )
    )
    if attachment is None:
        raise MessageNotFoundError

    root = FILE_DIRECTORY.resolve()
    storage_path = (root / attachment.storage_key).resolve()
    if storage_path.parent != root or not storage_path.is_file():
        raise StoredFileNotFoundError
    return attachment, storage_path
