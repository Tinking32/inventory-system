from datetime import datetime, timedelta, timezone

import bcrypt
import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from jwt import InvalidTokenError
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.models import User

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/auth/token")


# ---- Password hashing ----


def hash_password(password: str) -> str:
    if len(password.encode("utf-8")) > 72:
        raise ValueError("Password must be at most 72 UTF-8 bytes")
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_password(plain: str, hashed: str) -> bool:
    try:
        # Retain verification of legacy bcrypt hashes, including its historical
        # 72-byte truncation. Registration rejects new oversized passwords.
        return bcrypt.checkpw(plain.encode("utf-8")[:72], hashed.encode("utf-8"))
    except ValueError:
        return False


# ---- Token creation / verification ----


def _create_token(data: dict, expires_delta: timedelta) -> str:
    to_encode = data.copy()
    to_encode.update({"exp": datetime.now(timezone.utc) + expires_delta})
    return jwt.encode(to_encode, settings.secret_key, algorithm=settings.algorithm)


def create_access_token(username: str) -> str:
    return _create_token(
        {"sub": username, "scope": "access"},
        timedelta(minutes=settings.access_token_expire_minutes),
    )


def create_refresh_token(username: str) -> str:
    return _create_token(
        {"sub": username, "scope": "refresh"},
        timedelta(days=settings.refresh_token_expire_days),
    )


def verify_token(token: str, expected_scope: str) -> dict | None:
    try:
        payload = jwt.decode(
            token,
            settings.secret_key,
            algorithms=[settings.algorithm],
            options={"require": ["exp", "sub", "scope"]},
        )
        if (
            payload.get("scope") != expected_scope
            or not isinstance(payload.get("sub"), str)
            or not payload["sub"]
        ):
            return None
        return payload
    except (InvalidTokenError, TypeError, ValueError):
        return None


# ---- Current user dependency ----


def get_current_user(token: str = Depends(oauth2_scheme), db: Session = Depends(get_db)) -> User:
    """FastAPI dependency — extracts the authenticated user from the Bearer token."""
    payload = verify_token(token, expected_scope="access")
    if payload is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired access token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    username = payload.get("sub")
    user = db.query(User).filter(User.username == username).first()
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found",
        )
    return user


def authenticate_user(db: Session, username: str, password: str) -> User:
    user = db.query(User).filter(User.username == username.strip()).first()
    if user is None or not verify_password(password, user.hashed_password):
        raise HTTPException(401, "Invalid username or password")
    return user


def register_user(db: Session, payload) -> User:
    from sqlalchemy.exc import IntegrityError

    if db.query(User).filter(User.username == payload.username).first():
        raise HTTPException(409, "Username already registered")
    user = User(username=payload.username, hashed_password=hash_password(payload.password))
    db.add(user)
    try:
        db.flush()
        from app.services.inventory import provision_first_user

        provision_first_user(db, user)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "Username already registered") from exc
    db.refresh(user)
    return user
