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


def test_webhook_stores_an_edit_and_keeps_the_original_time(client):
    settings.fairlead_webhook_secret = SECRET
    message = {
        "id": "msg_edit",
        "channel_id": "chan_edit",
        "type": "text",
        "text": "helo",
        "sender": {"id": "1", "display_name": "Ada"},
        "created_at": "2026-12-15T00:00:00Z",
    }
    created = {"id": "evt_edit_1", "event": "message.created", "data": {"channel": {"id": "chan_edit"}, "message": message}}
    updated = {
        "id": "evt_edit_2",
        "event": "message.updated",
        "data": {
            "channel": {"id": "chan_edit"},
            "message": {**message, "text": "hello", "created_at": None, "edited_at": "2026-12-15T00:05:00Z"},
            "edited_by": {"id": "1"},
        },
    }
    assert _post(client, "/fairlead/webhook", created).status_code == 204
    assert _post(client, "/fairlead/webhook", updated).status_code == 204

    history = _post(client, "/fairlead/history", {"channel_id": "chan_edit", "direction": "before", "limit": 50})
    row = history.json()["data"][0]
    assert row["text"] == "hello"
    assert row["created_at"] == "2026-12-15T00:00:00Z"
    assert row["edited_at"] == "2026-12-15T00:05:00Z"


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


def test_widget_media_and_text_are_stored_on_the_user_thread(client, monkeypatch):
    from sqlalchemy import select

    from app.db.database import SessionLocal
    from app.models.chat import Conversation

    settings.fairlead_webhook_secret = SECRET
    settings.do_spaces_access_key_id = "key"
    settings.do_spaces_secret_access_key = "secret"
    settings.do_spaces_bucket = "bkp-v1"
    settings.do_spaces_endpoint = "https://blr1.digitaloceanspaces.com"
    settings.do_spaces_prefix = "bkp-v1/chat_app"
    stored: dict[str, bytes] = {}

    def put_bytes(channel: str, file_id: str, content: bytes, content_type: str) -> None:
        stored[f"{channel}/{file_id}"] = content

    def put_object(key: str, content: bytes, content_type: str) -> None:
        assert content_type == "image/png"
        stored[key] = content

    monkeypatch.setattr("app.services.spaces.put_bytes", put_bytes)
    monkeypatch.setattr("app.services.spaces.put_object", put_object)
    try:
        registered = client.post(
            "/api/auth/register",
            json={
                "username": "mediauser",
                "email": "mediauser@example.com",
                "password": "password123",
                "display_name": "Media User",
            },
        )
        assert registered.status_code == 201, registered.text
        user = registered.json()["user"]
        user_token = registered.json()["access_token"]
        super_login = client.post(
            "/api/auth/login",
            json={"username": "superadmin", "password": "ChangeMe123!"},
        )
        assert super_login.status_code == 200, super_login.text
        created = client.post(
            "/api/admin/users",
            headers={"Authorization": f"Bearer {super_login.json()['access_token']}"},
            json={
                "username": "mediasub",
                "email": "mediasub@example.com",
                "password": "password123",
                "display_name": "Media Sub",
                "role": "sub_admin",
            },
        )
        assert created.status_code == 201, created.text
        sub_login = client.post("/api/auth/login", json={"username": "mediasub", "password": "password123"})
        sub_token = sub_login.json()["access_token"]
        sub_id = sub_login.json()["user"]["id"]
        opened = client.get("/api/conversations", headers={"Authorization": f"Bearer {user_token}"})
        thread_id = opened.json()[0]["id"]
        db = SessionLocal()
        try:
            conversation = db.scalar(select(Conversation).where(Conversation.id == thread_id))
            conversation.fairlead_channel_id = "mediachan"
            db.commit()
        finally:
            db.close()

        client.cookies.set("chat_session", sub_token)
        reserved = _post(
            client,
            "/fairlead/media",
            {"channel_id": "mediachan", "type": "image", "size_bytes": 5, "name": "photo.png"},
        )
        assert reserved.status_code == 200, reserved.text
        slot = reserved.json()
        parsed = urlparse(slot["upload_url"])
        uploaded = client.put(
            f"{parsed.path}?{parsed.query}",
            content=b"hello",
            headers={"Content-Type": "image/png"},
        )
        assert uploaded.status_code == 204, uploaded.text
        client.cookies.clear()

        phone = client.get(f"/api/conversations/{thread_id}/messages", headers={"Authorization": f"Bearer {user_token}"})
        assert phone.status_code == 200, phone.text
        messages = phone.json()["messages"]
        assert len(messages) == 1
        assert messages[0]["files"][0]["type"] == "image"
        assert messages[0]["files"][0]["url"].startswith(
            f"https://bkp-v1.blr1.digitaloceanspaces.com/bkp-v1/chat_app/messages/{thread_id}/"
        )
        assert messages[0]["sender_name"] == "Media Sub"
        assert messages[0]["is_mine"] is False

        saved = _post(
            client,
            "/fairlead/webhook",
            {
                "id": "evt_media_1",
                "event": "message.created",
                "data": {
                    "channel": {"id": "mediachan", "external_id": f"user-{user['id']}"},
                    "message": {
                        "id": "msgphoto",
                        "channel_id": "mediachan",
                        "type": "image",
                        "text": "The receipt",
                        "file_reference": slot["file_reference"],
                        "sender": {"id": str(sub_id), "display_name": "Media Sub"},
                        "created_at": "2026-12-17T12:00:00Z",
                    },
                },
            },
        )
        assert saved.status_code == 204, saved.text
        noted = _post(
            client,
            "/fairlead/webhook",
            {
                "id": "evt_media_text",
                "event": "message.created",
                "data": {
                    "channel": {"id": "mediachan", "external_id": f"user-{user['id']}"},
                    "message": {
                        "id": "msgnote",
                        "channel_id": "mediachan",
                        "type": "text",
                        "text": "I can see it",
                        "sender": {"id": str(sub_id), "display_name": "Media Sub"},
                        "created_at": "2026-12-17T12:01:00Z",
                    },
                },
            },
        )
        assert noted.status_code == 204, noted.text

        history = _post(client, "/fairlead/history", {"channel_id": "mediachan", "direction": "before", "limit": 50})
        assert history.status_code == 200, history.text
        rows = history.json()["data"]
        assert [row["id"] for row in rows] == ["msgphoto", "msgnote"]
        assert rows[0]["type"] == "image"
        assert rows[0]["text"] == "The receipt"
        assert rows[0]["download_url"] == messages[0]["files"][0]["url"]
        assert rows[0]["metadata"]["size_bytes"] == 5
        assert rows[1]["text"] == "I can see it"
        again = client.get(f"/api/conversations/{thread_id}/messages", headers={"Authorization": f"Bearer {user_token}"})
        assert len(again.json()["messages"]) == 2
        opened = client.post(
            f"/api/conversations/{thread_id}/read",
            headers={"Authorization": f"Bearer {user_token}"},
        )
        assert opened.status_code == 200, opened.text
        seen = _post(client, "/fairlead/history", {"channel_id": "mediachan", "direction": "before", "limit": 50})
        photo = next(row for row in seen.json()["data"] if row["id"] == "msgphoto")
        assert photo["delivered_at"]
        assert photo["read_at"]
    finally:
        settings.do_spaces_access_key_id = ""
        settings.do_spaces_secret_access_key = ""


