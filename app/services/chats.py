import mimetypes
import uuid
from datetime import datetime, timezone
from pathlib import Path

from fastapi import HTTPException, status
from sqlalchemy import and_, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.core.config import settings
from app.core.roles import UserRole
from app.models.chat import Conversation, ConversationMember, Message, MessageFile
from app.models.user import User
from app.schemas.chat import ConversationOut, MessageFileOut, MessageOut, MessagePage, MessageReplyOut
from app.schemas.user import ChatInboxItem
from app.services import spaces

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


def _is_sub_admin_for_user(actor: User, owner: User | None) -> bool:
    return actor.role == UserRole.SUB_ADMIN.value and owner is not None and owner.role == UserRole.USER.value


def _display_name(user: User | None) -> str | None:
    if user is None:
        return None
    name = user.display_name.strip()
    return name or None


def _sender_name(message: Message, actor: User) -> str:
    if message.sender_id == actor.id:
        return actor.display_name
    named = _display_name(message.sender)
    if named is not None:
        return named
    return "User"


def _support_display_name(db: Session, conversation: Conversation, latest: Message | None) -> str:
    """Name a user sees for the support thread: the admin who last replied."""
    if latest is not None and latest.sender_id != conversation.user_id:
        named = _display_name(latest.sender)
        if named is not None:
            return named
    admin = db.scalar(
        select(User)
        .join(Message, Message.sender_id == User.id)
        .where(
            Message.conversation_id == conversation.id,
            Message.deleted_at.is_(None),
            User.role != UserRole.USER.value,
        )
        .order_by(Message.id.desc())
        .limit(1)
    )
    named = _display_name(admin)
    if named is not None:
        return named
    return PLATFORM_SUBTITLE


def to_file(stored: MessageFile) -> MessageFileOut:
    return MessageFileOut(
        id=stored.id,
        type=stored.type,
        name=stored.name,
        content_type=stored.content_type,
        size_bytes=stored.size_bytes,
        url=stored.url,
        deleted_at=stored.deleted_at,
    )


def live_file(message: Message) -> MessageFile | None:
    return next((stored for stored in message.files if stored.deleted_at is None), None)


def message_kind(message: Message) -> str:
    stored = live_file(message)
    return stored.type if stored is not None else "text"


def quoted_text(message: Message) -> str:
    if message.deleted_at is not None:
        return "This message was deleted"
    return _preview_text(message) or "Message"


def to_message(message: Message, actor: User) -> MessageOut:
    files = [to_file(stored) for stored in message.files if stored.deleted_at is None]
    quoted = message.reply_to
    return MessageOut(
        id=message.id,
        text=message.text,
        is_mine=message.sender_id == actor.id,
        sent_at=message.created_at,
        sender_name=_sender_name(message, actor),
        files=files,
        delivered_at=message.delivered_at or message.read_at,
        read_at=message.read_at,
        edited_at=message.edited_at,
        forwarded=bool(message.forwarded),
        reply_to=(
            MessageReplyOut(
                id=quoted.id,
                text=quoted_text(quoted),
                sender_name=_sender_name(quoted, actor),
                type=message_kind(quoted),
            )
            if quoted is not None
            else None
        ),
    )


def _title(db: Session, conversation: Conversation, actor: User, latest: Message | None) -> str:
    if actor.role == UserRole.USER.value:
        return _support_display_name(db, conversation, latest)
    named = _display_name(conversation.user)
    if named is not None:
        return named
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
    db: Session,
    conversation: Conversation,
    actor: User,
    latest: Message | None,
    unread: int,
) -> ConversationOut:
    title = _title(db, conversation, actor, latest)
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
    if _is_sub_admin_for_user(actor, conversation.user):
        return conversation
    raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Chat not found")


def _visible_messages():
    return Message.deleted_at.is_(None)


def _with_files(stmt):
    return stmt.options(
        selectinload(Message.sender),
        selectinload(Message.files),
        selectinload(Message.reply_to).selectinload(Message.sender),
        selectinload(Message.reply_to).selectinload(Message.files),
    )


