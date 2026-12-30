from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from threading import Lock
from typing import Any, cast
from uuid import uuid4

import bcrypt
import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from email_validator import validate_email
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import func, or_, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import RefreshToken, User, UserSession
from ..schemas import LoginRequest, UserRegistration
from ..settings import (
    get_access_token_expire_minutes,
    get_refresh_token_expire_days,
)

logger = logging.getLogger(__name__)

JWT_ALGORITHM = "HS256"
ACCESS_TOKEN_LIFETIME = timedelta(minutes=15)
bearer_scheme = HTTPBearer(auto_error=False)
password_hasher = PasswordHasher()
USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9_]{3,20}$")
_sqlite_rotation_lock = Lock()


class DuplicateUserError(Exception):
    pass


class DuplicateUsernameError(DuplicateUserError):
    pass


class DuplicateEmailError(DuplicateUserError):
    pass


class InvalidCredentialsError(Exception):
    pass


class InactiveUserError(Exception):
    pass


class DuplicateProfileValueError(Exception):
    pass


class InvalidRefreshTokenError(Exception):
    pass


class SessionNotFoundError(Exception):
    pass


class SessionAccessDeniedError(Exception):
    pass


@dataclass(frozen=True)
class SessionTokens:
    access_token: str
    refresh_token: str
    expires_in: int
    refresh_expires_in: int
    session_id: str


@dataclass(frozen=True)
class AuthenticatedContext:
    user: User
    session_id: str | None


def _jwt_secret() -> str:
    secret = os.getenv("JWT_SECRET_KEY")
    if not secret or len(secret.encode("utf-8")) < 32:
        raise RuntimeError(
            "JWT_SECRET_KEY must be set to at least 32 characters in backend/.env"
        )
    return secret


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def get_access_token_lifetime() -> timedelta:
    return timedelta(minutes=get_access_token_expire_minutes())


def get_refresh_token_lifetime() -> timedelta:
    return timedelta(days=get_refresh_token_expire_days())


def hash_refresh_token(token: str) -> str:
    return sha256(token.encode("utf-8")).hexdigest()


def hash_password(password: str) -> str:
    return password_hasher.hash(password)


def verify_password(password: str, hashed_password: str) -> bool:
    if hashed_password.startswith("$argon2"):
        try:
            return password_hasher.verify(hashed_password, password)
        except VerifyMismatchError, InvalidHashError:
            return False
    try:
        return bcrypt.checkpw(password.encode("utf-8"), hashed_password.encode("utf-8"))
    except ValueError:
        return False


def password_needs_rehash(hashed_password: str) -> bool:
    if not hashed_password.startswith("$argon2"):
        return True
    try:
        return password_hasher.check_needs_rehash(hashed_password)
    except InvalidHashError, ValueError:
        return True


