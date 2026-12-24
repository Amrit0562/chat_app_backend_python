import hashlib
import hmac
import logging
import mimetypes
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import httpx
from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.core.config import ROOT, settings
from app.core.roles import UserRole
from app.models.chat import Conversation, Message, MessageFile
from app.models.fairlead import FairleadChannel, FairleadEvent, FairleadMember, FairleadMessage, FairleadUpload
from app.models.user import User
from app.services import spaces

logger = logging.getLogger("uvicorn.error")

STORAGE_DIR = ROOT / "storage" / "fairlead"
CHANNEL_ID = re.compile(r"^[A-Za-z0-9]+$")
FILE_ID = re.compile(r"^[0-9a-fA-F-]{36}$")
FILE_REFERENCE = re.compile(r"^([A-Za-z0-9]+)/([0-9a-fA-F-]{36})$")
MEDIA_TYPES = {"image", "audio", "video", "file"}
HISTORY_MAX = 100


class FairleadError(Exception):
    pass


def signature_valid(secret: str, header: str | None, body: bytes, *, now: int | None = None, tolerance: int = 300) -> bool:
    if not secret or not header:
        return False
    parts: dict[str, str] = {}
    for piece in header.split(","):
        key, _, value = piece.partition("=")
        if key and value:
            parts[key] = value
    timestamp = parts.get("t")
    given = parts.get("v1")
    if timestamp is None or not timestamp.isdigit() or given is None or len(given) != 64:
        return False
    try:
        int(given, 16)
    except ValueError:
        return False
    current = int(time.time()) if now is None else now
    if abs(current - int(timestamp)) > tolerance:
        return False
    expected = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, given.lower())


def _signing_key() -> bytes:
    return settings.jwt_secret_key.encode()


def _file_signature(method: str, channel: str, file_id: str, expires: int) -> str:
    message = f"{method}\n{channel}/{file_id}\n{expires}".encode()
    return hmac.new(_signing_key(), message, hashlib.sha256).hexdigest()


def file_signature_valid(method: str, channel: str, file_id: str, expires: int, signature: str) -> bool:
    if expires < int(time.time()):
        return False
    expected = _file_signature(method, channel, file_id, expires)
    return hmac.compare_digest(expected, signature)


def _signed_file_url(kind: str, method: str, channel: str, file_id: str) -> str:
    expires = int(time.time()) + settings.fairlead_upload_ttl_minutes * 60
    signature = _file_signature(method, channel, file_id, expires)
    base = settings.public_base_url.rstrip("/")
    return f"{base}/fairlead/{kind}/{quote(channel)}/{quote(file_id)}?expires={expires}&signature={signature}"


def receive_event(db: Session, envelope: dict) -> None:
    event_id = envelope.get("id")
    event_name = envelope.get("event")
    if not isinstance(event_id, str) or not event_id or len(event_id) > 64 or not isinstance(event_name, str) or not event_name:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="A Fairlead event needs an id and an event name.")
    if db.get(FairleadEvent, event_id) is not None:
        return
    data = envelope.get("data")
    if not isinstance(data, dict):
        data = {}
    try:
        db.add(FairleadEvent(id=event_id, event=event_name))
        _apply(db, event_name, data)
        db.commit()
    except IntegrityError:
        db.rollback()
        if db.get(FairleadEvent, event_id) is None:
            raise
    except HTTPException:
        db.rollback()
        raise


def _apply(db: Session, event_name: str, data: dict) -> None:
    if event_name == "message.created":
        _store_message(db, data, event_name)
        _copy_panel_message(db, data)
    elif event_name == "message.updated":
        _store_message(db, data, event_name)
        _edit_panel_copy(db, data)
    elif event_name == "message.deleted":
        _delete_message(db, data)
        _delete_panel_copy(db, data)
    elif event_name == "channel.created":
        _require_channel(db, data.get("channel"), "channel.created needs a channel id.")
    elif event_name == "member.added":
        _add_member(db, data)
    elif event_name == "member.removed":
        _remove_member(db, data)
    elif event_name == "read.updated":
        _update_read(db, data)


