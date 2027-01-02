#!/usr/bin/env python3
"""Keep the deprecation labels current: one place for issue #1521's triage rules.

Labels only. Nothing here closes an issue, edits a title, changes a removal date or
merges a pull request. A scheduled run sweeps open `deprecation` issues; event runs
handle a labelled issue, a comment on one, and a PR that deprecates or removes
something.

Uses only the standard library so the workflow runs it without installing the workspace.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Iterable, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

DEPRECATION_LABEL = "deprecation"
KEEPER_LABEL = "keeper"
NEEDS_TRIAGE_LABEL = "needs-triage"

DATE = re.compile(r"\b(20\d{2}-\d{2}-\d{2})\b")
LABELLED_DATE = re.compile(
    r"\b(?:not\s+before|earliest(?:\s+removal)?(?:\s+date)?)\D{0,12}(20\d{2}-\d{2}-\d{2})\b",
    re.IGNORECASE,
)
DEPRECATED_MARKER = "Deprecated:"
REPLACEMENT = re.compile(r"Deprecated:\s*use\s+([A-Za-z_][A-Za-z0-9_]*)")
TOOL_NAME = re.compile(r'(?:"name"\s*:\s*"|\bname\s*=\s*")([A-Za-z_][A-Za-z0-9_]*)"')
ENV_NAME = re.compile(r"\bUNIFI_[A-Z][A-Z0-9_]*\b")
TOOL_TOKEN = re.compile(r"\b(?:unifi|protect|access|sitemanager|innerspace|drive)_[a-z][a-z0-9_]*\b")
BASE_URL = "https://api.github.com"
USER_AGENT = "unifi-mcp-deprecation-watch/1"


def removal_date(title: str) -> date | None:
    """The earliest removal date named in a deprecation issue's title, if any.

    Prefer the date after "not before" / "earliest", so a "since" date in the same
    title is not mistaken for the removal date; otherwise take the last date.
    """
    title = title or ""
    candidates = LABELLED_DATE.findall(title) or DATE.findall(title)[-1:]
    for value in candidates:
        try:
            return date.fromisoformat(value)
        except ValueError:
            continue
    return None


@dataclass(frozen=True)
class Issue:
    number: int
    title: str
    body: str
    labels: frozenset[str]
    state: str = "open"
    is_pull_request: bool = False
    author_login: str = ""
    author_type: str = "User"

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> Issue:
        user = data.get("user") or {}
        return cls(
            number=data["number"],
            title=data.get("title") or "",
            body=data.get("body") or "",
            labels=_labels_from_api(data.get("labels")),
            state=data.get("state") or "open",
            is_pull_request="pull_request" in data,
            author_login=user.get("login") or "",
            author_type=user.get("type") or "User",
        )

    @property
    def text(self) -> str:
        return f"{self.title}\n{self.body}"


def _labels_from_api(labels: Any) -> frozenset[str]:
    names = set()
    for label in labels or []:
        if isinstance(label, dict) and isinstance(label.get("name"), str):
            names.add(label["name"])
        elif isinstance(label, str):
            names.add(label)
    return frozenset(names)


def _is_bot(user: dict[str, Any]) -> bool:
    login = user.get("login") or ""
    return (user.get("type") or "").lower() == "bot" or login.endswith("[bot]")


def _mentions(text: str, subject: str) -> bool:
    return re.search(rf"(?<![A-Za-z0-9_]){re.escape(subject)}(?![A-Za-z0-9_])", text) is not None


@dataclass(frozen=True)
class _Hunk:
    lines: tuple[str, ...]

    def _marker_lines(self, prefix: str) -> list[str]:
        return [
            line
            for line in self.lines
            if line.startswith(prefix) and (DEPRECATED_MARKER in line or "deprecation_reason" in line)
        ]

    @property
    def added_deprecation(self) -> bool:
        return bool(self._marker_lines("+"))

    @property
    def removed_deprecation(self) -> bool:
        return bool(self._marker_lines("-"))

    def _subjects_from(self, text_lines: Sequence[str], nearby: Sequence[str]) -> frozenset[str]:
        text = "\n".join(text_lines)
        additions = "\n".join(nearby)
        env = set(ENV_NAME.findall(text))
        mentioned = set(TOOL_TOKEN.findall(text))
        names = set(TOOL_NAME.findall(additions))
        replacements = set(REPLACEMENT.findall(text))
        return frozenset((names | env | mentioned) - replacements)

    def added_subjects(self) -> frozenset[str]:
        """What the added `Deprecated:` lines deprecate, named well enough for an issue to cover it."""
        markers = self._marker_lines("+")
        added = [line for line in self.lines if line.startswith("+")]
        # A marker line may name only the replacement; take names from added lines too.
        return self._subjects_from(markers, added)

    def removed_subjects(self) -> frozenset[str]:
        markers = self._marker_lines("-")
        removed = [line for line in self.lines if line.startswith("-")]
        readded = {name for line in self.lines if line.startswith("+") for name in TOOL_NAME.findall(line)}
        names = {name for line in removed for name in TOOL_NAME.findall(line)} - readded
        text = "\n".join(markers)
        matched = set(TOOL_TOKEN.findall(text)) | set(ENV_NAME.findall(text)) - set(REPLACEMENT.findall(text))
        return frozenset(names | matched)


def _hunks(diff: str) -> Iterable[_Hunk]:
    current: list[str] | None = None
    for line in (diff or "").splitlines():
        if line.startswith("@@"):
            if current is not None:
                yield _Hunk(tuple(current))
            current = [line]
        elif line.startswith("diff --git"):
            if current is not None:
                yield _Hunk(tuple(current))
                current = None
        elif current is not None:
            current.append(line)
    if current is not None:
        yield _Hunk(tuple(current))


def _covered(subjects: frozenset[str], open_issues: Sequence[Issue]) -> bool:
    return any(_mentions(issue.text, subject) for subject in subjects for issue in open_issues)


def pull_needs_triage(diff: str, open_issues: Sequence[Issue], today: date) -> bool:
    """Whether a pull request adds an untracked deprecation or removes one before its date."""
    for hunk in _hunks(diff):
        if hunk.added_deprecation:
            subjects = hunk.added_subjects()
            if not subjects or not _covered(subjects, open_issues):
                return True

        removed = hunk.removed_subjects()
        if hunk.removed_deprecation:
            matches = [issue for issue in open_issues if any(_mentions(issue.text, subject) for subject in removed)]
            if not matches:
                return True
        else:
            # A plain removal matters only when an open deprecation issue tracks that name.
            matches = [issue for issue in open_issues if any(_mentions(issue.text, subject) for subject in removed)]
            if not matches:
                continue
        for issue in matches:
            due = removal_date(issue.title)
            if due is None or today < due:
                return True
    return False


def _add_labels(client: Any, number: int, existing: frozenset[str], wanted: Sequence[str]) -> list[str]:
    missing = [label for label in wanted if label not in existing]
    if not missing:
        return []
    client.add_labels(number, missing)
    return [f"#{number}: add {', '.join(missing)}"]


def _apply_issue(
    issue: Issue,
    client: Any,
    today: date,
    *,
    date_moved: bool = False,
) -> list[str]:
    messages: list[str] = []
    wanted = []
    if KEEPER_LABEL not in issue.labels:
        wanted.append(KEEPER_LABEL)
    due = removal_date(issue.title)
    if due is None or today >= due:
        if NEEDS_TRIAGE_LABEL not in issue.labels:
            wanted.append(NEEDS_TRIAGE_LABEL)
    elif date_moved and NEEDS_TRIAGE_LABEL in issue.labels:
        client.remove_label(issue.number, NEEDS_TRIAGE_LABEL)
        messages.append(f"#{issue.number}: remove {NEEDS_TRIAGE_LABEL}")
    messages.extend(_add_labels(client, issue.number, issue.labels, wanted))
    return messages


def sweep(client: Any, today: date) -> list[str]:
    """Weekly check of every open deprecation issue."""
    messages: list[str] = []
    for issue in client.open_deprecation_issues():
        if DEPRECATION_LABEL not in issue.labels:
            continue
        messages.extend(_apply_issue(issue, client, today))
    return messages


def handle_event(event_name: str, payload: dict[str, Any], client: Any, today: date) -> list[str]:
    """Apply the label rules for one GitHub event (or the scheduled sweep)."""
    if event_name in ("schedule", "workflow_dispatch"):
        return sweep(client, today)

    if event_name == "issues":
        if payload.get("action") not in ("opened", "labeled", "edited", "reopened"):
            return []
        issue = Issue.from_api(payload["issue"])
        if issue.is_pull_request or issue.state != "open" or DEPRECATION_LABEL not in issue.labels:
            return []
        date_moved = payload.get("action") == "edited" and "title" in (payload.get("changes") or {})
        return _apply_issue(issue, client, today, date_moved=date_moved)

    if event_name == "issue_comment":
        if payload.get("action", "created") != "created":
            return []
        issue = Issue.from_api(payload["issue"])
        if issue.is_pull_request or issue.state != "open" or DEPRECATION_LABEL not in issue.labels:
            return []
        comment = payload.get("comment") or {}
        if _is_bot(comment.get("user") or {}):
            return []
        return _add_labels(client, issue.number, issue.labels, [NEEDS_TRIAGE_LABEL])

    if event_name in ("pull_request", "pull_request_target"):
        pull = payload.get("pull_request") or {}
        if not pull or pull.get("draft"):
            return []
        open_issues = client.open_deprecation_issues()
        diff = client.pull_diff(pull["number"])
        if not pull_needs_triage(diff, open_issues, today):
            return []
        return _add_labels(client, pull["number"], _labels_from_api(pull.get("labels")), [NEEDS_TRIAGE_LABEL])

    return []


class GitHubClient:
    """Small GitHub REST client; only the calls this script needs."""

    def __init__(self, repo: str, token: str, base_url: str = BASE_URL) -> None:
        if not repo or "/" not in repo:
            raise ValueError("repository must be owner/name")
        if not token:
            raise ValueError("a GitHub token is required")
        self.repo = repo
        self.token = token
        self.base_url = base_url.rstrip("/")

    def _request(self, method: str, path: str, payload: Any = None, accept: str | None = None) -> str:
        headers = {
            "Accept": accept or "application/vnd.github+json",
            "Authorization": f"Bearer {self.token}",
            "User-Agent": USER_AGENT,
            "X-GitHub-Api-Version": "2022-11-28",
        }
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = Request(f"{self.base_url}{path}", data=data, headers=headers, method=method)
        try:
            with urlopen(request, timeout=30) as response:
                return response.read().decode("utf-8")
        except HTTPError as exc:
            raise RuntimeError(f"GitHub {method} {path} failed with HTTP {exc.code}") from exc
        except (URLError, TimeoutError) as exc:
            raise RuntimeError(f"GitHub {method} {path} failed: {exc}") from exc

    def _json(self, method: str, path: str, payload: Any = None) -> Any:
        text = self._request(method, path, payload)
        return json.loads(text) if text.strip() else None

    def open_deprecation_issues(self) -> list[Issue]:
        issues: list[Issue] = []
        for page in range(1, 101):
            query = urlencode({"labels": DEPRECATION_LABEL, "state": "open", "per_page": 100, "page": page})
            batch = self._json("GET", f"/repos/{self.repo}/issues?{query}")
            if not isinstance(batch, list):
                raise RuntimeError("GitHub issues response is not a list")
            for item in batch:
                if "pull_request" in item:
                    continue
                issues.append(Issue.from_api(item))
            if len(batch) < 100:
                return issues
        raise RuntimeError("open deprecation issues exceeded 10,000 results")

    def add_labels(self, number: int, labels: Sequence[str]) -> None:
        self._json("POST", f"/repos/{self.repo}/issues/{number}/labels", {"labels": list(labels)})

    def remove_label(self, number: int, label: str) -> None:
        self._request("DELETE", f"/repos/{self.repo}/issues/{number}/labels/{label}")

    def pull_diff(self, number: int) -> str:
        return self._request(
            "GET",
            f"/repos/{self.repo}/pulls/{number}",
            accept="application/vnd.github.v3.diff",
        )


def _gh_token() -> str:
    try:
        result = subprocess.run(["gh", "auth", "token"], check=True, capture_output=True, text=True)
    except (FileNotFoundError, subprocess.CalledProcessError) as exc:
        raise RuntimeError("Set GITHUB_TOKEN or authenticate gh") from exc
    token = result.stdout.strip()
    if not token:
        raise RuntimeError("Set GITHUB_TOKEN or authenticate gh")
    return token


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--today", help="ISO date to compare removal dates against (default: UTC today)")
    args = parser.parse_args(argv)
    today = date.fromisoformat(args.today) if args.today else datetime.now(UTC).date()

    event_name = os.environ.get("GITHUB_EVENT_NAME", "schedule")
    event_path = os.environ.get("GITHUB_EVENT_PATH")
    payload: dict[str, Any] = {}
    if event_path and Path(event_path).is_file():
        payload = json.loads(Path(event_path).read_text(encoding="utf-8"))

    repo = os.environ.get("GITHUB_REPOSITORY") or "sirkirby/unifi-mcp"
    try:
        token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or _gh_token()
        messages = handle_event(event_name, payload, GitHubClient(repo, token), today)
    except (RuntimeError, ValueError, json.JSONDecodeError) as exc:
        print(f"Deprecation label run failed: {exc}", file=sys.stderr)
        return 1
    for message in messages:
        print(message)
    if not messages:
        print("No deprecation labels to change")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
