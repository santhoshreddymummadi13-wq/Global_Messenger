from logging import getLogger
from typing import cast
from urllib.parse import quote

from fastapi import (
    APIRouter,
    Body,
    Depends,
    HTTPException,
    Path,
    Request,
    Response,
    status,
)
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import User
from ..schemas import (
    AccountDeletionResponse,
    ChangePasswordRequest,
    DeleteAccountRequest,
    ForgotPasswordRequest,
    LoginRequest,
    LogoutRequest,
    MessageResponseModel,
    RefreshTokenRequest,
    ResetPasswordRequest,
    SessionResponse,
    TokenResponse,
    UserRegistration,
    UserResponse,
)
from ..services.account_service import (
    InvalidAccountPasswordError,
    InvalidPasswordResetTokenError,
    change_password,
    deactivate_user_account,
    invalidate_user_sessions,
    request_password_reset,
    reset_password,
    revoke_password_reset,
)
from ..services.auth_service import (
    AuthenticatedContext,
    DuplicateEmailError,
    DuplicateUserError,
    DuplicateUsernameError,
    InactiveUserError,
    InvalidCredentialsError,
    InvalidRefreshTokenError,
    SessionAccessDeniedError,
    SessionNotFoundError,
    authenticate_user,
    create_login_session,
    get_auth_context,
    get_current_user,
    list_active_sessions,
    logout_current_session,
    register_user,
    revoke_user_session,
    rotate_refresh_token,
)
from ..services.email_service import (
    EmailConfigurationError,
    EmailDeliveryError,
    get_email_settings,
    send_password_reset_email,
)
from ..services.pubsub_service import pubsub_manager
from ..services.rate_limit_service import enforce_ip_rate_limit, get_client_ip
from ..settings import (
    get_refresh_cookie_name,
    get_refresh_cookie_path,
    get_refresh_cookie_samesite,
    is_refresh_cookie_secure,
)
from ..websocket_manager import connection_manager

router = APIRouter(prefix="/auth", tags=["authentication"])
logger = getLogger(__name__)


def login_rate_limit(request: Request) -> None:
    enforce_ip_rate_limit(request, scope="login")


def register_rate_limit(request: Request) -> None:
    enforce_ip_rate_limit(request, scope="register")


def refresh_rate_limit(request: Request) -> None:
    enforce_ip_rate_limit(request, scope="refresh")


def forgot_password_rate_limit(request: Request) -> None:
    enforce_ip_rate_limit(
        request,
        scope="password_reset",
        bucket="password_reset:forgot",
    )


def reset_password_rate_limit(request: Request) -> None:
    enforce_ip_rate_limit(
        request,
        scope="password_reset",
        bucket="password_reset:reset",
    )


def _set_refresh_cookie(
    response: Response,
    refresh_token: str,
    max_age_seconds: int,
) -> None:
    response.set_cookie(
        key=get_refresh_cookie_name(),
        value=refresh_token,
        max_age=max_age_seconds,
        path=get_refresh_cookie_path(),
        httponly=True,
        secure=is_refresh_cookie_secure(),
        samesite=get_refresh_cookie_samesite(),
    )


def _clear_refresh_cookie(response: Response) -> None:
    response.delete_cookie(
        key=get_refresh_cookie_name(),
        path=get_refresh_cookie_path(),
        httponly=True,
        secure=is_refresh_cookie_secure(),
        samesite=get_refresh_cookie_samesite(),
    )


def _extract_refresh_token(request: Request, body_token: str | None) -> str | None:
    if body_token and body_token.strip():
        return body_token.strip()
    cookie_token = request.cookies.get(get_refresh_cookie_name())
    if cookie_token and cookie_token.strip():
        return cookie_token.strip()
    return None


@router.post(
    "/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
)
def register(
    data: UserRegistration,
    db: Session = Depends(get_db),
    _: None = Depends(register_rate_limit),
) -> User:
    try:
        return register_user(db, data)
    except DuplicateUsernameError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="That username is already in use.",
        ) from exc
    except DuplicateEmailError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="That email address is already registered.",
        ) from exc
    except DuplicateUserError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="That username or email address is already in use.",
        ) from exc


