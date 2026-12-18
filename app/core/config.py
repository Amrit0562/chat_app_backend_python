from pathlib import Path
from urllib.parse import quote_plus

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
    db_engine: str = "MySQL"
    db_name: str = "chat_app"
    db_user: str = "root"
    db_password: str = "root"
    db_host: str = "127.0.0.1"
    db_port: int = 3306
    jwt_secret_key: str = "dev-only-change-me"
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 30
    public_base_url: str = "http://127.0.0.1:8000"
    fairlead_url: str = ""
    fairlead_server_key: str = ""
    fairlead_webhook_secret: str = ""
    fairlead_client_key: str = ""
    fairlead_ws_host: str = ""
    fairlead_ws_port: int = 0
    fairlead_ws_scheme: str = "https"
    fairlead_upload_ttl_minutes: int = 15
    fairlead_upload_max_bytes: int = 100 * 1024 * 1024
    chat_attachment_max_bytes: int = 10 * 1024 * 1024
    do_spaces_access_key_id: str = ""
    do_spaces_secret_access_key: str = ""
    do_spaces_region: str = "blr1"
    do_spaces_bucket: str = "bkp-v1"
    do_spaces_endpoint: str = "https://blr1.digitaloceanspaces.com"
    do_spaces_prefix: str = "bkp-v1/chat_app"

    def sqlalchemy_url(self) -> str:
        engine = self.db_engine.strip().lower()
        if engine in {"sqlite", "sqlite3"}:
            return f"sqlite:///./{self.db_name}.db"
        user = quote_plus(self.db_user)
        password = quote_plus(self.db_password)
        return (
            f"mysql+pymysql://{user}:{password}@{self.db_host}:{self.db_port}/"
            f"{self.db_name}?charset=utf8mb4"
        )


settings = Settings()
