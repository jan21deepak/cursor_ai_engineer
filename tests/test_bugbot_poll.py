"""Bugbot poller must not complete ReviewTasks from stale BUGBOT_REVIEW evidence."""

from datetime import datetime, timedelta, timezone

import pytest

from app import worker
from app.database import db_session
from app.models import ReviewTask, TaskStatus
from app.worker import review_runtime_from_github_reviews


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class BugbotGitHub:
    def __init__(self, *, reviews=None, comments=None):
        self.reviews = reviews or []
        self.comments = comments or []

    async def list_pull_request_reviews(self, repository, pr_number):
        return list(self.reviews)

    async def list_issue_comments(self, repository, issue_number, *, per_page=100):
        return list(self.comments)


def _add_running_review(**overrides):
    defaults = dict(
        repository="acme/demo",
        repository_url="https://github.com/acme/demo",
        pr_number=42,
        pr_title="Fix thing",
        pr_url="https://github.com/acme/demo/pull/42",
        cursor_agent_id=worker.BUGBOT_AGENT_ID,
        status=TaskStatus.RUNNING,
        created_at=datetime.now(timezone.utc),
    )
    defaults.update(overrides)
    with db_session() as session:
        row = ReviewTask(**defaults)
        session.add(row)
        session.flush()
        return row.id


@pytest.mark.asyncio
async def test_poll_ignores_stale_bugbot_review_before_latest_trigger():
    """Re-trigger / new run: old BUGBOT_REVIEW must not mark the row completed."""
    now = datetime.now(timezone.utc)
    old_trigger = now - timedelta(hours=5)
    old_review = now - timedelta(hours=4)
    new_trigger = now - timedelta(minutes=5)
    review_id = _add_running_review(created_at=new_trigger)

    github = BugbotGitHub(
        reviews=[
            {
                "user": {"login": "cursor[bot]"},
                "submitted_at": _iso(old_review),
                "body": "<!-- BUGBOT_REVIEW -->\nOld completed review",
            }
        ],
        comments=[
            {"body": "bugbot run", "created_at": _iso(old_trigger)},
            {"body": "bugbot run", "created_at": _iso(new_trigger)},
        ],
    )

    updated = await worker.poll_bugbot_reviews_once(github)

    assert updated == 0
    with db_session() as session:
        row = session.get(ReviewTask, review_id)
        assert row.status == TaskStatus.RUNNING
        assert row.summary is None
        assert row.completed_at is None


@pytest.mark.asyncio
async def test_poll_completes_only_after_post_trigger_bugbot_review():
    now = datetime.now(timezone.utc)
    trigger = now - timedelta(minutes=10)
    old_review = now - timedelta(hours=2)
    new_review = now - timedelta(minutes=2)
    review_id = _add_running_review(created_at=trigger)

    github = BugbotGitHub(
        reviews=[
            {
                "user": {"login": "cursor[bot]"},
                "submitted_at": _iso(old_review),
                "body": "<!-- BUGBOT_REVIEW -->\nStale",
            },
            {
                "user": {"login": "cursor[bot]"},
                "submitted_at": _iso(new_review),
                "body": "<!-- BUGBOT_REVIEW -->\nFresh review",
            },
        ],
        comments=[{"body": "bugbot run", "created_at": _iso(trigger)}],
    )

    updated = await worker.poll_bugbot_reviews_once(github)

    assert updated == 1
    with db_session() as session:
        row = session.get(ReviewTask, review_id)
        assert row.status == TaskStatus.COMPLETED
        assert row.summary == "Fresh review"
        assert row.duration_seconds == pytest.approx(8 * 60)


@pytest.mark.asyncio
async def test_poll_ignores_non_marker_cursor_reviews():
    """A cursor[bot] review without BUGBOT_REVIEW must not complete the row."""
    now = datetime.now(timezone.utc)
    trigger = now - timedelta(minutes=5)
    review_id = _add_running_review(created_at=trigger)

    github = BugbotGitHub(
        reviews=[
            {
                "user": {"login": "cursor[bot]"},
                "submitted_at": _iso(now - timedelta(minutes=1)),
                "body": "Looks fine to me",
            }
        ],
        comments=[{"body": "bugbot run", "created_at": _iso(trigger)}],
    )

    updated = await worker.poll_bugbot_reviews_once(github)

    assert updated == 0
    with db_session() as session:
        assert session.get(ReviewTask, review_id).status == TaskStatus.RUNNING


def test_runtime_returns_none_when_all_bugbot_reviews_precede_trigger():
    trigger = datetime(2026, 8, 17, 12, 0, 0, tzinfo=timezone.utc)
    reviews = [
        {
            "user": {"login": "cursor[bot]"},
            "submitted_at": "2026-08-17T10:00:00Z",
            "body": "<!-- BUGBOT_REVIEW -->\nold",
        },
        {
            "user": {"login": "cursor[bot]"},
            "submitted_at": "2026-08-17T11:00:00Z",
            "body": "<!-- BUGBOT_REVIEW -->\nalso old",
        },
    ]
    assert (
        review_runtime_from_github_reviews(
            reviews, trigger_at=trigger, require_bugbot_marker=True
        )
        is None
    )
