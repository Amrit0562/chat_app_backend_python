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


def test_users_message_the_platform_and_every_admin_can_reply(client):
    sam_token, _sam = _register(client, "sam", "Sam Okonkwo")
    riley_token, _riley = _register(client, "riley", "Riley Park")
    super_token, _super = _login(client, "superadmin", "ChangeMe123!")
    master_token, _master = _create_staff(client, super_token, "master", "Master Admin", "master_admin")
    admin_token, _admin = _create_staff(client, super_token, "ada", "Ada Admin", "admin")
    sub_token, _sub = _create_staff(client, super_token, "mina", "Mina Sub", "sub_admin")
    staff = {
        "super_admin": super_token,
        "master_admin": master_token,
        "admin": admin_token,
        "sub_admin": sub_token,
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

    for role, token in staff.items():
        inbox = client.get("/api/conversations", headers=_auth(token))
        assert inbox.status_code == 200, role
        assert [item["id"] for item in inbox.json()] == [thread["id"]], role
        item = inbox.json()[0]
        assert item["title"] == "Sam Okonkwo", role
        assert item["initials"] == "SO", role
        assert item["subtitle"] == "@sam", role
        assert item["unread"] == 1, role
        assert item["latest"]["text"] == "I need help with my order", role
        assert item["latest"]["is_mine"] is False, role
        assert item["latest"]["sender_name"] == "Sam Okonkwo", role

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
    assert master_view.json()["messages"][1]["is_mine"] is False
    assert master_view.json()["messages"][1]["sender_name"] == "Mina Sub"

    second = client.post(
        f"/api/conversations/{thread['id']}/messages",
        headers=_auth(master_token),
        json={"text": "I checked the order."},
    )
    assert second.status_code == 201, second.text

    after_two = client.get(f"/api/conversations/{thread['id']}/messages", headers=_auth(sam_token))
    platform_replies = [message for message in after_two.json()["messages"] if not message["is_mine"]]
    assert [message["sender_name"] for message in platform_replies] == ["Platform Admin", "Platform Admin"]

    staff_names = client.get(f"/api/conversations/{thread['id']}/messages", headers=_auth(admin_token))
    assert [message["sender_name"] for message in staff_names.json()["messages"]] == [
        "Sam Okonkwo",
        "Mina Sub",
        "Master Admin",
    ]

    marked = client.post(f"/api/conversations/{thread['id']}/read", headers=_auth(admin_token))
    assert marked.status_code == 200
    assert marked.json()["unread"] == 0

    still_unread = client.get("/api/conversations", headers=_auth(super_token))
    assert still_unread.json()[0]["unread"] == 3

    client.post(
        f"/api/conversations/{other.json()[0]['id']}/messages",
        headers=_auth(riley_token),
        json={"text": "Where is the palette guide?"},
    )
    listed = client.get("/api/conversations", headers=_auth(super_token), params={"q": "palette"})
    assert [item["title"] for item in listed.json()] == ["Riley Park"]

    people = client.get("/api/users", headers=_auth(sam_token))
    assert people.status_code == 404
    direct = client.post("/api/conversations", headers=_auth(sam_token), json={"member_ids": [1]})
    assert direct.status_code == 405
