from fastapi import APIRouter, Depends, HTTPException
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import User
from app.schemas.auth import (
    AccessTokenResponse,
    TokenRefresh,
    TokenResponse,
    UserLogin,
    UserRegister,
    UserResponse,
)
from app.services.auth import (
    authenticate_user,
    create_access_token,
    create_refresh_token,
    get_current_user,
    register_user,
    verify_token,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.post("/register", response_model=UserResponse, status_code=201)
def register(payload: UserRegister, db: Session = Depends(get_db)):
    return register_user(db, payload)


def tokens_for(user: User):
    return TokenResponse(
        access_token=create_access_token(user.username),
        refresh_token=create_refresh_token(user.username),
    )


@router.post("/login", response_model=TokenResponse)
def login(payload: UserLogin, db: Session = Depends(get_db)):
    return tokens_for(authenticate_user(db, payload.username, payload.password))


@router.post("/token", response_model=TokenResponse)
def oauth_token(form: OAuth2PasswordRequestForm = Depends(), db: Session = Depends(get_db)):
    return tokens_for(authenticate_user(db, form.username, form.password))


@router.post("/refresh", response_model=AccessTokenResponse)
def refresh(payload: TokenRefresh, db: Session = Depends(get_db)):
    token = verify_token(payload.refresh_token, expected_scope="refresh")
    if token is None or not db.query(User).filter(User.username == token["sub"]).first():
        raise HTTPException(401, "Invalid or expired refresh token")
    return AccessTokenResponse(access_token=create_access_token(token["sub"]))


@router.get("/me", response_model=UserResponse)
def me(current_user: User = Depends(get_current_user)):
    return current_user
