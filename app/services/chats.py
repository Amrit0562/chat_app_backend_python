from datetime import datetime, timezone

from fastapi import HTTPException, status
from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.models.chat import Conversation, ConversationMember, Message
from app.models.user import User
from app.schemas.chat import (
    ChatUserOut,
    ConversationDetail,
    ConversationOut,
    CreateConversationRequest,
    MemberOut,
    MessageOut,
    MessagePage,
)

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


def _like_pattern(term: str) -> str:
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _direct_key(user_a: int, user_b: int) -> str:
    low, high = sorted((user_a, user_b))
    return f"{low}:{high}"


def to_chat_user(user: User) -> ChatUserOut:
    return ChatUserOut(
        id=user.id,
        username=user.username,
        display_name=user.display_name,
        initials=initials_for(user.display_name),
        color=avatar_color(user.id),
    )


def to_message(message: Message, actor_id: int, sender_name: str | None = None) -> MessageOut:
    if sender_name is None:
        sender_name = message.sender.display_name if message.sender is not None else ""
    return MessageOut(
        id=message.id,
        text=message.text,
        is_mine=message.sender_id == actor_id,
        sent_at=message.created_at,
        sender_id=message.sender_id,
        sender_name=sender_name,
    )


def _others(conversation: Conversation, actor_id: int) -> list[User]:
    users = [member.user for member in conversation.members if member.user_id != actor_id and member.user is not None]
    users.sort(key=lambda user: user.display_name.lower())
    return users


def _title(conversation: Conversation, actor_id: int) -> str:
    if conversation.is_group:
        return conversation.title or "Group"
    others = _others(conversation, actor_id)
    if others:
        return others[0].display_name
    return "Chat"


def _subtitle(conversation: Conversation, actor_id: int) -> str:
    others = _others(conversation, actor_id)
    if conversation.is_group:
        return ", ".join(user.display_name for user in others) if others else "Group"
    if others:
        return f"@{others[0].username}"
    return ""


def _color(conversation: Conversation, actor_id: int) -> str:
    if conversation.is_group:
        return avatar_color(conversation.id)
    others = _others(conversation, actor_id)
    if others:
        return avatar_color(others[0].id)
    return avatar_color(conversation.id)


def _peer_id(conversation: Conversation, actor_id: int) -> int | None:
    if conversation.is_group:
        return None
    others = _others(conversation, actor_id)
    if others:
        return others[0].id
    return None


def present(
    conversation: Conversation,
    actor_id: int,
    latest: Message | None,
    unread: int,
) -> ConversationOut:
    return ConversationOut(
        id=conversation.id,
        title=_title(conversation, actor_id),
        initials=initials_for(_title(conversation, actor_id)),
        color=_color(conversation, actor_id),
        subtitle=_subtitle(conversation, actor_id),
        is_group=conversation.is_group,
        unread=unread,
        peer_id=_peer_id(conversation, actor_id),
        latest=to_message(latest, actor_id) if latest is not None else None,
    )


def present_detail(
    conversation: Conversation,
    actor_id: int,
    latest: Message | None,
    unread: int,
) -> ConversationDetail:
    summary = present(conversation, actor_id, latest, unread)
    members = sorted(
        (member.user for member in conversation.members if member.user is not None),
        key=lambda user: user.display_name.lower(),
    )
    return ConversationDetail(
        **summary.model_dump(),
        members=[
            MemberOut(
                id=user.id,
                username=user.username,
                display_name=user.display_name,
                initials=initials_for(user.display_name),
                color=avatar_color(user.id),
            )
            for user in members
        ],
    )


def search_users(db: Session, actor: User, query: str | None) -> list[ChatUserOut]:
    stmt = select(User).where(User.is_active.is_(True), User.id != actor.id)
    term = (query or "").strip().lower()
    if term:
        pattern = _like_pattern(term)
        stmt = stmt.where(
            or_(
                func.lower(User.username).like(pattern, escape="\\"),
                func.lower(User.display_name).like(pattern, escape="\\"),
            )
        )
    users = db.scalars(stmt.order_by(func.lower(User.display_name), User.id).limit(30)).all()
    return [to_chat_user(user) for user in users]


