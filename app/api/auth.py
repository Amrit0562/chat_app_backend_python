import logging

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.deps import get_current_user
from app.core.roles import UserRole
from app.core.security import create_access_token
from app.db.database import get_db
from app.models import User
from app.schemas import FairleadSession, LoginRequest, RegisterRequest, TokenResponse, UserPublic
from app.services.accounts import add_user, authenticate
from app.services.fairlead import FairleadError, issue_user_token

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


@router.post("/fairlead-token", response_model=FairleadSession, summary="Issue a Fairlead user token")
def fairlead_token(user: User = Depends(get_current_user)) -> FairleadSession:
    if not settings.fairlead_server_key or not settings.fairlead_url:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Fairlead is not configured.")
    try:
        issued = issue_user_token(user)
    except FairleadError as error:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(error)) from error
    if issued is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Fairlead is not configured.")
    return FairleadSession(token=issued["token"], expires_at=issued["expires_at"])
