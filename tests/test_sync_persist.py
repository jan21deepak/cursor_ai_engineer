"""Regression tests for synced issue/PR cache persistence."""

import httpx

from app.app import _persist_synced_issues, _persist_synced_pulls
from app.database import db_session
from app.models import Repository, SyncedIssue, SyncedPullRequest


def _seed_issues():
    with db_session() as session:
        session.add(
            Repository(
                full_name="jan21deepak/superset",
                url="https://github.com/jan21deepak/superset",
            )
        )
        for number in (1, 2, 3):
            session.add(
                SyncedIssue(
                    repository="jan21deepak/superset",
                    repository_url="https://github.com/jan21deepak/superset",
                    issue_number=number,
                    title=f"Issue {number}",
                    body="body",
                    state="open",
                    labels="[]",
                    html_url=f"https://github.com/jan21deepak/superset/issues/{number}",
                )
            )


def test_partial_persist_does_not_wipe_existing_issues():
    _seed_issues()
    kept = _persist_synced_issues(
        "jan21deepak/superset",
        "https://github.com/jan21deepak/superset",
        [
            {
                "number": 99,
                "title": "New",
                "body": "created",
                "state": "open",
                "labels": [],
                "html_url": "https://github.com/jan21deepak/superset/issues/99",
            }
        ],
        prune_missing=False,
    )
    assert kept == 1
    with db_session() as session:
        numbers = {
            row.issue_number
            for row in session.query(SyncedIssue)
            .filter(SyncedIssue.repository == "jan21deepak/superset")
            .all()
        }
    assert numbers == {1, 2, 3, 99}


def test_complete_persist_prunes_missing_issues():
    _seed_issues()
    kept = _persist_synced_issues(
        "jan21deepak/superset",
        "https://github.com/jan21deepak/superset",
        [
            {
                "number": 2,
                "title": "Still open",
                "body": "body",
                "state": "open",
                "labels": [],
                "html_url": "https://github.com/jan21deepak/superset/issues/2",
            }
        ],
        prune_missing=True,
    )
    assert kept == 1
    with db_session() as session:
        numbers = {
            row.issue_number
            for row in session.query(SyncedIssue)
            .filter(SyncedIssue.repository == "jan21deepak/superset")
            .all()
        }
    assert numbers == {2}


def test_create_issues_list_failure_preserves_cache(client, monkeypatch):
    with db_session() as session:
        repo = Repository(
            full_name="jan21deepak/superset",
            url="https://github.com/jan21deepak/superset",
        )
        session.add(repo)
        session.flush()
        repo_id = repo.id
        for number in (1, 2, 3):
            session.add(
                SyncedIssue(
                    repository="jan21deepak/superset",
                    repository_url="https://github.com/jan21deepak/superset",
                    issue_number=number,
                    title=f"Issue {number}",
                    body="body",
                    state="open",
                    labels="[]",
                    html_url=f"https://github.com/jan21deepak/superset/issues/{number}",
                )
            )

    async def fake_get_repository(self, full_name):
        return {
            "full_name": full_name,
            "parent": {"full_name": "apache/superset"},
        }

    async def fake_list_open_issues(self, full_name, per_page=50, max_pages=100):
        if full_name == "apache/superset":
            return [
                {
                    "number": 101,
                    "title": "Parent issue 101",
                    "body": "Acceptance criteria",
                    "state": "open",
                    "labels": [],
                    "html_url": "https://github.com/apache/superset/issues/101",
                }
            ], True
        # Simulate GitHub list failing after create (previously wiped the cache).
        raise httpx.HTTPError("boom")

    async def fake_list_issues(self, full_name, state="open", per_page=50, max_pages=100):
        return [], True

    async def fake_create_issue(self, repository, title, body="", labels=None):
        return {
            "number": 77,
            "title": title,
            "body": body,
            "state": "open",
            "labels": [],
            "html_url": f"https://github.com/{repository}/issues/77",
        }

    monkeypatch.setattr("app.github.GitHubClient.get_repository", fake_get_repository)
    monkeypatch.setattr("app.github.GitHubClient.list_open_issues", fake_list_open_issues)
    monkeypatch.setattr("app.github.GitHubClient.list_issues", fake_list_issues)
    monkeypatch.setattr("app.github.GitHubClient.create_issue", fake_create_issue)

    response = client.post(f"/api/repositories/{repo_id}/issues")
    assert response.status_code == 200
    assert response.json()["sync_complete"] is False

    with db_session() as session:
        numbers = {
            row.issue_number
            for row in session.query(SyncedIssue)
            .filter(SyncedIssue.repository == "jan21deepak/superset")
            .all()
        }
    assert numbers == {1, 2, 3, 77}


def test_truncated_pull_sync_does_not_wipe(client, monkeypatch):
    with db_session() as session:
        repo = Repository(
            full_name="jan21deepak/superset",
            url="https://github.com/jan21deepak/superset",
        )
        session.add(repo)
        for number in (10, 11):
            session.add(
                SyncedPullRequest(
                    repository="jan21deepak/superset",
                    repository_url="https://github.com/jan21deepak/superset",
                    pr_number=number,
                    title=f"PR {number}",
                    body="",
                    html_url=f"https://github.com/jan21deepak/superset/pull/{number}",
                    head_sha="abc",
                    author="dev",
                    draft=False,
                )
            )

    async def fake_list_open_pull_requests(self, full_name, per_page=50, max_pages=100):
        return [
            {
                "number": 99,
                "title": "New PR",
                "body": "",
                "html_url": f"https://github.com/{full_name}/pull/99",
                "draft": False,
                "state": "open",
                "user": {"login": "dev"},
                "head": {"sha": "def"},
            }
        ], False

    monkeypatch.setattr(
        "app.github.GitHubClient.list_open_pull_requests", fake_list_open_pull_requests
    )

    response = client.get("/api/pulls")
    assert response.status_code == 200
    with db_session() as session:
        numbers = {
            row.pr_number
            for row in session.query(SyncedPullRequest)
            .filter(SyncedPullRequest.repository == "jan21deepak/superset")
            .all()
        }
    assert numbers == {10, 11, 99}
