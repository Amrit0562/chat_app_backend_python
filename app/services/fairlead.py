import hashlib
import hmac
import logging
import mimetypes
import re
import time
import uuid
from pathlib import Path
from urllib.parse import quote

import httpx
from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import ROOT, settings
from app.models.chat import Conversation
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
        _store_message(db, data)
    elif event_name == "message.deleted":
        _delete_message(db, data)
    elif event_name == "channel.created":
        _require_channel(db, data.get("channel"), "channel.created needs a channel id.")
    elif event_name == "member.added":
        _add_member(db, data)
    elif event_name == "member.removed":
        _remove_member(db, data)
    elif event_name == "read.updated":
        _update_read(db, data)


def _store_message(db: Session, data: dict) -> None:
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
            detail="message.created needs a message id and a channel id.",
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
        "created_at": message.get("created_at"),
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
    return {"data": [_with_download_url(row.payload) for row in rows], "has_more": has_more}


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


def store_upload(db: Session, channel: str, file_id: str, content: bytes) -> None:
    upload = db.get(FairleadUpload, f"{channel}/{file_id}")
    if upload is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Upload slot not found.")
    if len(content) != upload.size_bytes:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="The upload size does not match the slot.")
    media_type = mimetypes.guess_type(upload.name or "")[0] or "application/octet-stream"
    if spaces.configured():
        spaces.put_bytes(channel, file_id, content, media_type)
        return
    path = STORAGE_DIR / channel / file_id
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)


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
    sub_admin: User | None,
    previous_sub_admin_id: int | None,
) -> str | None:
    """Keep the Fairlead channel limited to this user and their sub admin.

    When Fairlead is not configured the local assignment still stands and this returns None.
    """
    if not fairlead_configured():
        return None
    external_id = f"user-{user.id}"
    members = [{"user_id": str(user.id), "display_name": user.display_name, "role": "member"}]
    if sub_admin is not None:
        members.append(
            {"user_id": str(sub_admin.id), "display_name": sub_admin.display_name, "role": "member"}
        )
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
    if previous_sub_admin_id is not None and (sub_admin is None or previous_sub_admin_id != sub_admin.id):
        _server_json(
            "DELETE",
            f"/api/v1/server/channels/{quote(channel_id)}/members/{quote(str(previous_sub_admin_id))}",
        )
        _drop_local_member(db, channel_id, str(previous_sub_admin_id))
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


def _drop_local_member(db: Session, channel_id: str, user_id: str) -> None:
    member = db.scalar(
        select(FairleadMember).where(FairleadMember.channel_id == channel_id, FairleadMember.user_id == user_id)
    )
    if member is not None:
        db.delete(member)
