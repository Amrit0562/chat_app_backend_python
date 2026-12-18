from datetime import datetime, timezone

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_serializer

from app.core.roles import UserRole


class UserPublic(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    username: str
    email: str
    display_name: str
    role: str
    is_active: bool
    full_backend_access: bool
    can_open_admin: bool
    created_at: datetime

    @field_serializer("created_at")
    def serialize_created_at(self, value: datetime) -> str:
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class AdminUserOut(UserPublic):
    can_change_role: bool


class FairleadSession(BaseModel):
    token: str
    expires_at: str | None = None


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user: UserPublic
    fairlead: FairleadSession | None = None


class RegisterRequest(BaseModel):
    username: str = Field(min_length=3, max_length=50, pattern=r"^[A-Za-z0-9_]+$")
    email: EmailStr = Field(max_length=255)
    password: str = Field(min_length=8, max_length=128)
    display_name: str | None = Field(default=None, max_length=100)


class LoginRequest(BaseModel):
    username: str = Field(
        min_length=1,
        max_length=255,
        description="Username or email",
    )
    password: str = Field(min_length=1, max_length=128)


class AdminCreateUser(BaseModel):
    username: str = Field(min_length=3, max_length=50, pattern=r"^[A-Za-z0-9_]+$")
    email: EmailStr = Field(max_length=255)
    password: str = Field(min_length=8, max_length=128)
    display_name: str | None = Field(default=None, max_length=100)
    role: UserRole = UserRole.USER


class RoleUpdateRequest(BaseModel):
    role: UserRole


class ChatWidgetOut(BaseModel):
    channel_id: str
    script_url: str
    api_url: str
    token_url: str
    key: str
    host: str
    port: int
    scheme: str


class ChatInboxItem(BaseModel):
    user_id: int
    conversation_id: int | None
    channel_id: str | None = None
    display_name: str
    username: str
    unread: int
    preview: str | None
    latest_message_id: int | None
    revision: str
    sent_at: datetime | None

    @field_serializer("sent_at")
    def serialize_sent_at(self, value: datetime | None) -> str | None:
        if value is None:
            return None
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class RoleOption(BaseModel):
    value: str
    label: str


class AdminMeta(BaseModel):
    full_backend_access: bool
    assignable_roles: list[RoleOption]
    roles: list[RoleOption]
