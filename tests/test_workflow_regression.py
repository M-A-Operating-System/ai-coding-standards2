"""Fixture-based end-to-end regression tests for the standard-delivery and
epic-completion flows (issue #1014, R1).

These tests run the real orchestrator logic (process_work_item, _run_agent,
_apply_result, _should_run) against an in-memory FakeGitHubClient.  Agent
invocations and script invocations are stubbed at their lowest boundary
(invoke_agent / invoke_script) so the full orchestration path runs but no
subprocess is spawned and no real GitHub API is called.

Scenario coverage
-----------------
Scenario 1: standard-delivery coder step in headless mode
Scenario 2: standard-delivery coder step in --interactive-result mode
Scenario 3: epic-completion create-pr step in headless mode (all children closed)
Scenario 4: epic-completion coder step in --interactive-result mode

Each scenario asserts:
  - final labels (expected :complete set, stale :wip cleared)
  - branch name correct (step_branch)
  - at least one closing announcement posted
  - no WARNING outside the reviewed allowlist
"""

import json
import logging
import re
import shutil
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "pipeline"))
import pipeline_orchestrator as orch
from pipeline_orchestrator import (
    AgentRunResult,
    WorkItem,
    _compute_agent_session_id,
    _scratch_path,
    load_pipeline,
    pipeline_by_name,
    process_work_item,
    step_branch,
)

PIPELINE_JSON = Path(__file__).parent.parent / "pipeline" / "pipeline.json"
FIXTURE_REPO = "fixture/repo"

# WARNINGs that may appear during fixture runs and are acceptable because the
# fixture deliberately omits real PRs, metrics branches, and labelled events.
_WARNING_ALLOWLIST = (
    "could not mark PR",
    "review_gate set",
    "no 'labeled' event",
    "could not look up PR",
    "could not post metrics",
    "orchestration-script",
    "lifecycle:",
    "sweep-repo-root",
    "commit-supervision",
)


def _allowlisted(message):
    return any(phrase in message for phrase in _WARNING_ALLOWLIST)


# ---------------------------------------------------------------------------
# In-memory fake GitHub client
# ---------------------------------------------------------------------------

