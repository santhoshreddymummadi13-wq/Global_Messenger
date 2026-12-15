import asyncio
import json
import logging
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response, status
from fastapi import WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi import File, Form, UploadFile
from fastapi.responses import FileResponse
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from ..database import SessionLocal, get_db
from ..models import Conversation, ConversationMember, User
from ..schemas import (
    AddGroupMemberRequest,
    ConversationListItemResponse,
    ConversationResponse,
    CreateConversationRequest,
    CreateGroupConversationRequest,
    EditMessageRequest,
    GroupConversationResponse,
    MessageDeliveredResponse,
    MessageReactionRequest,
    MessageReadResponse,
    MessageReceiptActionRequest,
    MessageReceiptResponse,
    MessageReactionsResponse,
    MessageResponse,
    SendMessageRequest,
)
from ..services.auth_service import get_current_user
from ..services.attachment_service import (
    MAX_FILE_SIZE_BYTES,
    FileTooLargeError,
    StoredFileNotFoundError,
    UnsupportedFileTypeError,
    create_attachment_message,
    get_attachment_for_member,
)
from ..services.conversation_service import (
    CannotRemoveGroupOwnerError,
    ConversationUserNotFoundError,
    GroupMemberAlreadyExistsError,
    GroupMemberNotFoundError,
    GroupOwnerRequiredError,
    NotGroupConversationError,
    SelfConversationError,
    add_group_member,
    create_or_get_direct_conversation,
    create_group_conversation,
    get_group_conversation,
    list_user_conversations,
    remove_group_member,
)
from ..services.message_service import (
    ConversationMembershipRequiredError,
    ConversationNotFoundError,
    MessageNotFoundError,
    MessageNotOwnedByUserError,
    mark_message_delivered,
    mark_message_read,
    get_message_receipts,
    UserReactionNotFoundError,
    ReplyMessageNotFoundError,
    delete_message,
    edit_message,
    get_message_history,
    remove_message_reaction,
    set_message_reaction,
    send_message,
)
from ..services.pubsub_service import (
    build_message_created_event,
    build_message_deleted_event,
    build_message_updated_event,
    build_presence_event,
    build_reactions_updated_event,
    build_receipt_event,
    build_typing_event,
    pubsub_manager,
)
from ..services.rate_limit_service import enforce_user_rate_limit
from ..settings import get_frontend_origins, is_message_delivery_enabled
from ..websocket_manager import connection_manager

router = APIRouter(prefix="/conversations", tags=["conversations"])
logger = logging.getLogger(__name__)


def message_send_rate_limit(
    current_user: User = Depends(get_current_user),
) -> None:
    enforce_user_rate_limit(current_user.id, scope="message_send")


class WebSocketUserUnavailableError(Exception):
    pass


def _authorize_websocket_user(
    token: str,
    conversation_id: int,
) -> tuple[int, str]:
    db = SessionLocal()
    try:
        credentials = HTTPAuthorizationCredentials(
            scheme="Bearer",
            credentials=token,
        )
        user = get_current_user(credentials, db)
        conversation_exists = db.scalar(
            select(Conversation.id).where(Conversation.id == conversation_id)
        )
        if conversation_exists is None:
            raise ConversationNotFoundError

        membership_exists = db.scalar(
            select(ConversationMember.id).where(
                ConversationMember.conversation_id == conversation_id,
                ConversationMember.user_id == user.id,
            )
        )
        if membership_exists is None:
            raise ConversationMembershipRequiredError
        return user.id, user.username
    finally:
        db.close()


def _save_websocket_message(
    conversation_id: int,
    user_id: int,
    data: SendMessageRequest,
) -> MessageResponse:
    db = SessionLocal()
    try:
        sender = db.get(User, user_id)
        if sender is None or not sender.is_active:
            raise WebSocketUserUnavailableError
        return send_message(db, conversation_id, sender, data)
    finally:
        db.close()


