import logging

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.deps import get_current_user, require_fairlead_chat
from app.core.roles import UserRole
from app.core.security import create_access_token, read_user_id
from app.db.database import get_db
from app.models import User
from app.schemas import FairleadSession, LoginRequest, RegisterRequest, TokenResponse, UserPublic
from app.services.accounts import add_user, authenticate
from app.services.fairlead import FairleadError, fairlead_chat_ready, issue_user_token

CHAT_SESSION_COOKIE = "chat_session"

logger = logging.getLogger("uvicorn.error")

router = APIRouter(prefix="/api/auth", tags=["auth"])


def _fairlead_session(user: User) -> FairleadSession | None:
    try:
        issued = issue_user_token(user)
    except FairleadError:
        logger.warning("Fairlead did not issue a token for user %s", user.id)
        return None
    if issued is None:
        return None
    return FairleadSession(token=issued["token"], expires_at=issued["expires_at"])


def _token_response(user: User) -> TokenResponse:
    return TokenResponse(
        access_token=create_access_token(user.id),
        token_type="bearer",
        expires_in=settings.access_token_expire_minutes * 60,
        user=UserPublic.model_validate(user),
        fairlead=_fairlead_session(user),
    )


@router.post(
    "/register",
    response_model=TokenResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a chat user",
)
def register(body: RegisterRequest, db: Session = Depends(get_db)) -> TokenResponse:
    user = add_user(
        db,
        username=body.username,
        email=str(body.email),
        password=body.password,
        display_name=body.display_name,
        role=UserRole.USER.value,
    )
    return _token_response(user)


@router.post("/login", response_model=TokenResponse, summary="Log in")
def login(body: LoginRequest, db: Session = Depends(get_db)) -> TokenResponse:
    user = authenticate(db, body.username, body.password)
    return _token_response(user)


@router.get("/me", response_model=UserPublic, summary="Current user")
def me(user: User = Depends(get_current_user)) -> User:
    return user


@router.get(
    "/fairlead-widget-token",
    response_model=FairleadSession,
    summary="Issue the token Fairlead's chat panel requests",
)
def fairlead_widget_token(
    request: Request,
    db: Session = Depends(get_db),
    _fairlead: None = Depends(require_fairlead_chat),
) -> FairleadSession:
    user = _user_for_widget(request, db)
    if user.role != UserRole.SUB_ADMIN.value:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only a sub admin can open the chat panel.")
    return _require_fairlead_session(user)


@router.post("/fairlead-token", response_model=FairleadSession, summary="Issue a Fairlead user token")
def fairlead_token(
    user: User = Depends(get_current_user),
    _fairlead: None = Depends(require_fairlead_chat),
) -> FairleadSession:
    return _require_fairlead_session(user)


def _require_fairlead_session(user: User) -> FairleadSession:
    if not fairlead_chat_ready():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Chat is unavailable because Fairlead is not configured.",
        )
    try:
        issued = issue_user_token(user)
    except FairleadError as error:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(error)) from error
    if issued is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Fairlead is not configured.")
    return FairleadSession(token=issued["token"], expires_at=issued["expires_at"])


def _user_for_widget(request: Request, db: Session) -> User:
    raw = request.cookies.get(CHAT_SESSION_COOKIE)
    header = request.headers.get("authorization")
    if header is not None and header.lower().startswith("bearer "):
        raw = header.split(" ", 1)[1].strip()
    user_id = read_user_id(raw) if raw else None
    user = db.get(User, user_id) if user_id is not None else None
    if user is None or not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user
