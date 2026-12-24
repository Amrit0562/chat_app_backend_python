import hashlib
import hmac
import json
import time

import pytest

from app.core.config import settings

SECRET = "whsec_panel"


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _register(client, username: str, display_name: str) -> tuple[str, dict]:
    response = client.post(
        "/api/auth/register",
        json={
            "username": username,
            "email": f"{username}@example.com",
            "password": "password123",
            "display_name": display_name,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()["access_token"], response.json()["user"]


def _sub_admin(client, username: str, display_name: str) -> tuple[str, dict]:
    super_login = client.post("/api/auth/login", json={"username": "superadmin", "password": "ChangeMe123!"})
    created = client.post(
        "/api/admin/users",
        headers=_auth(super_login.json()["access_token"]),
        json={
            "username": username,
            "email": f"{username}@example.com",
            "password": "password123",
            "display_name": display_name,
            "role": "sub_admin",
        },
    )
    assert created.status_code == 201, created.text
    login = client.post("/api/auth/login", json={"username": username, "password": "password123"})
    return login.json()["access_token"], login.json()["user"]


def _thread(client, token: str, channel_id: str) -> int:
    from sqlalchemy import select

    from app.db.database import SessionLocal
    from app.models.chat import Conversation

    thread_id = client.get("/api/conversations", headers=_auth(token)).json()[0]["id"]
    db = SessionLocal()
    try:
        db.scalar(select(Conversation).where(Conversation.id == thread_id)).fairlead_channel_id = channel_id
        db.commit()
    finally:
        db.close()
    return thread_id


def _history(client, channel_id: str) -> list[dict]:
    body = json.dumps({"channel_id": channel_id, "direction": "before", "limit": 50}).encode()
    stamp = str(int(time.time()))
    digest = hmac.new(SECRET.encode(), f"{stamp}.".encode() + body, hashlib.sha256).hexdigest()
    response = client.post(
        "/fairlead/history",
        content=body,
        headers={"Fairlead-Signature": f"t={stamp},v1={digest}", "Content-Type": "application/json"},
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]


@pytest.fixture
def panel(monkeypatch):
    settings.fairlead_webhook_secret = SECRET
    settings.fairlead_server_key = "server-key"
    settings.fairlead_url = "http://fairlead.test"
    settings.fairlead_client_key = "client-key"
    settings.do_spaces_access_key_id = "key"
    settings.do_spaces_secret_access_key = "secret"
    settings.do_spaces_bucket = "bkp-v1"
    settings.do_spaces_endpoint = "https://blr1.digitaloceanspaces.com"
    settings.do_spaces_prefix = "bkp-v1/chat_app"
    copies: list[tuple[str, str]] = []
    monkeypatch.setattr("app.services.spaces.put_object", lambda key, content, content_type: None)
    monkeypatch.setattr(
        "app.services.spaces.copy_object",
        lambda source, key, content_type: copies.append((source, key)),
    )
    yield copies
    settings.do_spaces_access_key_id = ""
    settings.do_spaces_secret_access_key = ""


def test_seen_waits_for_the_user_and_keeps_each_message_time(client, panel):
    user_token, _user = _register(client, "seenuser", "Seen User")
    sub_token, _sub = _sub_admin(client, "seensub", "Seen Sub")
    other_token, _other = _sub_admin(client, "seenother", "Seen Other")
    thread_id = _thread(client, user_token, "seenchan")

    first = client.post(f"/api/conversations/{thread_id}/messages", headers=_auth(sub_token), json={"text": "Hello"})
    assert first.status_code == 201, first.text
    client.post(f"/api/conversations/{thread_id}/read", headers=_auth(other_token))

    rows = _history(client, "seenchan")
    assert rows[0]["read_at"] is None
    assert rows[0]["delivered_at"] is None

    phone = client.get(f"/api/conversations/{thread_id}/messages", headers=_auth(user_token))
    assert phone.json()["messages"][0]["delivered_at"]
    assert phone.json()["messages"][0]["read_at"] is None

    client.post(f"/api/conversations/{thread_id}/read", headers=_auth(user_token))
    read_first = _history(client, "seenchan")[0]["read_at"]
    assert read_first

    time.sleep(1.1)
    client.post(f"/api/conversations/{thread_id}/messages", headers=_auth(sub_token), json={"text": "Still there?"})
    client.post(f"/api/conversations/{thread_id}/read", headers=_auth(user_token))
    rows = _history(client, "seenchan")
    assert rows[0]["read_at"] == read_first
    assert rows[1]["read_at"] and rows[1]["read_at"] != read_first


def test_panel_edits_in_place_and_deletes_for_everyone(client, panel):
    user_token, _user = _register(client, "edituser", "Edit User")
    sub_token, _sub = _sub_admin(client, "editsub", "Edit Sub")
    other_token, _other = _sub_admin(client, "editother", "Edit Other")
    thread_id = _thread(client, user_token, "editchan")
    first = client.post(f"/api/conversations/{thread_id}/messages", headers=_auth(sub_token), json={"text": "Helo"})
    second = client.post(f"/api/conversations/{thread_id}/messages", headers=_auth(sub_token), json={"text": "Bye"})
    reference = f"native-{first.json()['id']}"

    refused = client.patch(f"/api/admin/chat-messages/{reference}", headers=_auth(other_token), json={"text": "Nope"})
    assert refused.status_code == 403
    edited = client.patch(f"/api/admin/chat-messages/{reference}", headers=_auth(sub_token), json={"text": "Hello"})
    assert edited.status_code == 204, edited.text

    rows = _history(client, "editchan")
    assert [row["text"] for row in rows] == ["Hello", "Bye"]
    assert rows[0]["edited_at"]
    phone = client.get(f"/api/conversations/{thread_id}/messages", headers=_auth(user_token)).json()["messages"]
    assert phone[0]["text"] == "Hello" and phone[0]["edited_at"]

    removed = client.delete(f"/api/admin/chat-messages/native-{second.json()['id']}", headers=_auth(sub_token))
    assert removed.status_code == 204, removed.text
    assert [row["text"] for row in _history(client, "editchan")] == ["Hello"]
    phone = client.get(f"/api/conversations/{thread_id}/messages", headers=_auth(user_token)).json()["messages"]
    assert [message["text"] for message in phone] == ["Hello"]


def test_panel_forwards_text_and_photos_to_several_users(client, panel):
    user_token, _user = _register(client, "fwdfrom", "Forward From")
    first_token, first = _register(client, "fwdone", "Forward One")
    second_token, second = _register(client, "fwdtwo", "Forward Two")
    sub_token, _sub = _sub_admin(client, "fwdsub", "Forward Sub")
    thread_id = _thread(client, user_token, "fwdchan")
    photo = client.post(
        f"/api/conversations/{thread_id}/messages/files",
        headers=_auth(user_token),
        files={"file": ("receipt.png", b"image", "image/png")},
        data={"text": "My receipt"},
    )
    assert photo.status_code == 201, photo.text
    reference = _history(client, "fwdchan")[0]["id"]

    forwarded = client.post(
        f"/api/admin/chat-messages/{reference}/forward",
        headers=_auth(sub_token),
        json={"user_ids": [first["id"], second["id"]]},
    )
    assert forwarded.status_code == 200, forwarded.text
    assert forwarded.json() == {"forwarded": 2}
    assert len(panel) == 2

    for token in (first_token, second_token):
        target_id = client.get("/api/conversations", headers=_auth(token)).json()[0]["id"]
        messages = client.get(f"/api/conversations/{target_id}/messages", headers=_auth(token)).json()["messages"]
        assert messages[-1]["forwarded"] is True
        assert messages[-1]["text"] == "My receipt"
        assert messages[-1]["files"][0]["type"] == "image"
        assert f"/bkp-v1/chat_app/messages/{target_id}/" in messages[-1]["files"][0]["url"]


def test_replies_show_the_quoted_message(client, panel):
    user_token, _user = _register(client, "replyuser", "Reply User")
    thread_id = _thread(client, user_token, "replychan")
    asked = client.post(f"/api/conversations/{thread_id}/messages", headers=_auth(user_token), json={"text": "Is it open?"})
    answered = client.post(
        f"/api/conversations/{thread_id}/messages",
        headers=_auth(user_token),
        json={"text": "Today, I mean", "reply_to_id": asked.json()["id"]},
    )
    assert answered.status_code == 201, answered.text
    assert answered.json()["reply_to"]["text"] == "Is it open?"
    rows = _history(client, "replychan")
    assert rows[1]["reply_to"]["id"] == rows[0]["id"]
    assert rows[1]["reply_to"]["text"] == "Is it open?"


def _webhook(client, payload: dict) -> None:
    body = json.dumps(payload).encode()
    stamp = str(int(time.time()))
    digest = hmac.new(SECRET.encode(), f"{stamp}.".encode() + body, hashlib.sha256).hexdigest()
    response = client.post("/fairlead/webhook", content=body, headers={"Fairlead-Signature": f"t={stamp},v1={digest}"})
    assert response.status_code == 204, response.text


def test_an_edit_made_through_fairlead_reaches_the_phone(client, panel):
    user_token, user = _register(client, "fledit", "Fairlead Edit")
    thread_id = _thread(client, user_token, "fleditchan")
    sent = client.post(f"/api/conversations/{thread_id}/messages", headers=_auth(user_token), json={"text": "Helo"})
    local_id = sent.json()["id"]
    message = {
        "id": "01JFLEDIT0000000000000000",
        "channel_id": "fleditchan",
        "type": "text",
        "text": "Helo",
        "sender": {"id": str(user["id"])},
        "client_message_id": f"native-{local_id}",
        "created_at": "2026-12-22T10:00:00Z",
    }
    _webhook(client, {"id": "evt_fledit_1", "event": "message.created", "data": {"message": message}})
    _webhook(
        client,
        {
            "id": "evt_fledit_2",
            "event": "message.updated",
            "data": {"message": {**message, "text": "Hello", "edited_at": "2026-12-22T10:01:00Z"}},
        },
    )

    phone = client.get(f"/api/conversations/{thread_id}/messages", headers=_auth(user_token)).json()["messages"]
    assert [item["text"] for item in phone] == ["Hello"]
    assert phone[0]["edited_at"]
    assert _history(client, "fleditchan")[0]["text"] == "Hello"


def test_phone_edits_own_text_and_replies_with_a_photo(client, panel):
    user_token, _user = _register(client, "phoneedit", "Phone Edit")
    sub_token, _sub = _sub_admin(client, "phonesub", "Phone Sub")
    thread_id = _thread(client, user_token, "phonechan")
    typo = client.post(f"/api/conversations/{thread_id}/messages", headers=_auth(user_token), json={"text": "Helo"})
    message_id = typo.json()["id"]

    refused = client.patch(
        f"/api/conversations/{thread_id}/messages/{message_id}",
        headers=_auth(sub_token),
        json={"text": "Nope"},
    )
    assert refused.status_code == 403
    edited = client.patch(
        f"/api/conversations/{thread_id}/messages/{message_id}",
        headers=_auth(user_token),
        json={"text": "Hello"},
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["text"] == "Hello"
    assert edited.json()["edited_at"]
    assert _history(client, "phonechan")[0]["text"] == "Hello"

    photo = client.post(
        f"/api/conversations/{thread_id}/messages/files",
        headers=_auth(sub_token),
        files={"file": ("shot.png", b"image", "image/png")},
        data={"text": "Like this?", "reply_to_id": str(message_id)},
    )
    assert photo.status_code == 201, photo.text
    assert photo.json()["reply_to"]["text"] == "Hello"
    blocked = client.patch(
        f"/api/conversations/{thread_id}/messages/{photo.json()['id']}",
        headers=_auth(sub_token),
        json={"text": "Changed"},
    )
    assert blocked.status_code == 422