def _latest_message(db: Session, conversation_id: int) -> Message | None:
    return db.scalar(
        _with_files(
            select(Message)
            .where(Message.conversation_id == conversation_id, _visible_messages())
            .order_by(Message.id.desc())
            .limit(1)
        )
    )


def _latest_by_conversation(db: Session, conversation_ids: list[int]) -> dict[int, Message]:
    if not conversation_ids:
        return {}
    latest_ids = {
        conversation_id: message_id
        for conversation_id, message_id in db.execute(
            select(Message.conversation_id, func.max(Message.id))
            .where(Message.conversation_id.in_(conversation_ids), _visible_messages())
            .group_by(Message.conversation_id)
        ).all()
    }
    if not latest_ids:
        return {}
    messages = db.scalars(
        _with_files(select(Message).where(Message.id.in_(latest_ids.values())))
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
            _visible_messages(),
            Message.sender_id != actor_id,
            Message.id > func.coalesce(ConversationMember.last_read_message_id, 0),
        )
        .group_by(Message.conversation_id)
    ).all()
    return {conversation_id: int(count) for conversation_id, count in rows}


def _read_cursor(conversation: Conversation, actor_id: int) -> ConversationMember | None:
    return next((member for member in conversation.members if member.user_id == actor_id), None)


def stamp_receipts(
    db: Session,
    conversation: Conversation,
    *,
    by_user: bool,
    through_id: int,
    read: bool,
) -> int:
    """Stamp delivery, and reading when `read` is set, on messages from the other side of the thread.

    The user reads what the platform sent. Any sub admin reads what the user sent.
    """
    now = _utcnow()
    from_other_side = (
        Message.sender_id != conversation.user_id if by_user else Message.sender_id == conversation.user_id
    )
    scope = (Message.conversation_id == conversation.id, Message.id <= through_id, from_other_side)
    changed = db.execute(
        update(Message).where(*scope, Message.delivered_at.is_(None)).values(delivered_at=now)
    ).rowcount
    if read:
        changed += db.execute(update(Message).where(*scope, Message.read_at.is_(None)).values(read_at=now)).rowcount
    return changed


def _mark_read_through(db: Session, conversation: Conversation, actor_id: int, message_id: int | None) -> None:
    if message_id is None:
        return
    now = _utcnow()
    member = _read_cursor(conversation, actor_id)
    if member is None:
        member = ConversationMember(
            conversation_id=conversation.id,
            user_id=actor_id,
            last_read_message_id=message_id,
            last_read_at=now,
            joined_at=now,
        )
        conversation.members.append(member)
        db.add(member)
    elif (member.last_read_message_id or 0) < message_id:
        member.last_read_message_id = message_id
        member.last_read_at = now
    else:
        return
    db.flush()
    stamp_receipts(db, conversation, by_user=actor_id == conversation.user_id, through_id=message_id, read=True)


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


def _preview_text(message: Message) -> str:
    stored = next((item for item in message.files if item.deleted_at is None), None)
    caption = (message.text or "").strip()
    if stored is None:
        return caption
    label = {"image": "Photo", "audio": "Voice message", "video": "Video"}.get(stored.type, stored.name or "File")
    if caption and caption != stored.name:
        return f"{label}: {caption}"
    return label


def _inbox_preview(message: Message, actor: User) -> str:
    text = _preview_text(message)
    return f"You: {text}" if message.sender_id == actor.id else text


