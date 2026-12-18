"""Apply the database schema from this release. Deploy runs this before the app starts."""

import app.models  # noqa: F401  (registers tables)
from app.db.database import upgrade_schema


def main() -> None:
    upgrade_schema()
    print("Database schema is up to date.")


if __name__ == "__main__":
    main()
