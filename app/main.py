from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, RedirectResponse

import app.models  # noqa: F401  (registers tables)
from app.api.admin import router as admin_router
from app.api.auth import router as auth_router
from app.api.chats import router as chats_router
from app.api.users import router as users_router
from app.db.database import Base, SessionLocal, engine
from app.services.seed import seed_super_admin

LOGIN_PAGE = Path(__file__).resolve().parent / "static" / "admin.html"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        seed_super_admin(db)
    finally:
        db.close()
    yield


app = FastAPI(
    title="Chat App Backend",
    description=(
        "API for the chat app and the admin dashboard. "
        "super_admin and master_admin have full backend access."
    ),
    version="1.0.0",
    lifespan=lifespan,
    openapi_tags=[
        {"name": "auth", "description": "Registration and login for the chat app."},
        {
            "name": "chats",
            "description": "Chat list, threads, and text messages for the app.",
        },
        {
            "name": "admin",
            "description": "User administration. Changing roles requires super_admin or master_admin.",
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
app.include_router(users_router)
app.include_router(chats_router)
app.include_router(admin_router)


@app.get("/", include_in_schema=False)
def login_page():
    return FileResponse(LOGIN_PAGE, headers={"Cache-Control": "no-cache"})


@app.get("/health")
def health_check():
    return {"status": "healthy"}


@app.get("/admin", include_in_schema=False)
def admin_shortcut():
    return RedirectResponse(url="/", status_code=307)