def list_inbox(db: Session, actor: User) -> list[ChatInboxItem]:
    """Every user, with the latest message preview and how many are still unread."""
    people = list(
        db.scalars(select(User).where(User.role == UserRole.USER.value).order_by(User.display_name, User.id)).all()
    )
    if not people:
        return []
    conversations = list(
        db.scalars(
            select(Conversation)
            .where(Conversation.user_id.in_([person.id for person in people]))
            .options(selectinload(Conversation.members))
        ).all()
    )
    by_user = {conversation.user_id: conversation for conversation in conversations}
    ids = [conversation.id for conversation in conversations]
    latest_by_conversation = _latest_by_conversation(db, ids)
    unread_by_conversation = _unread_by_conversation(db, actor.id, ids)
    items: list[ChatInboxItem] = []
    for person in people:
        conversation = by_user.get(person.id)
        latest = latest_by_conversation.get(conversation.id) if conversation is not None else None
        items.append(
            ChatInboxItem(
                user_id=person.id,
                conversation_id=conversation.id if conversation is not None else None,
                channel_id=conversation.fairlead_channel_id if conversation is not None else None,
                display_name=person.display_name,
                username=person.username,
                unread=unread_by_conversation.get(conversation.id, 0) if conversation is not None else 0,
                preview=_inbox_preview(latest, actor) if latest is not None else None,
                latest_message_id=latest.id if latest is not None else None,
                revision=f"{latest.id}:{latest.fairlead_id or ''}" if latest is not None else "0",
                sent_at=latest.created_at if latest is not None else None,
            )
        )
    items.sort(
        key=lambda item: (
            item.sent_at is None,
            -(_aware(item.sent_at).timestamp() if item.sent_at is not None else 0),
            item.display_name.lower(),
        )
    )
    return items


def list_conversations(db: Session, actor: User, query: str | None) -> list[ConversationOut]:
    if actor.role == UserRole.USER.value:
        conversations = [ensure_user_thread(db, actor)]
    elif actor.role == UserRole.SUB_ADMIN.value:
        has_message = (
            select(Message.id).where(Message.conversation_id == Conversation.id, _visible_messages()).exists()
        )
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
            db,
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
        db,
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
    conversation = _require_visible(db, actor, conversation_id)
    if actor.id == conversation.user_id:
        latest_id = db.scalar(select(func.max(Message.id)).where(Message.conversation_id == conversation.id))
        if latest_id is not None and stamp_receipts(db, conversation, by_user=True, through_id=latest_id, read=False):
            db.commit()
    stmt = (
        _with_files(select(Message).where(Message.conversation_id == conversation_id, _visible_messages()))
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


def _reply_target(db: Session, conversation: Conversation, message_id: int | None) -> int | None:
    if message_id is None:
        return None
    found = db.scalar(
        select(Message.id).where(
            Message.id == message_id,
            Message.conversation_id == conversation.id,
            _visible_messages(),
        )
    )
    if found is None:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="The message being replied to is not in this chat.")
    return found


def send_message(
    db: Session,
    actor: User,
    conversation_id: int,
    text: str,
    reply_to_id: int | None = None,
) -> MessageOut:
    conversation = _require_visible(db, actor, conversation_id)
    now = _utcnow()
    message = Message(
        conversation_id=conversation.id,
        sender_id=actor.id,
        text=text,
        reply_to_id=_reply_target(db, conversation, reply_to_id),
        created_at=now,
    )
    conversation.updated_at = now
    db.add(message)
    db.flush()
    _mark_read_through(db, conversation, actor.id, message.id)
    db.commit()
    message = _reload(db, message.id)
    _publish(db, message)
    return to_message(message, actor)


def _reload(db: Session, message_id: int) -> Message:
    return db.scalar(_with_files(select(Message).where(Message.id == message_id)).execution_options(populate_existing=True))


def _file_kind(content_type: str) -> str:
    if content_type.startswith("image/"):
        return "image"
    if content_type.startswith("audio/"):
        return "audio"
    if content_type.startswith("video/"):
        return "video"
    return "file"


def _safe_filename(name: str | None) -> str | None:
    if not name:
        return None
    base = Path(name.replace("\\", "/")).name
    if base in {"", ".", ".."} or len(base) > 255:
        return None
    return base