def _mark_one_delivered_in_new_session(
    conversation_id: int,
    message_id: int,
    user_id: int,
) -> tuple[int, datetime | None]:
    db = SessionLocal()
    try:
        return mark_message_delivered(
            db,
            conversation_id,
            message_id,
            user_id,
        )
    finally:
        db.close()


def _mark_read_in_new_session(
    conversation_id: int,
    message_id: int,
    user_id: int,
) -> tuple[int, datetime | None]:
    db = SessionLocal()
    try:
        return mark_message_read(
            db,
            conversation_id,
            message_id,
            user_id,
        )
    finally:
        db.close()


async def _send_websocket_error(
    websocket: WebSocket,
    conversation_id: int,
    code: str,
    detail: str,
) -> None:
    await connection_manager.send_to(
        conversation_id,
        websocket,
        {"type": "error", "code": code, "detail": detail},
    )


@router.get("", response_model=list[ConversationListItemResponse])
def list_conversations(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[ConversationListItemResponse]:
    return list_user_conversations(db, current_user.id)


@router.post("", response_model=ConversationResponse)
def create_conversation(
    data: CreateConversationRequest,
    response: Response,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ConversationResponse:
    try:
        conversation, created = create_or_get_direct_conversation(
            db,
            current_user,
            data.user_id,
        )
    except SelfConversationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="You cannot create a conversation with yourself",
        ) from exc
    except ConversationUserNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="The requested user was not found or is inactive",
        ) from exc

    if created:
        response.status_code = status.HTTP_201_CREATED
    return conversation


@router.post(
    "/groups",
    response_model=GroupConversationResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_group(
    data: CreateGroupConversationRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> GroupConversationResponse:
    try:
        return create_group_conversation(db, current_user, data)
    except GroupMemberAlreadyExistsError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The creator is already included in the group",
        ) from exc
    except ConversationUserNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="One or more requested users were not found or are inactive",
        ) from exc


@router.get(
    "/{conversation_id}",
    response_model=GroupConversationResponse,
)
def group_details(
    conversation_id: int = Path(gt=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> GroupConversationResponse:
    try:
        return get_group_conversation(db, conversation_id, current_user.id)
    except ConversationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found",
        ) from exc
    except ConversationMembershipRequiredError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are not a member of this conversation",
        ) from exc
    except NotGroupConversationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This conversation is not a group",
        ) from exc


@router.post(
    "/{conversation_id}/members",
    response_model=GroupConversationResponse,
)
def add_member_to_group(
    data: AddGroupMemberRequest,
    conversation_id: int = Path(gt=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> GroupConversationResponse:
    try:
        return add_group_member(
            db,
            conversation_id,
            current_user.id,
            data.user_id,
        )
    except ConversationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found",
        ) from exc
    except NotGroupConversationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This conversation is not a group",
        ) from exc
    except GroupOwnerRequiredError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the group creator can manage members",
        ) from exc
    except GroupMemberAlreadyExistsError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="User is already a group member",
        ) from exc
    except ConversationUserNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="The requested user was not found or is inactive",
        ) from exc


