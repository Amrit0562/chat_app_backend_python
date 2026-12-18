from sqlalchemy import inspect, text

from app.db.database import engine, upgrade_schema


def test_deploy_upgrade_adds_columns_missing_from_an_older_database(client):
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE conversation_members DROP COLUMN last_read_at"))
        connection.execute(text("ALTER TABLE messages DROP COLUMN deleted_at"))

    upgrade_schema()

    inspector = inspect(engine)
    members = {column["name"] for column in inspector.get_columns("conversation_members")}
    messages = {column["name"] for column in inspector.get_columns("messages")}
    assert "last_read_at" in members
    assert "deleted_at" in messages
