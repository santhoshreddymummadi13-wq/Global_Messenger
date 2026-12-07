from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload, selectinload

from ..models import Conversation, ConversationGroup, ConversationMember, User
from ..schemas import (
    ConversationListItemResponse,
    ConversationMemberResponse,
    ConversationResponse,
    CreateGroupConversationRequest,
    GroupConversationResponse,
    GroupMemberResponse,
)
from .message_service import (
    ConversationMembershipRequiredError,
    ConversationNotFoundError,
)


class ConversationUserNotFoundError(Exception):
    pass


class SelfConversationError(Exception):
    pass


class NotGroupConversationError(Exception):
    pass


class GroupOwnerRequiredError(Exception):
    pass


class GroupMemberAlreadyExistsError(Exception):
    pass


class GroupMemberNotFoundError(Exception):
    pass


class CannotRemoveGroupOwnerError(Exception):
    pass


def _to_response(conversation: Conversation) -> ConversationResponse:
    members = sorted(conversation.members, key=lambda member: member.user_id)
    return ConversationResponse(
        id=conversation.id,
        conversation_type=conversation.conversation_type,
        created_at=conversation.created_at,
        members=[
            ConversationMemberResponse(
                user_id=member.user_id,
                username=member.user.username,
                email=member.user.email,
            )
            for member in members
        ],
    )


def _load_group(
    db: Session,
    conversation_id: int,
) -> Conversation | None:
    return db.scalar(
        select(Conversation)
        .options(
            selectinload(Conversation.members).selectinload(
                ConversationMember.user
            ),
            joinedload(Conversation.group_details),
        )
        .where(Conversation.id == conversation_id)
    )


def _group_to_response(conversation: Conversation) -> GroupConversationResponse:
    group = conversation.group_details
    if group is None:
        raise NotGroupConversationError

    members = sorted(conversation.members, key=lambda member: member.user_id)
    return GroupConversationResponse(
        id=conversation.id,
        conversation_type=conversation.conversation_type,
        name=group.name,
        created_at=conversation.created_at,
        members=[
            GroupMemberResponse(
                user_id=member.user_id,
                username=member.user.username,
                role="owner" if member.user_id == group.created_by else "member",
            )
            for member in members
        ],
    )


def create_group_conversation(
    db: Session,
    creator: User,
    data: CreateGroupConversationRequest,
) -> GroupConversationResponse:
    committed = False
    try:
        if creator.id in data.member_ids:
            raise GroupMemberAlreadyExistsError

        requested_ids = set(data.member_ids)
        users = list(
            db.scalars(
                select(User).where(
                    User.id.in_(requested_ids),
                    User.is_active.is_(True),
                )
            ).all()
        )
        if len(users) != len(requested_ids):
            raise ConversationUserNotFoundError

        conversation = Conversation(
            conversation_type="group",
            members=[
                ConversationMember(user=creator),
                *(ConversationMember(user=user) for user in users),
            ],
        )
        conversation.group_details = ConversationGroup(
            name=data.name,
            created_by=creator.id,
        )
        db.add(conversation)
        db.flush()
        db.refresh(conversation)
        result = _group_to_response(conversation)
        db.commit()
        committed = True
        return result
    finally:
        if not committed:
            db.rollback()


def get_group_conversation(
    db: Session,
    conversation_id: int,
    user_id: int,
) -> GroupConversationResponse:
    conversation = _load_group(db, conversation_id)
    if conversation is None:
        raise ConversationNotFoundError
    if not any(member.user_id == user_id for member in conversation.members):
        raise ConversationMembershipRequiredError
    return _group_to_response(conversation)


def list_user_conversations(
    db: Session,
    user_id: int,
) -> list[ConversationListItemResponse]:
    conversations = db.scalars(
        select(Conversation)
        .options(
            selectinload(Conversation.members).selectinload(
                ConversationMember.user
            ),
            joinedload(Conversation.group_details),
        )
        .where(
            Conversation.members.any(ConversationMember.user_id == user_id)
        )
        .order_by(Conversation.created_at.desc(), Conversation.id.desc())
    ).all()

    responses: list[ConversationListItemResponse] = []
    for conversation in conversations:
        group = conversation.group_details
        members = sorted(conversation.members, key=lambda member: member.user_id)
        responses.append(
            ConversationListItemResponse(
                id=conversation.id,
                conversation_type=conversation.conversation_type,
                name=group.name if group is not None else None,
                created_at=conversation.created_at,
                members=[
                    GroupMemberResponse(
                        user_id=member.user_id,
                        username=member.user.username,
                        role=(
                            "owner"
                            if group is not None and member.user_id == group.created_by
                            else "member"
                        ),
                    )
                    for member in members
                ],
            )
        )
    return responses