def register_user(db: Session, data: UserRegistration) -> User:
    username = data.username.strip()
    email = str(data.email).lower()
    existing_username = db.scalar(
        select(User.id).where(func.lower(User.username) == username.lower())
    )
    if existing_username is not None:
        raise DuplicateUsernameError
    existing_email = db.scalar(select(User.id).where(func.lower(User.email) == email))
    if existing_email is not None:
        raise DuplicateEmailError

    user = User(
        first_name=data.first_name,
        last_name=data.last_name,
        username=username,
        email=email,
        hashed_password=hash_password(data.password),
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise DuplicateUserError from exc
    db.refresh(user)
    return user


def username_available(db: Session, username: str) -> bool:
    username = username.strip()
    if not USERNAME_PATTERN.fullmatch(username):
        raise ValueError(
            "Username must be 3-20 characters and contain only letters, "
            "numbers, and underscores"
        )
    return (
        db.scalar(select(User.id).where(func.lower(User.username) == username.lower()))
        is None
    )


def email_available(db: Session, email: str) -> bool:
    normalized = email.strip().lower()
    try:
        validate_email(normalized)
    except ValueError as exc:
        raise ValueError("Enter a valid email address") from exc
    return (
        db.scalar(select(User.id).where(func.lower(User.email) == normalized)) is None
    )


def authenticate_user(db: Session, data: LoginRequest) -> User:
    identifier = data.identifier.strip().lower()
    user = db.scalar(
        select(User).where(
            or_(
                func.lower(User.username) == identifier,
                User.email == identifier,
            )
        )
    )
    if user is None or not verify_password(data.password, user.hashed_password):
        raise InvalidCredentialsError
    if not user.is_active:
        raise InactiveUserError
    if password_needs_rehash(user.hashed_password):
        user.hashed_password = hash_password(data.password)
        db.commit()
    return user


def create_access_token(
    user_id: int,
    token_version: int = 0,
    session_id: str | None = None,
) -> str:
    now = datetime.now(timezone.utc)
    lifetime = get_access_token_lifetime()
    claims: dict[str, object] = {
        "sub": str(user_id),
        "tv": token_version,
        "type": "access",
        "jti": str(uuid4()),
        "iat": now,
        "exp": now + lifetime,
    }
    if session_id is not None:
        claims["sid"] = session_id
    return jwt.encode(claims, _jwt_secret(), algorithm=JWT_ALGORITHM)


def _create_refresh_token(
    user_id: int,
    token_version: int,
    session_id: str,
    jti: str,
    now: datetime,
    expires_at: datetime,
) -> str:
    claims = {
        "sub": str(user_id),
        "tv": token_version,
        "sid": session_id,
        "jti": jti,
        "type": "refresh",
        "iat": now,
        "exp": expires_at,
    }
    return jwt.encode(claims, _jwt_secret(), algorithm=JWT_ALGORITHM)


def create_login_session(
    db: Session,
    user: User,
    *,
    device_info: str | None = None,
    ip_address: str | None = None,
) -> SessionTokens:
    now = datetime.now(timezone.utc)
    access_lifetime = get_access_token_lifetime()
    refresh_lifetime = get_refresh_token_lifetime()
    refresh_expires_at = now + refresh_lifetime

    session_id = str(uuid4())
    family_id = str(uuid4())
    jti = str(uuid4())
    refresh_token = _create_refresh_token(
        user.id,
        user.token_version,
        session_id,
        jti,
        now,
        refresh_expires_at,
    )
    access_token = create_access_token(
        user.id,
        user.token_version,
        session_id=session_id,
    )

    clean_device = (
        device_info.strip()[:255] if device_info and device_info.strip() else None
    )
    clean_ip = ip_address.strip()[:64] if ip_address and ip_address.strip() else None

    session = UserSession(
        id=session_id,
        user_id=user.id,
        token_family_id=family_id,
        device_info=clean_device,
        ip_address=clean_ip,
        created_at=now,
        last_used_at=now,
        expires_at=refresh_expires_at,
    )
    token_record = RefreshToken(
        session_id=session_id,
        user_id=user.id,
        jti=jti,
        token_hash=hash_refresh_token(refresh_token),
        created_at=now,
        expires_at=refresh_expires_at,
    )
    db.add(session)
    db.add(token_record)
    db.commit()

    return SessionTokens(
        access_token=access_token,
        refresh_token=refresh_token,
        expires_in=int(access_lifetime.total_seconds()),
        refresh_expires_in=int(refresh_lifetime.total_seconds()),
        session_id=session_id,
    )


def revoke_session_tokens(
    db: Session,
    session_id: str,
    *,
    reason: str,
    now: datetime | None = None,
) -> None:
    current_time = now or datetime.now(timezone.utc)
    db.execute(
        update(UserSession)
        .where(
            UserSession.id == session_id,
            UserSession.revoked_at.is_(None),
        )
        .values(revoked_at=current_time, revoked_reason=reason)
    )
    db.execute(
        update(RefreshToken)
        .where(
            RefreshToken.session_id == session_id,
            RefreshToken.revoked_at.is_(None),
        )
        .values(revoked_at=current_time)
    )


def revoke_all_user_sessions(
    db: Session,
    user_id: int,
    *,
    reason: str,
    now: datetime | None = None,
) -> None:
    current_time = now or datetime.now(timezone.utc)
    db.execute(
        update(UserSession)
        .where(
            UserSession.user_id == user_id,
            UserSession.revoked_at.is_(None),
        )
        .values(revoked_at=current_time, revoked_reason=reason)
    )
    db.execute(
        update(RefreshToken)
        .where(
            RefreshToken.user_id == user_id,
            RefreshToken.revoked_at.is_(None),
        )
        .values(revoked_at=current_time)
    )


def _rotate_refresh_token_tx(
    db: Session,
    raw_refresh_token: str,
    user_id: int,
    token_version: int,
    session_id: str,
    jti: str,
) -> SessionTokens:
    now = datetime.now(timezone.utc)
    token_hash = hash_refresh_token(raw_refresh_token)
    token_row = db.scalar(
        select(RefreshToken)
        .where(RefreshToken.token_hash == token_hash)
        .with_for_update()
    )
    if (
        token_row is None
        or token_row.jti != jti
        or token_row.session_id != session_id
        or token_row.user_id != user_id
    ):
        raise InvalidRefreshTokenError

    session = db.scalar(
        select(UserSession).where(UserSession.id == session_id).with_for_update()
    )
    user = db.get(User, user_id)
    if (
        session is None
        or user is None
        or not user.is_active
        or token_version != user.token_version
    ):
        raise InvalidRefreshTokenError

    if session.revoked_at is not None:
        raise InvalidRefreshTokenError

    if token_row.used_at is not None or token_row.revoked_at is not None:
        revoke_session_tokens(db, session.id, reason="token_reuse", now=now)
        db.commit()
        logger.warning(
            "Refresh token reuse detected for user_id=%s session_id=%s",
            user.id,
            session.id,
        )
        raise InvalidRefreshTokenError

    if _as_utc(token_row.expires_at) <= now or _as_utc(session.expires_at) <= now:
        raise InvalidRefreshTokenError

    # Atomic compare-and-set prevents concurrent requests from rotating twice.
    consumed = cast(
        CursorResult[Any],
        db.execute(
            update(RefreshToken)
            .where(
                RefreshToken.id == token_row.id,
                RefreshToken.used_at.is_(None),
                RefreshToken.revoked_at.is_(None),
            )
            .values(used_at=now, revoked_at=now)
        ),
    )
    if consumed.rowcount != 1:
        db.rollback()
        raise InvalidRefreshTokenError

    access_lifetime = get_access_token_lifetime()
    refresh_lifetime = get_refresh_token_lifetime()
    new_refresh_expires_at = now + refresh_lifetime
    new_jti = str(uuid4())
    new_refresh_token = _create_refresh_token(
        user.id,
        user.token_version,
        session.id,
        new_jti,
        now,
        new_refresh_expires_at,
    )
    new_token_row = RefreshToken(
        session_id=session.id,
        user_id=user.id,
        jti=new_jti,
        token_hash=hash_refresh_token(new_refresh_token),
        parent_token_id=token_row.id,
        created_at=now,
        expires_at=new_refresh_expires_at,
    )
    db.add(new_token_row)
    db.flush()

    token_row.replaced_by_token_id = new_token_row.id
    session.last_used_at = now
    session.expires_at = new_refresh_expires_at
    db.commit()

    access_token = create_access_token(
        user.id,
        user.token_version,
        session_id=session.id,
    )
    return SessionTokens(
        access_token=access_token,
        refresh_token=new_refresh_token,
        expires_in=int(access_lifetime.total_seconds()),
        refresh_expires_in=int(refresh_lifetime.total_seconds()),
        session_id=session.id,
    )


def rotate_refresh_token(db: Session, raw_refresh_token: str) -> SessionTokens:
    if not raw_refresh_token or not raw_refresh_token.strip():
        raise InvalidRefreshTokenError

    try:
        claims = jwt.decode(
            raw_refresh_token,
            _jwt_secret(),
            algorithms=[JWT_ALGORITHM],
        )
    except jwt.InvalidTokenError as exc:
        raise InvalidRefreshTokenError from exc

    if claims.get("type") != "refresh":
        raise InvalidRefreshTokenError

    subject = claims.get("sub")
    token_version = claims.get("tv")
    session_id = claims.get("sid")
    jti = claims.get("jti")
    if (
        not isinstance(subject, str)
        or not subject.isdecimal()
        or type(token_version) is not int
        or not isinstance(session_id, str)
        or not session_id
        or not isinstance(jti, str)
        or not jti
    ):
        raise InvalidRefreshTokenError

    user_id = int(subject)
    dialect_name = db.bind.dialect.name if db.bind is not None else ""
    if dialect_name == "sqlite":
        with _sqlite_rotation_lock:
            return _rotate_refresh_token_tx(
                db,
                raw_refresh_token,
                user_id,
                token_version,
                session_id,
                jti,
            )
    return _rotate_refresh_token_tx(
        db,
        raw_refresh_token,
        user_id,
        token_version,
        session_id,
        jti,
    )


def logout_current_session(
    db: Session,
    user: User,
    *,
    session_id: str | None = None,
    raw_refresh_token: str | None = None,
) -> None:
    now = datetime.now(timezone.utc)
    target_session_id = session_id

    if target_session_id is None and raw_refresh_token:
        token_hash = hash_refresh_token(raw_refresh_token)
        token_row = db.scalar(
            select(RefreshToken).where(
                RefreshToken.token_hash == token_hash,
                RefreshToken.user_id == user.id,
            )
        )
        if token_row is not None:
            target_session_id = token_row.session_id

    if target_session_id is not None:
        session = db.scalar(
            select(UserSession).where(
                UserSession.id == target_session_id,
                UserSession.user_id == user.id,
            )
        )
        if session is not None:
            revoke_session_tokens(db, session.id, reason="logout", now=now)
            db.commit()
            return

    # Legacy tokens without a session_id preserve global token_version invalidation.
    user.token_version += 1
    revoke_all_user_sessions(db, user.id, reason="logout", now=now)
    db.commit()


def list_active_sessions(db: Session, user_id: int) -> list[UserSession]:
    now = datetime.now(timezone.utc)
    return list(
        db.scalars(
            select(UserSession)
            .where(
                UserSession.user_id == user_id,
                UserSession.revoked_at.is_(None),
                UserSession.expires_at > now,
            )
            .order_by(UserSession.last_used_at.desc(), UserSession.created_at.desc())
        ).all()
    )


def revoke_user_session(
    db: Session,
    user_id: int,
    session_id: str,
) -> None:
    session = db.get(UserSession, session_id)
    if session is None:
        raise SessionNotFoundError
    if session.user_id != user_id:
        raise SessionAccessDeniedError
    revoke_session_tokens(db, session.id, reason="session_revoked")
    db.commit()


def authenticate_access_token(
    credentials: HTTPAuthorizationCredentials | None,
    db: Session,
) -> AuthenticatedContext:
    unauthorized = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid or expired access token",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise unauthorized

    try:
        claims = jwt.decode(
            credentials.credentials,
            _jwt_secret(),
            algorithms=[JWT_ALGORITHM],
        )
    except jwt.InvalidTokenError:
        raise unauthorized from None

    if claims.get("type") == "refresh":
        raise unauthorized

    subject = claims.get("sub")
    token_version = claims.get("tv", 0)
    session_id = claims.get("sid")
    if not isinstance(subject, str) or not subject.isdecimal():
        raise unauthorized
    if type(token_version) is not int:
        raise unauthorized
    if session_id is not None and (not isinstance(session_id, str) or not session_id):
        raise unauthorized

    user = db.get(User, int(subject))
    if user is None or not user.is_active or token_version != user.token_version:
        raise unauthorized

    if session_id is not None:
        now = datetime.now(timezone.utc)
        session = db.scalar(
            select(UserSession).where(
                UserSession.id == session_id,
                UserSession.user_id == user.id,
            )
        )
        if (
            session is None
            or session.revoked_at is not None
            or _as_utc(session.expires_at) <= now
        ):
            raise unauthorized

    return AuthenticatedContext(user=user, session_id=session_id)


def get_auth_context(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> AuthenticatedContext:
    return authenticate_access_token(credentials, db)


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    return authenticate_access_token(credentials, db).user


def get_admin_user(
    current_user: User = Depends(get_current_user),
) -> User:
    if not current_user.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Administrator access is required",
        )
    return current_user
