"""
github_client.py — GitHub REST API client (async, httpx).

Headers per GitHub docs:
  Authorization: Bearer <token>
  Accept: application/vnd.github+json
  X-GitHub-Api-Version: 2022-11-28

Fine-grained PAT scopes required:
  Pull requests: Read & Write
  Contents:      Read (+ Write only for commit mode, out of scope)
  Metadata:      Read

PR URL parsing enforces a strict regex; raises GitHubURLError on bad input.
Repo allowlist (GITHUB_ALLOWED_REPOS) is checked on every fetch_pr() call.

Large file blobs (base64) are decoded transparently.
"""

from __future__ import annotations

import base64
import logging
import re
from dataclasses import dataclass, field
from typing import Any

import httpx

from config import Settings

logger = logging.getLogger(__name__)

# ─────────────────────────────────────────────────────────────────────────────
# Typed errors
# ─────────────────────────────────────────────────────────────────────────────

class GitHubError(Exception):
    """Base class for all GitHub client errors."""


class GitHubURLError(GitHubError):
    """Raised when a PR URL cannot be parsed."""


class GitHubAuthError(GitHubError):
    """401 / 403 — bad token or insufficient scopes."""


class GitHubNotFoundError(GitHubError):
    """404 — PR, repo, or file not found."""


class GitHubRateLimitError(GitHubError):
    """403 with rate-limit headers, or 429."""


class GitHubServerError(GitHubError):
    """5xx — GitHub server error."""


class GitHubForkError(GitHubError):
    """PR is from a fork — commit mode is not supported on forks."""


class GitHubAllowlistError(GitHubError):
    """Repo is not in the GITHUB_ALLOWED_REPOS allowlist."""


class GitHubStaleError(GitHubError):
    """PR head SHA has changed since the proposal was analysed."""


# ─────────────────────────────────────────────────────────────────────────────
# Data classes
# ─────────────────────────────────────────────────────────────────────────────

@dataclass
class PRInfo:
    number: int
    title: str
    body: str
    state: str           # "open" | "closed" | "merged"
    head_sha: str        # commit SHA at head
    base_sha: str        # merge base SHA
    base_ref: str        # e.g. "main"
    head_ref: str        # e.g. "feature/pricing-v2"
    head_repo: str       # "owner/repo" of the head (may differ on forks)
    base_repo: str       # "owner/repo" of the base
    is_fork: bool
    author: str
    html_url: str
    additions: int
    deletions: int
    changed_files: int


@dataclass
class PRFile:
    filename: str
    status: str          # "added" | "modified" | "removed" | "renamed"
    additions: int
    deletions: int
    changes: int
    patch: str           # unified diff patch (may be absent for binary/large files)
    blob_url: str
    sha: str             # blob SHA (not commit SHA)


@dataclass
class FileContent:
    path: str
    content: str         # decoded UTF-8 text
    encoding: str        # "base64" etc.
    sha: str             # blob SHA
    size: int


@dataclass
class GitHubReviewComment:
    path: str
    line: int
    start_line: int | None
    side: str            # "RIGHT"
    start_side: str | None
    body: str            # may contain a ```suggestion block


@dataclass
class GitHubReview:
    id: int
    html_url: str
    state: str           # "COMMENTED"


@dataclass
class GitHubComment:
    id: int
    html_url: str


# ─────────────────────────────────────────────────────────────────────────────
# PR URL parser
# ─────────────────────────────────────────────────────────────────────────────

_PR_URL_RE = re.compile(
    r"^https://github\.com/(?P<owner>[A-Za-z0-9_.-]+)/(?P<repo>[A-Za-z0-9_.-]+)"
    r"/pull/(?P<number>\d+)(?:[/?#].*)?$"
)


def parse_pr_url(url: str) -> tuple[str, str, int]:
    """
    Parse a GitHub PR URL into (owner, repo, pr_number).

    Raises:
        GitHubURLError: if the URL does not match the expected pattern.
    """
    m = _PR_URL_RE.match(url.strip())
    if not m:
        raise GitHubURLError(
            f"Invalid GitHub PR URL: {url!r}. "
            "Expected format: https://github.com/owner/repo/pull/123"
        )
    return m.group("owner"), m.group("repo"), int(m.group("number"))


# ─────────────────────────────────────────────────────────────────────────────
# File skip heuristics (deterministic)
# ─────────────────────────────────────────────────────────────────────────────

