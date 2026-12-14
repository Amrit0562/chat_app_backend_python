from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.deps import get_current_user
from app.db.database import get_db
from app.models import User
from app.schemas.chat import ChatUserOut
from app.services.chats import search_users

router = APIRouter(prefix="/api/users", tags=["chats"])


@router.get("", response_model=list[ChatUserOut], summary="People you can message")
def list_people(
    q: str | None = Query(default=None, max_length=100, description="Match username or display name"),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[ChatUserOut]:
    return search_users(db, user, q)