def _store_message(db: Session, data: dict, event_name: str) -> None:
    message = data.get("message")
    if (
        not isinstance(message, dict)
        or not isinstance(message.get("id"), str)
        or not message["id"]
        or not isinstance(message.get("channel_id"), str)
        or not message["channel_id"]
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"{event_name} needs a message id and a channel id.",
        )
    channel = data.get("channel")
    _remember_channel(db, channel if isinstance(channel, dict) else {}, message["channel_id"])
    existing = db.get(FairleadMessage, message["id"])
    previous = existing.payload if existing is not None and isinstance(existing.payload, dict) else {}
    payload = {
        "id": message["id"],
        "channel_id": message["channel_id"],
        "type": message["type"] if isinstance(message.get("type"), str) else "text",
        "text": message["text"] if "text" in message else previous.get("text"),
        "attachment": message.get("attachment"),
        "file_reference": message.get("file_reference"),
        "sender": message.get("sender") if isinstance(message.get("sender"), dict) else None,
        "reply_to_id": message.get("reply_to_id"),
        "metadata": message.get("metadata"),
        "client_message_id": message.get("client_message_id"),
        "created_at": message.get("created_at") or previous.get("created_at"),
        "edited_at": message.get("edited_at") or previous.get("edited_at"),
    }
    if existing is None:
        db.add(FairleadMessage(id=message["id"], channel_id=message["channel_id"], payload=payload))
    else:
        existing.channel_id = message["channel_id"]
        existing.payload = payload


def _delete_message(db: Session, data: dict) -> None:
    message_id = data.get("message_id")
    if not isinstance(message_id, str) or not message_id:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="message.deleted needs a message id.")
    row = db.get(FairleadMessage, message_id)
    if row is not None:
        db.delete(row)


def _member_keys(db: Session, data: dict, detail: str) -> tuple[str, str]:
    channel = data.get("channel")
    channel = channel if isinstance(channel, dict) else {}
    channel_id = channel.get("id")
    user_id = data.get("user_id")
    if not isinstance(channel_id, str) or not channel_id or not isinstance(user_id, str) or not user_id:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=detail)
    _remember_channel(db, channel)
    return channel_id, user_id


def _add_member(db: Session, data: dict) -> None:
    channel_id, user_id = _member_keys(db, data, "member.added needs a channel id and a user id.")
    member = db.scalar(
        select(FairleadMember).where(FairleadMember.channel_id == channel_id, FairleadMember.user_id == user_id)
    )
    if member is None:
        member = FairleadMember(channel_id=channel_id, user_id=user_id)
        db.add(member)
    if isinstance(data.get("role"), str):
        member.role = data["role"]


def _remove_member(db: Session, data: dict) -> None:
    channel_id, user_id = _member_keys(db, data, "member.removed needs a channel id and a user id.")
    member = db.scalar(
        select(FairleadMember).where(FairleadMember.channel_id == channel_id, FairleadMember.user_id == user_id)
    )
    if member is not None:
        db.delete(member)


def _update_read(db: Session, data: dict) -> None:
    channel_id, user_id = _member_keys(db, data, "read.updated needs a channel id, a user id, and a message id.")
    message_id = data.get("message_id")
    if not isinstance(message_id, str) or not message_id:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="read.updated needs a channel id, a user id, and a message id.",
        )
    member = db.scalar(
        select(FairleadMember).where(FairleadMember.channel_id == channel_id, FairleadMember.user_id == user_id)
    )
    if member is None:
        member = FairleadMember(channel_id=channel_id, user_id=user_id)
        db.add(member)
    if member.last_read_message_id is None or message_id > member.last_read_message_id:
        member.last_read_message_id = message_id
    _mark_support_read(db, user_id, message_id)


def _require_channel(db: Session, channel: object, detail: str) -> None:
    if not isinstance(channel, dict) or not isinstance(channel.get("id"), str) or not channel["id"]:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=detail)
    _remember_channel(db, channel)


def _remember_channel(db: Session, channel: dict, fallback_id: str | None = None) -> None:
    channel_id = channel.get("id", fallback_id)
    if not isinstance(channel_id, str) or not channel_id:
        return
    row = db.get(FairleadChannel, channel_id)
    if row is None:
        row = FairleadChannel(id=channel_id)
        db.add(row)
    if "external_id" in channel:
        external_id = channel["external_id"]
        row.external_id = external_id if isinstance(external_id, str) else None
    if isinstance(channel.get("name"), str):
        row.name = channel["name"]


