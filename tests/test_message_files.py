from app.core.config import settings
from app.services import spaces


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _enable_spaces():
    settings.do_spaces_access_key_id = "key"
    settings.do_spaces_secret_access_key = "secret"
    settings.do_spaces_bucket = "bkp-v1"
    settings.do_spaces_endpoint = "https://blr1.digitaloceanspaces.com"
    settings.do_spaces_prefix = "bkp-v1/chat_app"


def _disable_spaces():
    settings.do_spaces_access_key_id = ""
    settings.do_spaces_secret_access_key = ""


def test_a_support_file_is_stored_in_spaces_and_the_database(client, monkeypatch):
    _enable_spaces()
    stored: dict[str, bytes] = {}

    def put_object(key: str, content: bytes, content_type: str) -> None:
        assert content_type == "image/png"
        stored[key] = content

    def get_object(key: str) -> bytes:
        return stored[key]

    monkeypatch.setattr("app.services.spaces.put_object", put_object)
    monkeypatch.setattr("app.services.spaces.get_object", get_object)
    try:
        registered = client.post(
            "/api/auth/register",
            json={
                "username": "filsender",
                "email": "filsender@example.com",
                "password": "password123",
                "display_name": "File Sender",
            },
        )
        assert registered.status_code == 201, registered.text
        token = registered.json()["access_token"]
        opened = client.get("/api/conversations", headers=_auth(token))
        thread_id = opened.json()[0]["id"]

        sent = client.post(
            f"/api/conversations/{thread_id}/messages/files",
            headers=_auth(token),
            files={"file": ("photo.png", b"image", "image/png")},
            data={"text": "See this"},
        )
        assert sent.status_code == 201, sent.text
        body = sent.json()
        assert body["text"] == "See this"
        assert body["files"][0]["type"] == "image"
        assert body["files"][0]["url"].startswith(
            f"https://bkp-v1.blr1.digitaloceanspaces.com/bkp-v1/chat_app/messages/{thread_id}/"
        )
        assert body["files"][0]["deleted_at"] is None
        assert list(stored) == [body["files"][0]["url"].split(".com/", 1)[1]]

        listed = client.get(f"/api/conversations/{thread_id}/files", headers=_auth(token))
        assert listed.status_code == 200
        assert listed.json()[0]["url"] == body["files"][0]["url"]

        downloaded = client.get(
            f"/api/conversations/{thread_id}/files/{body['files'][0]['id']}",
            headers=_auth(token),
        )
        assert downloaded.status_code == 200
        assert downloaded.content == b"image"

        removed = client.delete(
            f"/api/conversations/{thread_id}/messages/{body['id']}",
            headers=_auth(token),
        )
        assert removed.status_code == 204
        remaining = client.get(f"/api/conversations/{thread_id}/messages", headers=_auth(token))
        assert remaining.json()["messages"] == []
        kept = client.get(f"/api/conversations/{thread_id}/files", headers=_auth(token))
        assert kept.json()[0]["deleted_at"] is not None
        assert kept.json()[0]["url"] == body["files"][0]["url"]
    finally:
        _disable_spaces()


def test_uploaded_objects_are_publicly_readable(monkeypatch):
    captured: dict = {}

    class _Client:
        def put_object(self, **kwargs):
            captured.update(kwargs)

        def close(self) -> None:
            return None

    monkeypatch.setattr(spaces, "_client", lambda: _Client())
    key = "bkp-v1/chat_app/messages/1/photo"
    spaces.put_object(key, b"image", "image/jpeg")
    assert captured["Bucket"] == settings.do_spaces_bucket
    assert captured["Key"] == key
    assert captured["ACL"] == "public-read"
    assert captured["ContentType"] == "image/jpeg"