def _active_users(db: Session, user_ids: list[int]) -> list[User]:
    users = db.scalars(select(User).where(User.id.in_(user_ids), User.is_active.is_(True))).all()
    found = {user.id: user for user in users}
    if set(found) != set(user_ids):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="One or more users were not found")
    return [found[user_id] for user_id in user_ids]


def _load_conversation(db: Session, conversation_id: int) -> Conversation:
    conversation = db.scalar(
        select(Conversation)
        .where(Conversation.id == conversation_id)
        .options(selectinload(Conversation.members).selectinload(ConversationMember.user))
    )
    if conversation is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Chat not found")
    return conversation


def _require_member(db: Session, actor: User, conversation_id: int) -> Conversation:
    conversation = db.scalar(
        select(Conversation)
        .join(ConversationMember, ConversationMember.conversation_id == Conversation.id)
        .where(Conversation.id == conversation_id, ConversationMember.user_id == actor.id)
        .options(selectinload(Conversation.members).selectinload(ConversationMember.user))
    )
    if conversation is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Chat not found")
    return conversation


def _latest_message(db: Session, conversation_id: int) -> Message | None:
    return db.scalar(
        select(Message)
        .where(Message.conversation_id == conversation_id)
        .options(selectinload(Message.sender))
        .order_by(Message.id.desc())
        .limit(1)
    )


def _unread_count(db: Session, actor_id: int, conversation: Conversation) -> int:
    member = next((item for item in conversation.members if item.user_id == actor_id), None)
    last_read = member.last_read_message_id if member is not None and member.last_read_message_id else 0
    count = db.scalar(
        select(func.count())
        .select_from(Message)
        .where(
            Message.conversation_id == conversation.id,
            Message.sender_id != actor_id,
            Message.id > last_read,
        )
    )
    return int(count or 0)


def summarize(db: Session, actor: User, conversation: Conversation) -> ConversationOut:
    return present(
        conversation,
        actor.id,
        _latest_message(db, conversation.id),
        _unread_count(db, actor.id, conversation),
    )


def summarize_detail(db: Session, actor: User, conversation: Conversation) -> ConversationDetail:
    return present_detail(
        conversation,
        actor.id,
        _latest_message(db, conversation.id),
        _unread_count(db, actor.id, conversation),
    )


def create_conversation(
    db: Session,
    actor: User,
    body: CreateConversationRequest,
) -> tuple[ConversationOut, bool]:
    if actor.id in body.member_ids:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="You are already a member of this chat",
        )
    others = _active_users(db, body.member_ids)
    if body.title is None:
        return _create_direct(db, actor, others[0])
    return _create_group(db, actor, body.title, others), True


def _create_direct(db: Session, actor: User, other: User) -> tuple[ConversationOut, bool]:
    if other.id == actor.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="You cannot start a chat with yourself",
        )
    key = _direct_key(actor.id, other.id)
    existing = db.scalar(select(Conversation.id).where(Conversation.direct_key == key))
    if existing is not None:
        conversation = _load_conversation(db, existing)
        return summarize(db, actor, conversation), False

    now = _utcnow()
    conversation = Conversation(is_group=False, title=None, direct_key=key, created_at=now, updated_at=now)
    db.add(conversation)
    try:
        db.flush()
        db.add_all(
            [
                ConversationMember(conversation_id=conversation.id, user_id=actor.id, joined_at=now),
                ConversationMember(conversation_id=conversation.id, user_id=other.id, joined_at=now),
            ]
        )
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = db.scalar(select(Conversation.id).where(Conversation.direct_key == key))
        if existing is None:
            raise
        conversation = _load_conversation(db, existing)
        return summarize(db, actor, conversation), False

    loaded = _load_conversation(db, conversation.id)
    return summarize(db, actor, loaded), True