def send_file(
    db: Session,
    actor: User,
    conversation_id: int,
    *,
    filename: str | None,
    content_type: str | None,
    content: bytes,
    text: str,
    reply_to_id: int | None = None,
) -> MessageOut:
    conversation = _require_visible(db, actor, conversation_id)
    reply_target = _reply_target(db, conversation, reply_to_id)
    if not spaces.configured():
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="File storage is not configured.")
    if not content:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Choose a file to send.")
    if len(content) > settings.fairlead_upload_max_bytes:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="That file is too large to store.")
    safe_name = _safe_filename(filename)
    media_type = content_type or mimetypes.guess_type(safe_name or "")[0] or "application/octet-stream"
    if _file_kind(media_type) in {"video", "file"} and len(content) > settings.chat_attachment_max_bytes:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Files and videos must be 10 MB or smaller.")
    caption = text.strip()
    if len(caption) > 4000:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Message is too long")
    file_id = str(uuid.uuid4())
    key = spaces.storage_key(f"messages/{conversation.id}/{file_id}")
    spaces.put_object(key, content, media_type)
    now = _utcnow()
    message = Message(
        conversation_id=conversation.id,
        sender_id=actor.id,
        text=caption,
        reply_to_id=reply_target,
        created_at=now,
    )
    conversation.updated_at = now
    db.add(message)
    db.flush()
    stored = MessageFile(
        message_id=message.id,
        type=_file_kind(media_type),
        name=safe_name,
        content_type=media_type,
        size_bytes=len(content),
        object_key=key,
        url=spaces.public_url(key),
        created_at=now,
    )
    db.add(stored)
    db.flush()
    _mark_read_through(db, conversation, actor.id, message.id)
    db.commit()
    message.sender = actor
    message.files = [stored]
    _publish(db, message)
    return to_message(message, actor)


def _publish(db: Session, message: Message) -> None:
    from app.services.fairlead import mirror_to_panel

    mirror_to_panel(db, message)


def list_files(db: Session, actor: User, conversation_id: int) -> list[MessageFileOut]:
    _require_visible(db, actor, conversation_id)
    rows = list(
        db.scalars(
            select(MessageFile)
            .join(Message, Message.id == MessageFile.message_id)
            .where(Message.conversation_id == conversation_id)
            .order_by(MessageFile.id)
        ).all()
    )
    return [to_file(row) for row in rows]


def delete_message(db: Session, actor: User, conversation_id: int, message_id: int) -> None:
    conversation = _require_visible(db, actor, conversation_id)
    message = db.scalar(
        select(Message)
        .where(Message.id == message_id, Message.conversation_id == conversation.id)
        .options(selectinload(Message.files))
    )
    if message is None or message.deleted_at is not None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Message not found")
    if message.sender_id != actor.id and actor.role != UserRole.SUB_ADMIN.value:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Message not found")
    now = _utcnow()
    message.deleted_at = now
    for stored in message.files:
        if stored.deleted_at is None:
            stored.deleted_at = now
    db.commit()
    from app.services.fairlead import remove_from_panel

    remove_from_panel(conversation, message)


def read_file(db: Session, actor: User, conversation_id: int, file_id: int) -> tuple[bytes, MessageFile]:
    _require_visible(db, actor, conversation_id)
    stored = db.scalar(
        select(MessageFile)
        .join(Message, Message.id == MessageFile.message_id)
        .where(
            MessageFile.id == file_id,
            Message.conversation_id == conversation_id,
            Message.deleted_at.is_(None),
            MessageFile.deleted_at.is_(None),
        )
    )
    if stored is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found")
    if not spaces.configured():
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="File storage is not configured.")
    try:
        content = spaces.get_object(stored.object_key)
    except spaces.MissingObject:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found") from None
    return content, stored


