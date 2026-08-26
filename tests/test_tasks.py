"""Tests for create_and_dispatch_task uniqueness / race handling."""

import asyncio
import json

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.database import db_session, get_engine
from app.models import Task, TaskStatus
from app.tasks import TaskCreateError, create_and_dispatch_task


REPO = "jan21deepak/superset"
REPO_URL = "https://github.com/jan21deepak/superset"


async def _dispatch(issue_number: int = 99, **kwargs):
    return await create_and_dispatch_task(
        repository=REPO,
        repository_url=REPO_URL,
        issue_number=issue_number,
        issue_title="Fix legend",
        issue_body="overlaps",
        labels=["bug"],
        **kwargs,
    )


def test_active_task_unique_index_exists():
    with get_engine().connect() as conn:
        rows = conn.execute(text("PRAGMA index_list('tasks')")).fetchall()
    names = {row[1] for row in rows}
    assert "uq_tasks_active_repo_issue" in names


def test_partial_unique_index_rejects_second_active_insert():
    with db_session() as session:
        session.add(
            Task(
                repository=REPO,
                repository_url=REPO_URL,
                issue_number=7,
                issue_title="one",
                status=TaskStatus.QUEUED,
            )
        )
    with pytest.raises(IntegrityError):
        with db_session() as session:
            session.add(
                Task(
                    repository=REPO,
                    repository_url=REPO_URL,
                    issue_number=7,
                    issue_title="two",
                    status=TaskStatus.RUNNING,
                )
            )
            session.flush()


def test_partial_unique_index_allows_multiple_completed():
    with db_session() as session:
        session.add(
            Task(
                repository=REPO,
                repository_url=REPO_URL,
                issue_number=9,
                issue_title="done-a",
                status=TaskStatus.COMPLETED,
            )
        )
        session.add(
            Task(
                repository=REPO,
                repository_url=REPO_URL,
                issue_number=9,
                issue_title="done-b",
                status=TaskStatus.COMPLETED,
            )
        )


def test_partial_unique_index_allows_retry_after_failed():
    with db_session() as session:
        session.add(
            Task(
                repository=REPO,
                repository_url=REPO_URL,
                issue_number=8,
                issue_title="failed attempt",
                status=TaskStatus.FAILED,
                error="Cursor agent creation failed",
            )
        )
    with db_session() as session:
        session.add(
            Task(
                repository=REPO,
                repository_url=REPO_URL,
                issue_number=8,
                issue_title="retry",
                status=TaskStatus.QUEUED,
            )
        )


@pytest.mark.asyncio
async def test_create_and_dispatch_returns_duplicate_for_existing():
    first = await _dispatch(issue_number=11)
    assert first["task_id"]
    with pytest.raises(TaskCreateError) as exc_info:
        await _dispatch(issue_number=11)
    assert exc_info.value.status_code == 200
    assert exc_info.value.task_id == first["task_id"]
    assert "duplicate" in exc_info.value.message


@pytest.mark.asyncio
async def test_create_and_dispatch_race_returns_duplicate(monkeypatch):
    """Simulate TOCTOU: both callers pass the SELECT; unique index blocks the loser."""
    from app import tasks as tasks_mod

    original_find = tasks_mod._find_active_task
    calls = {"n": 0}

    def flaky_find(session, repository, issue_number):
        calls["n"] += 1
        # First two lookups (one per racing caller) pretend nothing exists.
        if calls["n"] <= 2:
            return None
        return original_find(session, repository, issue_number)

    monkeypatch.setattr(tasks_mod, "_find_active_task", flaky_find)

    results = await asyncio.gather(
        _dispatch(issue_number=21),
        _dispatch(issue_number=21),
        return_exceptions=True,
    )

    successes = [r for r in results if isinstance(r, dict)]
    duplicates = [r for r in results if isinstance(r, TaskCreateError)]
    assert len(successes) == 1
    assert len(duplicates) == 1
    assert duplicates[0].status_code == 200
    assert duplicates[0].task_id == successes[0]["task_id"]

    with db_session() as session:
        active = (
            session.query(Task)
            .filter(
                Task.repository == REPO,
                Task.issue_number == 21,
                Task.status.in_(
                    (TaskStatus.QUEUED, TaskStatus.RUNNING, TaskStatus.COMPLETED)
                ),
            )
            .all()
        )
    assert len(active) == 1


@pytest.mark.asyncio
async def test_failed_task_can_be_redispatched():
    with db_session() as session:
        session.add(
            Task(
                repository=REPO,
                repository_url=REPO_URL,
                issue_number=33,
                issue_title="old",
                status=TaskStatus.FAILED,
                labels=json.dumps([]),
            )
        )
    result = await _dispatch(issue_number=33)
    assert result["status"] == TaskStatus.QUEUED
    with db_session() as session:
        rows = (
            session.query(Task)
            .filter(Task.repository == REPO, Task.issue_number == 33)
            .all()
        )
    assert len(rows) == 2
    assert sum(1 for r in rows if r.status == TaskStatus.FAILED) == 1
    assert sum(1 for r in rows if r.status == TaskStatus.QUEUED) == 1
