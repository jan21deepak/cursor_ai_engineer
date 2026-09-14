"""Bugbot trigger must see recent ``bugbot run`` comments on busy PRs."""

from unittest.mock import MagicMock

import httpx
import pytest

from app.config import get_settings
from app.github import GitHubClient


class _FakeResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code
        self.headers = {"content-type": "application/json"}
        self.text = str(payload)

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                "error",
                request=httpx.Request("GET", "https://api.github.com"),
                response=httpx.Response(self.status_code),
            )

    def json(self):
        return self._payload


@pytest.mark.asyncio
async def test_list_issue_comments_defaults_to_newest_first(monkeypatch):
    captured = []

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, headers=None, params=None):
            captured.append({"url": url, "params": dict(params or {})})
            return _FakeResponse(
                [{"id": 2, "body": "bugbot run"}, {"id": 1, "body": "older"}]
            )

    monkeypatch.setattr("app.github.httpx.AsyncClient", FakeAsyncClient)
    client = GitHubClient(token="gh_test", api_url="https://api.github.com")
    comments = await client.list_issue_comments("acme/demo", 9)

    assert [c["body"] for c in comments] == ["bugbot run", "older"]
    assert captured[0]["params"]["sort"] == "created"
    assert captured[0]["params"]["direction"] == "desc"
    assert captured[0]["params"]["page"] == 1


@pytest.mark.asyncio
async def test_request_bugbot_sees_recent_trigger_beyond_old_page_budget(monkeypatch):
    """A ``bugbot run`` among the newest comments must block re-trigger.

    Previously list_issue_comments used oldest-first with ``page <= 5``, so on
    PRs with >500 older comments the recent trigger was invisible and every
    Assign posted another ``bugbot run``.
    """
    get_settings.cache_clear()
    monkeypatch.setenv("BUGBOT_TRIGGER_ON_PR", "true")
    get_settings.cache_clear()

    posted = []

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, headers=None, params=None):
            assert params["direction"] == "desc"
            # Newest page: prior forge/human trigger is visible immediately.
            return _FakeResponse(
                [
                    {"id": 9001, "body": "bugbot run", "created_at": "2026-09-14T18:00:00Z"},
                    {"id": 9000, "body": "lgtm", "created_at": "2026-09-14T17:59:00Z"},
                ]
            )

        async def post(self, url, headers=None, json=None):
            posted.append(json)
            return _FakeResponse({"id": 1}, status_code=201)

    monkeypatch.setattr("app.github.httpx.AsyncClient", FakeAsyncClient)
    client = GitHubClient(token="gh_test", api_url="https://api.github.com")

    assert await client.request_bugbot_review("acme/busy", 42) is False
    assert posted == []


@pytest.mark.asyncio
async def test_request_bugbot_posts_when_no_prior_trigger(monkeypatch):
    get_settings.cache_clear()
    monkeypatch.setenv("BUGBOT_TRIGGER_ON_PR", "true")
    get_settings.cache_clear()

    posted = []

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, headers=None, params=None):
            return _FakeResponse([{"id": 1, "body": "ordinary comment"}])

        async def post(self, url, headers=None, json=None):
            posted.append(json)
            resp = _FakeResponse({"id": 99}, status_code=201)
            return resp

    monkeypatch.setattr("app.github.httpx.AsyncClient", FakeAsyncClient)
    client = GitHubClient(token="gh_test", api_url="https://api.github.com")

    assert await client.request_bugbot_review("acme/demo", 7) is True
    assert posted == [{"body": "bugbot run"}]