class FakeGitHubClient:
    """Minimal in-memory GitHub state for orchestrator fixture tests."""

    def __init__(self, issues=None):
        # issues: {number: {"labels": set, "state": str, "title": str}}
        self.issues = {}
        for n, info in (issues or {}).items():
            self.issues[n] = {
                "labels": set(info.get("labels", [])),
                "state": info.get("state", "open"),
                "title": info.get("title", f"Issue #{n}"),
            }
        # human_gate_labels: {issue_number: set of label names applied by a human}
        self._human_gate_labels = {}
        self.comments = []  # list of (number, body)
        self.pr_ready_calls = []
        self.repo = FIXTURE_REPO

    # -- label management --

    def get_issue_labels(self, number):
        return set(self.issues.get(number, {}).get("labels", []))

    def add_label(self, number, label):
        if number not in self.issues:
            self.issues[number] = {"labels": set(), "state": "open", "title": f"#{number}"}
        self.issues[number]["labels"].add(label)

    def remove_label(self, number, label):
        if number in self.issues:
            self.issues[number]["labels"].discard(label)

    def transition_label(self, number, agent, from_status, to_status):
        self.remove_label(number, f"{agent}:{from_status}")
        self.add_label(number, f"{agent}:{to_status}")

    # -- comments --

    def post_comment(self, number, body):
        self.comments.append((number, body))

    def list_comment_bodies(self, number):
        return [body for n, body in self.comments if n == number]

    # -- PR stubs (no real PRs in fixture) --

    def mark_pr_ready(self, pr_number):
        self.pr_ready_calls.append(pr_number)

    def find_pr_by_branch(self, branch):
        return None

    def find_pr_by_label(self, label):
        return None

    def get_pr_reviews(self, pr_number):
        return []

    # -- issue listing --

    def list_open_issues(self, kind="all"):
        result = []
        for n, info in self.issues.items():
            if info.get("state", "open") == "open" and not info.get("is_pr", False):
                result.append(WorkItem(
                    number=n,
                    kind="issue",
                    title=info.get("title", f"#{n}"),
                    labels=set(info["labels"]),
                    url=f"https://github.com/fixture/repo/issues/{n}",
                ))
        return result

    # -- raw API (handles paths used by find_child_items, _gate_label_human_applied, etc.) --

    def _get(self, path, params=None):
        # children lookup: /repos/{repo}/issues?labels=parent-issue:{N}
        if path.endswith("/issues") and params and "labels" in params:
            lf = params.get("labels", "")
            if lf.startswith("parent-issue:"):
                parent_n = int(lf.split(":")[1])
                return [
                    {
                        "number": n,
                        "state": info["state"],
                        "labels": [{"name": lb} for lb in info.get("labels", [])],
                        "title": info.get("title", f"#{n}"),
                        "html_url": f"https://github.com/fixture/repo/issues/{n}",
                    }
                    for n, info in self.issues.items()
                    if f"parent-issue:{parent_n}" in info.get("labels", set())
                    and not info.get("is_pr", False)
                ]
            return []

        # gate label events: /repos/{repo}/issues/{N}/events
        m = re.match(r".*/issues/(\d+)/events$", path)
        if m:
            n = int(m.group(1))
            events = []
            for label in (self._human_gate_labels.get(n) or set()):
                events.append({
                    "event": "labeled",
                    "label": {"name": label},
                    "actor": {"type": "User", "login": "fixture-human"},
                })
            return events

        # comment listing: /repos/{repo}/issues/{N}/comments
        m = re.match(r".*/issues/(\d+)/comments$", path)
        if m:
            n = int(m.group(1))
            return [{"body": body} for _, body in self.comments if _ == n]

        # issue detail: /repos/{repo}/issues/{N}
        m = re.match(r".*/issues/(\d+)$", path)
        if m:
            n = int(m.group(1))
            info = self.issues.get(n, {})
            return {
                "number": n,
                "state": info.get("state", "open"),
                "labels": [{"name": lb} for lb in info.get("labels", [])],
                "title": info.get("title", f"#{n}"),
                "html_url": f"https://github.com/fixture/repo/issues/{n}",
            }

        raise ValueError(f"FakeGitHubClient._get: unhandled path {path!r}")

    # -- test helpers --

    def add_label_as_human(self, issue_number, label):
        """Add a label and mark it as applied by a human (for gate verification)."""
        self.add_label(issue_number, label)
        self._human_gate_labels.setdefault(issue_number, set()).add(label)

    def has_label(self, number, label):
        return label in self.issues.get(number, {}).get("labels", set())

    def closing_announcement_count(self, number):
        """Count closing-announcement comments (phase=end) for an issue."""
        return sum(
            1 for n, body in self.comments
            if n == number
            and "ai-agile/announcement/v1" in body
            and '"phase": "end"' in body
        )


# ---------------------------------------------------------------------------
# Agent / script stubs
# ---------------------------------------------------------------------------

def _stub_invoke_agent(agent_def, work_item, dry_run, repo, attempt=0, **kw):
    """Write a successful result.json to scratch and return success."""
    session_id = _compute_agent_session_id(agent_def, work_item, repo)
    scratch = Path(_scratch_path(session_id))
    scratch.mkdir(parents=True, exist_ok=True)
    (scratch / "result.json").write_text(json.dumps({
        "outcome": "complete",
        "summary": f"Fixture: {agent_def.agent} completed",
    }))
    return AgentRunResult(success=True)


def _stub_invoke_script(agent_def, work_item, dry_run, repo, **kw):
    """Return success with the required AI_AGILE_STATUS sentinel line."""
    return AgentRunResult(
        success=True,
        captured_tail="AI_AGILE_STATUS: complete\nFixture script",
    )


