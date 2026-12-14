from datetime import datetime, timezone

from pydantic import BaseModel, Field, field_serializer, field_validator, model_validator


def as_utc_iso(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class ChatUserOut(BaseModel):
    id: int
    username: str
    display_name: str
    initials: str
    color: str


class MessageOut(BaseModel):
    id: int
    text: str
    is_mine: bool
    sent_at: datetime
    sender_id: int
    sender_name: str

    @field_serializer("sent_at")
    def serialize_sent_at(self, value: datetime) -> str:
        return as_utc_iso(value)


class ConversationOut(BaseModel):
    id: int
    title: str
    initials: str
    color: str
    subtitle: str
    is_group: bool
    unread: int
    peer_id: int | None
    latest: MessageOut | None


class MemberOut(BaseModel):
    id: int
    username: str
    display_name: str
    initials: str
    color: str


class ConversationDetail(ConversationOut):
    members: list[MemberOut]


class MessagePage(BaseModel):
    messages: list[MessageOut]
    has_more: bool


class CreateConversationRequest(BaseModel):
    title: str | None = Field(default=None, max_length=100)
    member_ids: list[int] = Field(min_length=1, max_length=50)

    @model_validator(mode="after")
    def check_shape(self) -> "CreateConversationRequest":
        title = (self.title or "").strip()
        self.title = title or None
        self.member_ids = list(dict.fromkeys(self.member_ids))
        if not self.member_ids:
            raise ValueError("Choose at least one person")
        if self.title is None and len(self.member_ids) > 1:
            raise ValueError("A group chat needs a title")
        return self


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
