"""Read one existing Finance file for local statement checks, without startup."""

import sqlite3
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import URL, create_engine, event
from sqlalchemy.orm import Session

from hermes_finance.database import coherent_read_snapshot
from hermes_finance.source_proof_file import file_incarnation


@contextmanager
def statement_snapshot(database: Path):
    path = database.resolve(strict=True)
    identity = file_incarnation(path)
    if not path.is_file() or not identity:
        raise ValueError("database identity unavailable")

    def connect():
        conn = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
        conn.execute("PRAGMA query_only=ON")
        return conn

    engine = create_engine(
        URL.create("sqlite", database=str(path)), creator=connect, hide_parameters=True
    )

    @event.listens_for(engine, "connect")
    def stamp(conn, record):
        if file_incarnation(path) != identity:
            raise ValueError("database replaced")
        record.info["source_proof_incarnation"] = identity

    try:
        with Session(engine, autoflush=False) as session, coherent_read_snapshot(session):
            yield session
            if file_incarnation(path) != identity:
                raise ValueError("database replaced")
    finally:
        engine.dispose()
