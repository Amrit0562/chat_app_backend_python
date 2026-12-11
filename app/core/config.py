from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "Chat App Backend"
    app_env: str = "development"
    app_debug: bool = True
    database_url: str = "sqlite:///./chat_app.db"
    jwt_secret_key: str = "dev-only-change-me"
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 30
    super_admin_username: str = "superadmin"
    super_admin_email: str = "superadmin@example.com"
    super_admin_password: str = "ChangeMe123!"


settings = Settings()
