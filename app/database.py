"""Database engine, session factory, initialization and lightweight migrations."""

import logging
import os
from contextlib import contextmanager

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings
from app.logging_conf import log_event
from app.models import Base

logger = logging.getLogger("app.database")

_engine = None
_SessionLocal: sessionmaker | None = None


def get_engine():
    global _engine
    if _engine is None:
        settings = get_settings()
        url = settings.database_url
        if url.startswith("sqlite:///"):
            path = url.replace("sqlite:///", "", 1)
            if path and not path.startswith(":memory:"):
                directory = os.path.dirname(os.path.abspath(path))
                os.makedirs(directory, exist_ok=True)
        _engine = create_engine(url, connect_args={"check_same_thread": False})
    return _engine


def get_session_factory() -> sessionmaker:
    global _SessionLocal
    if _SessionLocal is None:
        _SessionLocal = sessionmaker(bind=get_engine(), expire_on_commit=False)
    return _SessionLocal


@contextmanager
def db_session() -> Session:
    session = get_session_factory()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def _run_lightweight_migrations(engine) -> None:
    """Add any columns present in models but missing from existing tables."""
    inspector = inspect(engine)
    for table_name, table in Base.metadata.tables.items():
        if table_name not in inspector.get_table_names():
            continue
        existing = {col["name"] for col in inspector.get_columns(table_name)}
        for column in table.columns:
            if column.name not in existing:
                col_type = column.type.compile(engine.dialect)
                with engine.begin() as conn:
                    conn.execute(
                        text(f"ALTER TABLE {table_name} ADD COLUMN {column.name} {col_type}")
                    )
                log_event(
                    logger, logging.INFO, "db.migration_applied",
                    table=table_name, column=column.name,
                )


def _ensure_active_task_unique_index(engine) -> None:
    """Prevent duplicate in-flight tasks for the same repo + issue (TOCTOU guard).

    ``create_and_dispatch_task`` checks then inserts. Concurrent webhook + Assign
    fallback can both pass the SELECT and launch two Cloud Agents. A partial
    unique index on queued/running makes the loser fail at INSERT so only one
    agent is created. COMPLETED/FAILED rows are excluded so metrics fixtures and
    intentional retries after failure still work; the app-level duplicate check
    still rejects re-dispatch while a completed task exists.
    """
    inspector = inspect(engine)
    if "tasks" not in inspector.get_table_names():
        return
    existing = {idx["name"] for idx in inspector.get_indexes("tasks")}
    if "uq_tasks_active_repo_issue" in existing:
        return

    with engine.begin() as conn:
        dupes = conn.execute(
            text(
                """
                SELECT repository, issue_number
                FROM tasks
                WHERE status IN ('queued', 'running')
                GROUP BY repository, issue_number
                HAVING COUNT(*) > 1
                """
            )
        ).fetchall()
        for repository, issue_number in dupes:
            ids = [
                row[0]
                for row in conn.execute(
                    text(
                        """
                        SELECT id FROM tasks
                        WHERE repository = :repository
                          AND issue_number = :issue_number
                          AND status IN ('queued', 'running')
                        ORDER BY id ASC
                        """
                    ),
                    {"repository": repository, "issue_number": issue_number},
                ).fetchall()
            ]
            for dup_id in ids[1:]:
                conn.execute(
                    text(
                        """
                        UPDATE tasks
                        SET status = 'failed',
                            error = CASE
                                WHEN error IS NULL OR error = ''
                                THEN 'superseded: duplicate active task'
                                ELSE error || ' [superseded: duplicate active task]'
                            END
                        WHERE id = :id
                        """
                    ),
                    {"id": dup_id},
                )
                log_event(
                    logger,
                    logging.WARNING,
                    "db.duplicate_active_task_superseded",
                    task_id=dup_id,
                    repo=repository,
                    issue=issue_number,
                )

        conn.execute(
            text(
                """
                CREATE UNIQUE INDEX uq_tasks_active_repo_issue
                ON tasks(repository, issue_number)
                WHERE status IN ('queued', 'running')
                """
            )
        )
        log_event(
            logger,
            logging.INFO,
            "db.migration_applied",
            table="tasks",
            index="uq_tasks_active_repo_issue",
        )


def init_db() -> None:
    engine = get_engine()
    _run_lightweight_migrations(engine)
    Base.metadata.create_all(engine)
    _ensure_active_task_unique_index(engine)
    log_event(logger, logging.INFO, "db.initialized", url=get_settings().database_url)


def check_db_connectivity() -> bool:
    try:
        with get_engine().connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception as exc:  # pragma: no cover - defensive
        log_event(logger, logging.ERROR, "db.connectivity_failed", error=str(exc))
        return False


def reset_for_tests() -> None:
    """Reset cached engine/session factory (used by the test suite)."""
    global _engine, _SessionLocal
    _engine = None
    _SessionLocal = None


