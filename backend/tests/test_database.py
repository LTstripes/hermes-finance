from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory

from hermes_finance.database import create_database
from hermes_finance.persistence import Base


def test_database_uses_temporary_file_and_session_factory() -> None:
    with TemporaryDirectory() as temporary_directory:
        temporary_root = Path(temporary_directory)
        database_path = temporary_root / "nested-data" / "synthetic-finance.db"

        database = create_database(database_path)
        try:
            assert database_path.parent.is_dir()
            with database.session_factory() as session:
                result = session.connection().exec_driver_sql("SELECT 1").scalar_one()
            assert result == 1
            assert database_path.is_file()
        finally:
            database.engine.dispose()

    assert not temporary_root.exists()


def test_database_enables_sqlite_foreign_keys() -> None:
    with TemporaryDirectory() as temporary_directory:
        database_path = Path(temporary_directory) / "foreign-keys.db"
        database = create_database(database_path)
        try:
            with database.engine.connect() as connection:
                foreign_keys_enabled = connection.exec_driver_sql(
                    "PRAGMA foreign_keys"
                ).scalar_one()
        finally:
            database.engine.dispose()

    assert foreign_keys_enabled == 1


def test_empty_database_copies_match_fresh_schema_and_isolate_commits(
    tmp_path, empty_database_factory
):
    with ExitStack() as cleanup:
        fresh = create_database(tmp_path / "fresh.db")
        cleanup.callback(fresh.engine.dispose)
        Base.metadata.create_all(fresh.engine)

        first = empty_database_factory(tmp_path / "first.db")
        cleanup.callback(first.engine.dispose)
        with first.engine.begin() as writer:
            writer.exec_driver_sql("CREATE TABLE only_in_first (id INTEGER PRIMARY KEY)")

        second = empty_database_factory(tmp_path / "second.db")
        cleanup.callback(second.engine.dispose)
        assert not first.database_path.samefile(second.database_path)
        schema = "SELECT type, name, tbl_name, sql FROM sqlite_schema ORDER BY type, name"
        with fresh.engine.connect() as reference, second.engine.connect() as copy:
            assert copy.exec_driver_sql(schema).all() == reference.exec_driver_sql(schema).all()
            assert copy.exec_driver_sql("PRAGMA foreign_keys").scalar_one() == 1