def history_page(db: Session, body: dict) -> dict:
    channel_id = body.get("channel_id")
    if not isinstance(channel_id, str) or not channel_id:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="History needs a channel id.")
    direction = body.get("direction", "before")
    if direction not in {"before", "after"}:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="History direction must be before or after.")
    cursor = body.get("cursor")
    if cursor is not None and not isinstance(cursor, str):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="History cursor must be a message id.")
    limit = body.get("limit", 50)
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="History limit must be a number.")
    limit = max(1, min(limit, HISTORY_MAX))
    query = select(FairleadMessage).where(FairleadMessage.channel_id == channel_id)
    if direction == "after":
        if isinstance(cursor, str):
            query = query.where(FairleadMessage.id > cursor)
        rows = list(db.scalars(query.order_by(FairleadMessage.id).limit(limit + 1)))
        has_more = len(rows) > limit
        rows = rows[:limit]
    else:
        if isinstance(cursor, str):
            query = query.where(FairleadMessage.id < cursor)
        rows = list(db.scalars(query.order_by(FairleadMessage.id.desc()).limit(limit + 1)))
        has_more = len(rows) > limit
        rows = list(reversed(rows[:limit]))
    conversation = _conversation_for_channel(db, channel_id)
    if conversation is not None:
        return _conversation_history(db, conversation, direction=direction, cursor=cursor, limit=limit)
    return {"data": [_with_download_url(row.payload) for row in rows], "has_more": has_more}


def _conversation_for_channel(db: Session, channel_id: str) -> Conversation | None:
    conversation = db.scalar(
        select(Conversation)
        .where(Conversation.fairlead_channel_id == channel_id)
        .options(selectinload(Conversation.user), selectinload(Conversation.members))
    )
    if conversation is not None:
        return conversation
    channel = db.get(FairleadChannel, channel_id)
    if channel is None or not isinstance(channel.external_id, str) or not channel.external_id.startswith("user-"):
        return None
    user_key = channel.external_id.removeprefix("user-")
    if not user_key.isdigit():
        return None
    return db.scalar(
        select(Conversation)
        .where(Conversation.user_id == int(user_key))
        .options(selectinload(Conversation.user), selectinload(Conversation.members))
    )


def _conversation_history(db: Session, conversation: Conversation, *, direction: str, cursor: str | None, limit: int) -> dict:
    from app.services.chats import stamp_receipts

    latest_id = db.scalar(select(func.max(Message.id)).where(Message.conversation_id == conversation.id))
    if latest_id is not None and stamp_receipts(db, conversation, by_user=False, through_id=latest_id, read=False):
        db.commit()
    cursor_id = _native_cursor(db, cursor)
    query = (
        select(Message)
        .where(Message.conversation_id == conversation.id, Message.deleted_at.is_(None))
        .options(
            selectinload(Message.sender),
            selectinload(Message.files),
            selectinload(Message.reply_to).selectinload(Message.sender),
            selectinload(Message.reply_to).selectinload(Message.files),
        )
    )
    if direction == "after":
        if cursor_id is not None:
            query = query.where(Message.id > cursor_id)
        rows = list(db.scalars(query.order_by(Message.id).limit(limit + 1)))
        has_more = len(rows) > limit
        rows = rows[:limit]
    else:
        if cursor_id is not None:
            query = query.where(Message.id < cursor_id)
        rows = list(db.scalars(query.order_by(Message.id.desc()).limit(limit + 1)))
        has_more = len(rows) > limit
        rows = list(reversed(rows[:limit]))
    return {
        "data": [_panel_message(conversation, message) for message in rows],
        "has_more": has_more,
    }


def _native_cursor(db: Session, cursor: str | None) -> int | None:
    if not isinstance(cursor, str) or not cursor:
        return None
    if cursor.startswith("native-") and cursor.removeprefix("native-").isdigit():
        return int(cursor.removeprefix("native-"))
    return db.scalar(select(Message.id).where(Message.fairlead_id == cursor))


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat().replace("+00:00", "Z")


def _read_time(conversation: Conversation, message: Message) -> datetime | None:
    """When the other side opened the thread through this message.

    Messages stamped since `read_at` was added carry their own time. Older ones fall
    back to the reader's cursor, which only counts the user for the platform's
    messages and only sub admins for the user's.
    """
    if message.read_at is not None:
        return message.read_at
    by_user = message.sender_id == conversation.user_id
    opened: datetime | None = None
    for member in conversation.members:
        if member.last_read_at is None or (member.last_read_message_id or 0) < message.id:
            continue
        if (member.user_id == conversation.user_id) == by_user:
            continue
        if opened is None or member.last_read_at < opened:
            opened = member.last_read_at
    return opened


def _panel_id(message: Message) -> str:
    return message.fairlead_id or f"native-{message.id}"