_SKIP_PATTERNS: list[re.Pattern] = [
    # Lockfiles
    re.compile(r"(^|/)package-lock\.json$"),
    re.compile(r"(^|/)yarn\.lock$"),
    re.compile(r"(^|/)pnpm-lock\.yaml$"),
    re.compile(r"(^|/)poetry\.lock$"),
    re.compile(r"(^|/)Pipfile\.lock$"),
    re.compile(r"(^|/)composer\.lock$"),
    re.compile(r"(^|/)Gemfile\.lock$"),
    # Generated / vendored
    re.compile(r"(^|/)vendor/"),
    re.compile(r"(^|/)node_modules/"),
    re.compile(r"(^|/)dist/"),
    re.compile(r"(^|/)build/"),
    re.compile(r"(^|/)\.next/"),
    re.compile(r"(^|/)__generated__/"),
    re.compile(r"(^|/)generated/"),
    re.compile(r"\.pb\.go$"),
    re.compile(r"\.pb\.py$"),
    re.compile(r"_pb2\.py$"),
    re.compile(r"\.min\.js$"),
    re.compile(r"\.min\.css$"),
    # Tests
    re.compile(r"(^|/)tests?/"),
    re.compile(r"(^|/)__tests__/"),
    re.compile(r"(^|/)spec/"),
    re.compile(r"\.(test|spec)\.(ts|tsx|js|jsx|py)$"),
    re.compile(r"_test\.go$"),
    # Binary / asset extensions
    re.compile(r"\.(png|jpg|jpeg|gif|svg|ico|woff|woff2|ttf|eot|otf|pdf|zip|tar|gz|db|sqlite)$"),
]


def should_skip_file(filename: str) -> bool:
    """Return True if the file should be excluded from analysis."""
    return any(p.search(filename) for p in _SKIP_PATTERNS)


# ─────────────────────────────────────────────────────────────────────────────
# Client
# ─────────────────────────────────────────────────────────────────────────────

_GH_API = "https://api.github.com"
_GH_HEADERS = {
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
}

# Caps to stay well within token budgets
_MAX_FILES = 50
_MAX_FILE_BYTES = 100_000   # ~100 KB per file


