from fastapi import APIRouter, Depends, HTTPException, Path, Query
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import User
from ..schemas import (
    AvailabilityResponse,
    OnlineStatusResponse,
    UpdateUserRequest,
    UserResponse,
    UserSearchResponse,
)
from ..services.auth_service import (
    email_available,
    get_admin_user,
    get_current_user,
    username_available,
)
from ..services.pubsub_service import pubsub_manager
from ..services.rate_limit_service import enforce_user_rate_limit
from ..services.user_service import (
    UserProfileConflictError,
    deactivate_user,
    get_user,
    list_users,
)
from ..services.user_service import search_users as find_users
from ..services.user_service import update_user
from ..websocket_manager import connection_manager

router = APIRouter(prefix="/users", tags=["users"])
availability_router = APIRouter(prefix="/api/v1", tags=["availability"])


@availability_router.get(
    "/check-username/{username}", response_model=AvailabilityResponse
)
def check_username(
    username: str,
    db: Session = Depends(get_db),
) -> AvailabilityResponse:
    try:
        return AvailabilityResponse(available=username_available(db, username))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@availability_router.get("/check-email/{email}", response_model=AvailabilityResponse)
def check_email(
    email: str,
    db: Session = Depends(get_db),
) -> AvailabilityResponse:
    try:
        return AvailabilityResponse(available=email_available(db, email))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/me", response_model=UserResponse)
def own_profile(
    current_user: User = Depends(get_current_user),
) -> User:
    return current_user


@router.patch("/me", response_model=UserResponse)
def update_own_profile(
    data: UpdateUserRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> User:
    try:
        return update_user(db, current_user, data)
    except UserProfileConflictError as exc:
        raise HTTPException(
            status_code=409,
            detail="That username or email address is already in use.",
        ) from exc


@router.get("/{user_id}", response_model=UserResponse)
def get_registered_user(
    user_id: int = Path(gt=0),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> User:
    if current_user.id != user_id and not current_user.is_admin:
        raise HTTPException(status_code=403, detail="Not permitted to access this user")
    user = get_user(db, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    return user


@router.get("", response_model=list[UserResponse])
def get_users(
    db: Session = Depends(get_db),
    _admin: User = Depends(get_admin_user),
) -> list[User]:
    return list_users(db)


@router.patch("/{user_id}", response_model=UserResponse)
def update_registered_user(
    user_id: int,
    data: UpdateUserRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> User:
    if current_user.id != user_id and not current_user.is_admin:
        raise HTTPException(status_code=403, detail="Not permitted to update this user")
    user = get_user(db, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    try:
        return update_user(db, user, data)
    except UserProfileConflictError as exc:
        raise HTTPException(
            status_code=409,
            detail="That username or email address is already in use.",
        ) from exc


@router.post("/{user_id}/deactivate", response_model=UserResponse)
async def deactivate_registered_user(
    user_id: int = Path(gt=0),
    db: Session = Depends(get_db),
    admin: User = Depends(get_admin_user),
) -> User:
    user = get_user(db, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    if user.id == admin.id:
        raise HTTPException(
            status_code=400, detail="Use the account settings to deactivate yourself"
        )
    result = deactivate_user(db, user)
    await connection_manager.disconnect_user_everywhere(result.id)
    await pubsub_manager.publish_control_disconnect(user_id=result.id)
    return result


def user_search_rate_limit(
    current_user: User = Depends(get_current_user),
) -> None:
    enforce_user_rate_limit(current_user.id, scope="user_search")


@router.get("/search", response_model=list[UserSearchResponse])
def search_registered_users(
    q: str = Query(..., max_length=254),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    _: None = Depends(user_search_rate_limit),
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
        is_online=await pubsub_manager.is_user_online(user.id),
    )
