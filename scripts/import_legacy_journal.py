"""Copy the legacy SQLite runs table into the configured 3.1 PostgreSQL journal."""
import argparse
import sqlite3
from pathlib import Path

from sqlalchemy import text

from app.core.config import settings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("journal", type=Path, help="Path to a backup of the 3.0 SQLite run journal")
    args = parser.parse_args()
    if not settings.database_url.startswith(("postgresql:", "postgres:", "postgresql+psycopg:")):
        parser.error("Set DATABASE_URL to the destination PostgreSQL journal")
    if not args.journal.is_file():
        parser.error("The legacy SQLite journal does not exist")
    from app.run_schema import import_legacy
    from app.store import store
    with sqlite3.connect(args.journal.resolve().as_uri() + "?mode=ro", uri=True) as source:
        source.row_factory = sqlite3.Row
        rows = source.execute("SELECT run_id, payload FROM runs")
        with store.engine.begin() as destination:
            destination.execute(text("SELECT pg_advisory_xact_lock(317001)"))
            imported = import_legacy(destination, rows)
    print(f"Imported {imported} legacy runs. Existing run IDs were preserved.")


if __name__ == "__main__":
    main()