@router.delete(
    "/{conversation_id}/members/{user_id}",
    response_model=GroupConversationResponse,
)
async def remove_member_from_group(
    conversation_id: int = Path(gt=0),
    user_id: int = Path(gt=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> GroupConversationResponse:
    try:
        result = await run_in_threadpool(
            remove_group_member,
            db,
            conversation_id,
            current_user.id,
            user_id,
        )
    except ConversationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found",
        ) from exc
    except NotGroupConversationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This conversation is not a group",
        ) from exc
    except GroupOwnerRequiredError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the group creator can manage members",
        ) from exc
    except CannotRemoveGroupOwnerError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="The group creator cannot be removed",
        ) from exc
    except GroupMemberNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User is not a member of this group",
        ) from exc

    disconnected_items = await connection_manager.disconnect_user(
        conversation_id,
        user_id,
        notify_local=not pubsub_manager.is_subscribed,
    )
    for item in disconnected_items:
        is_now_offline = await pubsub_manager.unregister_presence_connection(
            item.user_id,
            item.connection_id,
            local_is_now_offline=item.is_now_offline,
        )
        if pubsub_manager.is_subscribed:
            if item.typing_stopped:
                await pubsub_manager.broadcast_conversation_event(
                    conversation_id,
                    build_typing_event(
                        conversation_id,
                        item.user_id,
                        item.username,
                        is_typing=False,
                    ),
                    exclude_user_id=item.user_id,
                )
            if is_now_offline:
                await pubsub_manager.broadcast_conversation_event(
                    conversation_id,
                    build_presence_event(
                        conversation_id,
                        item.user_id,
                        item.username,
                        is_online=False,
                    ),
                )
    await pubsub_manager.publish_control_disconnect(
        user_id=user_id,
        conversation_id=conversation_id,
    )
    return result


@router.post(
    "/{conversation_id}/messages",
    response_model=MessageResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_message(
    data: SendMessageRequest,
    conversation_id: int = Path(gt=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _: None = Depends(message_send_rate_limit),
) -> MessageResponse:
    try:
        message = await run_in_threadpool(
            send_message,
            db,
            conversation_id,
            current_user,
            data,
        )
    except ConversationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found",
        ) from exc
    except ConversationMembershipRequiredError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are not a member of this conversation",
        ) from exc
    except ReplyMessageNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Reply-to message not found in this conversation",
        ) from exc

    if not is_message_delivery_enabled():
        await pubsub_manager.broadcast_conversation_event(
            conversation_id,
            build_message_created_event(message.model_dump(mode="json")),
        )
    return message


@router.post(
    "/{conversation_id}/messages/attachments",
    response_model=MessageResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_attachment_message(
    file: UploadFile = File(...),
    caption: str = Form(default="", max_length=5000),
    conversation_id: int = Path(gt=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _: None = Depends(message_send_rate_limit),
) -> MessageResponse:
    try:
        content = await run_in_threadpool(
            file.file.read,
            MAX_FILE_SIZE_BYTES + 1,
        )
        message = await run_in_threadpool(
            create_attachment_message,
            db,
            conversation_id,
            current_user,
            file.filename or "",
            file.content_type,
            content,
            caption,
        )
        if not is_message_delivery_enabled():
            await pubsub_manager.broadcast_conversation_event(
                conversation_id,
                build_message_created_event(message.model_dump(mode="json")),
            )
        return message
    except ConversationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found",
        ) from exc
    except ConversationMembershipRequiredError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are not a member of this conversation",
        ) from exc
    except FileTooLargeError as exc:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="File size must not exceed 10 MiB",
        ) from exc
    except UnsupportedFileTypeError as exc:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Supported files are JPG, PNG, PDF, TXT, and DOCX",
        ) from exc
    finally:
        file.file.close()


@router.get(
    "/{conversation_id}/attachments/{attachment_id}",
    response_class=FileResponse,
)
def download_attachment(
    conversation_id: int = Path(gt=0),
    attachment_id: int = Path(gt=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> FileResponse:
    try:
        attachment, storage_path = get_attachment_for_member(
            db,
            conversation_id,
            attachment_id,
            current_user.id,
        )
    except ConversationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found",
        ) from exc
    except ConversationMembershipRequiredError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are not a member of this conversation",
        ) from exc
    except MessageNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Attachment not found in this conversation",
        ) from exc
    except StoredFileNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Stored file is unavailable",
        ) from exc

    return FileResponse(
        storage_path,
        media_type=attachment.file_type,
        filename=attachment.file_name,
    )


