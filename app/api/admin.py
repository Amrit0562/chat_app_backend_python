import logging

from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.deps import require_admin, require_fairlead_chat, require_full_access
from app.core.roles import (
    FULL_ACCESS_ROLES,
    ROLE_LABELS,
    ROLE_ORDER,
    UserRole,
    assignable_role_values,
    can_edit_target,
    role_change_error,
    role_grant_error,
)
from app.db.database import get_db
from app.models import User
from app.schemas import (
    AdminCreateUser,
    AdminMeta,
    AdminUserOut,
    ChatInboxItem,
    ChatWidgetOut,
    RoleOption,
    RoleUpdateRequest,
    UserPublic,
)
from app.schemas.chat import EditMessageRequest, ForwardMessageOut, ForwardMessageRequest
from app.services.accounts import add_user
from app.services.chats import (
    delete_panel_message,
    edit_panel_message,
    ensure_user_thread,
    forward_panel_message,
    list_inbox,
)
from app.services.fairlead import FairleadError, sync_support_channel, widget_settings

logger = logging.getLogger("uvicorn.error")
router = APIRouter(prefix="/api/admin", tags=["admin"])


def to_admin_user(actor: User, target: User) -> AdminUserOut:
    public = UserPublic.model_validate(target)
    return AdminUserOut(
        **public.model_dump(),
        can_change_role=can_edit_target(actor.role, target.role, actor.id == target.id),
    )


@router.get("/meta", response_model=AdminMeta, summary="Roles the signed-in admin can assign")
def admin_meta(actor: User = Depends(require_admin)) -> AdminMeta:
    return AdminMeta(
        full_backend_access=actor.role in FULL_ACCESS_ROLES,
        assignable_roles=[
            RoleOption(value=value, label=ROLE_LABELS[UserRole(value)])
            for value in assignable_role_values(actor.role)
        ],
        roles=[RoleOption(value=role.value, label=ROLE_LABELS[role]) for role in ROLE_ORDER],
    )


@router.get("/users", response_model=list[AdminUserOut], summary="List users")
def list_users(
    actor: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> list[AdminUserOut]:
    query = select(User).order_by(User.created_at.desc(), User.id.desc())
    if actor.role == UserRole.SUB_ADMIN.value:
        query = query.where(User.role == UserRole.USER.value)
    users = db.scalars(query).all()
    return [to_admin_user(actor, user) for user in users]


@router.post(
    "/users",
    response_model=AdminUserOut,
    status_code=status.HTTP_201_CREATED,
    summary="Create a user",
)
def create_user(
    body: AdminCreateUser,
    actor: User = Depends(require_full_access),
    db: Session = Depends(get_db),
) -> AdminUserOut:
    error = role_grant_error(actor.role, body.role.value)
    if error:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=error)
    user = add_user(
        db,
        username=body.username,
        email=str(body.email),
        password=body.password,
        display_name=body.display_name,
        role=body.role.value,
    )
    logger.info("%s created user %s with role %s", actor.username, user.username, user.role)
    return to_admin_user(actor, user)


@router.patch("/users/{user_id}/role", response_model=AdminUserOut, summary="Change a user's role")
def update_role(
    user_id: int,
    body: RoleUpdateRequest,
    actor: User = Depends(require_full_access),
    db: Session = Depends(get_db),
) -> AdminUserOut:
    target = db.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    error = role_change_error(actor.role, target.role, body.role.value, actor.id == target.id)
    if error:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=error)

    if target.role == UserRole.SUPER_ADMIN.value and body.role != UserRole.SUPER_ADMIN:
        other_supers = db.scalar(
            select(func.count())
            .select_from(User)
            .where(User.role == UserRole.SUPER_ADMIN.value, User.id != target.id)
        )
        if not other_supers:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="At least one Super Admin must remain",
            )

    previous = target.role
    target.role = body.role.value
    db.commit()
    db.refresh(target)
    logger.info(
        "%s changed user %s role from %s to %s",
        actor.username,
        target.username,
        previous,
        target.role,
    )
    return to_admin_user(actor, target)


@router.get("/inbox", response_model=list[ChatInboxItem], summary="User chats with a preview and unread count")
def inbox(
    actor: User = Depends(require_admin),
    db: Session = Depends(get_db),
    _fairlead: None = Depends(require_fairlead_chat),
) -> list[ChatInboxItem]:
    if actor.role != UserRole.SUB_ADMIN.value:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only a sub admin can open the chat inbox")
    return list_inbox(db, actor)


@router.get("/chat-widget", response_model=ChatWidgetOut, summary="Fairlead chat panel for one user")
def chat_widget(
    user_id: int = Query(ge=1),
    actor: User = Depends(require_admin),
    db: Session = Depends(get_db),
    _fairlead: None = Depends(require_fairlead_chat),
) -> ChatWidgetOut:
    if actor.role != UserRole.SUB_ADMIN.value:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only a sub admin can open a user chat")
    target = db.get(User, user_id)
    if target is None or target.role != UserRole.USER.value:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    embed = widget_settings()
    if embed is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Fairlead chat UI is not configured.")
    conversation = ensure_user_thread(db, target)
    sub_admins = list(
        db.scalars(
            select(User)
            .where(User.role == UserRole.SUB_ADMIN.value, User.is_active.is_(True))
            .order_by(User.id)
        ).all()
    )
    try:
        channel_id = sync_support_channel(db, conversation, target, sub_admins)
    except FairleadError as error:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(error)) from error
    if channel_id is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Fairlead is not configured.")
    db.commit()
    return ChatWidgetOut(channel_id=channel_id, **embed)


def _require_sub_admin(actor: User) -> None:
    if actor.role != UserRole.SUB_ADMIN.value:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only a sub admin can change chat messages")


@router.patch(
    "/chat-messages/{reference}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Edit a text message from the chat panel",
)
def edit_chat_message(
    body: EditMessageRequest,
    reference: str = Path(min_length=1, max_length=64),
    actor: User = Depends(require_admin),
    db: Session = Depends(get_db),
    _fairlead: None = Depends(require_fairlead_chat),
) -> None:
    _require_sub_admin(actor)
    edit_panel_message(db, actor, reference, body.text)


@router.delete(
    "/chat-messages/{reference}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a message for everyone from the chat panel",
)
def delete_chat_message(
    reference: str = Path(min_length=1, max_length=64),
    actor: User = Depends(require_admin),
    db: Session = Depends(get_db),
    _fairlead: None = Depends(require_fairlead_chat),
) -> None:
    _require_sub_admin(actor)
    delete_panel_message(db, actor, reference)


@router.post(
    "/chat-messages/{reference}/forward",
    response_model=ForwardMessageOut,
    summary="Forward a message, including photos, videos, and files, to other users",
)
def forward_chat_message(
    body: ForwardMessageRequest,
    reference: str = Path(min_length=1, max_length=64),
    actor: User = Depends(require_admin),
    db: Session = Depends(get_db),
    _fairlead: None = Depends(require_fairlead_chat),
) -> ForwardMessageOut:
    _require_sub_admin(actor)
    return ForwardMessageOut(forwarded=forward_panel_message(db, actor, reference, body.user_ids))