def mark_read(db: Session, actor: User, conversation_id: int) -> ConversationOut:
    conversation = _require_visible(db, actor, conversation_id)
    latest_id = db.scalar(select(func.max(Message.id)).where(Message.conversation_id == conversation.id))
    member = _read_cursor(conversation, actor.id)
    if latest_id is not None and (member is None or member.last_read_message_id != latest_id):
        _mark_read_through(db, conversation, actor.id, latest_id)
        db.commit()
    return present(
        db,
        conversation,
        actor,
        _latest_message(db, conversation.id),
        _unread_by_conversation(db, actor.id, [conversation.id]).get(conversation.id, 0),
    )


def panel_message(db: Session, actor: User, reference: str) -> tuple[Conversation, Message]:
    """Find a message by the id the chat panel shows: a Fairlead id, or `native-{id}`."""
    query = select(Message).options(selectinload(Message.files))
    local = reference.removeprefix("native-")
    if reference.startswith("native-") and local.isdigit():
        message = db.scalar(query.where(Message.id == int(local)))
    else:
        message = db.scalar(query.where(Message.fairlead_id == reference))
    if message is None or message.deleted_at is not None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Message not found")
    return _require_visible(db, actor, message.conversation_id), message


def _apply_edit(db: Session, actor: User, message: Message, text: str) -> None:
    if message.sender_id != actor.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="You can only edit your own messages.")
    if live_file(message) is not None:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Only a text message can be edited.")
    if message.text != text:
        message.text = text
        message.edited_at = _utcnow()
        db.commit()
        from app.services.fairlead import edit_in_panel

        edit_in_panel(db, message)


def edit_panel_message(db: Session, actor: User, reference: str, text: str) -> None:
    _conversation, message = panel_message(db, actor, reference)
    _apply_edit(db, actor, message, text)


def edit_message(db: Session, actor: User, conversation_id: int, message_id: int, text: str) -> MessageOut:
    """Edit a text message from the phone app. Only the sender can change it."""
    conversation = _require_visible(db, actor, conversation_id)
    message = db.scalar(
        select(Message)
        .where(Message.id == message_id, Message.conversation_id == conversation.id, _visible_messages())
        .options(selectinload(Message.files))
    )
    if message is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Message not found")
    _apply_edit(db, actor, message, text)
    return to_message(_reload(db, message.id), actor)


def delete_panel_message(db: Session, actor: User, reference: str) -> None:
    conversation, message = panel_message(db, actor, reference)
    delete_message(db, actor, conversation.id, message.id)


def forward_panel_message(db: Session, actor: User, reference: str, user_ids: list[int]) -> int:
    _conversation, source = panel_message(db, actor, reference)
    stored = live_file(source)
    if stored is None and not (source.text or "").strip():
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="This message cannot be forwarded.")
    targets = list(
        db.scalars(
            select(User)
            .where(User.id.in_(set(user_ids)), User.role == UserRole.USER.value, User.is_active.is_(True))
            .order_by(User.id)
        ).all()
    )
    if not targets:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Choose who to forward this message to.")
    for target in targets:
        thread = ensure_user_thread(db, target)
        now = _utcnow()
        message = Message(
            conversation_id=thread.id,
            sender_id=actor.id,
            text=source.text or "",
            forwarded=True,
            created_at=now,
        )
        thread.updated_at = now
        db.add(message)
        db.flush()
        if stored is not None:
            db.add(_copied_file(message, thread.id, stored, now))
        _mark_read_through(db, thread, actor.id, message.id)
        db.commit()
        _publish(db, _reload(db, message.id))
    return len(targets)


def _copied_file(message: Message, conversation_id: int, stored: MessageFile, now: datetime) -> MessageFile:
    key, url = stored.object_key, stored.url
    if spaces.configured():
        key = spaces.storage_key(f"messages/{conversation_id}/{uuid.uuid4()}")
        spaces.copy_object(stored.object_key, key, stored.content_type)
        url = spaces.public_url(key)
    return MessageFile(
        message_id=message.id,
        type=stored.type,
        name=stored.name,
        content_type=stored.content_type,
        size_bytes=stored.size_bytes,
        object_key=key,
        url=url,
        created_at=now,
    )
