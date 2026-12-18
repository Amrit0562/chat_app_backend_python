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


def rename_messaging_tables() -> None:
    """Move tables that were created under the messaging vendor's name.

    Startup used to call them fairlead_*. The rows belong to this app.
    """
    from sqlalchemy import inspect, text

    renames = (
        ("fairlead_events", "delivery_events"),
        ("fairlead_channels", "channels"),
        ("fairlead_messages", "channel_messages"),
        ("fairlead_members", "channel_members"),
        ("fairlead_uploads", "media_uploads"),
    )
    inspector = inspect(engine)
    existing = set(inspector.get_table_names())
    with engine.begin() as connection:
        for old, new in renames:
            if old in existing and new not in existing:
                connection.execute(text(f"ALTER TABLE {old} RENAME TO {new}"))
        if engine.dialect.name == "mysql":
            index = connection.execute(
                text(
                    "SELECT COUNT(*) FROM information_schema.statistics "
                    "WHERE table_schema = DATABASE() AND table_name = 'channel_members' "
                    "AND index_name = 'uq_fairlead_member'"
                )
            ).scalar()
            if index:
                connection.execute(
                    text("ALTER TABLE channel_members RENAME INDEX uq_fairlead_member TO uq_channel_member")
                )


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


def ensure_support_assignment_columns() -> None:
    """Add the sub-admin assignment and the Fairlead channel id on databases created earlier."""
    from sqlalchemy import inspect, text

    inspector = inspect(engine)
    with engine.begin() as connection:
        if inspector.has_table("users"):
            columns = {column["name"] for column in inspector.get_columns("users")}
            if "assigned_sub_admin_id" not in columns:
                connection.execute(text("ALTER TABLE users ADD COLUMN assigned_sub_admin_id INTEGER"))
        if inspector.has_table("conversations"):
            columns = {column["name"] for column in inspector.get_columns("conversations")}
            if "fairlead_channel_id" not in columns:
                connection.execute(text("ALTER TABLE conversations ADD COLUMN fairlead_channel_id VARCHAR(64)"))
        if inspector.has_table("messages"):
            columns = {column["name"] for column in inspector.get_columns("messages")}
            if "fairlead_id" not in columns:
                connection.execute(text("ALTER TABLE messages ADD COLUMN fairlead_id VARCHAR(64)"))


def ensure_read_timestamp_column() -> None:
    """Remember when a member last opened the thread, so a sent message can become seen."""
    from sqlalchemy import inspect, text

    inspector = inspect(engine)
    if not inspector.has_table("conversation_members"):
        return
    columns = {column["name"] for column in inspector.get_columns("conversation_members")}
    if "last_read_at" in columns:
        return
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE conversation_members ADD COLUMN last_read_at DATETIME"))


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