def _write_interactive_result(agent_def, work_item, repo):
    """Pre-write a successful result.json for --interactive-result mode."""
    session_id = _compute_agent_session_id(agent_def, work_item, repo)
    scratch = Path(_scratch_path(session_id))
    scratch.mkdir(parents=True, exist_ok=True)
    (scratch / "result.json").write_text(json.dumps({
        "outcome": "complete",
        "summary": f"Fixture: {agent_def.agent} completed (interactive_result)",
    }))
    return scratch


def _cleanup_scratch(agents, work_item, repo):
    """Remove scratch dirs written during a fixture run."""
    for a in agents:
        s = Path(_scratch_path(_compute_agent_session_id(a, work_item, repo)))
        if s.exists():
            shutil.rmtree(s, ignore_errors=True)


# ---------------------------------------------------------------------------
# Shared fixture applying all required monkeypatches
# ---------------------------------------------------------------------------

@pytest.fixture
def fixture_patches(monkeypatch, tmp_path):
    """Apply all monkeypatches for fixture-based flow tests."""
    monkeypatch.setattr(orch, "invoke_agent", _stub_invoke_agent)
    monkeypatch.setattr(orch, "invoke_script", _stub_invoke_script)
    worktree_dir = str(tmp_path / "worktree")
    Path(worktree_dir).mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(orch, "_create_run_worktree", lambda branch: worktree_dir)
    monkeypatch.setattr(orch, "_remove_run_worktree", lambda p: None)
    push_calls = []
    monkeypatch.setattr(orch, "_push_step_branch", lambda *a, **k: push_calls.append((a, k)))
    monkeypatch.setattr(orch, "_post_cycle_metrics", lambda *a, **k: None)
    monkeypatch.setattr(orch, "_emit_audit_event", lambda *a, **k: None)
    monkeypatch.setattr(orch, "_gate_label_human_applied", lambda *a, **k: True)
    monkeypatch.setattr(orch, "is_pipeline_paused", lambda: (False, None, None))
    monkeypatch.setattr(orch, "is_pipeline_stopped", lambda: (0, ""))
    monkeypatch.setattr(orch, "_run_lifecycle_scripts", lambda *a, **k: None)
    monkeypatch.setattr(orch, "_HEADLESS", True)
    # _check_path_rule_violations calls git in the worktree; the fixture worktree
    # is not a real git repo, so the call would fail and block the push.
    # Return [] (no violations) so commit-supervision passes without a real repo.
    monkeypatch.setattr(orch, "_check_path_rule_violations", lambda *a, **k: [])
    return types.SimpleNamespace(tmp_path=tmp_path, push_calls=push_calls)


# ---------------------------------------------------------------------------
# Standard-delivery regression
# ---------------------------------------------------------------------------

def _sd_pre_labels():
    """Labels simulating all standard-delivery steps before the coder completing.

    Includes the testing-pipeline steps (feature-to-tests, test-writer,
    test-reviewer, validate-test-design) added in issue-900, so the coder
    is directly eligible without those steps needing to run in fixture mode.
    """
    return {
        "issue-classifier:complete",
        "request-sizing:complete",
        "sizer:complete",
        "prd-writer:complete",
        "prd-writer:approved",
        "pdd-measurements:complete",
        "create-docs-pr:complete",
        "prd-docs-updater:complete",
        "prd-docs-updater:approved",
        "merge-docs-pr:complete",
        "create-pr:complete",
        "feature-to-tests:complete",
        "test-writer:complete",
        "test-reviewer:complete",
        "validate-test-design:complete",
    }


