from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator


class UserRegistration(BaseModel):
    username: str = Field(
        min_length=3,
        max_length=30,
        pattern=r"^[A-Za-z0-9_.-]+$",
    )
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)

    @field_validator("email", mode="before")
    @classmethod
    def trim_email(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value

    @field_validator("password")
    @classmethod
    def validate_bcrypt_password_length(cls, value: str) -> str:
        if len(value.encode("utf-8")) > 72:
            raise ValueError("Password must be no more than 72 UTF-8 bytes")
        return value


class LoginRequest(BaseModel):
    identifier: str = Field(min_length=1, max_length=254)
    password: str = Field(min_length=1, max_length=128)

    @field_validator("password")
    @classmethod
    def validate_bcrypt_password_length(cls, value: str) -> str:
        if len(value.encode("utf-8")) > 72:
            raise ValueError("Password must be no more than 72 UTF-8 bytes")
        return value


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    email: EmailStr
    is_active: bool
    created_at: datetime


class UserSearchResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    email: EmailStr


class CreateConversationRequest(BaseModel):
    user_id: int = Field(gt=0)


class ConversationMemberResponse(BaseModel):
    user_id: int
    username: str
    email: EmailStr


class ConversationResponse(BaseModel):
    id: int
    conversation_type: str
    created_at: datetime
    members: list[ConversationMemberResponse]


class CreateGroupConversationRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    member_ids: list[int] = Field(min_length=1, max_length=99)

    @field_validator("name")
    @classmethod
    def group_name_must_not_be_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Group name must not be empty")
        return value

    @field_validator("member_ids")
    @classmethod
    def member_ids_must_be_positive_and_unique(cls, value: list[int]) -> list[int]:
        if any(user_id <= 0 for user_id in value):
            raise ValueError("Member IDs must be positive")
        if len(set(value)) != len(value):
            raise ValueError("Member IDs must not contain duplicates")
        return value


class GroupMemberResponse(BaseModel):
    user_id: int
    username: str
    role: str


class GroupConversationResponse(BaseModel):
    id: int
    conversation_type: str
    name: str
    created_at: datetime
    members: list[GroupMemberResponse]


class ConversationListItemResponse(BaseModel):
    id: int
    conversation_type: str
    name: str | None
    created_at: datetime
    members: list[GroupMemberResponse]


class AddGroupMemberRequest(BaseModel):
    user_id: int = Field(gt=0)


class OnlineStatusResponse(BaseModel):
    user_id: int
    username: str
    is_online: bool


class AttachmentResponse(BaseModel):
    id: int
    file_name: str
    file_type: str
    file_size: int
    download_url: str
    created_at: datetime


class MessageReceiptEntry(BaseModel):
    user_id: int
    username: str
    delivered_at: datetime | None
    read_at: datetime | None


class MessageReceiptResponse(BaseModel):
    message_id: int
    conversation_id: int
    sent_at: datetime
    recipients: list[MessageReceiptEntry]


class MessageReadResponse(BaseModel):
    message_id: int
    is_read: bool


class MessageDeliveredResponse(BaseModel):
    message_id: int
    is_delivered: bool


class MessageReceiptActionRequest(BaseModel):
    message_id: int = Field(gt=0)


class SendMessageRequest(BaseModel):
    content: str = Field(min_length=1)
    reply_to_message_id: int | None = Field(default=None, gt=0)

    @field_validator("content")
    @classmethod
    def content_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Message content must not be empty")
        return value


class EditMessageRequest(BaseModel):
    content: str = Field(min_length=1)

    @field_validator("content")
    @classmethod
    def content_must_not_be_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Message content must not be empty")
        return value


class ReplyMessageDetails(BaseModel):
    id: int
    sender_username: str
    content: str


class MessageReactionRequest(BaseModel):
    emoji: Literal["👍", "❤️", "😂", "😮", "😢", "🔥"]


class MessageReactionSummary(BaseModel):
    emoji: str
    count: int
    reacted_by_me: bool


class MessageReactionsResponse(BaseModel):
    message_id: int
    reactions: list[MessageReactionSummary]


class MessageResponse(BaseModel):
    id: int
    conversation_id: int
    sender_id: int
    sender_username: str
    content: str
    reply_to_message_id: int | None
    reply_to_message: ReplyMessageDetails | None = None
    created_at: datetime
    is_edited: bool
    is_deleted: bool
    reactions: list[MessageReactionSummary] = Field(default_factory=list)
    attachments: list[AttachmentResponse] = Field(default_factory=list)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
