import logging

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.roles import UserRole
from app.core.security import hash_password
from app.models import User

logger = logging.getLogger("uvicorn.error")


def seed_super_admin(db: Session) -> None:
    existing = db.scalar(select(User.id).where(User.role == UserRole.SUPER_ADMIN.value))
    if existing is not None:
        return

    username = settings.super_admin_username.strip().lower()
    email = settings.super_admin_email.strip().lower()
    if not username or not email:
        logger.warning("Super admin was not created because the username or email is empty")
        return
    if len(settings.super_admin_password) < 8:
        logger.warning("Super admin was not created because the password must be at least 8 characters")
        return

    conflict = db.scalar(
        select(User.id).where(
            or_(
                func.lower(User.username) == username,
                func.lower(User.email) == email,
            )
        )
    )
    if conflict is not None:
        logger.warning("Super admin was not created because that username or email is already used")
        return

    db.add(
        User(
            username=username,
            email=email,
            display_name="Super Admin",
            password_hash=hash_password(settings.super_admin_password),
            role=UserRole.SUPER_ADMIN.value,
            is_active=True,
        )
    )
    db.commit()
    logger.info("Created super admin '%s'", username)
    if settings.super_admin_password == "ChangeMe123!":
        logger.warning("Super admin is using the default password. Change SUPER_ADMIN_PASSWORD.")
