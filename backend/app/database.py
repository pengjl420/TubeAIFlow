from collections.abc import Generator, Iterator
from contextlib import closing, contextmanager
from datetime import datetime, timezone
import logging
import os
import sqlite3
from pathlib import Path

from sqlalchemy import event
from sqlmodel import Session, SQLModel, create_engine

import app.models  # noqa: F401
from app.config import DATABASE_PATH
from app.db.schema import (
    LATEST_SCHEMA_VERSION,
    bootstrap_or_upgrade,
    ready_schema as _ready_schema,
)

__all__ = [
    "LATEST_SCHEMA_VERSION",
    "SQLModel",
    "begin_immediate",
    "create_db_and_tables",
    "engine",
    "get_session",
    "immediate_transaction",
    "mark_shutdown",
]

DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)
engine = create_engine(
    f"sqlite:///{DATABASE_PATH}",
    connect_args={"check_same_thread": False, "timeout": 30},
)


@event.listens_for(engine, "connect")
def _enable_sqlite_foreign_keys(dbapi_connection, _connection_record) -> None:
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute("PRAGMA busy_timeout=30000")
    cursor.execute("PRAGMA synchronous=NORMAL")
    cursor.close()


def begin_immediate(session: Session) -> None:
    """Acquire SQLite's RESERVED write lock upfront to prevent deferred-upgrade deadlocks."""
    session.connection().exec_driver_sql("BEGIN IMMEDIATE")


@contextmanager
def immediate_transaction(session: Session) -> Iterator[Session]:
    """Run a write transaction with an upfront SQLite IMMEDIATE lock."""
    begin_immediate(session)
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise


def _apply_migrations(*, target_version: int = LATEST_SCHEMA_VERSION, backup: bool = False) -> None:
    with engine.begin() as connection:
        # Explicit BEGIN keeps DDL and the version marker in the same transaction.
        connection.exec_driver_sql("BEGIN IMMEDIATE")
        if backup and target_version == LATEST_SCHEMA_VERSION and _ready_schema(connection):
            return
        if backup:
            _backup_database_before_migration()
        bootstrap_or_upgrade(connection, target_version=target_version, validate_fn=_validate_database)


def mark_shutdown(clean: bool) -> None:
    with engine.begin() as connection:
        connection.exec_driver_sql("UPDATE list_state SET clean=? WHERE id=1", (int(clean),))


def _enable_local_wal() -> None:
    # WAL requires shared memory on a local filesystem. Skip network and removable drives on Windows.
    if not engine.url.database or engine.url.database == ":memory:":
        return
    from sqlalchemy.exc import OperationalError

    if os.name == "nt":
        import ctypes

        path = _engine_database_path().resolve()
        if not path.anchor or ctypes.windll.kernel32.GetDriveTypeW(path.anchor) != 3:
            return
    try:
        with engine.connect() as connection:
            mode = connection.exec_driver_sql("PRAGMA journal_mode=WAL").scalar()
            if mode != "wal":
                logging.getLogger(__name__).warning("SQLite retained journal mode %s", mode)
            else:
                connection.exec_driver_sql("PRAGMA synchronous=NORMAL")
    except OperationalError:
        logging.getLogger(__name__).warning("Could not switch SQLite to WAL", exc_info=True)


def create_db_and_tables() -> None:
    _apply_migrations(backup=True)
    _enable_local_wal()


def _engine_database_path() -> Path:
    database = engine.url.database
    return Path(database).resolve() if database else DATABASE_PATH.resolve()


def _backup_database_before_migration() -> Path | None:
    database_path = _engine_database_path()
    if not database_path.is_file() or database_path.stat().st_size == 0:
        return None
    with closing(sqlite3.connect(database_path)) as connection:
        table = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'"
        ).fetchone()
        current_version = (
            int(
                connection.execute(
                    "SELECT COALESCE(MAX(version), 0) FROM schema_migrations"
                ).fetchone()[0]
            )
            if table
            else 0
        )
        if current_version >= LATEST_SCHEMA_VERSION:
            return None
        backup_dir = database_path.parent / ".backup"
        backup_dir.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        backup_path = backup_dir / f"{database_path.stem}-schema-{current_version}-{timestamp}.db"
        with closing(sqlite3.connect(backup_path)) as backup:
            connection.backup(backup)
            if backup.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise RuntimeError(f"Database backup failed integrity check: {backup_path}")
    return backup_path


def _validate_database(connection) -> None:
    integrity = connection.exec_driver_sql("PRAGMA integrity_check").scalars().all()
    if integrity != ["ok"]:
        raise RuntimeError(f"Database integrity check failed: {integrity}")
    violations = connection.exec_driver_sql("PRAGMA foreign_key_check").fetchmany(10)
    if violations:
        raise RuntimeError(f"Database foreign key check failed: {violations}")
    version = connection.exec_driver_sql(
        "SELECT COALESCE(MAX(version), 0) FROM schema_migrations"
    ).scalar_one()
    if int(version) != LATEST_SCHEMA_VERSION:
        raise RuntimeError(
            f"Database schema version is {version}, expected {LATEST_SCHEMA_VERSION}"
        )


def get_session() -> Generator[Session, None, None]:
    with Session(engine) as session:
        yield session