class TestStandardDeliveryRegression:
    """R1: standard-delivery flow - headless and --interactive-result."""

    def _build_fixture(self):
        gh = FakeGitHubClient(issues={
            42: {
                "labels": _sd_pre_labels(),
                "state": "open",
                "title": "Fixture issue",
            },
        })
        gh._human_gate_labels[42] = {"prd-writer:approved", "prd-docs-updater:approved"}
        return gh

    def _load_agents(self):
        """Return only standard-delivery agents up to and including the coder step."""
        agents, _extra_tools = load_pipeline(PIPELINE_JSON)
        pipeline_map = pipeline_by_name(agents)
        sd_agents = []
        for a in agents:
            if a.flow != "standard-delivery":
                continue
            sd_agents.append(a)
            if a.agent == "03_execute/coder":
                break  # stop here; ci-gate and beyond are tested separately
        return sd_agents, pipeline_map

    def test_headless_coder_step_runs_and_advances_labels(self, fixture_patches, caplog):
        """headless mode: coder step eligible after create-pr:complete, runs, sets :complete."""
        gh = self._build_fixture()
        agents, pipeline_map = self._load_agents()
        work_item = WorkItem(
            number=42, kind="issue", title="Fixture issue",
            labels=set(gh.get_issue_labels(42)),
            url="https://github.com/fixture/repo/issues/42",
        )

        with caplog.at_level(logging.WARNING, logger="orchestrator"):
            count = process_work_item(
                work_item, agents, pipeline_map, gh,
                dry_run=False, repo=FIXTURE_REPO,
                session_id="test-session",
                interactive_result=False,
            )

        try:
            assert count >= 1, f"Expected at least 1 triggered step, got {count}"
            assert gh.has_label(42, "coder:complete"), "coder:complete not set"
            assert not gh.has_label(42, "coder:wip"), "coder:wip should have been cleared"
            coder = pipeline_map["03_execute/coder"]
            assert step_branch(coder, work_item) == "issue-42"
            assert gh.closing_announcement_count(42) >= 1, "No closing announcement found"
            assert fixture_patches.push_calls, (
                "coder has commit_after=True; _push_step_branch must be called in headless mode"
            )
            for rec in caplog.records:
                if rec.levelno == logging.WARNING:
                    assert _allowlisted(rec.message), (
                        f"Unexpected WARNING in fixture run: {rec.message!r}"
                    )
        finally:
            _cleanup_scratch(agents, work_item, FIXTURE_REPO)

    def test_interactive_result_coder_reads_prewritten_result(self, fixture_patches, caplog):
        """--interactive-result mode: coder reads pre-written result.json without spawning."""
        gh = self._build_fixture()
        agents, pipeline_map = self._load_agents()
        work_item = WorkItem(
            number=42, kind="issue", title="Fixture issue",
            labels=set(gh.get_issue_labels(42)),
            url="https://github.com/fixture/repo/issues/42",
        )

        coder = pipeline_map["03_execute/coder"]
        scratch = _write_interactive_result(coder, work_item, FIXTURE_REPO)

        with caplog.at_level(logging.WARNING, logger="orchestrator"):
            count = process_work_item(
                work_item, agents, pipeline_map, gh,
                dry_run=False, repo=FIXTURE_REPO,
                session_id="test-session",
                interactive_result=True,
            )

        try:
            assert count >= 1, f"Expected at least 1 triggered step, got {count}"
            assert gh.has_label(42, "coder:complete"), "coder:complete not set"
            assert not gh.has_label(42, "coder:wip"), "coder:wip should be cleared"
            coder = pipeline_map["03_execute/coder"]
            assert step_branch(coder, work_item) == "issue-42"
            assert gh.closing_announcement_count(42) >= 1, "No closing announcement found"
            assert not fixture_patches.push_calls, (
                "interactive_result mode must not call _push_step_branch"
            )
            for rec in caplog.records:
                if rec.levelno == logging.WARNING:
                    assert _allowlisted(rec.message), (
                        f"Unexpected WARNING: {rec.message!r}"
                    )
        finally:
            shutil.rmtree(scratch, ignore_errors=True)


# ---------------------------------------------------------------------------
# Epic-with-two-children regression
# ---------------------------------------------------------------------------

