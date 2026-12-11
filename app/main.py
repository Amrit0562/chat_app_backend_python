from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

import app.models  # noqa: F401  (registers tables)
from app.api.admin import router as admin_router
from app.api.auth import router as auth_router
from app.db.database import Base, SessionLocal, engine
from app.services.seed import seed_super_admin

ADMIN_PAGE = Path(__file__).resolve().parent / "static" / "admin.html"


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
app.include_router(admin_router)


@app.get("/")
def home():
    return {
        "message": "Chat App Backend is running",
        "status": "success",
        "admin_dashboard": "/admin",
        "docs": "/docs",
    }


@app.get("/health")
def health_check():
    return {"status": "healthy"}


@app.get("/admin", include_in_schema=False)
def admin_dashboard():
    return FileResponse(ADMIN_PAGE, headers={"Cache-Control": "no-cache"})