@router.post("/login", response_model=TokenResponse)
def login(
    request: Request,
    response: Response,
    data: LoginRequest,
    db: Session = Depends(get_db),
    _: None = Depends(login_rate_limit),
) -> TokenResponse:
    try:
        user = authenticate_user(db, data)
    except InvalidCredentialsError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username/email or password",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    except InactiveUserError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This account is inactive",
        ) from exc

    tokens = create_login_session(
        db,
        user,
        device_info=request.headers.get("user-agent"),
        ip_address=get_client_ip(request),
    )
    _set_refresh_cookie(response, tokens.refresh_token, tokens.refresh_expires_in)
    return TokenResponse(
        access_token=tokens.access_token,
        expires_in=tokens.expires_in,
        refresh_token=tokens.refresh_token,
        refresh_expires_in=tokens.refresh_expires_in,
        session_id=tokens.session_id,
    )


def _unauthorized_refresh_response(detail: str) -> JSONResponse:
    error_response = JSONResponse(
        status_code=status.HTTP_401_UNAUTHORIZED,
        content={"detail": detail},
        headers={"WWW-Authenticate": "Bearer"},
    )
    _clear_refresh_cookie(error_response)
    return error_response


@router.post("/refresh", response_model=TokenResponse)
def refresh_tokens(
    request: Request,
    response: Response,
    data: RefreshTokenRequest | None = Body(default=None),
    db: Session = Depends(get_db),
    _: None = Depends(refresh_rate_limit),
) -> TokenResponse | JSONResponse:
    raw_refresh_token = _extract_refresh_token(
        request,
        data.refresh_token if data is not None else None,
    )
    if not raw_refresh_token:
        return _unauthorized_refresh_response("Refresh token is required")

    try:
        tokens = rotate_refresh_token(db, raw_refresh_token)
    except InvalidRefreshTokenError:
        return _unauthorized_refresh_response("Invalid or expired refresh token")

    _set_refresh_cookie(response, tokens.refresh_token, tokens.refresh_expires_in)
    return TokenResponse(
        access_token=tokens.access_token,
        expires_in=tokens.expires_in,
        refresh_token=tokens.refresh_token,
        refresh_expires_in=tokens.refresh_expires_in,
        session_id=tokens.session_id,
    )


@router.post("/forgot-password", response_model=MessageResponseModel)
def forgot_password(
    data: ForgotPasswordRequest,
    db: Session = Depends(get_db),
    _: None = Depends(forgot_password_rate_limit),
) -> MessageResponseModel:
    try:
        email_settings = get_email_settings()
    except EmailConfigurationError as exc:
        logger.error("Password-reset email configuration is invalid.")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Password reset is temporarily unavailable. Please try again later.",
        ) from exc
    if email_settings is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "Password reset is unavailable until email delivery is configured "
                "by the service operator."
            ),
        )

    reset_details = request_password_reset(db, str(data.email))
    if reset_details is not None:
        token, recipient = reset_details
        reset_url = (
            f"{email_settings.frontend_base_url}/"
            f"#reset-password?token={quote(token, safe='')}"
        )
        try:
            send_password_reset_email(email_settings, recipient, reset_url)
        except EmailDeliveryError as exc:
            logger.error(
                "Password-reset email delivery failed (%s).",
                type(exc.__cause__).__name__ if exc.__cause__ else "unknown error",
            )
            revoke_password_reset(db, token)

    return MessageResponseModel(
        message=(
            "If an account exists for that email, a reset link will be sent. "
            "Contact support if you do not receive one."
        )
    )


@router.post("/reset-password", response_model=MessageResponseModel)
def complete_password_reset(
    data: ResetPasswordRequest,
    db: Session = Depends(get_db),
    _: None = Depends(reset_password_rate_limit),
) -> MessageResponseModel:
    try:
        reset_password(db, data.token, data.new_password)
    except InvalidPasswordResetTokenError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This password reset link is invalid or has expired.",
        ) from exc
    return MessageResponseModel(message="Your password has been reset.")


