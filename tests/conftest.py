import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.environ["DB_ENGINE"] = "sqlite"
os.environ["DB_NAME"] = "chat_api_test"
os.environ["DO_SPACES_ACCESS_KEY_ID"] = ""
os.environ["DO_SPACES_SECRET_ACCESS_KEY"] = ""
os.environ["FAIRLEAD_URL"] = "http://fairlead.test"
os.environ["FAIRLEAD_SERVER_KEY"] = "server-key"
os.environ["FAIRLEAD_WEBHOOK_SECRET"] = "whsec_test"
os.environ["FAIRLEAD_CLIENT_KEY"] = "client-key"
os.environ["FAIRLEAD_WS_HOST"] = "fairlead.test"
os.environ["FAIRLEAD_WS_PORT"] = "6001"

db_path = ROOT / "chat_api_test.db"
if db_path.exists():
    db_path.unlink()

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app


class _FairleadResponse:
    status_code = 200
    content = b'{"token":"test-token","data":{"id":"chan-test"}}'
    text = content.decode()

    def json(self):
        return {"token": "test-token", "expires_at": None, "data": {"id": "chan-test"}}


def _fairlead_ok(*_args, **_kwargs):
    return _FairleadResponse()


httpx.post = _fairlead_ok
httpx.patch = _fairlead_ok
httpx.request = _fairlead_ok


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as test_client:
        yield test_client
