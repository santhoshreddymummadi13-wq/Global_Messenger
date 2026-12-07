from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..models import User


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
