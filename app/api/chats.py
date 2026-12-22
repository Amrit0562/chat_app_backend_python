from functools import partial

import anyio
from fastapi import APIRouter, Depends, File, Form, Query, UploadFile, status
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.deps import get_current_user, require_fairlead_chat
from app.db.database import get_db
from app.models import User
from app.schemas.chat import (
    ConversationOut,
    EditMessageRequest,
    MessageFileOut,
    MessageOut,
    MessagePage,
    SendMessageRequest,
)
from app.services.chats import (
    delete_message,
    edit_message,
    get_conversation,
    list_conversations,
    list_files,
    list_messages,
    mark_read,
    read_file,
    send_file,
    send_message,
)

router = APIRouter(
    prefix="/api/conversations",
    tags=["chats"],
    dependencies=[Depends(require_fairlead_chat)],
)


@router.get("", response_model=list[ConversationOut], summary="Support threads visible to the signed-in account")
def list_chats(
    q: str | None = Query(default=None, max_length=100, description="Filter by name or message text"),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[ConversationOut]:
    return list_conversations(db, user, q)


@router.get("/{conversation_id}", response_model=ConversationOut, summary="One support thread")
def read_chat(
    conversation_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ConversationOut:
    return get_conversation(db, user, conversation_id)


@router.get(
    "/{conversation_id}/messages",
    response_model=MessagePage,
    summary="Messages in a support thread, oldest first",
)
def read_messages(
    conversation_id: int,
    before: int | None = Query(default=None, ge=1, description="Return messages older than this id"),
    limit: int = Query(default=50, ge=1, le=200),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MessagePage:
    return list_messages(db, user, conversation_id, before=before, limit=limit)


@router.post(
    "/{conversation_id}/messages",
    response_model=MessageOut,
    status_code=201,
    summary="Send a text message on a support thread",
)
def post_message(
    conversation_id: int,
    body: SendMessageRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MessageOut:
    return send_message(db, user, conversation_id, body.text, body.reply_to_id)


@router.post(
    "/{conversation_id}/messages/files",
    response_model=MessageOut,
    status_code=201,
    summary="Send a file or media item on a support thread",
)
async def post_file(
    conversation_id: int,
    file: UploadFile = File(),
    text: str = Form(""),
    reply_to_id: int | None = Form(default=None, ge=1),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MessageOut:
    content = await file.read()
    return await anyio.to_thread.run_sync(
        partial(
            send_file,
            db,
            user,
            conversation_id,
            filename=file.filename,
            content_type=file.content_type,
            content=content,
            text=text,
            reply_to_id=reply_to_id,
        )
    )


@router.get(
    "/{conversation_id}/files",
    response_model=list[MessageFileOut],
    summary="Files stored for a support thread, including ones marked deleted",
)
def read_files(
    conversation_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[MessageFileOut]:
    return list_files(db, user, conversation_id)


@router.get(
    "/{conversation_id}/files/{file_id}",
    summary="Download a file stored on a support thread",
)
def download_message_file(
    conversation_id: int,
    file_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Response:
    content, stored = read_file(db, user, conversation_id, file_id)
    headers = {"Content-Disposition": f'inline; filename="{stored.name}"'} if stored.name else None
    return Response(content, media_type=stored.content_type, headers=headers)


@router.patch(
    "/{conversation_id}/messages/{message_id}",
    response_model=MessageOut,
    summary="Edit your own text message on a support thread",
)
def change_message(
    conversation_id: int,
    message_id: int,
    body: EditMessageRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MessageOut:
    return edit_message(db, user, conversation_id, message_id, body.text)


@router.delete(
    "/{conversation_id}/messages/{message_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Mark a support message and its files deleted",
)
def remove_message(
    conversation_id: int,
    message_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> None:
    delete_message(db, user, conversation_id, message_id)


@router.post(
    "/{conversation_id}/read",
    response_model=ConversationOut,
    summary="Mark a support thread as read",
)
def read_up_to_latest(
    conversation_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ConversationOut:
    return mark_read(db, user, conversation_id)