def _panel_reply(message: Message | None) -> dict | None:
    if message is None:
        return None
    from app.services.chats import message_kind, quoted_text

    return {
        "id": _panel_id(message),
        "type": message_kind(message),
        "text": quoted_text(message),
        "sender": {
            "id": str(message.sender_id),
            "display_name": message.sender.display_name if message.sender is not None else "User",
        },
    }


def _mark_support_read(db: Session, user_id: str, fairlead_message_id: str) -> None:
    if not user_id.isdigit():
        return
    message = db.scalar(select(Message).where(Message.fairlead_id == fairlead_message_id))
    if message is None and fairlead_message_id.startswith("native-") and fairlead_message_id.removeprefix("native-").isdigit():
        message = db.get(Message, int(fairlead_message_id.removeprefix("native-")))
    if message is None:
        return
    conversation = db.scalar(
        select(Conversation)
        .where(Conversation.id == message.conversation_id)
        .options(selectinload(Conversation.members))
    )
    if conversation is None:
        return
    from app.services.chats import _mark_read_through

    _mark_read_through(db, conversation, int(user_id), message.id)


def _panel_message(conversation: Conversation, message: Message) -> dict:
    sender = message.sender
    read_at = _read_time(conversation, message)
    body = {
        "id": _panel_id(message),
        "client_message_id": f"native-{message.id}",
        "channel_id": conversation.fairlead_channel_id,
        "type": "text",
        "text": message.text or None,
        "sender": {
            "id": str(message.sender_id),
            "display_name": sender.display_name if sender is not None else "User",
        },
        "created_at": _iso(message.created_at),
        "delivered_at": _iso(message.delivered_at or read_at),
        "read_at": _iso(read_at),
        "edited_at": _iso(message.edited_at),
        "forwarded": bool(message.forwarded),
        "reply_to": _panel_reply(message.reply_to),
    }
    stored = next((item for item in message.files if item.deleted_at is None), None)
    if stored is not None:
        body["type"] = stored.type
        body["download_url"] = stored.url
        body["url"] = stored.url
        body["attachment"] = {"url": stored.url, "name": stored.name}
        body["metadata"] = {"name": stored.name, "size_bytes": stored.size_bytes}
        file_id = stored.object_key.rsplit("/", 1)[-1]
        if conversation.fairlead_channel_id and file_id:
            body["file_reference"] = f"{conversation.fairlead_channel_id}/{file_id}"
    return body


def mirror_to_panel(db: Session, message: Message) -> None:
    """Show a phone message in the sub admin's Fairlead panel."""
    if not fairlead_configured():
        return
    try:
        conversation = db.scalar(
            select(Conversation)
            .where(Conversation.id == message.conversation_id)
            .options(selectinload(Conversation.user))
        )
        if conversation is None or conversation.user is None:
            return
        channel_id = conversation.fairlead_channel_id
        if not channel_id:
            sub_admins = list(
                db.scalars(
                    select(User).where(User.role == UserRole.SUB_ADMIN.value, User.is_active.is_(True)).order_by(User.id)
                ).all()
            )
            channel_id = sync_support_channel(db, conversation, conversation.user, sub_admins)
            db.commit()
        if channel_id is None or message.files:
            return
        text = (message.text or "").strip()
        if not text:
            return
        payload = {
            "user_id": str(message.sender_id),
            "type": "text",
            "text": text,
            "client_message_id": f"native-{message.id}",
        }
        metadata = {}
        if message.forwarded:
            metadata["forwarded"] = True
        if message.reply_to is not None:
            metadata["reply_to"] = _panel_id(message.reply_to)
        if metadata:
            payload["metadata"] = metadata
        _server_json("POST", f"/api/v1/server/channels/{quote(channel_id)}/messages", payload)
    except Exception:
        db.rollback()
        logger.warning("Could not show message %s in the Fairlead panel.", message.id)


def remove_from_panel(conversation: Conversation, message: Message) -> None:
    """Take a deleted message out of every open chat panel."""
    if not fairlead_configured() or not message.fairlead_id or not conversation.fairlead_channel_id:
        return
    try:
        _server_json(
            "DELETE",
            f"/api/v1/server/channels/{quote(conversation.fairlead_channel_id)}/messages/{quote(message.fairlead_id)}",
        )
    except FairleadError:
        logger.warning("Could not remove message %s from the Fairlead panel.", message.id)