def add_group_member(
    db: Session,
    conversation_id: int,
    owner_id: int,
    user_id: int,
) -> GroupConversationResponse:
    committed = False
    try:
        conversation = _load_group(db, conversation_id)
        if conversation is None:
            raise ConversationNotFoundError
        group = conversation.group_details
        if group is None:
            raise NotGroupConversationError
        if group.created_by != owner_id:
            raise GroupOwnerRequiredError
        if any(member.user_id == user_id for member in conversation.members):
            raise GroupMemberAlreadyExistsError

        user = db.scalar(
            select(User).where(User.id == user_id, User.is_active.is_(True))
        )
        if user is None:
            raise ConversationUserNotFoundError

        conversation.members.append(ConversationMember(user=user))
        db.flush()
        result = _group_to_response(conversation)
        db.commit()
        committed = True
        return result
    except IntegrityError as exc:
        constraint_name = getattr(
            getattr(exc.orig, "diag", None),
            "constraint_name",
            None,
        )
        if constraint_name == "uq_conversation_members_conversation_user":
            raise GroupMemberAlreadyExistsError from exc
        raise
    finally:
        if not committed:
            db.rollback()


def remove_group_member(
    db: Session,
    conversation_id: int,
    owner_id: int,
    user_id: int,
) -> GroupConversationResponse:
    committed = False
    try:
        conversation = _load_group(db, conversation_id)
        if conversation is None:
            raise ConversationNotFoundError
        group = conversation.group_details
        if group is None:
            raise NotGroupConversationError
        if group.created_by != owner_id:
            raise GroupOwnerRequiredError
        if user_id == group.created_by:
            raise CannotRemoveGroupOwnerError

        member = next(
            (
                item
                for item in conversation.members
                if item.user_id == user_id
            ),
            None,
        )
        if member is None:
            raise GroupMemberNotFoundError

        conversation.members.remove(member)
        db.flush()
        result = _group_to_response(conversation)
        db.commit()
        committed = True
        return result
    finally:
        if not committed:
            db.rollback()


def create_or_get_direct_conversation(
    db: Session,
    current_user: User,
    other_user_id: int,
) -> tuple[ConversationResponse, bool]:
    committed = False
    try:
        if current_user.id == other_user_id:
            raise SelfConversationError

        other_user = db.scalar(
            select(User)
            .where(User.id == other_user_id, User.is_active.is_(True))
            .with_for_update()
        )
        if other_user is None:
            raise ConversationUserNotFoundError

        first_id, second_id = sorted((current_user.id, other_user.id))
        pair_lock_id = (first_id << 32) | second_id
        db.execute(
            text("SELECT pg_advisory_xact_lock(CAST(:lock_id AS BIGINT))"),
            {"lock_id": pair_lock_id},
        )

        pair_ids = (current_user.id, other_user.id)
        existing = db.scalar(
            select(Conversation)
            .where(
                Conversation.conversation_type == "direct",
                Conversation.members.any(
                    ConversationMember.user_id == current_user.id
                ),
                Conversation.members.any(
                    ConversationMember.user_id == other_user.id
                ),
                ~Conversation.members.any(
                    ConversationMember.user_id.notin_(pair_ids)
                ),
            )
            .options(
                selectinload(Conversation.members).selectinload(
                    ConversationMember.user
                )
            )
        )
        if existing is not None:
            result = _to_response(existing)
            db.commit()
            committed = True
            return result, False

        conversation = Conversation(
            conversation_type="direct",
            members=[
                ConversationMember(user=current_user),
                ConversationMember(user=other_user),
            ],
        )
        db.add(conversation)
        db.flush()
        db.refresh(conversation)
        result = _to_response(conversation)
        db.commit()
        committed = True
        return result, True
    finally:
        if not committed:
            db.rollback()
