"""Bugbot trigger outcomes must not conflate failure with already-requested."""

from datetime import datetime, timezone

import httpx
import pytest

from app import worker
from app.config import get_settings
from app.database import db_session
from app.github import GitHubClient
from app.models import ReviewTask, SyncedPullRequest


class CommentFailGitHub:
    """Simulates a token that can list comments but cannot post."""

    async def list_issue_comments(self, repository, issue_number, *, per_page=100):
        return []

    async def post_issue_comment(self, repository, issue_number, body):
        return False


class ListFailGitHub:
    async def list_issue_comments(self, repository, issue_number, *, per_page=100):
        raise httpx.HTTPStatusError(
            "forbidden",
            request=httpx.Request("GET", "https://api.github.com"),
            response=httpx.Response(
                403, request=httpx.Request("GET", "https://api.github.com")
            ),
        )

    async def post_issue_comment(self, repository, issue_number, body):
        raise AssertionError("post should not run after list failure")


@pytest.mark.asyncio
async def test_request_bugbot_review_failed_post_is_not_already_requested(monkeypatch):
    monkeypatch.setenv("BUGBOT_TRIGGER_ON_PR", "true")
    get_settings.cache_clear()
    client = GitHubClient(token="ghs_test")
    stub = CommentFailGitHub()
    monkeypatch.setattr(client, "list_issue_comments", stub.list_issue_comments)
    monkeypatch.setattr(client, "post_issue_comment", stub.post_issue_comment)

    assert await client.request_bugbot_review("acme/demo", 7) == "failed"


@pytest.mark.asyncio
async def test_request_bugbot_review_list_failure_is_failed(monkeypatch):
    monkeypatch.setenv("BUGBOT_TRIGGER_ON_PR", "true")
    get_settings.cache_clear()
    client = GitHubClient(token="ghs_test")
    stub = ListFailGitHub()
    monkeypatch.setattr(client, "list_issue_comments", stub.list_issue_comments)

    assert await client.request_bugbot_review("acme/demo", 7) == "failed"


@pytest.mark.asyncio
async def test_safe_request_bugbot_skips_review_task_on_failed_trigger():
    class FailingBugbotGitHub:
        async def request_bugbot_review(self, repository, pr_number):
            return "failed"

    await worker._safe_request_bugbot(
        FailingBugbotGitHub(),
        "acme/demo",
        42,
        repository_url="https://github.com/acme/demo",
        pr_url="https://github.com/acme/demo/pull/42",
        pr_title="Fix thing",
    )

    with db_session() as session:
        rows = (
            session.query(ReviewTask)
            .filter(ReviewTask.repository == "acme/demo", ReviewTask.pr_number == 42)
            .all()
        )
        assert rows == []


def test_assign_pulls_reports_failure_when_bugbot_comment_fails(client, monkeypatch):
    with db_session() as session:
        pull = SyncedPullRequest(
            repository="acme/demo",
            repository_url="https://github.com/acme/demo",
            pr_number=9,
            title="Fix null deref",
            html_url="https://github.com/acme/demo/pull/9",
            synced_at=datetime.now(timezone.utc),
        )
        session.add(pull)
        session.flush()
        pull_id = pull.id

    async def fake_failed(self, repository, pr_number):
        return "failed"

    monkeypatch.setattr(
        "app.github.GitHubClient.request_bugbot_review", fake_failed
    )

    resp = client.post("/api/pulls/assign", json={"pull_ids": [pull_id]})
    assert resp.status_code == 200
    body = resp.json()
    assert body["accepted"] == 0
    assert body["results"][0]["ok"] is False
    assert body["results"][0]["detail"] == "bugbot_failed"

    with db_session() as session:
        assert (
            session.query(ReviewTask)
            .filter(ReviewTask.repository == "acme/demo", ReviewTask.pr_number == 9)
            .count()
            == 0
        )