def _copy_panel_message(db: Session, data: dict) -> None:
    message = data.get("message")
    if not isinstance(message, dict) or not isinstance(message.get("id"), str) or not isinstance(message.get("channel_id"), str):
        return
    client_message_id = message.get("client_message_id")
    if isinstance(client_message_id, str) and client_message_id.startswith("native-"):
        native_key = client_message_id.removeprefix("native-")
        if native_key.isdigit():
            existing = db.get(Message, int(native_key))
            if existing is not None and existing.fairlead_id is None:
                existing.fairlead_id = message["id"]
        return
    if db.scalar(select(Message.id).where(Message.fairlead_id == message["id"])) is not None:
        return
    conversation = _conversation_for_channel(db, message["channel_id"])
    if conversation is None:
        return
    if conversation.fairlead_channel_id is None:
        conversation.fairlead_channel_id = message["channel_id"]
    sender = _panel_sender(db, message.get("sender"), conversation)
    if sender is None:
        return
    metadata = message.get("metadata") if isinstance(message.get("metadata"), dict) else {}
    reply_to_id = _local_message_id(db, conversation, metadata.get("reply_to"))
    uploaded = _uploaded_message(db, conversation, message.get("file_reference"))
    if uploaded is not None:
        if uploaded.fairlead_id is None:
            uploaded.fairlead_id = message["id"]
        if isinstance(message.get("text"), str) and message["text"]:
            uploaded.text = message["text"]
        uploaded.sender_id = sender.id
        if uploaded.reply_to_id is None:
            uploaded.reply_to_id = reply_to_id
        conversation.updated_at = uploaded.created_at
        return
    text = message.get("text") if isinstance(message.get("text"), str) else ""
    row = Message(
        conversation_id=conversation.id,
        sender_id=sender.id,
        text=text,
        fairlead_id=message["id"],
        reply_to_id=reply_to_id,
        forwarded=metadata.get("forwarded") is True,
        created_at=_message_time(message.get("created_at")),
    )
    conversation.updated_at = row.created_at
    db.add(row)
    db.flush()
    _copy_panel_file(db, row, message.get("file_reference"), message.get("type"))


def _local_message_id(db: Session, conversation: Conversation, reference: object) -> int | None:
    if not isinstance(reference, str) or not reference:
        return None
    local = reference.removeprefix("native-")
    if reference.startswith("native-") and local.isdigit():
        condition = Message.id == int(local)
    else:
        condition = Message.fairlead_id == reference
    return db.scalar(select(Message.id).where(condition, Message.conversation_id == conversation.id))


def _panel_sender(db: Session, sender: object, conversation: Conversation) -> User | None:
    if isinstance(sender, dict) and isinstance(sender.get("id"), str) and sender["id"].isdigit():
        user = db.get(User, int(sender["id"]))
        if user is not None:
            return user
    return conversation.user


def _message_time(value: object):
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            parsed = None
        if parsed is not None:
            return parsed
    return datetime.now(timezone.utc)


def _copy_panel_file(db: Session, message: Message, reference: object, media_type: object) -> None:
    if not isinstance(reference, str) or FILE_REFERENCE.fullmatch(reference) is None:
        return
    channel, file_id = reference.split("/", 1)
    try:
        content, name, content_type = stored_file(db, channel, file_id)
    except HTTPException:
        return
    kind = media_type if isinstance(media_type, str) and media_type in MEDIA_TYPES else "file"
    try:
        if spaces.configured():
            key = spaces.storage_key(f"messages/{message.conversation_id}/{file_id}")
            spaces.put_object(key, content, content_type)
            url = spaces.public_url(key)
        else:
            key = f"fairlead/{reference}"
            url = _signed_file_url("files", "GET", channel, file_id)
    except Exception:
        logger.warning("Could not store the file for message %s.", message.id)
        return
    db.add(
        MessageFile(
            message_id=message.id,
            type=kind,
            name=name,
            content_type=content_type,
            size_bytes=len(content),
            object_key=key,
            url=url,
            created_at=message.created_at,
        )
    )


def _edit_panel_copy(db: Session, data: dict) -> None:
    message = data.get("message")
    if not isinstance(message, dict) or not isinstance(message.get("id"), str) or not isinstance(message.get("text"), str):
        return
    row = db.scalar(select(Message).where(Message.fairlead_id == message["id"]))
    if row is None or row.deleted_at is not None or row.text == message["text"]:
        return
    row.text = message["text"]
    row.edited_at = _message_time(message.get("edited_at"))


