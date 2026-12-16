from datetime import datetime, timezone

from pydantic import BaseModel, Field, field_serializer, field_validator


def as_utc_iso(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class MessageFileOut(BaseModel):
    id: int
    type: str
    name: str | None
    content_type: str
    size_bytes: int
    url: str
    deleted_at: datetime | None = None

    @field_serializer("deleted_at")
    def serialize_deleted_at(self, value: datetime | None) -> str | None:
        if value is None:
            return None
        return as_utc_iso(value)


class MessageOut(BaseModel):
    id: int
    text: str
    is_mine: bool
    sent_at: datetime
    sender_name: str
    files: list[MessageFileOut] = []

    @field_serializer("sent_at")
    def serialize_sent_at(self, value: datetime) -> str:
        return as_utc_iso(value)


class ConversationOut(BaseModel):
    id: int
    title: str
    initials: str
    color: str
    subtitle: str
    unread: int
    latest: MessageOut | None


class MessagePage(BaseModel):
    messages: list[MessageOut]
    has_more: bool


class SendMessageRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)

    @field_validator("text")
    @classmethod
    def not_blank(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Message cannot be empty")
        if len(cleaned) > 4000:
            raise ValueError("Message is too long")
        return cleaned
