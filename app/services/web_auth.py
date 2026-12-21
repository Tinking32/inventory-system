import secrets

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import User


def csrf_token(request: Request) -> str:
    if "csrf_token" not in request.session:
        request.session["csrf_token"] = secrets.token_urlsafe(32)
    return request.session["csrf_token"]


def template_context(request: Request):
    return {
        "csrf_token": csrf_token(request),
        "web_username": request.session.get("username"),
        "web_authenticated": bool(request.session.get("user_id")),
    }


def require_web_user(request: Request, db: Session = Depends(get_db)) -> User:
    user_id = request.session.get("user_id")
    user = db.get(User, user_id) if isinstance(user_id, int) else None
    if user is None:
        if request.method == "GET":
            raise HTTPException(303, headers={"Location": "/login"})
        raise HTTPException(401, "Please sign in before changing inventory")
    return user


async def verify_csrf(request: Request):
    form = await request.form()
    expected = request.session.get("csrf_token")
    submitted = form.get("csrf_token")
    if (
        not isinstance(expected, str)
        or not isinstance(submitted, str)
        or not secrets.compare_digest(expected.encode("utf-8"), submitted.encode("utf-8"))
    ):
        raise HTTPException(403, "Invalid or missing CSRF token; reload the form")


async def require_form_user(request: Request, user: User = Depends(require_web_user)) -> User:
    await verify_csrf(request)
    return user


def establish_session(request: Request, user: User):
    request.session.clear()
    request.session.update(
        user_id=user.id, username=user.username, csrf_token=secrets.token_urlsafe(32)
    )


def inventory_reader(request: Request, db: Session = Depends(get_db)) -> User:
    """Read-only questions accept either a web session or a real Bearer token."""
    authorization = request.headers.get("authorization")
    if authorization:
        from app.services.auth import get_current_user

        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not token:
            raise HTTPException(401, "Invalid access token")
        return get_current_user(token, db)
    return require_web_user(request, db)
