"""Assign-to-Cursor must not poison local labels when GitHub labeling fails."""

import json
from unittest.mock import AsyncMock

import pytest

from app.database import db_session
from app.models import SyncedIssue, TaskStatus


def _seed_issue(*, labels=None):
    with db_session() as session:
        issue = SyncedIssue(
            repository="jan21deepak/omnigent",
            repository_url="https://github.com/jan21deepak/omnigent",
            issue_number=42,
            title="Fix the thing",
            body="details",
            state="open",
            labels=json.dumps(labels or []),
            html_url="https://github.com/jan21deepak/omnigent/issues/42",
        )
        session.add(issue)
        session.flush()
        return issue.id


@pytest.mark.asyncio
async def test_failed_label_does_not_persist_locally_or_block_retry(client, monkeypatch):
    """A failed add_issue_label must not write Cursor-complete into SyncedIssue.

    Before the fix, the local row was updated even when GitHub returned failure,
    so the next Assign skipped the GitHub write forever (webhook never fires;
    only the direct fallback could launch — without the trigger label).
    """
    issue_id = _seed_issue(labels=["bug"])
    label_calls: list[tuple[str, int, str]] = []

    async def fail_then_succeed(self, repository, issue_number, label):
        label_calls.append((repository, issue_number, label))
        # First Assign attempt fails; retry must call GitHub again and succeed.
        return len(label_calls) > 1

    monkeypatch.setattr(
        "app.github.GitHubClient.ensure_label",
        AsyncMock(return_value=True),
    )
    monkeypatch.setattr(
        "app.github.GitHubClient.add_issue_label",
        fail_then_succeed,
    )

    dispatched: list[dict] = []

    async def fake_dispatch(**kwargs):
        dispatched.append(kwargs)
        return {
            "task_id": 1,
            "agent_id": "bc-1",
            "run_id": "run-1",
            "status": TaskStatus.RUNNING,
        }

    monkeypatch.setattr("app.app.create_and_dispatch_task", fake_dispatch)
    from app.config import get_settings

    # Prefer direct dispatch (no PUBLIC_BASE_URL) so the test does not sleep on webhook wait.
    monkeypatch.setenv("PUBLIC_BASE_URL", "")
    get_settings.cache_clear()

    first = client.post("/api/issues/assign", json={"issue_ids": [issue_id]})
    assert first.status_code == 200
    body = first.json()
    assert body["accepted"] == 0
    assert body["results"][0]["ok"] is False
    assert "failed to add trigger label" in body["results"][0]["detail"]
    assert len(label_calls) == 1
    assert not dispatched

    with db_session() as session:
        row = session.get(SyncedIssue, issue_id)
        assert "Cursor-complete" not in json.loads(row.labels)

    second = client.post("/api/issues/assign", json={"issue_ids": [issue_id]})
    assert second.status_code == 200
    body = second.json()
    assert body["accepted"] == 1
    assert body["results"][0]["ok"] is True
    assert len(label_calls) == 2, "retry must re-attempt GitHub labeling"
    assert len(dispatched) == 1

    with db_session() as session:
        row = session.get(SyncedIssue, issue_id)
        assert "Cursor-complete" in json.loads(row.labels)


@pytest.mark.asyncio
async def test_poisoned_local_label_still_reapplies_on_github(client, monkeypatch):
    """Local cache already showing the trigger label must not skip the GitHub write."""
    issue_id = _seed_issue(labels=["bug", "Cursor-complete"])
    label_calls: list[tuple[str, int, str]] = []

    async def record_label(self, repository, issue_number, label):
        label_calls.append((repository, issue_number, label))
        return True

    monkeypatch.setattr(
        "app.github.GitHubClient.ensure_label",
        AsyncMock(return_value=True),
    )
    monkeypatch.setattr(
        "app.github.GitHubClient.add_issue_label",
        record_label,
    )

    async def fake_dispatch(**kwargs):
        return {
            "task_id": 9,
            "agent_id": "bc-9",
            "run_id": "run-9",
            "status": TaskStatus.RUNNING,
        }

    monkeypatch.setattr("app.app.create_and_dispatch_task", fake_dispatch)
    from app.config import get_settings

    monkeypatch.setenv("PUBLIC_BASE_URL", "")
    get_settings.cache_clear()

    resp = client.post("/api/issues/assign", json={"issue_ids": [issue_id]})
    assert resp.status_code == 200
    assert resp.json()["accepted"] == 1
    assert label_calls == [("jan21deepak/omnigent", 42, "Cursor-complete")]
