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


def _assign(client, actor_token: str, user_id: int, sub_admin_id: int):
    response = client.patch(
        f"/api/admin/users/{user_id}/assignment",
        headers=_auth(actor_token),
        json={"sub_admin_id": sub_admin_id},
    )
    assert response.status_code == 200, response.text
    assert response.json()["assigned_sub_admin_id"] == sub_admin_id


def test_only_the_assigned_sub_admin_can_message_a_user(client):
    sam_token, _sam = _register(client, "sam", "Sam Okonkwo")
    riley_token, _riley = _register(client, "riley", "Riley Park")
    super_token, _super = _login(client, "superadmin", "ChangeMe123!")
    master_token, _master = _create_staff(client, super_token, "master", "Master Admin", "master_admin")
    admin_token, _admin = _create_staff(client, super_token, "ada", "Ada Admin", "admin")
    sub_token, sub = _create_staff(client, super_token, "mina", "Mina Sub", "sub_admin")
    other_token, other_sub = _create_staff(client, super_token, "noah", "Noah Sub", "sub_admin")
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

    unassigned = client.get("/api/conversations", headers=_auth(sub_token))
    assert unassigned.status_code == 200
    assert unassigned.json() == []

    _assign(client, super_token, _sam["id"], sub["id"])
    _assign(client, master_token, _riley["id"], other_sub["id"])
    refused = client.patch(
        f"/api/admin/users/{_sam['id']}/assignment",
        headers=_auth(admin_token),
        json={"sub_admin_id": sub["id"]},
    )
    assert refused.status_code == 403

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
    assert noah_inbox.json() == []
    noah_hidden = client.get(f"/api/conversations/{thread['id']}", headers=_auth(other_token))
    assert noah_hidden.status_code == 404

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
    assert mina_search.json() == []

    people = client.get("/api/users", headers=_auth(sam_token))
    assert people.status_code == 404
    direct = client.post("/api/conversations", headers=_auth(sam_token), json={"member_ids": [1]})
    assert direct.status_code == 405


def test_assignment_opens_a_fairlead_channel_for_that_pair(client, monkeypatch):
    import httpx

    from app.core.config import settings

    _token, user = _register(client, "isha", "Isha Adeyemi")
    super_token, _super = _login(client, "superadmin", "ChangeMe123!")
    mina_token, mina = _create_staff(client, super_token, "mina2", "Mina Two", "sub_admin")
    noah_token, noah = _create_staff(client, super_token, "noah2", "Noah Two", "sub_admin")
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
        _assign(client, super_token, user["id"], mina["id"])
        created = next(call for call in calls if call[0] == "POST")
        assert created[2]["external_id"] == f"user-{user['id']}"
        assert created[2]["is_public"] is False
        assert [member["user_id"] for member in created[2]["members"]] == [str(user["id"]), str(mina["id"])]

        mina_people = client.get("/api/admin/users", headers=_auth(mina_token))
        assert [person["id"] for person in mina_people.json()] == [user["id"]]
        noah_people = client.get("/api/admin/users", headers=_auth(noah_token))
        assert noah_people.json() == []

        blocked = client.get(f"/api/admin/chat-widget?user_id={user['id']}", headers=_auth(admin_token))
        assert blocked.status_code == 403
        hidden = client.get(f"/api/admin/chat-widget?user_id={user['id']}", headers=_auth(noah_token))
        assert hidden.status_code == 404
        widget = client.get(f"/api/admin/chat-widget?user_id={user['id']}", headers=_auth(mina_token))
        assert widget.status_code == 200, widget.text
        body = widget.json()
        assert body["channel_id"] == "chan-isha"
        assert body["script_url"] == "http://fairlead.test/widget.js"
        assert body["api_url"] == "http://fairlead.test/api/v1"
        assert body["token_url"].endswith("/api/auth/fairlead-widget-token")
        assert body["key"] == "client-key"
        assert body["host"] == "fairlead.test"
        assert body["port"] == 6001
        assert body["scheme"] == "https"

        calls.clear()
        _assign(client, super_token, user["id"], noah["id"])
        assert any(call[0] == "DELETE" and call[1].endswith(f"/members/{mina['id']}") for call in calls)
        moved = next(call for call in calls if call[0] == "POST")
        assert [member["user_id"] for member in moved[2]["members"]] == [str(user["id"]), str(noah["id"])]

        staff = client.patch(
            f"/api/admin/users/{mina['id']}/assignment",
            headers=_auth(super_token),
            json={"sub_admin_id": noah["id"]},
        )
        assert staff.status_code == 422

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
