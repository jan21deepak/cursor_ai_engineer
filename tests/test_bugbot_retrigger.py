"""Bugbot re-trigger: allow a new ``bugbot run`` after completion or stale in-flight."""

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest

from app.database import db_session
from app.github import BUGBOT_IN_FLIGHT_SECONDS, GitHubClient
from app.models import ReviewTask, TaskStatus
from app.worker import BUGBOT_AGENT_ID, ensure_bugbot_review_task


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.mark.asyncio
async def test_request_bugbot_skips_while_in_flight(monkeypatch):
    client = GitHubClient(token="gh_test")
    now = datetime.now(timezone.utc)
    monkeypatch.setattr(
        client,
        "list_issue_comments",
        AsyncMock(
            return_value=[
                {"body": "bugbot run", "created_at": _iso(now - timedelta(minutes=10))}
            ]
        ),
    )
    monkeypatch.setattr(client, "list_pull_request_reviews", AsyncMock(return_value=[]))
    post = AsyncMock(return_value=True)
    monkeypatch.setattr(client, "post_issue_comment", post)

    assert await client.request_bugbot_review("acme/widgets", 7) is False
    post.assert_not_awaited()


@pytest.mark.asyncio
async def test_request_bugbot_reruns_after_completed_review(monkeypatch):
    client = GitHubClient(token="gh_test")
    now = datetime.now(timezone.utc)
    trigger = now - timedelta(minutes=30)
    monkeypatch.setattr(
        client,
        "list_issue_comments",
        AsyncMock(
            return_value=[{"body": "bugbot run", "created_at": _iso(trigger)}]
        ),
    )
    monkeypatch.setattr(
        client,
        "list_pull_request_reviews",
        AsyncMock(
            return_value=[
                {
                    "user": {"login": "cursor[bot]"},
                    "body": "<!-- BUGBOT_REVIEW -->\nlooks good",
                    "submitted_at": _iso(trigger + timedelta(minutes=5)),
                }
            ]
        ),
    )
    post = AsyncMock(return_value=True)
    monkeypatch.setattr(client, "post_issue_comment", post)

    assert await client.request_bugbot_review("acme/widgets", 7) is True
    post.assert_awaited_once_with("acme/widgets", 7, "bugbot run")


@pytest.mark.asyncio
async def test_request_bugbot_reruns_when_in_flight_goes_stale(monkeypatch):
    client = GitHubClient(token="gh_test")
    stale = datetime.now(timezone.utc) - timedelta(
        seconds=BUGBOT_IN_FLIGHT_SECONDS + 60
    )
    monkeypatch.setattr(
        client,
        "list_issue_comments",
        AsyncMock(
            return_value=[{"body": "bugbot run", "created_at": _iso(stale)}]
        ),
    )
    list_reviews = AsyncMock(return_value=[])
    monkeypatch.setattr(client, "list_pull_request_reviews", list_reviews)
    post = AsyncMock(return_value=True)
    monkeypatch.setattr(client, "post_issue_comment", post)

    assert await client.request_bugbot_review("acme/widgets", 7) is True
    post.assert_awaited_once()
    # Stale path must not bother GitHub for reviews.
    list_reviews.assert_not_awaited()


def test_ensure_bugbot_review_task_resets_completed_row():
    with db_session() as session:
        review = ReviewTask(
            repository="acme/widgets",
            repository_url="https://github.com/acme/widgets",
            pr_number=7,
            pr_title="Fix widgets",
            pr_url="https://github.com/acme/widgets/pull/7",
            cursor_agent_id=BUGBOT_AGENT_ID,
            status=TaskStatus.COMPLETED,
            duration_seconds=42.0,
            summary="old summary",
            completed_at=datetime.now(timezone.utc),
        )
        session.add(review)
        session.flush()
        review_id = review.id

    reused = ensure_bugbot_review_task(
        repository="acme/widgets",
        repository_url="https://github.com/acme/widgets",
        pr_number=7,
        pr_url="https://github.com/acme/widgets/pull/7",
        pr_title="Fix widgets",
    )
    assert reused == review_id

    with db_session() as session:
        row = session.get(ReviewTask, review_id)
        assert row.status == TaskStatus.RUNNING
        assert row.duration_seconds is None
        assert row.summary is None
        assert row.completed_at is None
        assert row.cursor_agent_id == BUGBOT_AGENT_ID
