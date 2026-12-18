from sqlalchemy import inspect, text

from app.db.database import engine, upgrade_schema


def test_deploy_upgrade_adds_columns_missing_from_an_older_database(client):
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE conversation_members DROP COLUMN last_read_at"))
        connection.execute(text("ALTER TABLE messages DROP COLUMN deleted_at"))
        for column in ("forwarded", "delivered_at", "read_at", "edited_at"):
            connection.execute(text(f"ALTER TABLE messages DROP COLUMN {column}"))

    upgrade_schema()

    inspector = inspect(engine)
    members = {column["name"] for column in inspector.get_columns("conversation_members")}
    messages = {column["name"] for column in inspector.get_columns("messages")}
    assert "last_read_at" in members
    assert {"deleted_at", "forwarded", "delivered_at", "read_at", "edited_at"} <= messages
    with engine.connect() as connection:
        assert connection.execute(text("SELECT COUNT(*) FROM messages WHERE forwarded IS NULL")).scalar() == 0
