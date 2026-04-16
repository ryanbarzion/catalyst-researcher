import os
from pathlib import Path

from sqlmodel import Session, SQLModel, create_engine, select

from api.models.idea import Idea

# Resolve database URL relative to project root
_default_db_path = Path(__file__).resolve().parents[2] / "data" / "catalyst.db"
_default_db_url = f"sqlite:///{_default_db_path}"
DATABASE_URL = os.getenv("DATABASE_URL", _default_db_url)

# SQLite needs check_same_thread=False for FastAPI
if DATABASE_URL.startswith("sqlite"):
    # Extract path and ensure data directory exists
    if "sqlite:///" in DATABASE_URL:
        db_path = Path(DATABASE_URL.replace("sqlite:///", ""))
        db_path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})
else:
    engine = create_engine(DATABASE_URL)


def _is_placeholder_idea(idea: Idea) -> bool:
    """Detect legacy demo/test records that should not appear in production workflow."""
    ticker = (idea.ticker or "").strip().upper()
    company = (idea.company or "").strip().lower()
    theme = (idea.catalyst_theme or "").strip().lower()
    summary = (idea.catalyst_summary or "").strip().lower()

    if ticker in {"TEST", "TST", "DEMO"}:
        return True

    placeholder_tokens = {"test", "demo", "example", "placeholder"}
    return any(token in field for token in placeholder_tokens for field in (company, theme, summary))


def _purge_placeholder_ideas() -> None:
    """Remove residual placeholder rows from old demos on startup."""
    with Session(engine) as session:
        ideas = session.exec(select(Idea)).all()
        removed = False
        for idea in ideas:
            if _is_placeholder_idea(idea):
                session.delete(idea)
                removed = True
        if removed:
            session.commit()


def _migrate_sqlite_idea_columns() -> None:
    """Add nullable columns on existing SQLite DBs without destructive reset."""
    if not DATABASE_URL.startswith("sqlite"):
        return

    statements = [
        "ALTER TABLE idea ADD COLUMN priced_in_score INTEGER",
        "ALTER TABLE idea ADD COLUMN news_saturation_count INTEGER",
        "ALTER TABLE idea ADD COLUMN crowding_reasoning TEXT",
        "ALTER TABLE idea ADD COLUMN strategy_fit_score INTEGER",
        "ALTER TABLE idea ADD COLUMN source_quality_score INTEGER",
        "ALTER TABLE idea ADD COLUMN notes TEXT",
        "ALTER TABLE idea ADD COLUMN hypothesis TEXT",
        "ALTER TABLE idea ADD COLUMN thesis_last_updated_at TEXT",
        "ALTER TABLE idea ADD COLUMN catalyst_window_start_date TEXT",
        "ALTER TABLE idea ADD COLUMN catalyst_window_end_date TEXT",
        "ALTER TABLE idea ADD COLUMN catalyst_status TEXT",
        "ALTER TABLE idea ADD COLUMN tags TEXT",
        "ALTER TABLE idea ADD COLUMN next_milestones TEXT",
        "ALTER TABLE idea ADD COLUMN confirmation_signals TEXT",
        "ALTER TABLE idea ADD COLUMN invalidation_signals TEXT",
        "ALTER TABLE idea ADD COLUMN end_of_line_risk INTEGER",
        "ALTER TABLE idea ADD COLUMN end_of_line_reason TEXT",
    ]

    with engine.begin() as conn:
        existing = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info('idea')").fetchall()}
        for stmt in statements:
            col = stmt.split("ADD COLUMN", 1)[1].strip().split(" ", 1)[0]
            if col not in existing:
                conn.exec_driver_sql(stmt)


def init_db() -> None:
    """Create tables, migrate nullable columns, and clean placeholder data."""
    SQLModel.metadata.create_all(engine)
    _migrate_sqlite_idea_columns()
    _purge_placeholder_ideas()


def get_session():
    """Dependency for FastAPI."""
    with Session(engine) as session:
        yield session
