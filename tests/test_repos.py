"""Helpers for repository URL / PR membership checks."""

from app.repos import (
    parse_repository_ref,
    pull_request_belongs_to_repository,
    repo_url_matches_repository,
)


def test_parse_repository_ref_accepts_scheme_less_github_host():
    assert parse_repository_ref("github.com/org/repo") == "org/repo"
    assert parse_repository_ref("https://github.com/org/repo.git") == "org/repo"


def test_pull_request_belongs_to_repository():
    assert pull_request_belongs_to_repository(
        "https://github.com/jan21deepak/omnigent/pull/99",
        "jan21deepak/omnigent",
    )
    assert not pull_request_belongs_to_repository(
        "https://github.com/Omni-AIgent/omnigent/pull/412",
        "jan21deepak/omnigent",
    )
    assert not pull_request_belongs_to_repository(
        "https://github.com/jan21deepak/omnigent/issues/99",
        "jan21deepak/omnigent",
    )


def test_repo_url_matches_repository():
    assert repo_url_matches_repository(
        "github.com/jan21deepak/omnigent", "jan21deepak/omnigent"
    )
    assert repo_url_matches_repository(
        "https://github.com/jan21deepak/omnigent.git", "jan21deepak/omnigent"
    )
    assert not repo_url_matches_repository(
        "github.com/Omni-AIgent/omnigent", "jan21deepak/omnigent"
    )
