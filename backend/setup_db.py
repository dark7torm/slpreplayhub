"""Gets the database ready when the API starts, so a fresh install needs no manual steps.

1. Waits for Postgres to accept connections (the db container can take a few seconds on first boot).
2. Creates any tables that don't exist yet. Existing tables and data are left alone.
3. Adds columns that newer versions of the app use to tables made by older ones.
"""
import time

from sqlalchemy import inspect, text
from sqlalchemy.exc import OperationalError

from db import Base, engine


def wait_for_db(timeout=60):
    deadline = time.monotonic() + timeout
    while True:
        try:
            with engine.connect() as conn:
                conn.execute(text("select 1"))
            return
        except OperationalError:
            if time.monotonic() > deadline:
                raise
            print("waiting for the database...")
            time.sleep(1)


def add_missing_columns():
    """create_all only makes whole tables; a column added to a model later is added here."""
    insp = inspect(engine)
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            have = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name not in have:
                    kind = col.type.compile(dialect=engine.dialect)
                    conn.exec_driver_sql(f'ALTER TABLE "{table.name}" ADD COLUMN "{col.name}" {kind}')
                    print(f"added {table.name}.{col.name}")
        # a column no version of the app ever filled in
        conn.exec_driver_sql("ALTER TABLE games DROP COLUMN IF EXISTS video_path")


def prepare_database():
    wait_for_db()
    Base.metadata.create_all(engine)
    add_missing_columns()
    print("database ready")


if __name__ == "__main__":
    prepare_database()
