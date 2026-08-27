"""Assign webhook-wait must not treat agent-less QUEUED as a successful launch."""

import json
from unittest.mock import AsyncMock

import pytest

from app.database import db_session
from app.models import SyncedIssue, Task, TaskStatus
from app.tasks import TaskCreateError


def _seed_issue(*, labels=None, number=42):
    with db_session() as session:
        issue = SyncedIssue(
            repository="jan21deepak/omnigent",
            repository_url="https://github.com/jan21deepak/omnigent",
            issue_number=number,
            title="Fix the thing",
            body="details",
            state="open",
            labels=json.dumps(labels or []),
            html_url=f"https://github.com/jan21deepak/omnigent/issues/{number}",
        )
        session.add(issue)
        session.flush()
        return issue.id


def _seed_task(**overrides):
    defaults = dict(
        repository="jan21deepak/omnigent",
        repository_url="https://github.com/jan21deepak/omnigent",
        issue_number=42,
        issue_title="Fix the thing",
        issue_body="details",
        labels="[]",
        status=TaskStatus.QUEUED,
        cursor_agent_id=None,
        cursor_run_id=None,
    )
    defaults.update(overrides)
    with db_session() as session:
        task = Task(**defaults)
        session.add(task)
        session.flush()
        return task.id


@pytest.fixture
def label_ok(monkeypatch):
    monkeypatch.setattr(
        "app.github.GitHubClient.ensure_label",
        AsyncMock(return_value=True),
    )
    monkeypatch.setattr(
        "app.github.GitHubClient.add_issue_label",
        AsyncMock(return_value=True),
    )


@pytest.mark.asyncio
async def test_webhook_wait_ignores_agentless_queued_and_falls_back(
    client, monkeypatch, label_ok
):
    """Agent-less QUEUED (webhook insert before agent link) must not end Assign early.

    Before the fix, prefer_webhook accepted any QUEUED/RUNNING/COMPLETED row —
    including cursor_agent_id=NULL — as via=webhook success, so a later agent-create
    failure left the UI reporting Assigned with no Cloud Agent, and fallback dispatch
    never ran.
    """
    issue_id = _seed_issue()
    _seed_task(status=TaskStatus.QUEUED, cursor_agent_id=None)

    sleeps: list[float] = []

    async def fast_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr("app.app.asyncio.sleep", fast_sleep)

    dispatched: list[dict] = []

    async def fake_dispatch(**kwargs):
        dispatched.append(kwargs)
        return {
            "task_id": 99,
            "agent_id": "bc-recovered",
            "run_id": "run-recovered",
            "status": TaskStatus.RUNNING,
        }

    monkeypatch.setattr("app.app.create_and_dispatch_task", fake_dispatch)

    from app.config import get_settings

    monkeypatch.setenv("PUBLIC_BASE_URL", "https://tunnel.example")
    get_settings.cache_clear()

    resp = client.post("/api/issues/assign", json={"issue_ids": [issue_id]})
    assert resp.status_code == 200
    body = resp.json()
    assert body["accepted"] == 1
    assert body["results"][0]["ok"] is True
    assert body["results"][0]["via"] == "webhook_fallback"
    assert body["results"][0]["agent_id"] == "bc-recovered"
    assert len(sleeps) == 8, "must exhaust webhook wait before fallback"
    assert len(dispatched) == 1


@pytest.mark.asyncio
async def test_webhook_wait_accepts_task_once_agent_linked(
    client, monkeypatch, label_ok
):
    """When the webhook links an agent during the wait, Assign should use via=webhook."""
    issue_id = _seed_issue(number=7)
    task_id = _seed_task(
        issue_number=7,
        status=TaskStatus.QUEUED,
        cursor_agent_id=None,
    )

    polls = {"n": 0}

    async def sleep_and_link(seconds):
        polls["n"] += 1
        if polls["n"] == 2:
            with db_session() as session:
                task = session.get(Task, task_id)
                task.cursor_agent_id = "bc-from-webhook"
                task.cursor_run_id = "run-from-webhook"
                task.status = TaskStatus.RUNNING

    monkeypatch.setattr("app.app.asyncio.sleep", sleep_and_link)

    async def boom(**kwargs):
        raise AssertionError("fallback dispatch must not run when webhook linked")

    monkeypatch.setattr("app.app.create_and_dispatch_task", boom)

    from app.config import get_settings

    monkeypatch.setenv("PUBLIC_BASE_URL", "https://tunnel.example")
    get_settings.cache_clear()

    resp = client.post("/api/issues/assign", json={"issue_ids": [issue_id]})
    assert resp.status_code == 200
    body = resp.json()
    assert body["accepted"] == 1
    assert body["results"][0]["via"] == "webhook"
    assert body["results"][0]["agent_id"] == "bc-from-webhook"
    assert body["results"][0]["task_id"] == task_id
    assert polls["n"] == 2


@pytest.mark.asyncio
async def test_fallback_duplicate_agentless_queued_is_not_ok(
    client, monkeypatch, label_ok
):
    """Duplicate of an agent-less QUEUED task must not be reported as Assign success."""
    issue_id = _seed_issue(number=3)
    task_id = _seed_task(issue_number=3, status=TaskStatus.QUEUED, cursor_agent_id=None)

    async def fast_sleep(_seconds):
        return None

    monkeypatch.setattr("app.app.asyncio.sleep", fast_sleep)

    async def duplicate(**kwargs):
        raise TaskCreateError(
            "duplicate: task already exists",
            status_code=200,
            task_id=task_id,
        )

    monkeypatch.setattr("app.app.create_and_dispatch_task", duplicate)

    from app.config import get_settings

    monkeypatch.setenv("PUBLIC_BASE_URL", "https://tunnel.example")
    get_settings.cache_clear()

    resp = client.post("/api/issues/assign", json={"issue_ids": [issue_id]})
    assert resp.status_code == 200
    body = resp.json()
    assert body["accepted"] == 0
    assert body["results"][0]["ok"] is False
    assert body["results"][0]["task_id"] == task_id
    assert "without a Cursor agent" in body["results"][0]["detail"]
