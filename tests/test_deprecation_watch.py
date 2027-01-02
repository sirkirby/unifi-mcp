"""Deprecation label rules from issue #1521, driven through the script's event entry point."""

from __future__ import annotations

import importlib.util
import sys
from datetime import date
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "deprecation_watch.py"
_spec = importlib.util.spec_from_file_location("deprecation_watch", SCRIPT)
watch = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = watch
_spec.loader.exec_module(watch)

TODAY = date(2027, 1, 3)


def _diff(*lines: str, new_count: str = "2") -> str:
    return (
        f"diff --git a/apps/network/src/x.py b/apps/network/src/x.py\n@@ -1,2 +1,{new_count} @@\n"
        + "\n".join(lines)
        + "\n"
    )


def issue(
    number: int, title: str, body: str = "", labels: tuple[str, ...] = ("deprecation", "keeper"), **extra
) -> dict:
    return {
        "number": number,
        "title": title,
        "body": body,
        "labels": [{"name": name} for name in labels],
        "state": "open",
        "user": {"login": "sirkirby", "type": "User"},
        **extra,
    }


class FakeClient:
    """Records label calls; serves a fixed set of open deprecation issues and one diff."""

    def __init__(self, issues: list[dict] | None = None, diff: str = "") -> None:
        self.issues = issues or []
        self.diff = diff
        self.added: list[tuple[int, list[str]]] = []
        self.removed: list[tuple[int, str]] = []

    def open_deprecation_issues(self):
        return [watch.Issue.from_api(item) for item in self.issues]

    def add_labels(self, number: int, labels):
        self.added.append((number, list(labels)))

    def remove_label(self, number: int, label: str):
        self.removed.append((number, label))

    def pull_diff(self, number: int) -> str:
        return self.diff


def scan(client: FakeClient) -> list[tuple[int, list[str]]]:
    """Run the weekly sweep and return the label calls it made."""
    watch.sweep(client, TODAY)
    return client.added


def test_removal_date_reads_the_title_and_ignores_other_dates() -> None:
    assert watch.removal_date("Remove unifi_rename_client (not before 2027-04-02)") == date(2027, 4, 2)
    assert watch.removal_date("Remove old tools (since 2026-12-22, earliest 2027-03-22)") == date(2027, 3, 22)
    assert watch.removal_date("Remove old tools, no date") is None
    assert watch.removal_date("Remove old tools (2027-13-40)") is None


def test_sweep_flags_a_date_that_has_passed_and_keeps_flagging_it() -> None:
    client = FakeClient(
        [
            issue(1, "Remove old tools (not before 2027-01-02)"),
            issue(2, "Remove unifi_rename_client (not before 2027-04-02)"),
        ]
    )

    assert scan(client) == [(1, ["needs-triage"])]
    # A second run does not add the same label again.
    client.added.clear()
    client.issues[0]["labels"].append({"name": "needs-triage"})
    assert scan(client) == []


def test_sweep_flags_an_issue_whose_title_has_no_date() -> None:
    client = FakeClient([issue(3, "Remove something deprecated")])

    assert scan(client) == [(3, ["needs-triage"])]


def test_sweep_flags_on_the_removal_day_itself() -> None:
    client = FakeClient([issue(4, "Remove something (not before 2027-01-03)")])

    assert scan(client) == [(4, ["needs-triage"])]


def test_sweep_leaves_a_future_date_and_existing_labels_alone() -> None:
    client = FakeClient(
        [
            issue(5, "Remove something (not before 2027-04-02)", labels=("deprecation", "keeper")),
            issue(6, "Remove gone (not before 2027-01-01)", labels=("deprecation", "keeper", "needs-triage")),
        ]
    )

    assert scan(client) == []


def test_sweep_still_adds_missing_labels_on_a_due_issue() -> None:
    client = FakeClient([issue(50, "Remove gone (not before 2027-01-01)", labels=("deprecation", "needs-triage"))])

    assert scan(client) == [(50, ["keeper"])]


def test_sweep_adds_keeper_to_deprecation_issues_missing_it() -> None:
    client = FakeClient([issue(7, "Remove something (not before 2027-04-02)", labels=("deprecation",))])

    assert scan(client) == [(7, ["keeper"])]


def test_new_deprecation_issue_gets_keeper_and_a_missing_date_gets_needs_triage() -> None:
    event = {
        "action": "opened",
        "issue": issue(8, "Remove unifi_rename_client (not before 2027-04-02)", labels=("deprecation",)),
    }

    client = FakeClient()
    messages = watch.handle_event("issues", event, client, TODAY)

    assert client.added == [(8, ["keeper"])]
    assert messages == ["#8: add keeper"]

    undated = FakeClient()
    watch.handle_event(
        "issues",
        {"action": "labeled", "issue": issue(9, "Remove something", labels=("deprecation",))},
        undated,
        TODAY,
    )
    assert undated.added == [(9, ["keeper", "needs-triage"])]


def test_a_comment_on_a_deprecation_issue_adds_needs_triage() -> None:
    client = FakeClient()
    event = {
        "action": "created",
        "issue": issue(10, "Remove unifi_rename_client (not before 2027-04-02)"),
        "comment": {"body": "I still need this tool", "user": {"login": "someone", "type": "User"}},
    }

    assert watch.handle_event("issue_comment", event, client, TODAY) == ["#10: add needs-triage"]
    assert client.added == [(10, ["needs-triage"])]


def test_a_bot_comment_does_not_add_needs_triage() -> None:
    client = FakeClient()
    event = {
        "action": "created",
        "issue": issue(11, "Remove something (not before 2027-04-02)"),
        "comment": {"body": "Automated", "user": {"login": "github-actions[bot]", "type": "Bot"}},
    }

    assert watch.handle_event("issue_comment", event, client, TODAY) == []
    assert client.added == []