class TestEpicTwoChildrenRegression:
    """R1: epic-completion flow - headless and --interactive-result."""

    def _build_fixture(self, pre_labels=None):
        base_labels = {"epic"}
        if pre_labels:
            base_labels.update(pre_labels)
        return FakeGitHubClient(issues={
            100: {
                "labels": base_labels,
                "state": "open",
                "title": "Epic issue",
            },
            101: {
                "labels": {"parent-issue:100"},
                "state": "closed",
                "title": "Child one",
            },
            102: {
                "labels": {"parent-issue:100"},
                "state": "closed",
                "title": "Child two",
            },
        })

    def _load_agents(self):
        """Return epic-completion agents up to and including the coder step."""
        agents, _extra_tools = load_pipeline(PIPELINE_JSON)
        pipeline_map = pipeline_by_name(agents)
        ec_agents = []
        for a in agents:
            if a.flow != "epic-completion":
                continue
            ec_agents.append(a)
            if a.agent == "04_evaluate/coder":
                break  # stop here; ci-gate and beyond are tested separately
        return ec_agents, pipeline_map

    def test_headless_create_pr_triggers_when_all_children_closed(
        self, fixture_patches, caplog
    ):
        """headless mode: create-pr script runs once both children are closed.

        Only the create-pr agent is loaded here (coder is excluded) so this
        test isolates the trigger behaviour without also running the coder.
        """
        gh = self._build_fixture()
        agents, pipeline_map = self._load_agents()
        # Narrow to create-pr only so the coder step doesn't run in the same tick.
        agents_create_pr = [a for a in agents if a.agent == "04_evaluate/create-pr"]
        work_item = WorkItem(
            number=100, kind="issue", title="Epic issue",
            labels=set(gh.get_issue_labels(100)),
            url="https://github.com/fixture/repo/issues/100",
        )

        with caplog.at_level(logging.WARNING, logger="orchestrator"):
            count = process_work_item(
                work_item, agents_create_pr, pipeline_map, gh,
                dry_run=False, repo=FIXTURE_REPO,
                session_id="test-session",
                interactive_result=False,
            )

        try:
            assert count >= 1, f"Expected at least 1 triggered step, got {count}"
            assert gh.has_label(100, "create-pr:complete"), "create-pr:complete not set"
            assert not gh.has_label(100, "create-pr:wip"), "create-pr:wip should be cleared"
            create_pr = pipeline_map["04_evaluate/create-pr"]
            assert step_branch(create_pr, work_item) == "issue-100"
            assert gh.closing_announcement_count(100) >= 1, "No closing announcement found"
            # create-pr is a script step without commit_after; push must not fire.
            assert not fixture_patches.push_calls, (
                "create-pr is a script step (commit_after=False); _push_step_branch must not be called"
            )
            for rec in caplog.records:
                if rec.levelno == logging.WARNING:
                    assert _allowlisted(rec.message), (
                        f"Unexpected WARNING: {rec.message!r}"
                    )
        finally:
            _cleanup_scratch(agents_create_pr, work_item, FIXTURE_REPO)

    def test_interactive_result_coder_runs_after_create_pr(
        self, fixture_patches, caplog
    ):
        """--interactive-result mode: coder reads pre-written result.json after create-pr."""
        gh = self._build_fixture(pre_labels={"create-pr:complete"})
        agents, pipeline_map = self._load_agents()
        work_item = WorkItem(
            number=100, kind="issue", title="Epic issue",
            labels=set(gh.get_issue_labels(100)),
            url="https://github.com/fixture/repo/issues/100",
        )

        coder = pipeline_map["04_evaluate/coder"]
        scratch = _write_interactive_result(coder, work_item, FIXTURE_REPO)

        with caplog.at_level(logging.WARNING, logger="orchestrator"):
            count = process_work_item(
                work_item, agents, pipeline_map, gh,
                dry_run=False, repo=FIXTURE_REPO,
                session_id="test-session",
                interactive_result=True,
            )

        try:
            assert count >= 1, f"Expected at least 1 triggered step, got {count}"
            assert gh.has_label(100, "coder:complete"), "coder:complete not set"
            assert not gh.has_label(100, "coder:wip"), "coder:wip should be cleared"
            coder_def = pipeline_map["04_evaluate/coder"]
            assert step_branch(coder_def, work_item) == "issue-100"
            assert gh.closing_announcement_count(100) >= 1, "No closing announcement found"
            assert not fixture_patches.push_calls, (
                "interactive_result mode must not call _push_step_branch"
            )
            for rec in caplog.records:
                if rec.levelno == logging.WARNING:
                    assert _allowlisted(rec.message), (
                        f"Unexpected WARNING: {rec.message!r}"
                    )
        finally:
            shutil.rmtree(scratch, ignore_errors=True)

    def test_headless_coder_runs_after_create_pr(
        self, fixture_patches, caplog
    ):
        """headless mode: coder step runs once create-pr:complete is set."""
        gh = self._build_fixture(pre_labels={"create-pr:complete"})
        agents, pipeline_map = self._load_agents()
        work_item = WorkItem(
            number=100, kind="issue", title="Epic issue",
            labels=set(gh.get_issue_labels(100)),
            url="https://github.com/fixture/repo/issues/100",
        )

        with caplog.at_level(logging.WARNING, logger="orchestrator"):
            count = process_work_item(
                work_item, agents, pipeline_map, gh,
                dry_run=False, repo=FIXTURE_REPO,
                session_id="test-session",
                interactive_result=False,
            )

        try:
            assert count >= 1, f"Expected at least 1 triggered step, got {count}"
            assert gh.has_label(100, "coder:complete"), "coder:complete not set"
            assert not gh.has_label(100, "coder:wip"), "coder:wip should be cleared"
            coder = pipeline_map["04_evaluate/coder"]
            assert step_branch(coder, work_item) == "issue-100"
            assert gh.closing_announcement_count(100) >= 1, "No closing announcement found"
            assert fixture_patches.push_calls, (
                "coder has commit_after=True; _push_step_branch must be called in headless mode"
            )
            for rec in caplog.records:
                if rec.levelno == logging.WARNING:
                    assert _allowlisted(rec.message), (
                        f"Unexpected WARNING: {rec.message!r}"
                    )
        finally:
            _cleanup_scratch(agents, work_item, FIXTURE_REPO)

    def test_interactive_result_create_pr_completes(
        self, fixture_patches, caplog
    ):
        """--interactive-result mode: create-pr (a script step) still runs correctly.

        Script steps are not affected by interactive_result mode -- they always
        run via invoke_script. This test confirms that setting interactive_result=True
        on process_work_item does not break a script-type step. Only the create-pr
        agent is loaded (coder is excluded) to isolate this scenario.
        """
        gh = self._build_fixture()
        agents, pipeline_map = self._load_agents()
        # Narrow to create-pr only so the coder step doesn't run in the same tick.
        agents_create_pr = [a for a in agents if a.agent == "04_evaluate/create-pr"]
        work_item = WorkItem(
            number=100, kind="issue", title="Epic issue",
            labels=set(gh.get_issue_labels(100)),
            url="https://github.com/fixture/repo/issues/100",
        )

        with caplog.at_level(logging.WARNING, logger="orchestrator"):
            count = process_work_item(
                work_item, agents_create_pr, pipeline_map, gh,
                dry_run=False, repo=FIXTURE_REPO,
                session_id="test-session",
                interactive_result=True,
            )

        try:
            assert count >= 1, f"Expected at least 1 triggered step, got {count}"
            assert gh.has_label(100, "create-pr:complete"), "create-pr:complete not set"
            assert not gh.has_label(100, "create-pr:wip"), "create-pr:wip should be cleared"
            assert gh.closing_announcement_count(100) >= 1, "No closing announcement found"
            assert not fixture_patches.push_calls, (
                "create-pr is a script step (commit_after=False); _push_step_branch must not be called"
            )
            for rec in caplog.records:
                if rec.levelno == logging.WARNING:
                    assert _allowlisted(rec.message), (
                        f"Unexpected WARNING: {rec.message!r}"
                    )
        finally:
            _cleanup_scratch(agents_create_pr, work_item, FIXTURE_REPO)