class GitHubClient:
    """
    Async GitHub REST API client.

    Usage:
        async with GitHubClient(settings) as client:
            pr = await client.fetch_pr("https://github.com/owner/repo/pull/42")
    """

    def __init__(self, settings: Settings) -> None:
        self._token = settings.github_token.get_secret_value()
        self._allowed_repos = settings.allowed_repos  # list[str], lower-cased
        self._headers = {
            **_GH_HEADERS,
            "Authorization": f"Bearer {self._token}",
        }
        self._client: httpx.AsyncClient | None = None

    # ── Context manager ───────────────────────────────────────────────────────

    async def __aenter__(self) -> "GitHubClient":
        self._client = httpx.AsyncClient(
            base_url=_GH_API,
            headers=self._headers,
            timeout=30.0,
            follow_redirects=True,
        )
        return self

    async def __aexit__(self, *_: Any) -> None:
        if self._client:
            await self._client.aclose()
            self._client = None

    @property
    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            raise RuntimeError("GitHubClient must be used as an async context manager.")
        return self._client

    # ── Error handling ────────────────────────────────────────────────────────

    def _raise_for_status(self, response: httpx.Response, context: str = "") -> None:
        if response.is_success:
            return
        try:
            body = response.json()
            detail = body.get("message") or str(body)
        except Exception:
            detail = response.text[:200]

        prefix = f"[{context}] " if context else ""
        code = response.status_code

        if code == 401:
            raise GitHubAuthError(
                f"{prefix}GitHub auth failed (401): {detail}. "
                "Check GITHUB_TOKEN — it must be a fine-grained PAT with "
                "Pull requests R/W, Contents R, Metadata R scopes."
            )
        if code == 403:
            # Distinguish rate-limit from permission error
            if (
                "rate limit" in detail.lower()
                or response.headers.get("X-RateLimit-Remaining") == "0"
            ):
                reset = response.headers.get("X-RateLimit-Reset", "unknown")
                raise GitHubRateLimitError(
                    f"{prefix}GitHub rate limit hit (403). Reset at epoch {reset}. "
                    f"Detail: {detail}"
                )
            raise GitHubAuthError(
                f"{prefix}GitHub permission denied (403): {detail}. "
                "Check PAT scopes: Pull requests R/W, Contents R, Metadata R."
            )
        if code == 404:
            raise GitHubNotFoundError(f"{prefix}Not found (404): {detail}")
        if code == 429:
            raise GitHubRateLimitError(f"{prefix}Rate limited (429): {detail}")
        if code >= 500:
            raise GitHubServerError(f"{prefix}GitHub server error ({code}): {detail}")
        raise GitHubError(f"{prefix}Unexpected response ({code}): {detail}")

    # ── Allowlist check ───────────────────────────────────────────────────────

    def _check_allowlist(self, owner: str, repo: str) -> None:
        """Raise GitHubAllowlistError if the repo is not in the allowlist."""
        full = f"{owner}/{repo}".lower()
        if self._allowed_repos and full not in self._allowed_repos:
            raise GitHubAllowlistError(
                f"Repository '{owner}/{repo}' is not in the GITHUB_ALLOWED_REPOS allowlist. "
                f"Allowed: {self._allowed_repos}. "
                "Add it to the GITHUB_ALLOWED_REPOS env var to proceed."
            )

    # ── PR fetch ──────────────────────────────────────────────────────────────

    async def fetch_pr(self, pr_url: str) -> PRInfo:
        """
        Fetch PR metadata from a GitHub PR URL.

        Checks the allowlist before making any network call.
        Raises GitHubAllowlistError, GitHubURLError, GitHubAuthError, etc.
        """
        owner, repo, number = parse_pr_url(pr_url)
        self._check_allowlist(owner, repo)

        resp = await self._http.get(f"/repos/{owner}/{repo}/pulls/{number}")
        self._raise_for_status(resp, context=f"GET /pulls/{number}")
        d = resp.json()

        head_repo_full = (d.get("head", {}).get("repo") or {}).get("full_name", f"{owner}/{repo}")
        base_repo_full = (d.get("base", {}).get("repo") or {}).get("full_name", f"{owner}/{repo}")
        is_fork = head_repo_full.lower() != base_repo_full.lower()

        return PRInfo(
            number=d["number"],
            title=d.get("title", ""),
            body=d.get("body") or "",
            state=d.get("state", "open"),
            head_sha=d["head"]["sha"],
            base_sha=d["base"]["sha"],
            base_ref=d["base"]["ref"],
            head_ref=d["head"]["ref"],
            head_repo=head_repo_full,
            base_repo=base_repo_full,
            is_fork=is_fork,
            author=(d.get("user") or {}).get("login", "unknown"),
            html_url=d.get("html_url", ""),
            additions=d.get("additions", 0),
            deletions=d.get("deletions", 0),
            changed_files=d.get("changed_files", 0),
        )

    async def fetch_pr_files(self, owner: str, repo: str, pr_number: int) -> list[PRFile]:
        """
        Fetch the list of changed files for a PR (paginated, per_page=100).
        Skips lockfiles, generated/vendored/test/binary files automatically.
        Caps at _MAX_FILES files; logs a warning if truncated.
        """
        files: list[PRFile] = []
        page = 1

        while True:
            resp = await self._http.get(
                f"/repos/{owner}/{repo}/pulls/{pr_number}/files",
                params={"per_page": 100, "page": page},
            )
            self._raise_for_status(resp, context=f"GET /pulls/{pr_number}/files page={page}")
            batch = resp.json()
            if not batch:
                break

            for d in batch:
                fname = d.get("filename", "")
                if should_skip_file(fname):
                    logger.debug("Skipping file (heuristic): %s", fname)
                    continue
                files.append(
                    PRFile(
                        filename=fname,
                        status=d.get("status", "modified"),
                        additions=d.get("additions", 0),
                        deletions=d.get("deletions", 0),
                        changes=d.get("changes", 0),
                        patch=d.get("patch", ""),
                        blob_url=d.get("blob_url", ""),
                        sha=d.get("sha", ""),
                    )
                )
                if len(files) >= _MAX_FILES:
                    logger.warning(
                        "Reached file cap (%d). Remaining files will not be analysed.", _MAX_FILES
                    )
                    return files

            # GitHub paginates until an empty page
            if len(batch) < 100:
                break
            page += 1

        return files

    async def fetch_file_content(
        self, owner: str, repo: str, path: str, ref: str
    ) -> FileContent | None:
        """
        Fetch file content at a specific commit SHA.
        Returns None if the file is binary or too large.
        Decodes base64 content transparently.
        """
        resp = await self._http.get(
            f"/repos/{owner}/{repo}/contents/{path}",
            params={"ref": ref},
        )
        if resp.status_code == 404:
            return None
        self._raise_for_status(resp, context=f"GET /contents/{path}")
        d = resp.json()

        # Binary or directory
        if isinstance(d, list) or d.get("type") not in ("file", None):
            return None

        size = d.get("size", 0)
        if size > _MAX_FILE_BYTES:
            logger.warning(
                "File %s is %d bytes (> %d cap) — skipping content fetch.",
                path, size, _MAX_FILE_BYTES,
            )
            return None

        raw_content = d.get("content", "")
        encoding = d.get("encoding", "none")

        if encoding == "base64":
            try:
                # GitHub includes newlines in the base64 string
                decoded = base64.b64decode(raw_content.replace("\n", "")).decode("utf-8", errors="replace")
            except Exception as exc:
                logger.warning("Failed to decode %s: %s", path, exc)
                return None
        else:
            decoded = raw_content

        return FileContent(
            path=path,
            content=decoded,
            encoding=encoding,
            sha=d.get("sha", ""),
            size=size,
        )

    # ── PR review / comment ───────────────────────────────────────────────────

    async def post_review(
        self,
        owner: str,
        repo: str,
        pr_number: int,
        *,
        commit_id: str,
        body: str,
        comments: list[GitHubReviewComment],
    ) -> GitHubReview:
        """
        Post a PR review (COMMENT event) with inline suggestion blocks.

        Each comment in `comments` is anchored to a RIGHT-side diff line.
        The body of each comment may contain a ```suggestion block.

        Args:
            commit_id: head SHA of the PR.
            body:      Summary body of the review.
            comments:  List of inline review comments.
        """
        payload: dict[str, Any] = {
            "commit_id": commit_id,
            "body": body,
            "event": "COMMENT",
            "comments": [],
        }
        for c in comments:
            comment_dict: dict[str, Any] = {
                "path": c.path,
                "line": c.line,
                "side": c.side,
                "body": c.body,
            }
            if c.start_line is not None:
                comment_dict["start_line"] = c.start_line
                comment_dict["start_side"] = c.start_side or "RIGHT"
            payload["comments"].append(comment_dict)

        resp = await self._http.post(
            f"/repos/{owner}/{repo}/pulls/{pr_number}/reviews",
            json=payload,
        )
        self._raise_for_status(resp, context=f"POST /pulls/{pr_number}/reviews")
        d = resp.json()
        return GitHubReview(
            id=d["id"],
            html_url=d.get("html_url", ""),
            state=d.get("state", "COMMENTED"),
        )

    async def post_issue_comment(
        self,
        owner: str,
        repo: str,
        pr_number: int,
        *,
        body: str,
    ) -> GitHubComment:
        """
        Post a summary comment on the PR (issue comment, always visible).
        Used for the risk report + rollout plan.
        """
        resp = await self._http.post(
            f"/repos/{owner}/{repo}/issues/{pr_number}/comments",
            json={"body": body},
        )
        self._raise_for_status(resp, context=f"POST /issues/{pr_number}/comments")
        d = resp.json()
        return GitHubComment(id=d["id"], html_url=d.get("html_url", ""))

    async def patch_issue_comment(
        self,
        owner: str,
        repo: str,
        comment_id: int,
        *,
        body: str,
    ) -> None:
        """Update an existing issue comment (used to append rollback notices)."""
        resp = await self._http.patch(
            f"/repos/{owner}/{repo}/issues/comments/{comment_id}",
            json={"body": body},
        )
        self._raise_for_status(resp, context=f"PATCH /issues/comments/{comment_id}")

    # ── Stale check ───────────────────────────────────────────────────────────

    async def assert_head_sha(
        self, owner: str, repo: str, pr_number: int, expected_sha: str
    ) -> None:
        """
        Re-fetch the PR head SHA and raise GitHubStaleError if it has changed.
        Called immediately before the saga executes to prevent operating on a
        stale proposal.
        """
        pr = await self.fetch_pr(f"https://github.com/{owner}/{repo}/pull/{pr_number}")
        if pr.head_sha != expected_sha:
            raise GitHubStaleError(
                f"PR #{pr_number} head SHA has changed: "
                f"proposal was analysed at {expected_sha!r}, "
                f"current head is {pr.head_sha!r}. "
                "Please re-analyse the PR before approving."
            )

    # ── Repo verify ───────────────────────────────────────────────────────────

    async def verify_token(self) -> dict[str, Any]:
        """
        Verify the GitHub token by calling /user (or /rate_limit for PATs
        that cannot read user info). Returns rate-limit info.
        """
        resp = await self._http.get("/rate_limit")
        self._raise_for_status(resp, context="GET /rate_limit")
        return resp.json()

