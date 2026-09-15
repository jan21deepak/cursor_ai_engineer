"""Follow-up must not retain a stale FINISHED run id when SDK returns none."""

from datetime import datetime, timezone
from unittest.mock import AsyncMock

from app.config import get_settings
from app.database import db_session
from app.models import Task, TaskStatus


def _seed_completed_task(**overrides) -> int:
    defaults = dict(
        repository="jan21deepak/superset",
        repository_url="https://github.com/jan21deepak/superset",
        issue_number=42,
        issue_title="Fix legend",
        issue_body="overlaps",
        labels="[]",
        cursor_agent_id="bc-abc",
        cursor_run_id="run-finished",
        status=TaskStatus.COMPLETED,
        pull_request_url="https://github.com/jan21deepak/superset/pull/9",
        completed_at=datetime(2026, 9, 14, 12, 0, tzinfo=timezone.utc),
        duration_seconds=120.0,
    )
    defaults.update(overrides)
    with db_session() as session:
        task = Task(**defaults)
        session.add(task)
        session.flush()
        return task.id


def test_follow_up_clears_stale_run_id_when_sdk_returns_empty(client, monkeypatch):
    """Successful follow-up with falsy run_id must not keep the prior FINISHED id.

    Otherwise the next poll_once calls get_agent_status on the old run, maps
    FINISHED → COMPLETED, and abandons tracking of the live follow-up.
    """
    task_id = _seed_completed_task()
    monkeypatch.setenv("CURSOR_API_KEY", "crsr_test")
    get_settings.cache_clear()
    monkeypatch.setattr(
        "app.app.CursorClient.send_follow_up",
        AsyncMock(
            return_value={
                "agent_id": "bc-abc",
                "run_id": "",
                "url": "https://cursor.com/agents/bc-abc",
                "run": {},
            }
        ),
    )

    response = client.post(
        f"/api/tasks/{task_id}/follow-up",
        json={"instruction": "Fix failing CI"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["detail"] == "accepted"
    assert body["run_id"] is None

    with db_session() as session:
        task = session.get(Task, task_id)
        assert task.status == TaskStatus.RUNNING
        assert task.cursor_run_id is None
        assert task.completed_at is None
        assert task.duration_seconds is None


def test_follow_up_stores_new_run_id(client, monkeypatch):
    task_id = _seed_completed_task()
    monkeypatch.setenv("CURSOR_API_KEY", "crsr_test")
    get_settings.cache_clear()
    monkeypatch.setattr(
        "app.app.CursorClient.send_follow_up",
        AsyncMock(
            return_value={
                "agent_id": "bc-abc",
                "run_id": "run-follow-up",
                "url": "https://cursor.com/agents/bc-abc",
                "run": {},
            }
        ),
    )

    response = client.post(
        f"/api/tasks/{task_id}/follow-up",
        json={"instruction": "Add regression test"},
    )
    assert response.status_code == 200
    assert response.json()["run_id"] == "run-follow-up"

    with db_session() as session:
        task = session.get(Task, task_id)
        assert task.status == TaskStatus.RUNNING
        assert task.cursor_run_id == "run-follow-up"
        assert task.completed_at is None