@router.patch(
    "/{conversation_id}/messages/{message_id}",
    response_model=MessageResponse,
)
async def update_message(
    data: EditMessageRequest,
    conversation_id: int = Path(gt=0),
    message_id: int = Path(gt=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> MessageResponse:
    try:
        message = await run_in_threadpool(
            edit_message,
            db,
            conversation_id,
            message_id,
            current_user,
            data,
        )
    except ConversationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found",
        ) from exc
    except ConversationMembershipRequiredError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are not a member of this conversation",
        ) from exc
    except MessageNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Message not found in this conversation",
        ) from exc
    except MessageNotOwnedByUserError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You can edit only your own messages",
        ) from exc

    await pubsub_manager.broadcast_conversation_event(
        conversation_id,
        build_message_updated_event(message.model_dump(mode="json")),
    )
    return message


@router.delete(
    "/{conversation_id}/messages/{message_id}",
    response_model=MessageResponse,
)
async def remove_message(
    conversation_id: int = Path(gt=0),
    message_id: int = Path(gt=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> MessageResponse:
    try:
        message = await run_in_threadpool(
            delete_message,
            db,
            conversation_id,
            message_id,
            current_user,
        )
    except ConversationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found",
        ) from exc
    except ConversationMembershipRequiredError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are not a member of this conversation",
        ) from exc
    except MessageNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Message not found in this conversation",
        ) from exc
    except MessageNotOwnedByUserError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You can delete only your own messages",
        ) from exc

    await pubsub_manager.broadcast_conversation_event(
        conversation_id,
        build_message_deleted_event(message.model_dump(mode="json")),
    )
    return message


@router.get(
    "/{conversation_id}/messages",
    response_model=list[MessageResponse],
)
def message_history(
    conversation_id: int = Path(gt=0),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[MessageResponse]:
    try:
        return get_message_history(
            db,
            conversation_id,
            current_user.id,
            limit,
            offset,
        )
    except ConversationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found",
        ) from exc
    except ConversationMembershipRequiredError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are not a member of this conversation",
        ) from exc


@router.get(
    "/{conversation_id}/messages/{message_id}/receipts",
    response_model=MessageReceiptResponse,
)
def message_receipt_status(
    conversation_id: int = Path(gt=0),
    message_id: int = Path(gt=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> MessageReceiptResponse:
    try:
        return get_message_receipts(
            db,
            conversation_id,
            message_id,
            current_user.id,
        )
    except ConversationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found",
        ) from exc
    except ConversationMembershipRequiredError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are not a member of this conversation",
        ) from exc
    except MessageNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Message not found in this conversation",
        ) from exc


@router.post(
    "/{conversation_id}/messages/{message_id}/delivered",
    response_model=MessageDeliveredResponse,
)
async def acknowledge_message_delivery(
    conversation_id: int = Path(gt=0),
    message_id: int = Path(gt=0),
    current_user: User = Depends(get_current_user),
) -> MessageDeliveredResponse:
    try:
        sender_id, delivered_at = await run_in_threadpool(
            _mark_one_delivered_in_new_session,
            conversation_id,
            message_id,
            current_user.id,
        )
    except ConversationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found",
        ) from exc
    except ConversationMembershipRequiredError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are not a member of this conversation",
        ) from exc
    except MessageNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Message not found in this conversation",
        ) from exc

    if delivered_at is not None:
        await pubsub_manager.broadcast_conversation_event(
            conversation_id,
            build_receipt_event(
                "message.delivered",
                conversation_id,
                message_id,
                sender_id,
                current_user.id,
                delivered_at,
            ),
            target_user_ids=[sender_id],
        )
    return MessageDeliveredResponse(
        message_id=message_id,
        is_delivered=delivered_at is not None,
    )


