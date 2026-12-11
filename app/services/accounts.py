from fastapi import HTTPException, status
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.security import hash_password, verify_password
from app.models import User


def get_by_login(db: Session, login: str) -> User | None:
    key = login.strip().lower()
    return db.scalar(
        select(User).where(
            or_(
                func.lower(User.username) == key,
                func.lower(User.email) == key,
            )
        )
    )


def add_user(
    db: Session,
    *,
    username: str,
    email: str,
    password: str,
    display_name: str | None,
    role: str,
) -> User:
    typed_username = username.strip()
    stored_username = typed_username.lower()
    stored_email = email.strip().lower()
    visible_name = (display_name or "").strip() or typed_username

    if db.scalar(select(User.id).where(func.lower(User.username) == stored_username)) is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Username is already taken")
    if db.scalar(select(User.id).where(func.lower(User.email) == stored_email)) is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Email is already taken")

    user = User(
        username=stored_username,
        email=stored_email,
        display_name=visible_name,
        password_hash=hash_password(password),
        role=role,
        is_active=True,
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Username or email is already taken",
        )
    db.refresh(user)
    return user


def authenticate(db: Session, login: str, password: str) -> User:
    user = get_by_login(db, login)
    if user is None or not verify_password(password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password",
        )
    if not user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="This account is disabled")
    return user