def _create_group(db: Session, actor: User, title: str, others: list[User]) -> ConversationOut:
    now = _utcnow()
    conversation = Conversation(is_group=True, title=title, direct_key=None, created_at=now, updated_at=now)
    db.add(conversation)
    db.flush()
    db.add(ConversationMember(conversation_id=conversation.id, user_id=actor.id, joined_at=now))
    for other in others:
        db.add(ConversationMember(conversation_id=conversation.id, user_id=other.id, joined_at=now))
    db.commit()
    loaded = _load_conversation(db, conversation.id)
    return summarize(db, actor, loaded)


def list_conversations(db: Session, actor: User, query: str | None) -> list[ConversationOut]:
    conversations = db.scalars(
        select(Conversation)
        .join(ConversationMember, ConversationMember.conversation_id == Conversation.id)
        .where(ConversationMember.user_id == actor.id)
        .options(selectinload(Conversation.members).selectinload(ConversationMember.user))
    ).unique().all()
    if not conversations:
        return []

    ids = [conversation.id for conversation in conversations]
    latest_ids = {
        conversation_id: message_id
        for conversation_id, message_id in db.execute(
            select(Message.conversation_id, func.max(Message.id))
            .where(Message.conversation_id.in_(ids))
            .group_by(Message.conversation_id)
        ).all()
    }
    latest_by_conversation: dict[int, Message] = {}
    if latest_ids:
        messages = db.scalars(
            select(Message).where(Message.id.in_(latest_ids.values())).options(selectinload(Message.sender))
        ).all()
        latest_by_conversation = {message.conversation_id: message for message in messages}

    unread_rows = db.execute(
        select(Message.conversation_id, func.count())
        .join(
            ConversationMember,
            and_(
                ConversationMember.conversation_id == Message.conversation_id,
                ConversationMember.user_id == actor.id,
            ),
        )
        .where(
            Message.conversation_id.in_(ids),
            Message.sender_id != actor.id,
            Message.id > func.coalesce(ConversationMember.last_read_message_id, 0),
        )
        .group_by(Message.conversation_id)
    ).all()
    unread_by_conversation = {conversation_id: int(count) for conversation_id, count in unread_rows}

    items = [
        present(
            conversation,
            actor.id,
            latest_by_conversation.get(conversation.id),
            unread_by_conversation.get(conversation.id, 0),
        )
        for conversation in conversations
    ]

    def sort_key(item: ConversationOut) -> datetime:
        source = next(conversation for conversation in conversations if conversation.id == item.id)
        if item.latest is not None:
            message = latest_by_conversation.get(source.id)
            if message is not None:
                return _aware(message.created_at)
        return _aware(source.updated_at)

    items.sort(key=sort_key, reverse=True)

    term = (query or "").strip().lower()
    if not term:
        return items
    return [
        item
        for item in items
        if term in item.title.lower()
        or term in item.subtitle.lower()
        or (item.latest is not None and term in item.latest.text.lower())
    ]


def get_conversation(db: Session, actor: User, conversation_id: int) -> ConversationDetail:
    conversation = _require_member(db, actor, conversation_id)
    return summarize_detail(db, actor, conversation)


def list_messages(
    db: Session,
    actor: User,
    conversation_id: int,
    *,
    before: int | None,
    limit: int,
) -> MessagePage:
    _require_member(db, actor, conversation_id)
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
    return MessagePage(messages=[to_message(message, actor.id) for message in page], has_more=has_more)


def send_message(db: Session, actor: User, conversation_id: int, text: str) -> MessageOut:
    conversation = _require_member(db, actor, conversation_id)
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
    member = next(item for item in conversation.members if item.user_id == actor.id)
    member.last_read_message_id = message.id
    db.commit()
    db.refresh(message)
    return to_message(message, actor.id, sender_name=actor.display_name)


def mark_read(db: Session, actor: User, conversation_id: int) -> ConversationOut:
    conversation = _require_member(db, actor, conversation_id)
    latest_id = db.scalar(select(func.max(Message.id)).where(Message.conversation_id == conversation.id))
    member = next(item for item in conversation.members if item.user_id == actor.id)
    if latest_id is not None and member.last_read_message_id != latest_id:
        member.last_read_message_id = latest_id
        db.commit()
    return summarize(db, actor, conversation)
