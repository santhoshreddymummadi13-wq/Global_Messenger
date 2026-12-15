import hmac
import os
from typing import Any

from fastapi import APIRouter, Header, HTTPException, status
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import select

from ..database import SessionLocal
from ..models import ConversationMember, Message
from ..services.pubsub_service import _iso_timestamp, pubsub_manager
from ..websocket_manager import connection_manager

router = APIRouter(prefix="/internal", tags=["internal"])


class MessageDeliveryRequest(BaseModel):
    conversation_id: int = Field(gt=0)
    message_id: int = Field(gt=0)
    recipient_user_ids: list[int]
    event: dict[str, Any]

    @model_validator(mode="after")
    def validate_message_event(self) -> "MessageDeliveryRequest":
        message = self.event.get("message")
        if (
            self.event.get("type") != "message.created"
            or not isinstance(message, dict)
            or message.get("id") != self.message_id
            or message.get("conversation_id") != self.conversation_id
            or type(message.get("sender_id")) is not int
            or message["sender_id"] <= 0
        ):
            raise ValueError("The delivery event does not match the message")
        if any(user_id <= 0 for user_id in self.recipient_user_ids):
            raise ValueError("Recipient IDs must be positive")
        return self


class MessageDeliveryResult(BaseModel):
    sessions_notified: int


def _active_member_ids(
    delivery: MessageDeliveryRequest,
) -> set[int]:
    with SessionLocal() as db:
        message_exists = db.scalar(
            select(Message.id).where(
                Message.id == delivery.message_id,
                Message.conversation_id == delivery.conversation_id,
            )
        )
        if message_exists is None:
            return set()
        return set(
            db.scalars(
                select(ConversationMember.user_id).where(
                    ConversationMember.conversation_id == delivery.conversation_id,
                    ConversationMember.user_id.in_(delivery.recipient_user_ids),
                    ConversationMember.user_id
                    != delivery.event["message"]["sender_id"],
                )
            ).all()
        )


@router.post(
    "/message-delivery",
    response_model=MessageDeliveryResult,
    include_in_schema=False,
)
async def deliver_message_to_active_sessions(
    delivery: MessageDeliveryRequest,
    internal_token: str | None = Header(default=None, alias="X-Internal-Token"),
) -> MessageDeliveryResult:
    expected_token = os.getenv("INTERNAL_DELIVERY_TOKEN", "").strip()
    if not expected_token:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Internal message delivery is not configured",
        )
    if not hmac.compare_digest(internal_token or "", expected_token):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid internal delivery credentials",
        )

    member_ids = await run_in_threadpool(_active_member_ids, delivery)
    if not member_ids:
        return MessageDeliveryResult(sessions_notified=0)

    message_payload = delivery.event.get("message") or {}
    event_payload = {
        **delivery.event,
        "conversation_id": delivery.conversation_id,
        "message_id": delivery.message_id,
        "sender_id": message_payload.get("sender_id"),
        "timestamp": _iso_timestamp(message_payload.get("created_at")),
    }
    if pubsub_manager.is_subscribed:
        await pubsub_manager.broadcast_conversation_event(
            delivery.conversation_id,
            event_payload,
            target_user_ids=sorted(member_ids),
        )
        return MessageDeliveryResult(sessions_notified=len(member_ids))

    sessions_notified = 0
    for user_id in sorted(member_ids):
        sessions_notified += await connection_manager.send_to_user(
            delivery.conversation_id,
            user_id,
            delivery.event,
        )
    return MessageDeliveryResult(sessions_notified=sessions_notified)
