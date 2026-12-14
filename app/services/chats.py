from datetime import datetime, timezone

from fastapi import HTTPException, status
from sqlalchemy import and_, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.core.roles import DASHBOARD_ROLES, UserRole
from app.models.chat import Conversation, ConversationMember, Message
from app.models.user import User
from app.schemas.chat import ConversationOut, MessageOut, MessagePage

PLATFORM_NAME = "Platform Admin"
PLATFORM_SUBTITLE = "Support"
PLATFORM_COLOR = "#0F766E"

PALETTE = (
    "#0F766E",
    "#1D4ED8",
    "#B45309",
    "#7C3AED",
    "#BE123C",
    "#0369A1",
    "#15803D",
    "#C2410C",
)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def initials_for(name: str) -> str:
    parts = [part for part in name.strip().split() if part]
    if not parts:
        return "?"
    if len(parts) == 1:
        return parts[0][:2].upper()
    return (parts[0][0] + parts[1][0]).upper()


def avatar_color(seed: int) -> str:
    return PALETTE[seed % len(PALETTE)]


def _is_staff(user: User) -> bool:
    return user.role in DASHBOARD_ROLES


def _sender_name(message: Message, actor: User) -> str:
    if actor.role == UserRole.USER.value and message.sender_id != actor.id:
        return PLATFORM_NAME
    if message.sender_id == actor.id:
        return actor.display_name
    if message.sender is not None:
        return message.sender.display_name
    return PLATFORM_NAME


def to_message(message: Message, actor: User) -> MessageOut:
    return MessageOut(
        id=message.id,
        text=message.text,
        is_mine=message.sender_id == actor.id,
        sent_at=message.created_at,
        sender_name=_sender_name(message, actor),
    )


def _title(conversation: Conversation, actor: User) -> str:
    if actor.role == UserRole.USER.value:
        return PLATFORM_NAME
    if conversation.user is not None:
        return conversation.user.display_name
    return "User"


def _subtitle(conversation: Conversation, actor: User) -> str:
    if actor.role == UserRole.USER.value:
        return PLATFORM_SUBTITLE
    if conversation.user is not None:
        return f"@{conversation.user.username}"
    return ""


def _color(conversation: Conversation, actor: User) -> str:
    if actor.role == UserRole.USER.value:
        return PLATFORM_COLOR
    return avatar_color(conversation.user_id)


def present(
    conversation: Conversation,
    actor: User,
    latest: Message | None,
    unread: int,
) -> ConversationOut:
    title = _title(conversation, actor)
    return ConversationOut(
        id=conversation.id,
        title=title,
        initials=initials_for(title),
        color=_color(conversation, actor),
        subtitle=_subtitle(conversation, actor),
        unread=unread,
        latest=to_message(latest, actor) if latest is not None else None,
    )


def _load_conversation(db: Session, conversation_id: int) -> Conversation:
    conversation = db.scalar(
        select(Conversation)
        .where(Conversation.id == conversation_id)
        .options(
            selectinload(Conversation.user),
            selectinload(Conversation.members),
        )
    )
    if conversation is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Chat not found")
    return conversation


def _require_visible(db: Session, actor: User, conversation_id: int) -> Conversation:
    conversation = _load_conversation(db, conversation_id)
    if actor.role == UserRole.USER.value and conversation.user_id == actor.id:
        return conversation
    if _is_staff(actor) and conversation.user is not None and conversation.user.role == UserRole.USER.value:
        return conversation
    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Chat not found")


def _latest_message(db: Session, conversation_id: int) -> Message | None:
    return db.scalar(
        select(Message)
        .where(Message.conversation_id == conversation_id)
        .options(selectinload(Message.sender))
        .order_by(Message.id.desc())
        .limit(1)
    )


def _latest_by_conversation(db: Session, conversation_ids: list[int]) -> dict[int, Message]:
    if not conversation_ids:
        return {}
    latest_ids = {
        conversation_id: message_id
        for conversation_id, message_id in db.execute(
            select(Message.conversation_id, func.max(Message.id))
            .where(Message.conversation_id.in_(conversation_ids))
            .group_by(Message.conversation_id)
        ).all()
    }
    if not latest_ids:
        return {}
    messages = db.scalars(
        select(Message).where(Message.id.in_(latest_ids.values())).options(selectinload(Message.sender))
    ).all()
    return {message.conversation_id: message for message in messages}


def _unread_by_conversation(db: Session, actor_id: int, conversation_ids: list[int]) -> dict[int, int]:
    if not conversation_ids:
        return {}
    rows = db.execute(
        select(Message.conversation_id, func.count())
        .outerjoin(
            ConversationMember,
            and_(
                ConversationMember.conversation_id == Message.conversation_id,
                ConversationMember.user_id == actor_id,
            ),
        )
        .where(
            Message.conversation_id.in_(conversation_ids),
            Message.sender_id != actor_id,
            Message.id > func.coalesce(ConversationMember.last_read_message_id, 0),
        )
        .group_by(Message.conversation_id)
    ).all()
    return {conversation_id: int(count) for conversation_id, count in rows}