@router.delete(
    "/account",
    response_model=AccountDeletionResponse,
)
async def delete_current_account(
    data: DeleteAccountRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    response: Response = cast(Response, None),
) -> AccountDeletionResponse:
    try:
        await run_in_threadpool(
            deactivate_user_account,
            db,
            current_user,
            data.password,
        )
    except InvalidAccountPasswordError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="The password you entered is incorrect.",
        ) from exc

    if response is not None:
        _clear_refresh_cookie(response)
    await connection_manager.disconnect_user_everywhere(current_user.id)
    await pubsub_manager.publish_control_disconnect(user_id=current_user.id)
    return AccountDeletionResponse(cleanup_warning="Your account has been deactivated.")


@router.post("/change-password", response_model=MessageResponseModel)
def change_current_password(
    data: ChangePasswordRequest,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    response: Response = cast(Response, None),
) -> MessageResponseModel:
    try:
        change_password(
            db,
            current_user,
            data.current_password,
            data.new_password,
        )
    except InvalidAccountPasswordError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="The current password is incorrect.",
        ) from exc
    if response is not None:
        _clear_refresh_cookie(response)
    return MessageResponseModel(
        message="Your password has been changed. Sign in again."
    )


@router.post("/logout", response_model=MessageResponseModel)
async def logout(
    request: Request,
    response: Response,
    data: LogoutRequest | None = Body(default=None),
    db: Session = Depends(get_db),
    auth: AuthenticatedContext = Depends(get_auth_context),
) -> MessageResponseModel:
    raw_refresh_token = _extract_refresh_token(
        request,
        data.refresh_token if data is not None else None,
    )
    logout_current_session(
        db,
        auth.user,
        session_id=auth.session_id,
        raw_refresh_token=raw_refresh_token,
    )
    _clear_refresh_cookie(response)
    if auth.session_id is None:
        await connection_manager.disconnect_user_everywhere(auth.user.id)
    return MessageResponseModel(message="Signed out.")


@router.post("/logout-all", response_model=MessageResponseModel)
async def logout_all_sessions(
    response: Response,
    db: Session = Depends(get_db),
    auth: AuthenticatedContext = Depends(get_auth_context),
) -> MessageResponseModel:
    invalidate_user_sessions(db, auth.user, reason="logout_all")
    _clear_refresh_cookie(response)
    await connection_manager.disconnect_user_everywhere(auth.user.id)
    await pubsub_manager.publish_control_disconnect(user_id=auth.user.id)
    return MessageResponseModel(message="Signed out from all devices.")


@router.get("/sessions", response_model=list[SessionResponse])
def get_active_sessions(
    db: Session = Depends(get_db),
    auth: AuthenticatedContext = Depends(get_auth_context),
) -> list[SessionResponse]:
    sessions = list_active_sessions(db, auth.user.id)
    return [
        SessionResponse(
            id=session.id,
            device_info=session.device_info,
            ip_address=session.ip_address,
            created_at=session.created_at,
            last_used_at=session.last_used_at,
            expires_at=session.expires_at,
            is_current=session.id == auth.session_id,
        )
        for session in sessions
    ]


@router.delete("/sessions/{session_id}", response_model=MessageResponseModel)
def delete_session(
    response: Response,
    session_id: str = Path(min_length=1, max_length=36),
    db: Session = Depends(get_db),
    auth: AuthenticatedContext = Depends(get_auth_context),
) -> MessageResponseModel:
    try:
        revoke_user_session(db, auth.user.id, session_id)
    except SessionNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Session not found",
        ) from exc
    except SessionAccessDeniedError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Not permitted to revoke this session",
        ) from exc

    if session_id == auth.session_id:
        _clear_refresh_cookie(response)
    return MessageResponseModel(message="Session revoked.")


@router.get("/me", response_model=UserResponse)
def current_user_profile(
    current_user: User = Depends(get_current_user),
) -> User:
    return current_user
