"""Engine and table creation."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from pathlib import Path

from sqlmodel import Session, SQLModel, create_engine

from api.core.config import settings

logger = logging.getLogger(__name__)


def _normalize_url(url: str) -> str:
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url[len("postgres://"):]
    if url.startswith("postgresql://") and "+psycopg" not in url:
        return "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


DATABASE_URL = _normalize_url(settings.database_url)
IS_SQLITE = DATABASE_URL.startswith("sqlite")

if IS_SQLITE:
    if "sqlite:///" in DATABASE_URL and ":memory:" not in DATABASE_URL:
        try:
            Path(DATABASE_URL.replace("sqlite:///", "")).parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            logger.warning("could not create the SQLite directory; the database may fail to open")
    engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})
else:
    engine = create_engine(DATABASE_URL, pool_pre_ping=True)


def get_session() -> Iterator[Session]:
    with Session(engine) as session:
        yield session


def init_db() -> None:
    from api.models import watchlist  # noqa: F401 - register tables

    SQLModel.metadata.create_all(engine)
    _add_missing_columns()


_ADDED_COLUMNS = {
    "watchlist_item": [("owner_id", "VARCHAR NOT NULL DEFAULT 'public'")],
}


def _add_missing_columns() -> None:
    """Additive migrations for databases created by an earlier version."""
    from sqlalchemy import inspect, text

    inspector = inspect(engine)
    for table, columns in _ADDED_COLUMNS.items():
        if table not in inspector.get_table_names():
            continue
        existing = {c["name"] for c in inspector.get_columns(table)}
        for name, ddl in columns:
            if name in existing:
                continue
            with engine.begin() as conn:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))
            logger.info("added column %s.%s", table, name)


def storage_description() -> dict:
    """What /health reports about persistence."""
    return {
        "driver": "sqlite" if IS_SQLITE else DATABASE_URL.split(":", 1)[0],
        "persistent": not IS_SQLITE or not settings.on_render,
    }
