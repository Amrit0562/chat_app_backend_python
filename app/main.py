from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, RedirectResponse

import app.models  # noqa: F401  (registers tables)
from app.api.admin import router as admin_router
from app.api.auth import router as auth_router
from app.api.chats import router as chats_router
from app.api.fairlead import router as fairlead_router
from app.db.database import (
    Base,
    SessionLocal,
    engine,
    ensure_message_delete_column,
    ensure_read_timestamp_column,
    ensure_support_assignment_columns,
    rebuild_legacy_direct_chats,
    rename_messaging_tables,
)
from app.services.fairlead import register_company_urls
from app.services.seed import seed_super_admin

LOGIN_PAGE = Path(__file__).resolve().parent / "static" / "admin.html"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    rename_messaging_tables()
    Base.metadata.create_all(bind=engine)
    rebuild_legacy_direct_chats()
    ensure_message_delete_column()
    ensure_read_timestamp_column()
    ensure_support_assignment_columns()
    db = SessionLocal()
    try:
        seed_super_admin(db)
    finally:
        db.close()
    register_company_urls()
    yield


app = FastAPI(
    title="Chat App Backend",
    description=(
        "Users message the platform. A sub admin reads those threads and replies, including files. "
        "A user sees replies as Platform Admin."
    ),
    version="1.0.0",
    lifespan=lifespan,
    openapi_tags=[
        {"name": "auth", "description": "Registration and login for the chat app."},
        {
            "name": "chats",
            "description": "One support thread per user. A sub admin can read it and reply, including files.",
        },
        {
            "name": "admin",
            "description": "User administration. Changing roles requires super_admin or master_admin.",
        },
        {
            "name": "fairlead",
            "description": "Endpoints Fairlead calls to store messages, read history, and move files.",
        },
    ],
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth_router)
app.include_router(chats_router)
app.include_router(admin_router)
app.include_router(fairlead_router)


@app.get("/", include_in_schema=False)
def login_page():
    return FileResponse(LOGIN_PAGE, headers={"Cache-Control": "no-cache"})


@app.get("/health")
def health_check():
    return {"status": "healthy"}


@app.get("/admin", include_in_schema=False)
def admin_shortcut():
    return RedirectResponse(url="/", status_code=307)


@app.get("/chat", include_in_schema=False)
def chat_page():
    return FileResponse(LOGIN_PAGE, headers={"Cache-Control": "no-cache"})
