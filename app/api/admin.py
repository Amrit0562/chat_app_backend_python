import logging

from fastapi import APIRouter, Depends, HTTPException, status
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
from app.schemas import AdminCreateUser, AdminMeta, AdminUserOut, RoleOption, RoleUpdateRequest, UserPublic
from app.services.accounts import add_user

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
    users = db.scalars(select(User).order_by(User.created_at.desc(), User.id.desc())).all()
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