@router.post(
    "/{conversation_id}/messages/{message_id}/read",
    response_model=MessageReadResponse,
)
async def acknowledge_message_read(
    conversation_id: int = Path(gt=0),
    message_id: int = Path(gt=0),
    current_user: User = Depends(get_current_user),
) -> MessageReadResponse:
    try:
        sender_id, read_at = await run_in_threadpool(
            _mark_read_in_new_session,
            conversation_id,
            message_id,
            current_user.id,
        )
    except ConversationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found",
        ) from exc
    except ConversationMembershipRequiredError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are not a member of this conversation",
        ) from exc
    except MessageNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Message not found in this conversation",
        ) from exc

    if read_at is not None:
        await pubsub_manager.broadcast_conversation_event(
            conversation_id,
            build_receipt_event(
                "message.read",
                conversation_id,
                message_id,
                sender_id,
                current_user.id,
                read_at,
            ),
            target_user_ids=[sender_id],
        )
    return MessageReadResponse(message_id=message_id, is_read=read_at is not None)


@router.websocket("/{conversation_id}/ws")
async def conversation_websocket(
    websocket: WebSocket,
    conversation_id: int = Path(gt=0),
) -> None:
    origin = websocket.headers.get("origin")
    if origin and origin not in get_frontend_origins():
        await websocket.close(code=1008, reason="Origin not allowed")
        return
    await websocket.accept()

    authorization = websocket.headers.get("authorization", "")
    scheme, separator, header_token = authorization.partition(" ")
    token = (
        header_token.strip()
        if separator and scheme.lower() == "bearer"
        else ""
    )

    if not token:
        try:
            auth_message = json.loads(
                await asyncio.wait_for(websocket.receive_text(), timeout=10)
            )
        except WebSocketDisconnect:
            return
        except (json.JSONDecodeError, TimeoutError):
            await websocket.close(code=1008, reason="Authentication required")
            return

        if (
            not isinstance(auth_message, dict)
            or auth_message.get("type") != "auth"
            or not isinstance(auth_message.get("token"), str)
        ):
            await websocket.close(code=1008, reason="Authentication required")
            return
        token = auth_message["token"].strip()
        if not token:
            await websocket.close(code=1008, reason="Authentication required")
            return

    try:
        user_id, username = await run_in_threadpool(
            _authorize_websocket_user,
            token,
            conversation_id,
        )
    except HTTPException:
        await websocket.close(code=1008, reason="Invalid or expired token")
        return
    except ConversationNotFoundError:
        await websocket.close(code=1008, reason="Conversation not found")
        return
    except ConversationMembershipRequiredError:
        await websocket.close(code=1008, reason="Conversation membership required")
        return

    local_first_connection = connection_manager.connect(
        conversation_id,
        websocket,
        user_id,
        username,
    )
    connection_id = connection_manager.connection_id_for(conversation_id, websocket)
    if connection_id is not None:
        await pubsub_manager.register_presence_connection(
            user_id,
            connection_id,
            local_first_connection=local_first_connection,
        )
    await connection_manager.send_to(
        conversation_id,
        websocket,
        {
            "type": "connected",
            "conversation_id": conversation_id,
            "user_id": user_id,
        },
    )
    await pubsub_manager.broadcast_conversation_event(
        conversation_id,
        build_presence_event(
            conversation_id,
            user_id,
            username,
            is_online=True,
        ),
        exclude_connection_id=connection_id,
    )

    try:
        while True:
            raw_message = await websocket.receive_text()
            try:
                payload = json.loads(raw_message)
            except json.JSONDecodeError:
                await _send_websocket_error(
                    websocket,
                    conversation_id,
                    "invalid_json",
                    "Send a valid JSON message.",
                )
                continue

            if isinstance(payload, dict):
                event_type = payload.get("type")
                if event_type == "typing.start" or event_type == "typing.stop":
                    if event_type == "typing.start":
                        changed = connection_manager.start_typing(
                            conversation_id,
                            user_id,
                            username,
                        )
                        event_name = "typing.started"
                    else:
                        changed = (
                            connection_manager.stop_typing(
                                conversation_id,
                                user_id,
                            )
                            is not None
                        )
                        event_name = "typing.stopped"
                    if changed:
                        await pubsub_manager.broadcast_conversation_event(
                            conversation_id,
                            build_typing_event(
                                conversation_id,
                                user_id,
                                username,
                                is_typing=(event_type == "typing.start"),
                            ),
                            exclude_user_id=user_id,
                        )
                    continue

                if (
                    event_type == "message.delivered"
                    or event_type == "message.read"
                ):
                    try:
                        action = MessageReceiptActionRequest.model_validate(payload)
                    except ValidationError:
                        await _send_websocket_error(
                            websocket,
                            conversation_id,
                            "invalid_receipt",
                            "Provide a positive message_id.",
                        )
                        continue

                    try:
                        if event_type == "message.delivered":
                            sender_id, timestamp = await run_in_threadpool(
                                _mark_one_delivered_in_new_session,
                                conversation_id,
                                action.message_id,
                                user_id,
                            )
                            receipt_event = "message.delivered"
                        else:
                            sender_id, timestamp = await run_in_threadpool(
                                _mark_read_in_new_session,
                                conversation_id,
                                action.message_id,
                                user_id,
                            )
                            receipt_event = "message.read"
                    except ConversationNotFoundError:
                        await _send_websocket_error(
                            websocket,
                            conversation_id,
                            "conversation_not_found",
                            "Conversation not found.",
                        )
                        continue
                    except ConversationMembershipRequiredError:
                        await _send_websocket_error(
                            websocket,
                            conversation_id,
                            "forbidden",
                            "You are not a member of this conversation.",
                        )
                        continue
                    except MessageNotFoundError:
                        await _send_websocket_error(
                            websocket,
                            conversation_id,
                            "message_not_found",
                            "Message not found in this conversation.",
                        )
                        continue
                    except SQLAlchemyError:
                        logger.exception("Could not save a message receipt")
                        await _send_websocket_error(
                            websocket,
                            conversation_id,
                            "receipt_save_failed",
                            "The receipt could not be saved.",
                        )
                        continue

                    if timestamp is not None:
                        await pubsub_manager.broadcast_conversation_event(
                            conversation_id,
                            build_receipt_event(
                                receipt_event,
                                conversation_id,
                                action.message_id,
                                sender_id,
                                user_id,
                                timestamp,
                            ),
                            target_user_ids=[sender_id],
                        )
                    await connection_manager.send_to(
                        conversation_id,
                        websocket,
                        {
                            "type": f"{receipt_event}.confirmed",
                            "message_id": action.message_id,
                            "updated": timestamp is not None,
                        },
                    )
                    continue

            if isinstance(payload, dict) and "sender_id" in payload:
                await _send_websocket_error(
                    websocket,
                    conversation_id,
                    "sender_id_not_allowed",
                    "The sender is determined from your access token.",
                )
                continue

            try:
                data = SendMessageRequest.model_validate(payload)
            except ValidationError:
                await _send_websocket_error(
                    websocket,
                    conversation_id,
                    "invalid_message",
                    "Provide non-empty message content and an optional valid reply_to_message_id.",
                )
                continue

            try:
                await run_in_threadpool(
                    enforce_user_rate_limit,
                    user_id,
                    scope="message_send",
                )
            except HTTPException as exc:
                await _send_websocket_error(
                    websocket,
                    conversation_id,
                    "rate_limited"
                    if exc.status_code == status.HTTP_429_TOO_MANY_REQUESTS
                    else "rate_limit_unavailable",
                    str(exc.detail),
                )
                continue

            try:
                message = await run_in_threadpool(
                    _save_websocket_message,
                    conversation_id,
                    user_id,
                    data,
                )
            except ConversationNotFoundError:
                await _send_websocket_error(
                    websocket,
                    conversation_id,
                    "conversation_not_found",
                    "Conversation not found.",
                )
                continue
            except ConversationMembershipRequiredError:
                await _send_websocket_error(
                    websocket,
                    conversation_id,
                    "forbidden",
                    "You are not a member of this conversation.",
                )
                continue
            except ReplyMessageNotFoundError:
                await _send_websocket_error(
                    websocket,
                    conversation_id,
                    "reply_not_found",
                    "Reply-to message not found in this conversation.",
                )
                continue
            except WebSocketUserUnavailableError:
                await websocket.close(code=1008, reason="User is no longer active")
                return
            except SQLAlchemyError:
                logger.exception("Could not save a message from a WebSocket")
                await _send_websocket_error(
                    websocket,
                    conversation_id,
                    "message_save_failed",
                    "The message could not be saved.",
                )
                continue

            event = build_message_created_event(message.model_dump(mode="json"))
            await connection_manager.send_to(
                conversation_id,
                websocket,
                event,
            )
            if is_message_delivery_enabled():
                if pubsub_manager.is_subscribed:
                    await pubsub_manager.broadcast_conversation_event(
                        conversation_id,
                        event,
                        exclude_connection_id=connection_id,
                        target_user_ids=[user_id],
                    )
                else:
                    await connection_manager.send_to_user(
                        conversation_id,
                        user_id,
                        event,
                        exclude_connection_id=connection_id,
                    )
            else:
                await pubsub_manager.broadcast_conversation_event(
                    conversation_id,
                    event,
                    exclude_connection_id=connection_id,
                )
    except WebSocketDisconnect:
        pass
    finally:
        disconnected = connection_manager.disconnect(conversation_id, websocket)
        if disconnected is not None:
            is_now_offline = await pubsub_manager.unregister_presence_connection(
                disconnected.user_id,
                disconnected.connection_id,
                local_is_now_offline=disconnected.is_now_offline,
            )
            if disconnected.typing_stopped:
                await pubsub_manager.broadcast_conversation_event(
                    conversation_id,
                    build_typing_event(
                        conversation_id,
                        disconnected.user_id,
                        disconnected.username,
                        is_typing=False,
                    ),
                    exclude_user_id=disconnected.user_id,
                )
            if is_now_offline:
                await pubsub_manager.broadcast_conversation_event(
                    conversation_id,
                    build_presence_event(
                        conversation_id,
                        disconnected.user_id,
                        disconnected.username,
                        is_online=False,
                    ),
                )