def _read_cursor(conversation: Conversation, actor_id: int) -> ConversationMember | None:
    return next((member for member in conversation.members if member.user_id == actor_id), None)


def _mark_read_through(db: Session, conversation: Conversation, actor_id: int, message_id: int | None) -> None:
    if message_id is None:
        return
    member = _read_cursor(conversation, actor_id)
    if member is None:
        member = ConversationMember(
            conversation_id=conversation.id,
            user_id=actor_id,
            last_read_message_id=message_id,
            joined_at=_utcnow(),
        )
        conversation.members.append(member)
        db.add(member)
        return
    if (member.last_read_message_id or 0) < message_id:
        member.last_read_message_id = message_id


def ensure_user_thread(db: Session, user: User) -> Conversation:
    existing = db.scalar(select(Conversation.id).where(Conversation.user_id == user.id))
    if existing is not None:
        return _load_conversation(db, existing)

    now = _utcnow()
    conversation = Conversation(user_id=user.id, created_at=now, updated_at=now)
    db.add(conversation)
    try:
        db.flush()
        db.add(
            ConversationMember(
                conversation_id=conversation.id,
                user_id=user.id,
                joined_at=now,
            )
        )
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.scalar(select(Conversation.id).where(Conversation.user_id == user.id))
        if existing is None:
            raise
        return _load_conversation(db, existing)
    return _load_conversation(db, conversation.id)


def _matches(item: ConversationOut, term: str) -> bool:
    if term in item.title.lower() or term in item.subtitle.lower():
        return True
    return item.latest is not None and term in item.latest.text.lower()


def list_conversations(db: Session, actor: User, query: str | None) -> list[ConversationOut]:
    if actor.role == UserRole.USER.value:
        conversations = [ensure_user_thread(db, actor)]
    elif _is_staff(actor):
        has_message = select(Message.id).where(Message.conversation_id == Conversation.id).exists()
        conversations = list(
            db.scalars(
                select(Conversation)
                .join(User, User.id == Conversation.user_id)
                .where(User.role == UserRole.USER.value, has_message)
                .options(selectinload(Conversation.user), selectinload(Conversation.members))
            ).unique().all()
        )
    else:
        return []

    ids = [conversation.id for conversation in conversations]
    latest_by_conversation = _latest_by_conversation(db, ids)
    unread_by_conversation = _unread_by_conversation(db, actor.id, ids)
    items = [
        present(
            conversation,
            actor,
            latest_by_conversation.get(conversation.id),
            unread_by_conversation.get(conversation.id, 0),
        )
        for conversation in conversations
    ]

    def sort_key(item: ConversationOut) -> datetime:
        source = next(conversation for conversation in conversations if conversation.id == item.id)
        message = latest_by_conversation.get(source.id)
        if message is not None:
            return _aware(message.created_at)
        return _aware(source.updated_at)

    items.sort(key=sort_key, reverse=True)
    term = (query or "").strip().lower()
    if not term:
        return items
    return [item for item in items if _matches(item, term)]


def get_conversation(db: Session, actor: User, conversation_id: int) -> ConversationOut:
    conversation = _require_visible(db, actor, conversation_id)
    return present(
        conversation,
        actor,
        _latest_message(db, conversation.id),
        _unread_by_conversation(db, actor.id, [conversation.id]).get(conversation.id, 0),
    )


def list_messages(
    db: Session,
    actor: User,
    conversation_id: int,
    *,
    before: int | None,
    limit: int,
) -> MessagePage:
    _require_visible(db, actor, conversation_id)
    stmt = (
        select(Message)
        .where(Message.conversation_id == conversation_id)
        .options(selectinload(Message.sender))
        .order_by(Message.id.desc())
        .limit(limit + 1)
    )
    if before is not None:
        stmt = stmt.where(Message.id < before)
    rows = list(db.scalars(stmt).all())
    has_more = len(rows) > limit
    page = rows[:limit]
    page.reverse()
    return MessagePage(messages=[to_message(message, actor) for message in page], has_more=has_more)


def send_message(db: Session, actor: User, conversation_id: int, text: str) -> MessageOut:
    conversation = _require_visible(db, actor, conversation_id)
    now = _utcnow()
    message = Message(
        conversation_id=conversation.id,
        sender_id=actor.id,
        text=text,
        created_at=now,
    )
    conversation.updated_at = now
    db.add(message)
    db.flush()
    _mark_read_through(db, conversation, actor.id, message.id)
    db.commit()
    db.refresh(message)
    message.sender = actor
    return to_message(message, actor)


def mark_read(db: Session, actor: User, conversation_id: int) -> ConversationOut:
    conversation = _require_visible(db, actor, conversation_id)
    latest_id = db.scalar(select(func.max(Message.id)).where(Message.conversation_id == conversation.id))
    member = _read_cursor(conversation, actor.id)
    if latest_id is not None and (member is None or member.last_read_message_id != latest_id):
        _mark_read_through(db, conversation, actor.id, latest_id)
        db.commit()
    return present(
        conversation,
        actor,
        _latest_message(db, conversation.id),
        _unread_by_conversation(db, actor.id, [conversation.id]).get(conversation.id, 0),
    )
