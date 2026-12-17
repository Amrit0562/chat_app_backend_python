import logging

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.deps import require_admin, require_full_access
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
    AssignmentUpdateRequest,
    ChatWidgetOut,
    RoleOption,
    RoleUpdateRequest,
    UserPublic,
)
from app.services.accounts import add_user
from app.services.chats import ensure_user_thread
from app.services.fairlead import FairleadError, sync_support_channel, widget_settings

logger = logging.getLogger("uvicorn.error")
router = APIRouter(prefix="/api/admin", tags=["admin"])


def to_admin_user(actor: User, target: User) -> AdminUserOut:
    public = UserPublic.model_validate(target)
    return AdminUserOut(
        **public.model_dump(),
        can_change_role=can_edit_target(actor.role, target.role, actor.id == target.id),
        assigned_sub_admin_id=target.assigned_sub_admin_id,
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
        query = query.where(
            User.role == UserRole.USER.value,
            User.assigned_sub_admin_id == actor.id,
        )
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
    if previous == UserRole.SUB_ADMIN.value and target.role != UserRole.SUB_ADMIN.value:
        _release_sub_admin(db, target)
    elif previous == UserRole.USER.value and target.role != UserRole.USER.value:
        _clear_user_assignment(db, target)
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


@router.patch(
    "/users/{user_id}/assignment",
    response_model=AdminUserOut,
    summary="Assign a chat user to one sub admin",
)
def update_assignment(
    user_id: int,
    body: AssignmentUpdateRequest,
    actor: User = Depends(require_full_access),
    db: Session = Depends(get_db),
) -> AdminUserOut:
    target = db.get(User, user_id)
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    if target.role != UserRole.USER.value:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Only a chat user can be assigned to a sub admin")

    sub_admin: User | None = None
    if body.sub_admin_id is not None:
        sub_admin = db.get(User, body.sub_admin_id)
        if sub_admin is None or not sub_admin.is_active or sub_admin.role != UserRole.SUB_ADMIN.value:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Choose an active sub admin")

    conversation = ensure_user_thread(db, target)
    previous_id = target.assigned_sub_admin_id
    try:
        sync_support_channel(db, conversation, target, sub_admin, previous_id)
    except FairleadError as error:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(error)) from error
    target.assigned_sub_admin_id = None if sub_admin is None else sub_admin.id
    db.commit()
    db.refresh(target)
    logger.info(
        "%s assigned user %s to sub admin %s",
        actor.username,
        target.username,
        sub_admin.username if sub_admin is not None else "nobody",
    )
    return to_admin_user(actor, target)


@router.get("/chat-widget", response_model=ChatWidgetOut, summary="Fairlead chat panel for one assigned user")
def chat_widget(
    user_id: int = Query(ge=1),
    actor: User = Depends(require_admin),
    db: Session = Depends(get_db),
) -> ChatWidgetOut:
    if actor.role != UserRole.SUB_ADMIN.value:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only a sub admin can open a user chat")
    target = db.get(User, user_id)
    if target is None or target.role != UserRole.USER.value or target.assigned_sub_admin_id != actor.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    settings = widget_settings()
    if settings is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Fairlead chat UI is not configured.")
    conversation = ensure_user_thread(db, target)
    try:
        channel_id = sync_support_channel(db, conversation, target, actor, None)
    except FairleadError as error:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(error)) from error
    if channel_id is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Fairlead is not configured.")
    db.commit()
    return ChatWidgetOut(channel_id=channel_id, **settings)


def _release_sub_admin(db: Session, sub_admin: User) -> None:
    people = list(db.scalars(select(User).where(User.assigned_sub_admin_id == sub_admin.id)).all())
    for person in people:
        conversation = ensure_user_thread(db, person)
        try:
            sync_support_channel(db, conversation, person, None, sub_admin.id)
        except FairleadError:
            logger.warning("Could not remove %s from the Fairlead channel for user %s", sub_admin.username, person.username)
        person.assigned_sub_admin_id = None


def _clear_user_assignment(db: Session, user: User) -> None:
    previous_id = user.assigned_sub_admin_id
    if previous_id is None:
        return
    conversation = ensure_user_thread(db, user)
    try:
        sync_support_channel(db, conversation, user, None, previous_id)
    except FairleadError:
        logger.warning("Could not remove the sub admin from the Fairlead channel for user %s", user.username)
    user.assigned_sub_admin_id = None
