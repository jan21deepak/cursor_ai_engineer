"""Same-repo PR lookup must never adopt a fork head with a colliding branch name."""

import httpx
import pytest
import respx

from app.github import GitHubClient


def _pr(
    *,
    number: int,
    repository: str,
    head_ref: str,
    head_repo: str | None = None,
    head_label: str | None = None,
):
    head_repo = head_repo if head_repo is not None else repository
    owner = repository.split("/", 1)[0]
    return {
        "number": number,
        "html_url": f"https://github.com/{repository}/pull/{number}",
        "head": {
            "ref": head_ref,
            "label": head_label or f"{head_repo.split('/', 1)[0]}:{head_ref}",
            "repo": {"full_name": head_repo} if head_repo else None,
        },
        "base": {
            "ref": "main",
            "repo": {"full_name": repository},
        },
    }


class TestSameRepoHeadHelper:
    def test_accepts_same_repo_head(self):
        item = _pr(number=1, repository="acme/app", head_ref="cursor/fix-x")
        assert GitHubClient._is_same_repo_head("acme/app", item, "cursor/fix-x")

    def test_rejects_fork_head_with_same_ref(self):
        item = _pr(
            number=7,
            repository="acme/app",
            head_ref="cursor/fix-x",
            head_repo="attacker/app",
            head_label="attacker:cursor/fix-x",
        )
        assert not GitHubClient._is_same_repo_head("acme/app", item, "cursor/fix-x")

    def test_label_fallback_when_repo_missing(self):
        item = {
            "number": 3,
            "head": {"ref": "cursor/fix-x", "label": "acme:cursor/fix-x", "repo": None},
        }
        assert GitHubClient._is_same_repo_head("acme/app", item, "cursor/fix-x")
        item["head"]["label"] = "attacker:cursor/fix-x"
        assert not GitHubClient._is_same_repo_head("acme/app", item, "cursor/fix-x")


@pytest.mark.asyncio
@respx.mock
async def test_find_open_pull_request_skips_fork_in_fallback():
    repository = "acme/app"
    branch = "cursor/fix-x"
    api = "https://api.github.com"
    client = GitHubClient(token="t", api_url=api)

    # Exact owner:branch lookup finds nothing (agent pushed branch, no PR yet).
    respx.get(f"{api}/repos/{repository}/pulls").mock(
        side_effect=[
            httpx.Response(200, json=[]),
            httpx.Response(
                200,
                json=[
                    _pr(
                        number=7,
                        repository=repository,
                        head_ref=branch,
                        head_repo="attacker/app",
                        head_label="attacker:cursor/fix-x",
                    ),
                    _pr(
                        number=9,
                        repository=repository,
                        head_ref=branch,
                        head_repo=repository,
                        head_label="acme:cursor/fix-x",
                    ),
                ],
            ),
        ]
    )

    found = await client.find_open_pull_request_for_head(repository, branch)
    assert found is not None
    assert found["number"] == 9
    assert found["head"]["repo"]["full_name"] == repository


@pytest.mark.asyncio
@respx.mock
async def test_find_open_pull_request_returns_none_when_only_fork_matches():
    repository = "acme/app"
    branch = "cursor/fix-x"
    api = "https://api.github.com"
    client = GitHubClient(token="t", api_url=api)

    respx.get(f"{api}/repos/{repository}/pulls").mock(
        side_effect=[
            httpx.Response(200, json=[]),
            httpx.Response(
                200,
                json=[
                    _pr(
                        number=7,
                        repository=repository,
                        head_ref=branch,
                        head_repo="attacker/app",
                        head_label="attacker:cursor/fix-x",
                    ),
                ],
            ),
        ]
    )

    found = await client.find_open_pull_request_for_head(repository, branch)
    assert found is None
