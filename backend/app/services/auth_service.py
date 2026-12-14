import os
import re
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from email_validator import validate_email
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..database import get_db
from ..models import User
from ..schemas import LoginRequest, UserRegistration

JWT_ALGORITHM = "HS256"
ACCESS_TOKEN_LIFETIME = timedelta(minutes=30)
bearer_scheme = HTTPBearer(auto_error=False)
password_hasher = PasswordHasher()
USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9_]{3,20}$")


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


def _jwt_secret() -> str:
    secret = os.getenv("JWT_SECRET_KEY")
    if not secret or len(secret.encode("utf-8")) < 32:
        raise RuntimeError("JWT_SECRET_KEY must be set to at least 32 characters in backend/.env")
    return secret


def hash_password(password: str) -> str:
    return password_hasher.hash(password)


def verify_password(password: str, hashed_password: str) -> bool:
    if hashed_password.startswith("$argon2"):
        try:
            return password_hasher.verify(hashed_password, password)
        except (VerifyMismatchError, InvalidHashError):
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
    except (InvalidHashError, ValueError):
        return True


def register_user(db: Session, data: UserRegistration) -> User:
    username = data.username.strip()
    email = str(data.email).lower()
    existing_username = db.scalar(
        select(User.id).where(func.lower(User.username) == username.lower())
    )
    if existing_username is not None:
        raise DuplicateUsernameError
    existing_email = db.scalar(
        select(User.id).where(func.lower(User.email) == email)
    )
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
    return db.scalar(
        select(User.id).where(func.lower(User.username) == username.lower())
    ) is None


def email_available(db: Session, email: str) -> bool:
    normalized = email.strip().lower()
    try:
        validate_email(normalized)
    except ValueError as exc:
        raise ValueError("Enter a valid email address") from exc
    return db.scalar(
        select(User.id).where(func.lower(User.email) == normalized)
    ) is None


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


def create_access_token(user_id: int, token_version: int = 0) -> str:
    now = datetime.now(timezone.utc)
    claims = {
        "sub": str(user_id),
        "tv": token_version,
        "iat": now,
        "exp": now + ACCESS_TOKEN_LIFETIME,
    }
    return jwt.encode(claims, _jwt_secret(), algorithm=JWT_ALGORITHM)


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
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

    subject = claims.get("sub")
    token_version = claims.get("tv", 0)
    if not isinstance(subject, str) or not subject.isdecimal():
        raise unauthorized
    if not isinstance(token_version, int):
        raise unauthorized

    user = db.get(User, int(subject))
    if (
        user is None
        or not user.is_active
        or token_version != user.token_version
    ):
        raise unauthorized
    return user


def get_admin_user(
    current_user: User = Depends(get_current_user),
) -> User:
    if not current_user.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Administrator access is required",
        )
    return current_user
