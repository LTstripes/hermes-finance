"""Time real Chromium opens and Back on a fresh synthetic database.

Build frontend first. From backend run `uv run python benchmarks/screen_open.py`.
Repeat in a fresh process for cold endpoint caches. OS caches are not cleared.
Use the same benchmark scripts on both revisions. No provider or Owner database.
"""

import os
import subprocess
import sys
from contextvars import ContextVar
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from time import sleep

import uvicorn
from fastapi.responses import JSONResponse
from sqlalchemy import event

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "backend/tests"), str(ROOT / "frontend/e2e")]
for name in tuple(os.environ):
    if name.upper().startswith("HERMES_"):
        del os.environ[name]
from hermes_finance.settings import Settings  # noqa: E402

Settings.model_config["env_file"] = None

import r07_t02_long_history as history  # noqa: E402
from spending_fixture import seed  # noqa: E402
from test_source_instrument_returns_service import save  # noqa: E402
from test_statement_import_mybroker import ISIN  # noqa: E402

from hermes_finance.database import create_database  # noqa: E402
from hermes_finance.main import create_app  # noqa: E402
from hermes_finance.persistence import Base, Instrument  # noqa: E402
from hermes_finance.services.database_admission import database_admission  # noqa: E402


def benchmark(db, script="scripts/benchmark-screen-open.mjs"):
    Base.metadata.create_all(db.engine)
    history.START_YEAR = 2026
    history._seed(db, 5)
    with db.session_factory() as session:
        session.add(Instrument(isin=ISIN, name="Synthetic stock", instrument_type="stock"))
        session.commit()
    for month in range(1, 13):
        save(db, month)
        with db.session_factory() as session:
            seed(
                session,
                f"2030-{month:02d}",
                history._period_end(2030, month).day,
                [(day, f"Покупка {day}", str(100 + day)) for day in range(1, 29)],
            )
            session.commit()
    app = create_app(db, static_dir=ROOT / "frontend/dist")
    counts = ContextVar("counts", default=None)

    @event.listens_for(db.engine, "before_cursor_execute")
    def count(conn, cursor, statement, parameters, context, many):
        if (counter := counts.get()) is not None and statement.startswith("SELECT"):
            counter[0] += 1

    @app.middleware("http")
    async def measure(request, call_next):
        if request.method != "GET":
            return JSONResponse({}, status_code=405)
        counter = [0]
        counts.set(counter)
        result = await call_next(request)
        result.headers["X-Selects"] = str(counter[0])
        return result

    config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning")
    server = uvicorn.Server(config)
    with config.bind_socket() as sock, database_admission(db.database_path):
        thread = Thread(target=server.run, kwargs={"sockets": [sock]})
        thread.start()
        try:
            while not server.started:
                if not thread.is_alive():
                    raise RuntimeError("Could not start benchmark server")
                sleep(0.01)
            subprocess.run(
                ["node", script, str(sock.getsockname()[1])],
                cwd=ROOT / "frontend",
                check=True,
            )
        finally:
            server.should_exit = True
            thread.join()


if __name__ == "__main__":
    with TemporaryDirectory(prefix="synthetic-opens-") as temp:
        db = create_database(Path(temp) / "synthetic.db")
        try:
            benchmark(db)
        finally:
            db.engine.dispose()