def edit_in_panel(db: Session, message: Message) -> None:
    """Show an edit made in the app in every open chat panel."""
    if not fairlead_configured() or not message.fairlead_id:
        return
    conversation = db.get(Conversation, message.conversation_id)
    if conversation is None or not conversation.fairlead_channel_id:
        return
    try:
        _server_json(
            "PATCH",
            f"/api/v1/server/channels/{quote(conversation.fairlead_channel_id)}/messages/{quote(message.fairlead_id)}",
            {"text": message.text},
        )
    except FairleadError:
        logger.warning("Could not show the edit of message %s in the Fairlead panel.", message.id)


def _delete_panel_copy(db: Session, data: dict) -> None:
    message_id = data.get("message_id")
    if not isinstance(message_id, str) or not message_id:
        return
    row = db.scalar(
        select(Message).where(Message.fairlead_id == message_id).options(selectinload(Message.files))
    )
    if row is None or row.deleted_at is not None:
        return
    now = datetime.now(timezone.utc)
    row.deleted_at = now
    for stored in row.files:
        if stored.deleted_at is None:
            stored.deleted_at = now


def _with_download_url(payload: dict) -> dict:
    body = dict(payload)
    reference = body.get("file_reference")
    if isinstance(reference, str) and FILE_REFERENCE.fullmatch(reference):
        channel, file_id = reference.split("/", 1)
        body["download_url"] = _signed_file_url("files", "GET", channel, file_id)
    return body


def issue_upload(db: Session, body: dict) -> dict:
    channel_id = body.get("channel_id")
    media_type = body.get("type")
    size = body.get("size_bytes")
    name = body.get("name")
    if not isinstance(channel_id, str) or CHANNEL_ID.fullmatch(channel_id) is None:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Media needs a channel id.")
    if media_type not in MEDIA_TYPES:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Media type must be image, audio, video, or file.")
    if isinstance(size, bool) or not isinstance(size, int) or size < 1 or size > settings.fairlead_upload_max_bytes:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Media needs a file size this app can store.")
    if media_type in {"video", "file"} and size > settings.chat_attachment_max_bytes:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Files and videos must be 10 MB or smaller.")
    if name is not None and not isinstance(name, str):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Media name must be a string.")
    file_id = str(uuid.uuid4())
    reference = f"{channel_id}/{file_id}"
    db.add(
        FairleadUpload(
            file_reference=reference,
            channel_id=channel_id,
            type=media_type,
            size_bytes=size,
            name=_safe_name(name),
        )
    )
    db.commit()
    return {
        "upload_url": _signed_file_url("uploads", "PUT", channel_id, file_id),
        "file_reference": reference,
    }


def _safe_name(name: str | None) -> str | None:
    if name is None:
        return None
    base = Path(name.replace("\\", "/")).name
    if base in {"", ".", ".."} or len(base) > 255:
        return None
    return base


def store_upload(
    db: Session,
    channel: str,
    file_id: str,
    content: bytes,
    *,
    sender: User | None = None,
    content_type: str | None = None,
) -> None:
    upload = db.get(FairleadUpload, f"{channel}/{file_id}")
    if upload is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Upload slot not found.")
    if len(content) != upload.size_bytes:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="The upload size does not match the slot.")
    media_type = _upload_content_type(content_type, upload.name)
    if spaces.configured():
        spaces.put_bytes(channel, file_id, content, media_type)
    else:
        path = STORAGE_DIR / channel / file_id
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    try:
        _record_chat_file(db, channel, file_id, upload, content, media_type, sender)
        db.commit()
    except Exception:
        db.rollback()
        logger.warning("Could not save the uploaded file %s on the user thread.", f"{channel}/{file_id}")


def _upload_content_type(header: str | None, name: str | None) -> str:
    if isinstance(header, str) and header.strip():
        return header.split(";", 1)[0].strip() or "application/octet-stream"
    return mimetypes.guess_type(name or "")[0] or "application/octet-stream"


def _chat_file_key(conversation_id: int, file_id: str) -> str:
    if spaces.configured():
        return spaces.storage_key(f"messages/{conversation_id}/{file_id}")
    return f"fairlead/messages/{conversation_id}/{file_id}"


