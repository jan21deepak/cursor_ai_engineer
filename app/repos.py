"""Helpers for parsing GitHub repository URLs / slugs and agent launch config."""

import re

from app.database import db_session
from app.models import Repository

_GITHUB_REPO_RE = re.compile(
    r"^(?:https?://)?(?:www\.)?github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?$"
)


def parse_repository_ref(value: str) -> str | None:
    """Return owner/repo from a GitHub URL or slug, or None if invalid."""
    raw = (value or "").strip().rstrip("/")
    if not raw:
        return None
    match = _GITHUB_REPO_RE.match(raw)
    if match:
        return f"{match.group(1)}/{match.group(2)}"
    # Cursor SDK often omits the scheme: github.com/owner/repo
    if raw.lower().startswith("github.com/"):
        match = _GITHUB_REPO_RE.match(f"https://{raw}")
        if match:
            return f"{match.group(1)}/{match.group(2)}"
    if re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", raw):
        return raw
    return None


def pull_request_belongs_to_repository(pr_url: str | None, repository: str | None) -> bool:
    """True when ``pr_url`` is a GitHub PR on ``repository`` (owner/repo).

    Forge must ignore Cursor-reported PR links that point at an upstream parent
    or any other repo — otherwise Bugbot / PR-state sync run against the wrong
    target and same-repo PAT fallback never runs.
    """
    if not pr_url or not repository:
        return False
    expected = parse_repository_ref(repository)
    if not expected:
        return False
    raw = pr_url.strip()
    match = re.search(
        r"(?:https?://)?(?:www\.)?github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/pull/\d+",
        raw,
        re.IGNORECASE,
    )
    if not match:
        return False
    actual = f"{match.group(1)}/{match.group(2)}"
    return actual.lower() == expected.lower()


def repo_url_matches_repository(repo_url: str | None, repository: str | None) -> bool:
    """True when a Cursor ``repoUrl`` / clone URL refers to ``repository``."""
    if not repository:
        return False
    expected = parse_repository_ref(repository)
    actual = parse_repository_ref(repo_url or "")
    if not expected or not actual:
        return False
    return actual.lower() == expected.lower()


def resolve_agent_launch_config(
    repository: str | None = None,
    repository_url: str | None = None,
) -> dict[str, str | None]:
    """Look up the Cursor environment / starting ref for a registered repo.

    Returns ``{"environment": str|None, "starting_ref": str|None}``. Missing
    registrations yield empty config so callers fall back to bare ``repos``.
    """
    full_name = parse_repository_ref(repository or "") or parse_repository_ref(
        repository_url or ""
    )
    if not full_name and repository and "/" in repository:
        full_name = repository.strip()
    if not full_name:
        return {"environment": None, "starting_ref": None}

    with db_session() as session:
        row = (
            session.query(Repository)
            .filter(Repository.full_name == full_name)
            .first()
        )
        if not row:
            # Case-insensitive fallback (GitHub full_name is usually canonical).
            row = (
                session.query(Repository)
                .filter(Repository.full_name.ilike(full_name))
                .first()
            )
        if not row:
            return {"environment": None, "starting_ref": None}
        environment = (row.cursor_environment or "").strip() or None
        starting_ref = (row.starting_ref or "").strip() or "main"
        return {"environment": environment, "starting_ref": starting_ref}
