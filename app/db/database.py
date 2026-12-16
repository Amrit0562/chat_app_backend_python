from collections.abc import Generator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import settings


def _engine():
    url = settings.sqlalchemy_url()
    if url.startswith("sqlite"):
        return create_engine(url, connect_args={"check_same_thread": False})
    return create_engine(url, pool_pre_ping=True, pool_recycle=3600)


engine = _engine()
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def rebuild_legacy_direct_chats() -> None:
    """Drop chat tables left over from person-to-person threads.

    Those tables have no user owner column, so they cannot store one
    platform thread per user. Accounts are left in place.
    """
    import logging

    from sqlalchemy import inspect

    from app.models.chat import Conversation, ConversationMember, Message, MessageFile

    inspector = inspect(engine)
    if not inspector.has_table("conversations"):
        return
    columns = {column["name"] for column in inspector.get_columns("conversations")}
    if "user_id" in columns:
        return
    # message_files points at messages, so it has to go first or MySQL rejects the drop.
    MessageFile.__table__.drop(bind=engine, checkfirst=True)
    Message.__table__.drop(bind=engine, checkfirst=True)
    ConversationMember.__table__.drop(bind=engine, checkfirst=True)
    Conversation.__table__.drop(bind=engine, checkfirst=True)
    Base.metadata.create_all(bind=engine)
    logging.getLogger("uvicorn.error").warning(
        "Rebuilt chat tables so each user has one platform thread. Previous direct chats were removed."
    )


def ensure_message_delete_column() -> None:
    """Add soft-delete to messages that were created before files were stored."""
    from sqlalchemy import inspect, text

    inspector = inspect(engine)
    if not inspector.has_table("messages"):
        return
    columns = {column["name"] for column in inspector.get_columns("messages")}
    if "deleted_at" in columns:
        return
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE messages ADD COLUMN deleted_at DATETIME"))