def _record_chat_file(
    db: Session,
    channel: str,
    file_id: str,
    upload: FairleadUpload,
    content: bytes,
    media_type: str,
    sender: User | None,
) -> None:
    """Keep a widget upload on the same thread as a phone file, in Spaces when it is configured."""
    conversation = _conversation_for_channel(db, channel)
    if conversation is None or conversation.user is None:
        return
    key = _chat_file_key(conversation.id, file_id)
    if db.scalar(select(MessageFile.id).where(MessageFile.object_key == key)) is not None:
        return
    actor = sender if sender is not None and sender.is_active else conversation.user
    if spaces.configured():
        spaces.put_object(key, content, media_type)
        url = spaces.public_url(key)
    else:
        url = _signed_file_url("files", "GET", channel, file_id)
    now = datetime.now(timezone.utc)
    row = Message(
        conversation_id=conversation.id,
        sender_id=actor.id,
        text="",
        created_at=now,
    )
    conversation.updated_at = now
    db.add(row)
    db.flush()
    db.add(
        MessageFile(
            message_id=row.id,
            type=upload.type if upload.type in MEDIA_TYPES else "file",
            name=upload.name,
            content_type=media_type,
            size_bytes=len(content),
            object_key=key,
            url=url,
            created_at=now,
        )
    )


def _uploaded_message(db: Session, conversation: Conversation, reference: object) -> Message | None:
    if not isinstance(reference, str) or FILE_REFERENCE.fullmatch(reference) is None:
        return None
    _channel, file_id = reference.split("/", 1)
    stored = db.scalar(select(MessageFile).where(MessageFile.object_key == _chat_file_key(conversation.id, file_id)))
    if stored is None:
        return None
    return db.get(Message, stored.message_id)


def stored_file(db: Session, channel: str, file_id: str) -> tuple[bytes, str | None, str]:
    upload = db.get(FairleadUpload, f"{channel}/{file_id}")
    if upload is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found.")
    media_type = mimetypes.guess_type(upload.name or "")[0] or "application/octet-stream"
    if spaces.configured():
        try:
            content = spaces.get_bytes(channel, file_id)
        except spaces.MissingObject:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found.") from None
        return content, upload.name, media_type
    path = STORAGE_DIR / channel / file_id
    if not path.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found.")
    return path.read_bytes(), upload.name, media_type


def issue_user_token(user: User) -> dict | None:
    if not settings.fairlead_server_key or not settings.fairlead_url:
        return None
    payload = {
        "user_id": str(user.id),
        "display_name": user.display_name,
        "role": user.role,
    }
    url = settings.fairlead_url.rstrip("/") + "/api/v1/server/tokens"
    try:
        response = httpx.post(
            url,
            json=payload,
            headers={"Authorization": f"Bearer {settings.fairlead_server_key}", "Accept": "application/json"},
            timeout=5,
        )
    except httpx.HTTPError as error:
        raise FairleadError("Fairlead did not accept the token request.") from error
    if response.status_code >= 400:
        logger.warning("Fairlead token request failed: %s %s", response.status_code, response.text[:300])
        raise FairleadError("Fairlead did not accept the token request.")
    body = response.json()
    token = body.get("token")
    if not isinstance(token, str) or not token:
        raise FairleadError("Fairlead did not return a token.")
    expires_at = body.get("expires_at")
    return {"token": token, "expires_at": expires_at if isinstance(expires_at, str) else None}


def register_company_urls() -> None:
    if not settings.fairlead_server_key or not settings.fairlead_url or not settings.public_base_url:
        return
    base = settings.public_base_url.rstrip("/")
    url = settings.fairlead_url.rstrip("/") + "/api/v1/server/settings"
    try:
        response = httpx.patch(
            url,
            json={
                "webhook_url": f"{base}/fairlead/webhook",
                "history_url": f"{base}/fairlead/history",
                "media_url": f"{base}/fairlead/media",
            },
            headers={"Authorization": f"Bearer {settings.fairlead_server_key}", "Accept": "application/json"},
            timeout=5,
        )
    except httpx.HTTPError:
        logger.warning("Could not register Fairlead webhook, history, and media URLs.")
        return
    if response.status_code >= 400:
        logger.warning("Fairlead settings were not updated: %s", response.status_code)
        return
    logger.info("Registered Fairlead webhook, history, and media URLs.")


def fairlead_configured() -> bool:
    return bool(settings.fairlead_server_key and settings.fairlead_url)


def fairlead_chat_ready() -> bool:
    """Chat stays closed unless the Fairlead URL and secrets are all set."""
    return bool(
        settings.fairlead_url.strip()
        and settings.fairlead_server_key.strip()
        and settings.fairlead_webhook_secret.strip()
        and settings.fairlead_client_key.strip()
    )


