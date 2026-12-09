from logging import getLogger
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import User
from ..schemas import (
    AccountDeletionResponse,
    DeleteAccountRequest,
    ForgotPasswordRequest,
    LoginRequest,
    MessageResponseModel,
    ResetPasswordRequest,
    TokenResponse,
    UserRegistration,
    UserResponse,
)
from ..services.account_service import (
    InvalidAccountPasswordError,
    InvalidPasswordResetTokenError,
    delete_user_account,
    request_password_reset,
    reset_password,
    revoke_password_reset,
)
from ..services.auth_service import (
    DuplicateEmailError,
    DuplicateUsernameError,
    DuplicateUserError,
    InactiveUserError,
    InvalidCredentialsError,
    authenticate_user,
    create_access_token,
    get_current_user,
    register_user,
)
from ..services.attachment_service import AttachmentCleanupError, remove_stored_files
from ..services.email_service import (
    EmailConfigurationError,
    EmailDeliveryError,
    get_email_settings,
    send_password_reset_email,
)
from ..websocket_manager import connection_manager

router = APIRouter(prefix="/auth", tags=["authentication"])
logger = getLogger(__name__)


@router.post(
    "/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
)
def register(
    data: UserRegistration,
    db: Session = Depends(get_db),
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
    data: LoginRequest,
    db: Session = Depends(get_db),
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

    return TokenResponse(access_token=create_access_token(user.id))


@router.post("/forgot-password", response_model=MessageResponseModel)
def forgot_password(
    data: ForgotPasswordRequest,
    db: Session = Depends(get_db),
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
) -> AccountDeletionResponse:
    try:
        storage_keys = await run_in_threadpool(
            delete_user_account,
            db,
            current_user,
            data.password,
        )
    except InvalidAccountPasswordError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="The password you entered is incorrect.",
        ) from exc

    await connection_manager.disconnect_user_everywhere(current_user.id)
    cleanup_warning = None
    try:
        await run_in_threadpool(remove_stored_files, storage_keys)
    except AttachmentCleanupError as exc:
        logger.error(
            "Account %s was deleted, but %s attachment file(s) need cleanup.",
            current_user.id,
            exc.failed_count,
        )
        cleanup_warning = (
            "Your account was deleted, but some uploaded files could not be removed. "
            "Please contact support."
        )
    return AccountDeletionResponse(cleanup_warning=cleanup_warning)


@router.get("/me", response_model=UserResponse)
def current_user_profile(
    current_user: User = Depends(get_current_user),
) -> User:
    return current_user
