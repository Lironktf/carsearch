"""Engine/session management + lightweight versioned migrations.

Migration strategy: `schema_migrations` records applied versions. Version 1 is
`Base.metadata.create_all`. Later versions are functions that apply incremental
DDL (ALTER TABLE ...) so existing SQLite/Postgres databases upgrade in place.
"""
from __future__ import annotations

from contextlib import contextmanager
from typing import Callable, Iterator

from sqlalchemy import Engine, create_engine, event, inspect, text
from sqlalchemy.orm import Session, sessionmaker

from carsearch.config.settings import get_settings
from carsearch.database.schema import Base, SchemaMigration
from carsearch.logging_setup import get_logger

log = get_logger(__name__)

_engine: Engine | None = None
_SessionLocal: sessionmaker[Session] | None = None


def _make_engine(url: str) -> Engine:
    kwargs: dict = {"future": True}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30}
    engine = create_engine(url, **kwargs)
    if url.startswith("sqlite"):

        @event.listens_for(engine, "connect")
        def _sqlite_pragmas(dbapi_conn, _record):  # pragma: no cover - trivial
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA synchronous=NORMAL")
            cur.execute("PRAGMA foreign_keys=ON")
            cur.close()

    return engine


# ---- migrations -------------------------------------------------------------

def _m1_initial(engine: Engine) -> None:
    Base.metadata.create_all(engine)


def _add_column_if_missing(engine: Engine, table: str, column: str, ddl_type: str) -> None:
    insp = inspect(engine)
    cols = {c["name"] for c in insp.get_columns(table)}
    if column not in cols:
        with engine.begin() as conn:
            conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl_type}"))


def _m2_example_additive(engine: Engine) -> None:
    """Additive migration example: keeps schema in sync for DBs created before a column existed.
    (create_all never alters existing tables, so any column added later goes here.)"""
    _add_column_if_missing(engine, "listings", "geo_precision", "VARCHAR(16)")
    _add_column_if_missing(engine, "listings", "snapshot_count", "INTEGER DEFAULT 0")
    _add_column_if_missing(engine, "provider_runs", "heartbeat_at", "TIMESTAMP")


MIGRATIONS: list[tuple[int, str, Callable[[Engine], None]]] = [
    (1, "initial_schema", _m1_initial),
    (2, "additive_columns", _m2_example_additive),
]


def run_migrations(engine: Engine) -> list[int]:
    """Apply pending migrations; returns versions applied in this call."""
    Base.metadata.tables["schema_migrations"].create(engine, checkfirst=True)
    applied: list[int] = []
    with Session(engine) as s:
        done = {r.version for r in s.query(SchemaMigration).all()}
    for version, name, fn in MIGRATIONS:
        if version in done:
            continue
        log.info("migration.apply", version=version, name=name)
        fn(engine)
        with Session(engine) as s:
            s.add(SchemaMigration(version=version, name=name))
            s.commit()
        applied.append(version)
    return applied


def get_engine(url: str | None = None) -> Engine:
    global _engine, _SessionLocal
    if _engine is None:
        url = url or get_settings().database_url
        _engine = _make_engine(url)
        run_migrations(_engine)
        _SessionLocal = sessionmaker(bind=_engine, expire_on_commit=False, future=True)
    return _engine


def set_engine(engine: Engine) -> None:
    """Replace the global engine (tests use an in-memory / temp SQLite DB)."""
    global _engine, _SessionLocal
    _engine = engine
    run_migrations(engine)
    _SessionLocal = sessionmaker(bind=engine, expire_on_commit=False, future=True)


def reset_engine() -> None:
    global _engine, _SessionLocal
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _SessionLocal = None


@contextmanager
def session_scope() -> Iterator[Session]:
    get_engine()
    assert _SessionLocal is not None
    s = _SessionLocal()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def new_session() -> Session:
    get_engine()
    assert _SessionLocal is not None
    return _SessionLocal()