def test_files_and_videos_over_10_mb_are_refused(client):
    settings.fairlead_webhook_secret = SECRET
    reserved = _post(
        client,
        "/fairlead/media",
        {"channel_id": "chan1", "type": "video", "size_bytes": 10 * 1024 * 1024 + 1, "name": "clip.mp4"},
    )
    assert reserved.status_code == 422, reserved.text
    assert "10 MB" in reserved.json()["detail"]


def test_login_still_works_when_fairlead_is_not_configured(client):
    settings.fairlead_server_key = ""
    settings.fairlead_url = ""
    settings.fairlead_webhook_secret = ""
    settings.fairlead_client_key = ""
    try:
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
        assert retry.json()["detail"] == "Chat is unavailable because Fairlead is not configured."
        blocked = client.get("/api/conversations", headers={"Authorization": f"Bearer {token}"})
        assert blocked.status_code == 503
        assert blocked.json()["detail"] == "Chat is unavailable because Fairlead is not configured."
        sent = client.post(
            "/api/conversations/1/messages",
            headers={"Authorization": f"Bearer {token}"},
            json={"text": "This should not send"},
        )
        assert sent.status_code == 503
        assert sent.json()["detail"] == "Chat is unavailable because Fairlead is not configured."

        super_login = client.post(
            "/api/auth/login",
            json={"username": "superadmin", "password": "ChangeMe123!"},
        )
        assert super_login.status_code == 200, super_login.text
        created = client.post(
            "/api/admin/users",
            headers={"Authorization": f"Bearer {super_login.json()['access_token']}"},
            json={
                "username": "fairleadsub",
                "email": "fairleadsub@example.com",
                "password": "password123",
                "display_name": "Fair Lead Sub",
                "role": "sub_admin",
            },
        )
        assert created.status_code == 201, created.text
        sub_login = client.post("/api/auth/login", json={"username": "fairleadsub", "password": "password123"})
        assert sub_login.status_code == 200, sub_login.text
        sub_token = sub_login.json()["access_token"]
        inbox = client.get("/api/admin/inbox", headers={"Authorization": f"Bearer {sub_token}"})
        assert inbox.status_code == 503
        assert inbox.json()["detail"] == "Chat is unavailable because Fairlead is not configured."
        widget = client.get(
            "/api/admin/chat-widget?user_id=" + str(body["user"]["id"]),
            headers={"Authorization": f"Bearer {sub_token}"},
        )
        assert widget.status_code == 503
        assert widget.json()["detail"] == "Chat is unavailable because Fairlead is not configured."
        client.cookies.set("chat_session", sub_token)
        panel = client.get("/api/auth/fairlead-widget-token")
        assert panel.status_code == 503
        assert panel.json()["detail"] == "Chat is unavailable because Fairlead is not configured."
        client.cookies.clear()
    finally:
        from tests.fairlead_settings import restore_fairlead_settings

        restore_fairlead_settings()
