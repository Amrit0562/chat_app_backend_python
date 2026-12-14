from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.orm import Session

from app.core.deps import get_current_user
from app.db.database import get_db
from app.models import User
from app.schemas.chat import (
    ConversationDetail,
    ConversationOut,
    CreateConversationRequest,
    MessageOut,
    MessagePage,
    SendMessageRequest,
)
from app.services.chats import (
    create_conversation,
    get_conversation,
    list_conversations,
    list_messages,
    mark_read,
    send_message,
)

router = APIRouter(prefix="/api/conversations", tags=["chats"])


@router.get("", response_model=list[ConversationOut], summary="List chats for the signed-in user")
def list_chats(
    q: str | None = Query(default=None, max_length=100, description="Filter by title, subtitle, or latest message"),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[ConversationOut]:
    return list_conversations(db, user, q)


@router.post("", response_model=ConversationOut, summary="Start a direct chat or a group")
def start_chat(
    body: CreateConversationRequest,
    response: Response,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ConversationOut:
    summary, created = create_conversation(db, user, body)
    response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
    return summary


@router.get("/{conversation_id}", response_model=ConversationDetail, summary="Chat header and members")
def read_chat(
    conversation_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ConversationDetail:
    return get_conversation(db, user, conversation_id)


@router.get(
    "/{conversation_id}/messages",
    response_model=MessagePage,
    summary="Messages in a chat, oldest first",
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
    status_code=status.HTTP_201_CREATED,
    summary="Send a text message",
)
def post_message(
    conversation_id: int,
    body: SendMessageRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> MessageOut:
    return send_message(db, user, conversation_id, body.text)


@router.post(
    "/{conversation_id}/read",
    response_model=ConversationOut,
    summary="Mark a chat as read",
)
def read_up_to_latest(
    conversation_id: int,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> ConversationOut:
    return mark_read(db, user, conversation_id)
