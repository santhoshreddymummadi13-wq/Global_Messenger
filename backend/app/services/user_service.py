from datetime import datetime, timezone

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..models import User
from ..schemas import UpdateUserRequest
from .auth_service import revoke_all_user_sessions


def search_users(
    db: Session,
    query: str,
    exclude_user_id: int,
) -> list[User]:
    escaped_query = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    pattern = f"%{escaped_query}%"

    statement = (
        select(User)
        .where(
            User.id != exclude_user_id,
            or_(
                User.username.ilike(pattern, escape="\\"),
                User.email.ilike(pattern, escape="\\"),
            ),
        )
        .order_by(func.lower(User.username), User.id)
    )
    return list(db.scalars(statement).all())


class UserProfileConflictError(Exception):
    pass


def get_user(db: Session, user_id: int) -> User | None:
    return db.get(User, user_id)


def list_users(db: Session) -> list[User]:
    return list(db.scalars(select(User).order_by(User.id)).all())


def update_user(
    db: Session,
    user: User,
    data: UpdateUserRequest,
) -> User:
    if data.first_name is not None:
        user.first_name = data.first_name
    if data.last_name is not None:
        user.last_name = data.last_name
    if data.username is not None:
        existing = db.scalar(
            select(User.id).where(
                User.id != user.id,
                func.lower(User.username) == data.username.lower(),
            )
        )
        if existing is not None:
            raise UserProfileConflictError
        user.username = data.username
    if data.email is not None:
        normalized = str(data.email).lower()
        existing = db.scalar(
            select(User.id).where(
                User.id != user.id,
                func.lower(User.email) == normalized,
            )
        )
        if existing is not None:
            raise UserProfileConflictError
        user.email = normalized
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise UserProfileConflictError from exc
    db.refresh(user)
    return user


def deactivate_user(db: Session, user: User) -> User:
    now = datetime.now(timezone.utc)
    user.is_active = False
    user.deactivated_at = now
    user.token_version += 1
    revoke_all_user_sessions(
        db,
        user.id,
        reason="admin_deactivated",
        now=now,
    )
    db.commit()
    db.refresh(user)
    return user
