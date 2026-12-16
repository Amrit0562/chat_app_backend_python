import hashlib
import hmac
import json
import time
from urllib.parse import urlparse

from app.core.config import settings

SECRET = "whsec_test"


def _sign(body: bytes, secret: str = SECRET, timestamp: int | None = None) -> str:
    stamp = str(int(time.time()) if timestamp is None else timestamp)
    digest = hmac.new(secret.encode(), f"{stamp}.".encode() + body, hashlib.sha256).hexdigest()
    return f"t={stamp},v1={digest}"


def _post(client, path: str, payload: dict, *, signature: str | None = None):
    body = json.dumps(payload).encode()
    headers = {"Fairlead-Signature": signature if signature is not None else _sign(body)}
    return client.post(path, content=body, headers=headers)


def test_webhook_rejects_a_bad_signature(client):
    settings.fairlead_webhook_secret = SECRET
    response = _post(
        client,
        "/fairlead/webhook",
        {"id": "evt_bad", "event": "channel.created", "data": {"channel": {"id": "chan"}}},
        signature="t=1,v1=" + "ab" * 32,
    )
    assert response.status_code == 401


def test_webhook_stores_a_message_once_and_history_returns_it(client):
    settings.fairlead_webhook_secret = SECRET
    payload = {
        "id": "evt_message_1",
        "event": "message.created",
        "created_at": "2026-12-15T00:00:00Z",
        "data": {
            "channel": {"id": "chan1", "name": "Support"},
            "message": {
                "id": "msg1",
                "channel_id": "chan1",
                "type": "text",
                "text": "hello",
                "sender": {"id": "1", "display_name": "Ada"},
                "created_at": "2026-12-15T00:00:00Z",
            },
        },
    }
    first = _post(client, "/fairlead/webhook", payload)
    second = _post(client, "/fairlead/webhook", payload)
    assert first.status_code == 204
    assert second.status_code == 204

    history = _post(client, "/fairlead/history", {"channel_id": "chan1", "direction": "before", "limit": 50})
    assert history.status_code == 200
    body = history.json()
    assert body["has_more"] is False
    assert [item["id"] for item in body["data"]] == ["msg1"]
    assert body["data"][0]["text"] == "hello"


def test_media_upload_and_download(client):
    settings.fairlead_webhook_secret = SECRET
    settings.public_base_url = "http://127.0.0.1:8000"
    reserved = _post(
        client,
        "/fairlead/media",
        {"channel_id": "chan1", "type": "image", "size_bytes": 5, "name": "note.txt"},
    )
    assert reserved.status_code == 200, reserved.text
    slot = reserved.json()
    parsed = urlparse(slot["upload_url"])
    uploaded = client.put(f"{parsed.path}?{parsed.query}", content=b"hello")
    assert uploaded.status_code == 204, uploaded.text

    saved = _post(
        client,
        "/fairlead/webhook",
        {
            "id": "evt_file_1",
            "event": "message.created",
            "data": {
                "message": {
                    "id": "msgfile",
                    "channel_id": "chan1",
                    "type": "image",
                    "file_reference": slot["file_reference"],
                }
            },
        },
    )
    assert saved.status_code == 204, saved.text
    history = _post(client, "/fairlead/history", {"channel_id": "chan1"}).json()
    download_url = next(item["download_url"] for item in history["data"] if item["id"] == "msgfile")
    parsed_download = urlparse(download_url)
    downloaded = client.get(f"{parsed_download.path}?{parsed_download.query}")
    assert downloaded.status_code == 200
    assert downloaded.content == b"hello"


def test_message_files_are_stored_in_spaces(client, monkeypatch):
    settings.fairlead_webhook_secret = SECRET
    settings.public_base_url = "http://127.0.0.1:8000"
    settings.do_spaces_access_key_id = "key"
    settings.do_spaces_secret_access_key = "secret"
    settings.do_spaces_bucket = "bkp-v1"
    settings.do_spaces_endpoint = "https://blr1.digitaloceanspaces.com"
    settings.do_spaces_prefix = "bkp-v1/chat_app"
    stored: dict[str, bytes] = {}

    def put_bytes(channel: str, file_id: str, content: bytes, content_type: str) -> None:
        assert content_type == "text/plain"
        stored[f"bkp-v1/chat_app/{channel}/{file_id}"] = content

    def get_bytes(channel: str, file_id: str) -> bytes:
        return stored[f"bkp-v1/chat_app/{channel}/{file_id}"]

    monkeypatch.setattr("app.services.spaces.put_bytes", put_bytes)
    monkeypatch.setattr("app.services.spaces.get_bytes", get_bytes)
    reserved = _post(
        client,
        "/fairlead/media",
        {"channel_id": "space1", "type": "file", "size_bytes": 5, "name": "clip.txt"},
    )
    assert reserved.status_code == 200, reserved.text
    slot = reserved.json()
    parsed = urlparse(slot["upload_url"])
    uploaded = client.put(f"{parsed.path}?{parsed.query}", content=b"hello")
    assert uploaded.status_code == 204, uploaded.text
    assert list(stored) == [f"bkp-v1/chat_app/{slot['file_reference']}"]
    saved = _post(
        client,
        "/fairlead/webhook",
        {
            "id": "evt_space_1",
            "event": "message.created",
            "data": {
                "message": {
                    "id": "msgspace",
                    "channel_id": "space1",
                    "type": "file",
                    "file_reference": slot["file_reference"],
                }
            },
        },
    )
    assert saved.status_code == 204, saved.text
    history = _post(client, "/fairlead/history", {"channel_id": "space1"}).json()
    download_url = next(item["download_url"] for item in history["data"] if item["id"] == "msgspace")
    parsed_download = urlparse(download_url)
    downloaded = client.get(f"{parsed_download.path}?{parsed_download.query}")
    assert downloaded.status_code == 200
    assert downloaded.content == b"hello"
    settings.do_spaces_access_key_id = ""
    settings.do_spaces_secret_access_key = ""


def test_login_still_works_when_fairlead_is_not_configured(client):
    settings.fairlead_server_key = ""
    settings.fairlead_url = ""
    response = client.post(
        "/api/auth/register",
        json={
            "username": "fairleaduser",
            "email": "fairleaduser@example.com",
            "password": "password123",
            "display_name": "Fair Lead",
        },
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["fairlead"] is None
    token = body["access_token"]
    retry = client.post("/api/auth/fairlead-token", headers={"Authorization": f"Bearer {token}"})
    assert retry.status_code == 503
