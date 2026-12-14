import logging

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.core.roles import UserRole
from app.core.security import hash_password
from app.models import User

logger = logging.getLogger("uvicorn.error")

SUPER_ADMIN_USERNAME = "superadmin"
SUPER_ADMIN_EMAIL = "superadmin@example.com"
SUPER_ADMIN_PASSWORD = "ChangeMe123!"


def seed_super_admin(db: Session) -> None:
    existing = db.scalar(select(User.id).where(User.role == UserRole.SUPER_ADMIN.value))
    if existing is not None:
        return

    username = SUPER_ADMIN_USERNAME.strip().lower()
    email = SUPER_ADMIN_EMAIL.strip().lower()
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
            password_hash=hash_password(SUPER_ADMIN_PASSWORD),
            role=UserRole.SUPER_ADMIN.value,
            is_active=True,
        )
    )
    db.commit()
    logger.info("Created super admin '%s'", username)
    logger.warning("Super admin is using the default password from the seed file.")
