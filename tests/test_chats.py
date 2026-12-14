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


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_chat_flow_for_the_app_screens(client):
    alice_token, alice = _register(client, "alice", "Alice Nguyen")
    bob_token, bob = _register(client, "bob", "Bob Singh")
    cara_token, cara = _register(client, "cara", "Cara Diaz")

    people = client.get("/api/users", headers=_auth(alice_token), params={"q": "bob"})
    assert people.status_code == 200
    assert [person["id"] for person in people.json()] == [bob["id"]]
    assert people.json()[0]["display_name"] == "Bob Singh"
    assert people.json()[0]["initials"] == "BS"

    started = client.post(
        "/api/conversations",
        headers=_auth(alice_token),
        json={"member_ids": [bob["id"]]},
    )
    assert started.status_code == 201, started.text
    direct = started.json()
    assert direct["title"] == "Bob Singh"
    assert direct["is_group"] is False
    assert direct["peer_id"] == bob["id"]
    assert direct["unread"] == 0
    assert direct["latest"] is None
    assert direct["subtitle"] == "@bob"

    again = client.post(
        "/api/conversations",
        headers=_auth(alice_token),
        json={"member_ids": [bob["id"]]},
    )
    assert again.status_code == 200
    assert again.json()["id"] == direct["id"]

    self_chat = client.post(
        "/api/conversations",
        headers=_auth(alice_token),
        json={"member_ids": [alice["id"]]},
    )
    assert self_chat.status_code == 400

    sent = client.post(
        f"/api/conversations/{direct['id']}/messages",
        headers=_auth(alice_token),
        json={"text": "  Are you free after 4?  "},
    )
    assert sent.status_code == 201, sent.text
    message = sent.json()
    assert message["text"] == "Are you free after 4?"
    assert message["is_mine"] is True
    assert message["sender_name"] == "Alice Nguyen"
    assert message["sent_at"].endswith("Z")

    blank = client.post(
        f"/api/conversations/{direct['id']}/messages",
        headers=_auth(alice_token),
        json={"text": "   "},
    )
    assert blank.status_code == 422

    bob_list = client.get("/api/conversations", headers=_auth(bob_token))
    assert bob_list.status_code == 200
    bob_direct = bob_list.json()[0]
    assert bob_direct["title"] == "Alice Nguyen"
    assert bob_direct["initials"] == "AN"
    assert bob_direct["unread"] == 1
    assert bob_direct["latest"]["text"] == "Are you free after 4?"
    assert bob_direct["latest"]["is_mine"] is False
    assert bob_direct["latest"]["sender_name"] == "Alice Nguyen"

    hidden = client.get(f"/api/conversations/{direct['id']}/messages", headers=_auth(cara_token))
    assert hidden.status_code == 404

    thread = client.get(f"/api/conversations/{direct['id']}/messages", headers=_auth(bob_token))
    assert thread.status_code == 200
    body = thread.json()
    assert body["has_more"] is False
    assert body["messages"][0]["text"] == "Are you free after 4?"
    assert body["messages"][0]["is_mine"] is False

    marked = client.post(f"/api/conversations/{direct['id']}/read", headers=_auth(bob_token))
    assert marked.status_code == 200
    assert marked.json()["unread"] == 0

    group = client.post(
        "/api/conversations",
        headers=_auth(alice_token),
        json={"title": "Design crew", "member_ids": [bob["id"], cara["id"]]},
    )
    assert group.status_code == 201, group.text
    created = group.json()
    assert created["title"] == "Design crew"
    assert created["initials"] == "DC"
    assert created["is_group"] is True
    assert "Bob Singh" in created["subtitle"]
    assert "Cara Diaz" in created["subtitle"]

    client.post(
        f"/api/conversations/{created['id']}/messages",
        headers=_auth(cara_token),
        json={"text": "Let's review the palette tomorrow."},
    )
    detail = client.get(f"/api/conversations/{created['id']}", headers=_auth(alice_token))
    assert detail.status_code == 200
    roster = {member["display_name"] for member in detail.json()["members"]}
    assert roster == {"Alice Nguyen", "Bob Singh", "Cara Diaz"}
    assert detail.json()["unread"] == 1
    assert detail.json()["latest"]["sender_name"] == "Cara Diaz"

    listed = client.get("/api/conversations", headers=_auth(alice_token), params={"q": "palette"})
    assert [item["id"] for item in listed.json()] == [created["id"]]

    missing_title = client.post(
        "/api/conversations",
        headers=_auth(alice_token),
        json={"member_ids": [bob["id"], cara["id"]]},
    )
    assert missing_title.status_code == 422
