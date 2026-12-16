import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.environ["DB_ENGINE"] = "sqlite"
os.environ["DB_NAME"] = "chat_api_test"
os.environ["DO_SPACES_ACCESS_KEY_ID"] = ""
os.environ["DO_SPACES_SECRET_ACCESS_KEY"] = ""

db_path = ROOT / "chat_api_test.db"
if db_path.exists():
    db_path.unlink()

import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as test_client:
        yield test_client