@router.put(
    "/{conversation_id}/messages/{message_id}/reactions",
    response_model=MessageReactionsResponse,
)
async def set_reaction(
    data: MessageReactionRequest,
    conversation_id: int = Path(gt=0),
    message_id: int = Path(gt=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> MessageReactionsResponse:
    try:
        result = await run_in_threadpool(
            set_message_reaction,
            db,
            conversation_id,
            message_id,
            current_user,
            data.emoji,
        )
    except ConversationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found",
        ) from exc
    except ConversationMembershipRequiredError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are not a member of this conversation",
        ) from exc
    except MessageNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Message not found in this conversation",
        ) from exc

    await pubsub_manager.broadcast_conversation_event(
        conversation_id,
        build_reactions_updated_event(
            conversation_id,
            message_id,
            current_user.id,
            data.emoji,
            "set",
            [item.model_dump(mode="json") for item in result.reactions],
        ),
    )
    return result


@router.delete(
    "/{conversation_id}/messages/{message_id}/reactions",
    response_model=MessageReactionsResponse,
)
async def delete_reaction(
    conversation_id: int = Path(gt=0),
    message_id: int = Path(gt=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> MessageReactionsResponse:
    try:
        result = await run_in_threadpool(
            remove_message_reaction,
            db,
            conversation_id,
            message_id,
            current_user,
        )
    except ConversationNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found",
        ) from exc
    except ConversationMembershipRequiredError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are not a member of this conversation",
        ) from exc
    except MessageNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Message not found in this conversation",
        ) from exc
    except UserReactionNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="You have no reaction on this message",
        ) from exc

    await pubsub_manager.broadcast_conversation_event(
        conversation_id,
        build_reactions_updated_event(
            conversation_id,
            message_id,
            current_user.id,
            None,
            "removed",
            [item.model_dump(mode="json") for item in result.reactions],
        ),
    )
    return result
