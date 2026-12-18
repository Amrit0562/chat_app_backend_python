import json
from functools import partial

import anyio
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.api.auth import CHAT_SESSION_COOKIE
from app.core.config import settings
from app.core.security import read_user_id
from app.db.database import get_db
from app.models.user import User
from app.services.fairlead import (
    CHANNEL_ID,
    FILE_ID,
    file_signature_valid,
    history_page,
    issue_upload,
    receive_event,
    signature_valid,
    store_upload,
    stored_file,
)

router = APIRouter(tags=["fairlead"])


def _signed_body(request: Request, body: bytes) -> None:
    header = request.headers.get("fairlead-signature")
    if not signature_valid(settings.fairlead_webhook_secret, header, body):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid Fairlead signature.")


def _json_object(body: bytes) -> dict:
    try:
        parsed = json.loads(body)
    except json.JSONDecodeError:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="The body must be a JSON object.") from None
    if not isinstance(parsed, dict):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="The body must be a JSON object.")
    return parsed


def _upload_sender(request: Request, db: Session) -> User | None:
    raw = request.cookies.get(CHAT_SESSION_COOKIE)
    user_id = read_user_id(raw) if raw else None
    if user_id is None:
        return None
    user = db.get(User, user_id)
    if user is None or not user.is_active:
        return None
    return user


def _file_access(method: str, channel: str, file_id: str, expires: int, signature: str) -> None:
    if CHANNEL_ID.fullmatch(channel) is None or FILE_ID.fullmatch(file_id) is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found.")
    if not file_signature_valid(method, channel, file_id, expires, signature):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid file signature.")


@router.post("/fairlead/webhook", status_code=status.HTTP_204_NO_CONTENT, summary="Store a Fairlead event")
async def webhook(request: Request, db: Session = Depends(get_db)) -> Response:
    body = await request.body()
    _signed_body(request, body)
    await anyio.to_thread.run_sync(receive_event, db, _json_object(body))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/fairlead/history", summary="Return stored messages for a channel")
async def history(request: Request, db: Session = Depends(get_db)) -> dict:
    body = await request.body()
    _signed_body(request, body)
    return history_page(db, _json_object(body))


@router.post("/fairlead/media", summary="Reserve an upload slot")
async def media(request: Request, db: Session = Depends(get_db)) -> dict:
    body = await request.body()
    _signed_body(request, body)
    return issue_upload(db, _json_object(body))


@router.put("/fairlead/uploads/{channel}/{file_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Store uploaded bytes")
async def upload_file(
    channel: str,
    file_id: str,
    request: Request,
    expires: int,
    signature: str,
    db: Session = Depends(get_db),
) -> Response:
    _file_access("PUT", channel, file_id, expires, signature)
    content = await request.body()
    await anyio.to_thread.run_sync(
        partial(
            store_upload,
            db,
            channel,
            file_id,
            content,
            sender=_upload_sender(request, db),
            content_type=request.headers.get("content-type"),
        )
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/fairlead/files/{channel}/{file_id}", summary="Download a stored file")
def download_file(
    channel: str,
    file_id: str,
    expires: int,
    signature: str,
    db: Session = Depends(get_db),
) -> Response:
    _file_access("GET", channel, file_id, expires, signature)
    content, name, media_type = stored_file(db, channel, file_id)
    headers = {"Content-Disposition": f'inline; filename="{name}"'} if name else None
    return Response(content, media_type=media_type, headers=headers)