def widget_settings() -> dict[str, str | int] | None:
    if (
        not settings.fairlead_url
        or not settings.fairlead_client_key
        or not settings.fairlead_ws_host
        or not settings.fairlead_ws_port
    ):
        return None
    origin = settings.fairlead_url.rstrip("/")
    return {
        "script_url": f"{origin}/widget.js",
        "api_url": f"{origin}/api/v1",
        "token_url": "/api/auth/fairlead-widget-token",
        "key": settings.fairlead_client_key,
        "host": settings.fairlead_ws_host,
        "port": settings.fairlead_ws_port,
        "scheme": settings.fairlead_ws_scheme or "https",
    }


def sync_support_channel(
    db: Session,
    conversation: Conversation,
    user: User,
    sub_admins: list[User],
) -> str | None:
    """Keep the Fairlead channel limited to this user and the sub admins.

    When Fairlead is not configured this returns None.
    """
    if not fairlead_configured():
        return None
    external_id = f"user-{user.id}"
    members = [{"user_id": str(user.id), "display_name": user.display_name, "role": "member"}]
    seen = {str(user.id)}
    for sub_admin in sub_admins:
        user_id = str(sub_admin.id)
        if user_id in seen:
            continue
        seen.add(user_id)
        members.append({"user_id": user_id, "display_name": sub_admin.display_name, "role": "member"})
    created = _server_json(
        "POST",
        "/api/v1/server/channels",
        {
            "name": user.display_name[:150],
            "external_id": external_id,
            "is_public": False,
            "members": members,
        },
    )
    channel_id = _channel_id(created)
    _server_json("PATCH", f"/api/v1/server/channels/{quote(channel_id)}", {"name": user.display_name[:150]})
    for member in members:
        _server_json(
            "PUT",
            f"/api/v1/server/channels/{quote(channel_id)}/members/{quote(member['user_id'])}",
            {"display_name": member["display_name"], "role": member["role"]},
        )
    for stale in db.scalars(select(FairleadMember).where(FairleadMember.channel_id == channel_id)).all():
        if stale.user_id in seen:
            continue
        _server_json("DELETE", f"/api/v1/server/channels/{quote(channel_id)}/members/{quote(stale.user_id)}")
        db.delete(stale)
    _remember_support_channel(db, channel_id, external_id, user.display_name, members)
    conversation.fairlead_channel_id = channel_id
    return channel_id


def _server_json(method: str, path: str, payload: dict | None = None) -> dict | None:
    url = settings.fairlead_url.rstrip("/") + path
    options: dict = {
        "headers": {
            "Authorization": f"Bearer {settings.fairlead_server_key}",
            "Accept": "application/json",
        },
        "timeout": 5,
    }
    if payload is not None:
        options["json"] = payload
    try:
        response = httpx.request(method, url, **options)
    except httpx.HTTPError as error:
        raise FairleadError("Fairlead did not accept the channel update.") from error
    if method == "DELETE" and response.status_code == 404:
        return None
    if response.status_code >= 400:
        logger.warning("Fairlead channel update failed: %s %s %s", method, path, response.status_code)
        raise FairleadError("Fairlead did not accept the channel update.")
    if response.status_code == 204 or not response.content:
        return None
    try:
        body = response.json()
    except ValueError as error:
        raise FairleadError("Fairlead did not accept the channel update.") from error
    if not isinstance(body, dict):
        raise FairleadError("Fairlead did not accept the channel update.")
    return body


def _channel_id(body: dict | None) -> str:
    data = body.get("data") if isinstance(body, dict) else None
    if isinstance(data, dict) and data.get("id") not in (None, ""):
        return str(data["id"])
    raise FairleadError("Fairlead did not accept the channel update.")


def _remember_support_channel(
    db: Session,
    channel_id: str,
    external_id: str,
    name: str,
    members: list[dict[str, str]],
) -> None:
    row = db.get(FairleadChannel, channel_id)
    if row is None:
        row = FairleadChannel(id=channel_id)
        db.add(row)
    row.external_id = external_id
    row.name = name
    for member in members:
        _keep_local_member(db, channel_id, member["user_id"], member["role"])


def _keep_local_member(db: Session, channel_id: str, user_id: str, role: str) -> None:
    member = db.scalar(
        select(FairleadMember).where(FairleadMember.channel_id == channel_id, FairleadMember.user_id == user_id)
    )
    if member is None:
        db.add(FairleadMember(channel_id=channel_id, user_id=user_id, role=role))
        return
    member.role = role

