
from fastapi import FastAPI

app = FastAPI(
    title="Chat App Backend",
    description="Backend API for a real-time messaging application",
    version="1.0.0",
)


@app.get("/")
def home():
    return {
        "message": "Chat App Backend is running",
        "status": "success",
    }


@app.get("/health")
def health_check():
    return {"status": "healthy"}
