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
    body = response.json()
    return body["access_token"], body["user"]


def _login(client, username: str, password: str = "password123") -> tuple[str, dict]:
    response = client.post(
        "/api/auth/login",
        json={"username": username, "password": password},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    return body["access_token"], body["user"]


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _create_staff(client, super_token: str, username: str, display_name: str, role: str) -> tuple[str, dict]:
    created = client.post(
        "/api/admin/users",
        headers=_auth(super_token),
        json={
            "username": username,
            "email": f"{username}@example.com",
            "password": "password123",
            "display_name": display_name,
            "role": role,
        },
    )
    assert created.status_code == 201, created.text
    return _login(client, username)


def test_every_sub_admin_can_message_users(client):
    sam_token, _sam = _register(client, "sam", "Sam Okonkwo")
    riley_token, _riley = _register(client, "riley", "Riley Park")
    super_token, _super = _login(client, "superadmin", "ChangeMe123!")
    master_token, _master = _create_staff(client, super_token, "master", "Master Admin", "master_admin")
    admin_token, _admin = _create_staff(client, super_token, "ada", "Ada Admin", "admin")
    sub_token, _sub = _create_staff(client, super_token, "mina", "Mina Sub", "sub_admin")
    other_token, _other_sub = _create_staff(client, super_token, "noah", "Noah Sub", "sub_admin")
    blocked_staff = {
        "super_admin": super_token,
        "master_admin": master_token,
        "admin": admin_token,
    }

    opened = client.get("/api/conversations", headers=_auth(sam_token))
    assert opened.status_code == 200, opened.text
    assert len(opened.json()) == 1
    thread = opened.json()[0]
    assert thread["title"] == "Platform Admin"
    assert thread["initials"] == "PA"
    assert thread["subtitle"] == "Support"
    assert thread["unread"] == 0
    assert thread["latest"] is None

    other = client.get("/api/conversations", headers=_auth(riley_token))
    assert other.status_code == 200
    assert other.json()[0]["id"] != thread["id"]
    assert other.json()[0]["title"] == "Platform Admin"

    hidden = client.get(f"/api/conversations/{thread['id']}", headers=_auth(riley_token))
    assert hidden.status_code == 404

    empty_inbox = client.get("/api/conversations", headers=_auth(sub_token))
    assert empty_inbox.status_code == 200
    assert empty_inbox.json() == []

    sent = client.post(
        f"/api/conversations/{thread['id']}/messages",
        headers=_auth(sam_token),
        json={"text": "  I need help with my order  "},
    )
    assert sent.status_code == 201, sent.text
    assert sent.json()["text"] == "I need help with my order"
    assert sent.json()["is_mine"] is True
    assert sent.json()["sender_name"] == "Sam Okonkwo"
    assert sent.json()["sent_at"].endswith("Z")

    blank = client.post(
        f"/api/conversations/{thread['id']}/messages",
        headers=_auth(sam_token),
        json={"text": "   "},
    )
    assert blank.status_code == 422

    blocked = client.post(
        f"/api/conversations/{thread['id']}/messages",
        headers=_auth(riley_token),
        json={"text": "This is not my thread"},
    )
    assert blocked.status_code == 404

    for role, token in blocked_staff.items():
        inbox = client.get("/api/conversations", headers=_auth(token))
        assert inbox.status_code == 200, role
        assert inbox.json() == [], role
        denied = client.get(f"/api/conversations/{thread['id']}", headers=_auth(token))
        assert denied.status_code == 404, role
        denied_reply = client.post(
            f"/api/conversations/{thread['id']}/messages",
            headers=_auth(token),
            json={"text": "I should not be able to reply"},
        )
        assert denied_reply.status_code == 404, role

    mina_inbox = client.get("/api/conversations", headers=_auth(sub_token))
    assert [item["id"] for item in mina_inbox.json()] == [thread["id"]]
    item = mina_inbox.json()[0]
    assert item["title"] == "Sam Okonkwo"
    assert item["initials"] == "SO"
    assert item["subtitle"] == "@sam"
    assert item["unread"] == 1
    assert item["latest"]["text"] == "I need help with my order"
    assert item["latest"]["is_mine"] is False
    assert item["latest"]["sender_name"] == "Sam Okonkwo"

    noah_inbox = client.get("/api/conversations", headers=_auth(other_token))
    assert [item["id"] for item in noah_inbox.json()] == [thread["id"]]
    noah_open = client.get(f"/api/conversations/{thread['id']}", headers=_auth(other_token))
    assert noah_open.status_code == 200

    reply = client.post(
        f"/api/conversations/{thread['id']}/messages",
        headers=_auth(sub_token),
        json={"text": "We can help with that."},
    )
    assert reply.status_code == 201, reply.text
    assert reply.json()["is_mine"] is True
    assert reply.json()["sender_name"] == "Mina Sub"

    user_thread = client.get(f"/api/conversations/{thread['id']}/messages", headers=_auth(sam_token))
    assert user_thread.status_code == 200
    messages = user_thread.json()["messages"]
    assert [message["text"] for message in messages] == [
        "I need help with my order",
        "We can help with that.",
    ]
    assert messages[1]["is_mine"] is False
    assert messages[1]["sender_name"] == "Platform Admin"
    assert "Mina" not in user_thread.text

    user_list = client.get("/api/conversations", headers=_auth(sam_token))
    assert user_list.json()[0]["unread"] == 1
    assert user_list.json()[0]["latest"]["sender_name"] == "Platform Admin"
    assert user_list.json()[0]["title"] == "Platform Admin"

    sub_view = client.get(f"/api/conversations/{thread['id']}/messages", headers=_auth(sub_token))
    assert sub_view.json()["messages"][1]["is_mine"] is True
    assert sub_view.json()["messages"][1]["sender_name"] == "Mina Sub"

    master_view = client.get(f"/api/conversations/{thread['id']}/messages", headers=_auth(master_token))
    assert master_view.status_code == 404

    file_denied = client.post(
        f"/api/conversations/{thread['id']}/messages/files",
        headers=_auth(admin_token),
        files={"file": ("photo.png", b"image", "image/png")},
    )
    assert file_denied.status_code == 404

    marked = client.post(f"/api/conversations/{thread['id']}/read", headers=_auth(sub_token))
    assert marked.status_code == 200
    assert marked.json()["unread"] == 0

    still_closed = client.get("/api/conversations", headers=_auth(super_token))
    assert still_closed.json() == []

    client.post(
        f"/api/conversations/{other.json()[0]['id']}/messages",
        headers=_auth(riley_token),
        json={"text": "Where is the palette guide?"},
    )
    listed = client.get("/api/conversations", headers=_auth(other_token), params={"q": "palette"})
    assert [item["title"] for item in listed.json()] == ["Riley Park"]
    mina_search = client.get("/api/conversations", headers=_auth(sub_token), params={"q": "palette"})
    assert [item["title"] for item in mina_search.json()] == ["Riley Park"]

    chat_page = client.get("/chat")
    assert chat_page.status_code == 200
    assert "location.assign(\"/chat\")" in chat_page.text
    assert "FairleadWidget" in chat_page.text

    people = client.get("/api/users", headers=_auth(sam_token))
    assert people.status_code == 404
    direct = client.post("/api/conversations", headers=_auth(sam_token), json={"member_ids": [1]})
    assert direct.status_code == 405


def test_opening_chat_puts_every_sub_admin_on_the_fairlead_channel(client, monkeypatch):
    import httpx

    from app.core.config import settings

    _token, user = _register(client, "isha", "Isha Adeyemi")
    super_token, _super = _login(client, "superadmin", "ChangeMe123!")
    mina_token, _mina = _create_staff(client, super_token, "mina2", "Mina Two", "sub_admin")
    noah_token, _noah = _create_staff(client, super_token, "noah2", "Noah Two", "sub_admin")
    admin_token, _admin = _create_staff(client, super_token, "ada2", "Ada Two", "admin")

    calls: list[tuple[str, str, dict | None]] = []

    class _Response:
        def __init__(self, status_code: int, payload: dict | None = None):
            self.status_code = status_code
            self._payload = payload
            self.content = b"{}" if payload is not None else b""
            self.text = ""

        def json(self):
            return self._payload

    def fake_request(method, url, **kwargs):
        calls.append((method, url, kwargs.get("json")))
        if method == "POST":
            return _Response(201, {"data": {"id": "chan-isha"}})
        if method == "DELETE":
            return _Response(204)
        return _Response(200, {"data": {"id": "chan-isha"}})

    monkeypatch.setattr(httpx, "request", fake_request)
    settings.fairlead_url = "http://fairlead.test"
    settings.fairlead_server_key = "server-key"
    settings.fairlead_client_key = "client-key"
    settings.fairlead_ws_host = "fairlead.test"
    settings.fairlead_ws_port = 6001
    settings.fairlead_ws_scheme = "https"
    try:
        staff = client.get("/api/admin/users", headers=_auth(super_token))
        sub_ids = {str(person["id"]) for person in staff.json() if person["role"] == "sub_admin"}
        blocked = client.get(f"/api/admin/chat-widget?user_id={user['id']}", headers=_auth(admin_token))
        assert blocked.status_code == 403
        widget = client.get(f"/api/admin/chat-widget?user_id={user['id']}", headers=_auth(mina_token))
        assert widget.status_code == 200, widget.text
        body = widget.json()
        assert body["channel_id"] == "chan-isha"
        assert body["script_url"] == "http://fairlead.test/widget.js"
        assert body["api_url"] == "http://fairlead.test/api/v1"
        assert body["token_url"].endswith("/api/auth/fairlead-widget-token")
        assert body["key"] == "client-key"
        created = next(call for call in calls if call[0] == "POST")
        assert created[2]["external_id"] == f"user-{user['id']}"
        assert created[2]["is_public"] is False
        assert {member["user_id"] for member in created[2]["members"]} == sub_ids | {str(user["id"])}

        again = client.get(f"/api/admin/chat-widget?user_id={user['id']}", headers=_auth(noah_token))
        assert again.status_code == 200, again.text
        mina_people = client.get("/api/admin/users", headers=_auth(mina_token))
        assert user["id"] in [person["id"] for person in mina_people.json()]
        assert all(person["role"] == "user" for person in mina_people.json())

        monkeypatch.setattr(
            "app.api.auth.issue_user_token",
            lambda account: {"token": "panel-token", "expires_at": None},
        )
        client.cookies.set("chat_session", noah_token)
        panel = client.get("/api/auth/fairlead-widget-token")
        assert panel.status_code == 200, panel.text
        assert panel.json()["token"] == "panel-token"
        client.cookies.set("chat_session", admin_token)
        refused = client.get("/api/auth/fairlead-widget-token")
        assert refused.status_code == 403
        client.cookies.clear()
        missing = client.get("/api/auth/fairlead-widget-token")
        assert missing.status_code == 401
    finally:
        settings.fairlead_url = ""
        settings.fairlead_server_key = ""
        settings.fairlead_client_key = ""
        settings.fairlead_ws_host = ""
        settings.fairlead_ws_port = 0
        settings.fairlead_ws_scheme = "https"


def test_sub_admin_inbox_shows_a_preview_and_unread_count(client):
    token, user = _register(client, "leila2", "Leila Two")
    super_token, _super = _login(client, "superadmin", "ChangeMe123!")
    sub_token, _sub = _create_staff(client, super_token, "kofi2", "Kofi Two", "sub_admin")
    admin_token, _admin = _create_staff(client, super_token, "ada3", "Ada Three", "admin")
    opened = client.get("/api/conversations", headers=_auth(token))
    thread_id = opened.json()[0]["id"]
    sent = client.post(
        f"/api/conversations/{thread_id}/messages",
        headers=_auth(token),
        json={"text": "The gate code changed"},
    )
    assert sent.status_code == 201, sent.text

    refused = client.get("/api/admin/inbox", headers=_auth(admin_token))
    assert refused.status_code == 403

    inbox = client.get("/api/admin/inbox", headers=_auth(sub_token))
    assert inbox.status_code == 200, inbox.text
    row = next(item for item in inbox.json() if item["user_id"] == user["id"])
    assert row["preview"] == "The gate code changed"
    assert row["unread"] == 1
    assert row["latest_message_id"] == sent.json()["id"]
    assert row["conversation_id"] == thread_id

    read = client.post(f"/api/conversations/{thread_id}/read", headers=_auth(sub_token))
    assert read.status_code == 200, read.text
    cleared = client.get("/api/admin/inbox", headers=_auth(sub_token))
    row = next(item for item in cleared.json() if item["user_id"] == user["id"])
    assert row["unread"] == 0


def test_phone_chats_show_in_the_panel_and_panel_replies_reach_the_phone(client, monkeypatch):
    import hashlib
    import hmac
    import json
    import time

    import httpx

    from app.core.config import settings

    token, user = _register(client, "leila", "Leila Mensah")
    super_token, _super = _login(client, "superadmin", "ChangeMe123!")
    _sub_token, sub = _create_staff(client, super_token, "kofi", "Kofi Sub", "sub_admin")
    opened = client.get("/api/conversations", headers=_auth(token))
    thread_id = opened.json()[0]["id"]

    calls: list[tuple[str, str, dict | None]] = []

    class _Response:
        def __init__(self, status_code: int, payload: dict | None = None):
            self.status_code = status_code
            self._payload = payload
            self.content = b"{}" if payload is not None else b""
            self.text = ""

        def json(self):
            return self._payload

    def fake_request(method, url, **kwargs):
        calls.append((method, url, kwargs.get("json")))
        if method == "POST" and url.endswith("/messages"):
            return _Response(201, {"data": {"id": "fl-text"}})
        if method == "POST" and "/channels" in url:
            return _Response(201, {"data": {"id": "chan-leila"}})
        if method == "DELETE":
            return _Response(204)
        return _Response(200, {"data": {"id": "chan-leila"}})

    monkeypatch.setattr(httpx, "request", fake_request)
    settings.fairlead_url = "http://fairlead.test"
    settings.fairlead_server_key = "server-key"
    settings.fairlead_webhook_secret = "whsec_test"
    settings.do_spaces_access_key_id = "key"
    settings.do_spaces_secret_access_key = "secret"
    settings.do_spaces_bucket = "bkp-v1"
    settings.do_spaces_endpoint = "https://blr1.digitaloceanspaces.com"
    monkeypatch.setattr("app.services.spaces.put_object", lambda key, content, content_type: None)
    try:
        sent = client.post(
            f"/api/conversations/{thread_id}/messages",
            headers=_auth(token),
            json={"text": "The receipt is missing"},
        )
        assert sent.status_code == 201, sent.text
        posted = next(call for call in calls if call[0] == "POST" and call[1].endswith("/messages"))
        assert posted[2]["user_id"] == str(user["id"])
        assert posted[2]["text"] == "The receipt is missing"
        assert posted[2]["client_message_id"] == f"native-{sent.json()['id']}"

        filed = client.post(
            f"/api/conversations/{thread_id}/messages/files",
            headers=_auth(token),
            files={"file": ("receipt.png", b"image", "image/png")},
            data={"text": "Here it is"},
        )
        assert filed.status_code == 201, filed.text

        def signed(payload: dict):
            body = json.dumps(payload).encode()
            stamp = str(int(time.time()))
            digest = hmac.new(b"whsec_test", f"{stamp}.".encode() + body, hashlib.sha256).hexdigest()
            return client.post(
                "/fairlead/history",
                content=body,
                headers={"Fairlead-Signature": f"t={stamp},v1={digest}"},
            )

        history = signed({"channel_id": "chan-leila", "direction": "before", "limit": 50})
        assert history.status_code == 200, history.text
        rows = history.json()["data"]
        assert [row["text"] for row in rows] == ["The receipt is missing", "Here it is"]
        assert rows[1]["type"] == "image"
        assert rows[1]["download_url"] == filed.json()["files"][0]["url"]
        assert rows[1]["url"] == rows[1]["download_url"]

        again = client.post(
            f"/api/conversations/{thread_id}/messages",
            headers=_auth(token),
            json={"text": "Sending the gate code"},
        )
        assert again.status_code == 201, again.text
        channel_posts = [call for call in calls if call[0] == "POST" and call[1].endswith("/channels")]
        message_posts = [call for call in calls if call[0] == "POST" and call[1].endswith("/messages")]
        assert len(channel_posts) == 1
        assert len(message_posts) == 2

        echo_body = {
            "id": "evt_echo",
            "event": "message.created",
            "data": {
                "channel": {"id": "chan-leila", "external_id": f"user-{user['id']}"},
                "message": {
                    "id": "fl-text",
                    "channel_id": "chan-leila",
                    "type": "text",
                    "text": "The receipt is missing",
                    "client_message_id": f"native-{sent.json()['id']}",
                    "sender": {"id": str(user["id"]), "display_name": "Leila Mensah"},
                    "created_at": "2026-12-17T08:00:00Z",
                },
            },
        }
        echo_raw = json.dumps(echo_body).encode()
        echo_stamp = str(int(time.time()))
        echo_digest = hmac.new(b"whsec_test", f"{echo_stamp}.".encode() + echo_raw, hashlib.sha256).hexdigest()
        echo = client.post(
            "/fairlead/webhook",
            content=echo_raw,
            headers={"Fairlead-Signature": f"t={echo_stamp},v1={echo_digest}"},
        )
        assert echo.status_code == 204, echo.text
        linked = signed({"channel_id": "chan-leila", "direction": "before", "limit": 50})
        assert [row["id"] for row in linked.json()["data"]].count("fl-text") == 1

        reply_body = {
            "id": "evt_reply",
            "event": "message.created",
            "data": {
                "channel": {"id": "chan-leila", "external_id": f"user-{user['id']}"},
                "message": {
                    "id": "msg-reply",
                    "channel_id": "chan-leila",
                    "type": "text",
                    "text": "I can see the receipt",
                    "sender": {"id": str(sub["id"]), "display_name": "Kofi Sub"},
                    "created_at": "2026-12-17T08:00:00Z",
                },
            },
        }
        raw = json.dumps(reply_body).encode()
        stamp = str(int(time.time()))
        digest = hmac.new(b"whsec_test", f"{stamp}.".encode() + raw, hashlib.sha256).hexdigest()
        saved = client.post("/fairlead/webhook", content=raw, headers={"Fairlead-Signature": f"t={stamp},v1={digest}"})
        assert saved.status_code == 204, saved.text

        phone = client.get(f"/api/conversations/{thread_id}/messages", headers=_auth(token))
        assert phone.status_code == 200, phone.text
        messages = phone.json()["messages"]
        assert messages[-1]["text"] == "I can see the receipt"
        assert messages[-1]["is_mine"] is False
        assert messages[-1]["sender_name"] == "Platform Admin"
    finally:
        settings.fairlead_url = ""
        settings.fairlead_server_key = ""
        settings.fairlead_webhook_secret = ""
        settings.do_spaces_access_key_id = ""
        settings.do_spaces_secret_access_key = ""