def test_a_comment_on_another_issue_or_a_pull_request_is_ignored() -> None:
    client = FakeClient()
    plain = {
        "action": "created",
        "issue": issue(12, "A bug", labels=("bug",)),
        "comment": {"body": "Me too", "user": {"login": "someone", "type": "User"}},
    }
    pull = {
        "action": "created",
        "issue": {**issue(13, "Fix"), "pull_request": {"url": "https://example.invalid"}},
        "comment": {"body": "Looks good", "user": {"login": "someone", "type": "User"}},
    }

    assert watch.handle_event("issue_comment", plain, client, TODAY) == []
    assert watch.handle_event("issue_comment", pull, client, TODAY) == []
    assert client.added == []


def test_moving_the_date_future_removes_needs_triage() -> None:
    client = FakeClient()
    event = {
        "action": "edited",
        "changes": {"title": {"from": "Remove something"}},
        "issue": issue(
            14, "Remove something (not before 2027-04-02)", labels=("deprecation", "needs-triage", "keeper")
        ),
    }

    assert watch.handle_event("issues", event, client, TODAY) == ["#14: remove needs-triage"]
    assert client.removed == [(14, "needs-triage")]


def test_a_pr_deprecating_a_tool_with_no_covering_issue_gets_needs_triage() -> None:
    diff = _diff(
        '-name="unifi_rename_client",',
        '+name="unifi_rename_client",',
        '+    description="Deprecated: use unifi_update_client.",',
    )
    client = FakeClient([issue(20, "Remove unifi_old_thing (not before 2027-05-01)")], diff=diff)
    event = {"action": "opened", "pull_request": {"number": 30, "draft": False, "labels": []}}

    watch.handle_event("pull_request", event, client, TODAY)

    assert client.added == [(30, ["needs-triage"])]


def test_a_pr_deprecating_a_tool_covered_by_an_open_issue_gets_no_label() -> None:
    diff = _diff(
        '-name="unifi_rename_client",',
        '+name="unifi_rename_client",',
        '+    description="Deprecated: use unifi_update_client.",',
    )
    client = FakeClient([issue(21, "Remove unifi_rename_client (not before 2027-04-02)")], diff=diff)
    event = {"action": "opened", "pull_request": {"number": 31, "draft": False, "labels": []}}

    watch.handle_event("pull_request_target", event, client, TODAY)

    assert client.added == []


def test_a_pr_removing_a_deprecated_tool_before_its_date_gets_needs_triage() -> None:
    diff = _diff(
        '-name="unifi_rename_client",',
        '-    description="Deprecated: use unifi_update_client.",',
        new_count="0",
    )
    client = FakeClient([issue(22, "Remove unifi_rename_client (not before 2027-04-02)")], diff=diff)
    event = {"action": "opened", "pull_request": {"number": 32, "draft": False, "labels": []}}

    watch.handle_event("pull_request_target", event, client, TODAY)

    assert client.added == [(32, ["needs-triage"])]


def test_a_pr_removing_a_deprecated_tool_on_or_after_its_date_gets_no_label() -> None:
    diff = _diff(
        '-name="unifi_rename_client",',
        '-    description="Deprecated: use unifi_update_client.",',
        new_count="0",
    )
    client = FakeClient([issue(23, "Remove unifi_rename_client (not before 2027-01-03)")], diff=diff)
    event = {"action": "opened", "pull_request": {"number": 33, "draft": False, "labels": []}}

    watch.handle_event("pull_request_target", event, client, TODAY)

    assert client.added == []


def test_a_pr_removing_an_untracked_deprecation_gets_needs_triage() -> None:
    diff = _diff(
        '-name="unifi_old_tool",',
        '-    description="Deprecated: use unifi_new_tool.",',
        new_count="0",
    )
    client = FakeClient(diff=diff)
    event = {"action": "opened", "pull_request": {"number": 34, "draft": False, "labels": []}}

    watch.handle_event("pull_request_target", event, client, TODAY)

    assert client.added == [(34, ["needs-triage"])]


def test_a_pr_removing_an_ordinary_tool_is_ignored() -> None:
    diff = _diff(
        '-name="unifi_unrelated_tool",',
        '-    description="Read something.",',
        new_count="0",
    )
    client = FakeClient(diff=diff)
    event = {"action": "opened", "pull_request": {"number": 36, "draft": False, "labels": []}}

    watch.handle_event("pull_request_target", event, client, TODAY)

    assert client.added == []


def test_a_pr_touching_unrelated_code_gets_no_label() -> None:
    diff = _diff("-old = 1", "+new = 2")
    client = FakeClient(diff=diff)
    event = {"action": "synchronize", "pull_request": {"number": 35, "draft": False, "labels": []}}

    watch.handle_event("pull_request_target", event, client, TODAY)

    assert client.added == []


def test_the_workflow_runs_weekly_and_on_the_events_the_rules_need() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/deprecation-watch.yml").read_text())
    # YAML parses the bare `on` key as a boolean in some loaders; accept both.
    triggers = workflow.get("on", workflow.get(True))

    assert any("cron" in entry for entry in triggers["schedule"])
    assert "workflow_dispatch" in triggers
    assert "issues" in triggers and "issue_comment" in triggers and "pull_request_target" in triggers
    job = workflow["jobs"]["watch"]
    assert job["permissions"]["issues"] == "write"
    assert job["permissions"]["pull-requests"] == "write"
    assert "scripts/deprecation_watch.py" in str(job["steps"])
