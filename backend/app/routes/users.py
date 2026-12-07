from fastapi import APIRouter, Depends, HTTPException, Path, Query
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import User
from ..schemas import OnlineStatusResponse, UserSearchResponse
from ..services.auth_service import get_current_user
from ..services.user_service import search_users as find_users
from ..websocket_manager import connection_manager

router = APIRouter(prefix="/users", tags=["users"])


@router.get("/search", response_model=list[UserSearchResponse])
def search_registered_users(
    q: str = Query(..., max_length=254),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[User]:
    query = q.strip()
    if not query:
        raise HTTPException(
            status_code=400,
            detail="Search query must not be empty",
        )

    return find_users(db, query, current_user.id)


@router.get(
    "/{user_id}/status",
    response_model=OnlineStatusResponse,
    dependencies=[Depends(get_current_user)],
)
async def user_online_status(
    user_id: int = Path(gt=0),
    db: Session = Depends(get_db),
) -> OnlineStatusResponse:
    user = await run_in_threadpool(db.get, User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")

    return OnlineStatusResponse(
        user_id=user.id,
        username=user.username,
        is_online=connection_manager.is_user_online(user.id),
    )
