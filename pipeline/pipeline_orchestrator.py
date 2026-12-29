#!/usr/bin/env python3
"""
pipeline_orchestrator.py

Reads pipeline.json and orchestrates agent execution  by inspecting GitHub
issue and PR labels of the form:

    {agent-name}:complete     — agent finished successfully
    {agent-name}:wip          — agent is currently running
    {agent-name}:review       — agent completed work and requests formal human
                                review/approval; remove label once approved
    {agent-name}:blocked      — agent cannot proceed (ambiguous spec, missing
                                data, conflict); remove label once resolved
    {agent-name}:failed       — agent exited with an error
    {agent-name}:exhausted    — agent ran out of its turn or wall-clock budget
    {agent-name}:skipped      — agent was bypassed by a human

For each open issue or PR, the orchestrator:
  1. Reads current labels to determine which agents have completed.
  2. Identifies agents whose dependencies are all complete (including any
     required human gate labels).
  3. Triggers eligible agents via the Claude CLI, applying {agent-name}:wip.
  4. Skips agents that are complete, wip, review, blocked, failed, or
     skipped, or whose dependencies are unmet.
  5. On blocked: posts a comment requesting human intervention and halts.
  6. On review: posts a comment requesting formal approval and waits for
     the label to be removed before the pipeline advances.

Usage:
    python pipeline_orchestrator.py [--repo OWNER/REPO] [--issue N] [--dry-run]

Requirements:
    pip install requests
    gh CLI authenticated
    ANTHROPIC_API_KEY set in environment (for agent execution; in CI
        this comes from a secret on the consuming repo, not this repo)
    GITHUB_TOKEN set in environment (or gh CLI authenticated)
"""

import argparse
import base64
import fnmatch
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal, Mapping, Optional
from zoneinfo import ZoneInfo

import requests

# The todos-block patching algorithm itself lives in todos_patch.py (issue
# #495, STD-ARCH-035) -- pure string transforms, no GitHub or orchestrator
# coupling. Imported under their original names so every call site and test
# import here is unchanged.
from todos_patch import (
    TODOS_HEADING as _TODOS_HEADING,
    TODOS_OUTER_START as _TODOS_OUTER_START,
    TODOS_OUTER_END as _TODOS_OUTER_END,
    todos_subsection_markers as _todos_subsection_markers,
    checked_items_would_be_lost as _checked_items_would_be_lost,
    apply_todos_patch as _apply_todos_patch,
)

# entitlement_groups catalog resolution (issue #523) lives in
# entitlement_groups.py -- pure data transform, no orchestrator or GitHub
# coupling, shared with generate_docs.py so the two can never silently
# disagree on what a group reference means (same reasoning as todos_patch.py
# above).
from entitlement_groups import resolve_pattern_groups as _resolve_pattern_groups

# The review-verdict computation itself lives in review_outcome.py (issue
# #512 Part 2, STD-ARCH-035) -- pure functions, no GitHub or orchestrator
# coupling. Imported under their original names so every call site and test
# import here is unchanged.
from review_outcome import (
    APPROVE as _REVIEW_APPROVE,
    build_deferred_findings_issue as _build_deferred_findings_issue,
    derive_review_verdict as _derive_review_verdict,
    find_duplicate_finding_ids as _find_duplicate_finding_ids,
    render_review_comment as _render_review_comment,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("orchestrator")

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

PIPELINE_PATH = Path(__file__).parent / "pipeline.json"
STATUS_COMPLETE    = "complete"
STATUS_WIP         = "wip"
STATUS_REVIEW      = "review"
STATUS_BLOCKED     = "blocked"
STATUS_FAILED      = "failed"
STATUS_EXHAUSTED   = "exhausted"
STATUS_SKIPPED     = "skipped"
STATUS_REQUESTED   = "requested"

# Alias kept for internal use
STATUS_IN_PROGRESS = STATUS_WIP

# Prefix identifying a component-claim label on an issue (e.g. "component:auth").
# Deliberately unvalidated -- no register of valid components anywhere; the
# orchestrator only compares these labels for equality (PRODUCT.md, "A
# component label lets unrelated work run at once").
COMPONENT_LABEL_PREFIX = "component:"

# Blocking eligibility (issue #405). blocks:{N} and blockedby:{N} declare an
# ordering dependency between two issues symmetrically -- PRODUCT.md,
# "Blocking declares an ordering dependency between issues". blockedby:{N}
# on an issue while N is still open makes that issue ineligible to start at
# all; blocks:{N} is the informational reciprocal on N's own label list.
BLOCKEDBY_LABEL_PREFIX = "blockedby:"
BLOCKS_LABEL_PREFIX = "blocks:"

ALL_STATUSES: list[str] = [
    STATUS_COMPLETE, STATUS_FAILED, STATUS_EXHAUSTED, STATUS_SKIPPED,  # terminal — highest priority
    STATUS_REVIEW, STATUS_BLOCKED,                     # halt
    STATUS_WIP,                                        # running
    STATUS_REQUESTED,                                  # manual trigger
]

# Statuses where the orchestrator takes no further action on this agent.
# review and blocked halt the pipeline but are NOT terminal — a human
# removes the label to resume. failed, exhausted and skipped are terminal:
# the orchestrator never auto-retries any of the three (PRODUCT.md, "A step
# returns exactly one of five outcomes" — exhausted is never retried because
# the budget itself has not changed between runs).
HALT_STATUSES    = {STATUS_REVIEW, STATUS_BLOCKED}
TERMINAL_STATUSES = {STATUS_COMPLETE, STATUS_FAILED, STATUS_EXHAUSTED, STATUS_SKIPPED}

# Label applied by the orchestrator when the pr-reviewer APPROVE path detects
# unresolved human REQUEST_CHANGES reviews and triggers a free coder re-invoke.
# Serves two purposes: (1) signals Mode B to the coder so it addresses human
# feedback, and (2) guards against repeated free re-invokes (the edge-case check
# in process_work_item skips a second free cycle when this label is present).
HUMAN_REVIEW_PENDING_LABEL = "human-review-pending"
OUTCOME_ROUTED_PENDING_LABEL = "outcome-routed:pending"
ROUTE_CYCLE_LABEL_PREFIX = "route-cycle:"
ROUTE_BUDGET_LABEL_PREFIX = "route-budget-spent:"

STATUSES_JSON = Path(__file__).parent / "statuses.json"

# Submodule root — the directory containing this repo's .github/ and
# pipeline/. Always derived from __file__ so it reliably points at the
# submodule regardless of where the consuming repo mounts it.
# Do NOT derive from AI_AGILE_ROOT: that env var now points at the
# consuming repo root (where standards/ and .claude/ live after sync),
# which is a different directory when installed as a submodule.
SUBMODULE_ROOT = Path(__file__).resolve().parent.parent


def load_statuses() -> tuple[list[dict], list[dict], list[str]]:
    """Load status, standalone-label, and priority-ordering definitions from statuses.json."""
    if not STATUSES_JSON.exists():
        log.error("statuses.json not found at %s — cannot start", STATUSES_JSON)
        sys.exit(1)
    try:
        with open(STATUSES_JSON) as f:
            data = json.load(f)
        return data["statuses"], data.get("standalone_labels", []), data.get("priority_ordering", [])
    except (KeyError, json.JSONDecodeError) as e:
        log.error("statuses.json is malformed: %s", e)
        sys.exit(1)


STATUSES, STANDALONE_LABELS, PRIORITY_LABEL_ORDERING = load_statuses()
LABEL_COLOURS = {s["status"]: s["colour"] for s in STATUSES}
# Standalone labels (no {agent}:{suffix} pattern) keyed by full label name.
STANDALONE_LABEL_COLOURS = {sl["label"]: sl["colour"] for sl in STANDALONE_LABELS}

# Maximum wall-clock time for a single script invocation.
SCRIPT_TIMEOUT_SECONDS = 300

# How much work a single tick will start before it stops, so a burst of
# eligible work (a hundred issues becoming eligible at once) does not consume
# everything available in one pass. A budget, not a concurrency-safety
# mechanism -- concurrent execution is governed by component-label claiming
# (ComponentClaims, below), independently of how many of those starts can run
# together (PRODUCT.md, "A component label lets unrelated work run at once").
# Default only -- load_pipeline() overwrites this from pipeline.json's
# budgets.max_launches_per_tick once the pipeline definition is loaded (AS-1).
MAX_LAUNCHES_PER_TICK = 20

# Maximum wall-clock time for a single agent invocation, unless the step
# declares its own override (AgentDef.max_wall_seconds).
# Default only -- load_pipeline() overwrites this from pipeline.json's
# budgets.max_wall_seconds once the pipeline definition is loaded (AS-1).
AGENT_TIMEOUT_SECONDS = 1800

# Controls stderr verbosity for the invoke_agent stdout read loop.
# False (default): only result-type stream-json events are forwarded.
# True (--verbose): all non-system events are forwarded.
# Set once in main() after arg parsing; non-JSON lines are always forwarded.
_VERBOSE: bool = False

# True when the orchestrator was invoked with --headless (the scheduled/CI path).
# Set once in main() after arg parsing; read by _make_audit_event to populate actor.
_HEADLESS: bool = False


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------

@dataclass
class AgentDef:
    agent: str
    phase: str
    objects: list[str]
    trigger: dict
    dependencies: list[str]
    human_gate_after: bool
    human_gate_label: Optional[str]
    description: str
    step_type: str = "agent"           # "agent" | "script"
    script_path: Optional[str] = None  # repo-relative path to script when step_type == "script"
    max_retries: int = 0               # how many times to re-invoke after :failed before giving up
    session_scope: str = "per_issue"   # "per_issue" | "global"
    session_id_pattern: Optional[str] = None  # None → use built-in default for scope
    session_resume: bool = True        # session.resume -- may a re-invocation continue the prior conversation. Resuming is an optimisation, never a source of truth; a step that re-derives everything has nothing worth carrying and declares false (issue #450).
    post_steps: list = field(default_factory=list)  # repo-relative script paths run after :complete
    lifecycle_before: list = field(default_factory=list)  # defaults.agent_lifecycle.before — run immediately before each invocation, including each retry
    lifecycle_after: list = field(default_factory=list)   # defaults.agent_lifecycle.after — run once after the last retry, whatever the outcome
    review_gate: bool = False             # True only for the agent that gates human review (pr-reviewer); controls free-reinvoke on unresolved human REQUEST_CHANGES
    commit_after: bool = False            # True when git_ops.commit_after is true; the step commits in its own worktree and the orchestrator pushes the branch
    resolve_pr_number: bool = False       # True for an issue-kind step whose own PR already exists by the time it runs and that needs its number (coder, pr-reviewer, merge-conflict) -- drives PR_NUMBER injection (issue #431/#433). Declared per-step, not named in orchestrator code (AS-2).
    # --- the flow this step belongs to (issue #406) -------------------------
    # A step is declared inside a named flow; the flow says what kind of work
    # it is, what makes an item its own, and what its branches and pull
    # requests are called. These fields carry that context onto the step so
    # every branch/PR name is resolved from the declaration (flow_naming),
    # never computed in orchestrator code.
    flow: str = ""                        # the flow's stable name (pipeline.json's flows key)
    flow_route_budget: int = 10           # flow's route_budget; default 10 when absent per schema
    flow_naming: dict = field(default_factory=dict)   # the flow's naming block: {"branch": ..., "base": ..., "pull_requests": [...]}; {} when the flow declares none
    flow_labels: list = field(default_factory=list)   # flow trigger.labels -- every one must be present for an item to enter this flow
    flow_classifications: list = field(default_factory=list)  # flow trigger.classification -- item must carry one of these classification: labels; [] means every classification
    flow_schedule: Optional[str] = None   # flow trigger.schedule (cron) -- this flow has no work item; it fires on cadence
    flow_schedule_timezone: str = ""      # resolved timezone for schedule matching (empty until load_pipeline resolves it)
    flow_event: Optional[str] = None      # flow trigger.event -- this flow has no work item; fires on this GitHub event (e.g. "pull_request.closed")
    commits_to: Optional[str] = None      # git_ops.commits_to -- which of the flow's naming.pull_requests entries this step commits to
    unit: str = "item"                    # "item" | "sub_item" -- what one invocation of this step addresses
    exclude_classifications: list = field(default_factory=list)  # skip if issue classification matches
    exclude_labels: list = field(default_factory=list)           # skip if any of these labels is on the work item
    review_loop: Optional[dict] = None  # {"re_invoke": str, "max_cycles": int, "also_clear": [...]} — auto-retry on :review
    outcomes: list = field(default_factory=list)  # declared outcome entries; each may carry "key" and "route" for outcome-keyed routing (issue #886)
    outcome_policy: Optional[dict] = None  # {"kind": "review_findings", "schema": str} -- the orchestrator computes this step's outcome from result.review, never trusts the model's own outcome field (issue #512 Part 2)
    script_timeout_seconds: int = SCRIPT_TIMEOUT_SECONDS  # override default timeout for script-type steps
    self_gates: bool = False  # if True, the agent's own AI_AGILE_STATUS (review vs complete) decides whether the gate fires -- :complete is NOT force-overridden to :review. human_gate_after/human_gate_label still apply for promotion when the agent itself emits :review.
    epic_integration_after: bool = False  # True when this step may decompose an issue into sub-issues; the orchestrator creates issue-{N} and applies epic+blocked after accepting a decomposition result (issue #823).
    extra_allowedTools: list[str] = field(default_factory=list)  # per-agent tools from pipeline.json; merged with defaults.extra_allowedTools (AS-1: nowhere else)
    denied_tools: list[str] = field(default_factory=list)  # effective deny list: defaults.deniedTools + step.deniedTools, merged in load_pipeline (AS-1: pipeline.json is sole source)
    model: Optional[str] = None         # agent-type steps only; which model this step runs on (AS-1: not a frontmatter field)
    max_turns: Optional[int] = None     # per-step override of budgets.max_turns; None means use the pipeline-wide default
    max_wall_seconds: Optional[int] = None  # per-step override of budgets.max_wall_seconds; None means use the pipeline-wide default
    expected_effect: dict = field(default_factory=dict)  # {"commits": bool, "creates_issues": bool} — what this step is supposed to change (MI-6)
    allowed_labels: dict = field(default_factory=dict)    # {"add": [...], "remove": [...]} — label patterns this step may request
    stop_on_level: int = 1  # halt eligibility when the active stop level >= this value (pipeline.json: stopOnLevel); default 1 when omitted
    skip_if: Optional[dict] = None  # {"script": "<repo-relative path>"} -- evaluated before the step runs in both headless and interactive mode (not on --interactive-result); exit 0 skips, exit 1 runs, other/timeout/missing blocks
    parameters: dict = field(default_factory=dict)  # merged effective parameters: defaults.parameters overridden by step parameters
    path_rules: list = field(default_factory=list)  # supervision rules: [{"glob": str, "access": "read"|"none"|"write"}]; checked after step returns, before push (issue #997)

    @property
    def label_key(self) -> str:
        """Short name used in GitHub labels — strips the phase/ prefix."""
        return self.agent.rsplit("/", 1)[-1]

    @property
    def complete_label(self) -> str:
        return f"{self.label_key}:{STATUS_COMPLETE}"

    @property
    def in_progress_label(self) -> str:
        return f"{self.label_key}:{STATUS_IN_PROGRESS}"

    @property
    def failed_label(self) -> str:
        return f"{self.label_key}:{STATUS_FAILED}"

    @property
    def exhausted_label(self) -> str:
        return f"{self.label_key}:{STATUS_EXHAUSTED}"

    @property
    def review_label(self) -> str:
        return f"{self.label_key}:{STATUS_REVIEW}"

    @property
    def blocked_label(self) -> str:
        return f"{self.label_key}:{STATUS_BLOCKED}"

    @property
    def skipped_label(self) -> str:
        return f"{self.label_key}:{STATUS_SKIPPED}"

    def status_label(self, status: str) -> str:
        return f"{self.label_key}:{status}"


@dataclass
class WorkItem:
    """Represents an open GitHub issue or PR."""
    number: int
    kind: str          # "issue" or "pr"
    title: str
    labels: set[str]
    url: str
    is_merged: bool = False
    is_closed: bool = False


@dataclass
class AgentRunResult:
    """Outcome of one invoke_agent call.

    success      — True if the agent subprocess exited 0.
    returncode   — The subprocess return code (None if not run).
    captured_tail — The tail of the agent's text output (extracted from the
                    stream-json event stream), capped so it can fit in a
                    GitHub comment. Empty when the agent didn't run
                    (dry-run, missing prompt file).
    rate_limited — True if the failure was an Anthropic rate-limit
                    error and the orchestrator wrote the pause marker.
                    Caller should NOT apply :failed in this case.
    input_tokens  — Total input tokens for the run, extracted from the
                    stream-json result event. None if unavailable.
    output_tokens — Total output tokens for the run, extracted from the
                    stream-json result event. None if unavailable.
    init_event   — Raw system/init event dict captured from the stream.
                    None when the agent did not emit an init event.
    result_event — Raw result event dict captured from the stream.
                    None when the agent did not emit a result event.
    retry_count  — Number of system/api_retry events observed during the run.
    retry_errors — Error category strings from each api_retry event.
    timed_out    — True if the subprocess was killed for exceeding its
                    wall-clock budget (agent_def.max_wall_seconds /
                    AGENT_TIMEOUT_SECONDS). Distinguishes a budget exhaustion
                    from a generic crash so the caller can apply :exhausted
                    (never retried) instead of :failed (retried).
    """
    success: bool
    returncode: Optional[int] = None
    captured_tail: str = ""
    rate_limited: bool = False
    input_tokens: Optional[int] = None
    output_tokens: Optional[int] = None
    init_event: Optional[dict] = None
    result_event: Optional[dict] = None
    retry_count: int = 0
    retry_errors: list = field(default_factory=list)
    timed_out: bool = False


@dataclass
class ComponentClaims:
    """Tracks which `component:` labels are currently claimed.

    PRODUCT.md, "A component label lets unrelated work run at once": before
    starting an item, an orchestrator instance claims every `component:`
    label the item names, all at once, and starts only if it can claim them
    all -- an item never holds part of what it needs while waiting for the
    rest, which is what keeps this from deadlocking. An untagged item claims
    everything, so it runs exactly as sequentially as the pipeline did before
    component claims existed.

    `claimed` holds the individual component labels currently held by some
    in-flight (or already-launched-this-tick) item; claims are disjoint by
    construction, since an item only ever claims components nothing else
    currently holds. `claims_everything` is True while an untagged item is
    in flight -- nothing else may claim anything until it finishes, and it
    itself may only start when nothing else is claimed.

    tick_launch_count tracks agents launched in this tick against the
    pipeline-wide per-tick budget (MAX_LAUNCHES_PER_TICK) -- unrelated to
    claiming; it exists purely to bound how much one tick starts.

    claimant_map and everything_claimant record (issue_number, reason) for
    each active claim so the skip log can name the blocking issue.
    """
    claimed: set = field(default_factory=set)
    claims_everything: bool = False
    tick_launch_count: int = 0
    claimant_map: dict = field(default_factory=dict)
    everything_claimant: Optional[tuple] = None

    def can_claim(self, components: "frozenset[str] | set[str]") -> bool:
        if self.claims_everything:
            return False
        if not components:
            return not self.claimed
        return not (set(components) & self.claimed)

    def claim(self, components: "frozenset[str] | set[str]", *, claimant: Optional[tuple] = None) -> None:
        if not components:
            self.claims_everything = True
            if claimant is not None:
                self.everything_claimant = claimant
        else:
            self.claimed |= set(components)
            if claimant is not None:
                for c in components:
                    self.claimant_map[c] = claimant

    def unclaim(self, components: "frozenset[str] | set[str]") -> None:
        if not components:
            self.claims_everything = False
            self.everything_claimant = None
        else:
            self.claimed -= set(components)
            for c in components:
                self.claimant_map.pop(c, None)

    def block_description(self, components: "frozenset[str] | set[str]") -> str:
        """Human-readable explanation of why the given components cannot be claimed."""
        if self.claims_everything:
            if self.everything_claimant is not None:
                num, reason = self.everything_claimant
                return f"blocked by #{num} ({reason})"
            return "untagged in-flight item holds everything"
        if not components:
            return (
                "item has no component: label; blocked while "
                f"component(s) in use: {', '.join(sorted(self.claimed))}"
            )
        blocked = set(components) & self.claimed
        if not blocked:
            return "blocked (unknown reason)"
        for c in sorted(blocked):
            if c in self.claimant_map:
                num, reason = self.claimant_map[c]
                return f"blocked by #{num} ({reason}), component: {c}"
        return f"component: {', '.join(sorted(blocked))} already claimed"


# ---------------------------------------------------------------------------
# Pipeline loader
# ---------------------------------------------------------------------------

def _denied_tools_from_entry(
    entry: dict, entitlement_groups: Optional[dict] = None
) -> list[str]:
    """Resolve a step's deny-list patterns.

    `deniedTools` and `deny_groups` (references into `entitlement_groups`, or
    legacy inline objects) are additive, not alternatives (issue #523) --
    symmetric with how `allow_groups` adds to `extra_allowedTools`. A step
    that only ever declared one of the two sees no change: this is additive
    only when both happen to be present, which no shipped step does today.
    """
    patterns = _coerce_tools(entry.get("deniedTools")) + _resolve_pattern_groups(
        entry.get("deny_groups"), entitlement_groups, "deny_groups"
    )
    return list(dict.fromkeys(patterns))


def _allowed_tools_from_entry(
    entry: dict, entitlement_groups: Optional[dict] = None
) -> list[str]:
    """Resolve a step's extra_allowedTools, merging literal patterns with any
    `allow_groups` references into the shared entitlement_groups catalog."""
    patterns = _coerce_tools(entry.get("extra_allowedTools")) + _resolve_pattern_groups(
        entry.get("allow_groups"), entitlement_groups, "allow_groups"
    )
    return list(dict.fromkeys(patterns))


def _deny_patterns_for_path_rules(rules: list) -> list[str]:
    """Generate tool deny patterns from a step's path_rules declarations.

    read: deny editing and writing tools (Edit, Write, NotebookEdit) for the governed path.
    none: also deny reading and searching tools (Read, Glob, Grep).
    write: no additional deny patterns at the tool layer.

    The leading '*' in each pattern matches any path prefix so both relative
    and absolute file paths are covered. This is best-effort: Bash commands
    that reach a governed path through an interpreter wrapper bypass these
    patterns because the matcher sees the wrapper invocation, not its payload.
    """
    patterns: list[str] = []
    for rule in rules:
        if not isinstance(rule, dict):
            continue
        access = rule.get("access")
        glob = rule.get("glob")
        if not isinstance(glob, str) or not glob:
            continue
        if access in ("read", "none"):
            patterns.append(f"Edit(*{glob})")
            patterns.append(f"Write(*{glob})")
            patterns.append(f"NotebookEdit(*{glob})")
        if access == "none":
            patterns.append(f"Read(*{glob})")
            patterns.append(f"Glob(*{glob})")
            patterns.append(f"Grep(*{glob})")
    return list(dict.fromkeys(patterns))


def _check_path_rule_violations(
    cwd: str, path_rules: list, base_ref: str,
) -> Optional[list[str]]:
    """Return paths that violate 'read' or 'none' path_rules (issue #997).

    Checks the net diff of commits since base_ref plus any uncommitted
    worktree changes.

    Returns:
      None          -- supervision could not run (a git subprocess failed);
                       the caller must block the push (STD-ARCH-014 fail-closed).
      []            -- no violations; the push may proceed.
      ["p1", ...]   -- violating paths; the caller must block the push.

    A net-zero change (modified and then fully reverted) passes because
    git diff base_ref..HEAD only reports paths where the final content
    differs from base_ref.
    """
    _all_rules = [
        r for r in path_rules
        if isinstance(r, dict) and r.get("access") in ("read", "none", "write")
        and isinstance(r.get("glob"), str) and r.get("glob")
    ]
    # Nothing to supervise if no read/none rules exist at all.
    if not any(r["access"] in ("read", "none") for r in _all_rules):
        return []

    # Rank for tie-breaking: more restrictive wins (none < read < write).
    _ACCESS_RANK = {"none": 0, "read": 1, "write": 2}

    def _effective_access(path: str) -> Optional[str]:
        """Effective access level: most specific matching glob wins; ties to more restrictive."""
        matching = [r for r in _all_rules if fnmatch.fnmatch(path, r["glob"])]
        if not matching:
            return None
        matching.sort(
            key=lambda r: (len(r["glob"]), -_ACCESS_RANK.get(r["access"], 3)),
            reverse=True,
        )
        return matching[0]["access"]

    def _matches(path: str) -> bool:
        return _effective_access(path) in ("read", "none")

    violations: set[str] = set()

    # Net diff of commits: a file changed and then fully reverted does not appear.
    _diff = _git_in(cwd, "diff", "--name-only", f"{base_ref}..HEAD")
    if _diff.returncode != 0:
        log.warning(
            "  commit-supervision: could not read net diff against %s: %s "
            "-- supervision guard cannot run; blocking push (STD-ARCH-014)",
            base_ref, (_diff.stderr or _diff.stdout).strip()[:300],
        )
        return None
    for _p in _diff.stdout.splitlines():
        _p = _p.strip()
        if _p and _matches(_p):
            violations.add(_p)

    # Uncommitted worktree changes (index + working tree).
    # -u/--untracked-files=all expands untracked directories to individual file
    # paths so glob matching works; without it, git shows only the directory.
    _status = _git_in(cwd, "status", "--porcelain", "-u")
    if _status.returncode != 0:
        log.warning(
            "  commit-supervision: could not check worktree status: %s "
            "-- supervision guard cannot run; blocking push (STD-ARCH-014)",
            (_status.stderr or _status.stdout).strip()[:300],
        )
        return None
    for _line in _status.stdout.splitlines():
        if len(_line) < 3:
            continue
        _p = _line[3:].strip()
        # git status uses "old -> new" for renames; supervise both source and destination.
        if " -> " in _p:
            _src, _p = _p.split(" -> ", 1)
            _src = _src.strip()
            if _src and _matches(_src):
                violations.add(_src)
            _p = _p.strip()
        if _p and _matches(_p):
            violations.add(_p)

    return sorted(violations)


def _has_supervised_rules(path_rules: list) -> bool:
    """True when at least one `read` or `none` rule exists, i.e. supervision has paths to check."""
    return any(
        isinstance(r, dict) and r.get("access") in ("read", "none")
        and isinstance(r.get("glob"), str) and bool(r.get("glob"))
        for r in path_rules
    )


def _make_supervision_artefact_body(path_rules: list, violations: list[str]) -> str:
    """Format commit-supervision results for an artefact comment (issue #998).

    Returns only the paths-checked / violations section, without a top-level
    heading, so callers that already supply a context-specific header (e.g.
    "blocked the push") do not produce a duplicate "Commit supervision" line.
    """
    checked = [
        r["glob"] for r in path_rules
        if isinstance(r, dict) and r.get("access") in ("read", "none")
        and isinstance(r.get("glob"), str) and r.get("glob")
    ]
    lines = []
    if checked:
        lines.append("Paths checked:")
        lines.extend(f"- `{g}`" for g in checked)
    if violations:
        if checked:
            lines.append("")
        lines.append("Violating paths:")
        lines.extend(f"- `{p}`" for p in violations)
    else:
        if checked:
            lines.append("")
        lines.append("No violations found.")
    return "\n".join(lines)


def _coerce_tools(val: object) -> list[str]:
    """Coerce an extra_allowedTools value to a list of strings.

    Accepts a JSON array (list), a comma-separated string (same format as
    defaults.extra_allowedTools), or None/missing (returns []).
    Raises TypeError for any other type so pipeline.json errors surface early.
    """
    if val is None or val == []:
        return []
    if isinstance(val, str):
        return [t.strip() for t in val.split(",") if t.strip()]
    if isinstance(val, list):
        for t in val:
            if not isinstance(t, str):
                raise TypeError(
                    f"extra_allowedTools list elements must be strings, got {type(t).__name__}: {t!r}"
                )
        return [t.strip() for t in val if t.strip()]
    raise TypeError(f"extra_allowedTools must be a list or comma-separated string, got {type(val).__name__}")


def repo_pipeline_override_path(shipped: Path) -> Optional[Path]:
    """The consuming repository's own pipeline/pipeline.json, if it has one.

    The framework ships its pipeline at SUBMODULE_ROOT/pipeline/pipeline.json
    (the *shipped* file, passed in as `shipped`). A repository that installs
    this repo as a submodule keeps its own complete definition at
    {consuming repo root}/pipeline/pipeline.json -- outside the submodule, in
    the same tree that carries the symlinked standards/ and .claude/. Where
    it exists it replaces the shipped file entirely (PRODUCT.md, AS-1).
    AI_AGILE_ROOT is the consuming repo root (see SUBMODULE_ROOT's comment).

    Returns None when there is no replacement: no AI_AGILE_ROOT, no such
    file, or -- in source mode, where the consuming repo IS this repo -- when
    the candidate resolves to the shipped file itself. Replacement also
    applies only to the framework's own shipped file: a pipeline pointed at
    explicitly with --pipeline is taken exactly as given, since naming a file
    is already the operator saying which definition to run.
    """
    root = os.environ.get("AI_AGILE_ROOT")
    if not root:
        return None
    try:
        if not Path(shipped).resolve().is_relative_to(SUBMODULE_ROOT.resolve()):
            return None  # not the shipped pipeline; nothing it could replace
    except OSError:
        return None
    candidate = Path(root) / "pipeline" / "pipeline.json"
    if not candidate.is_file():
        return None
    try:
        if candidate.resolve() == Path(shipped).resolve():
            return None  # source mode: the override candidate IS the shipped file
    except OSError:
        return None
    return candidate


def _validate_pipeline_definition(raw: dict, schema_path: Path, source: Path) -> None:
    """Validate a repository's own pipeline definition against the live schema.

    Precedence is per file, not per flow (PRODUCT.md, AS-1): the repository's
    file is a complete definition validated on its own, never a fragment
    composed with the shipped one, so what is checked here is exactly what
    will be run.

    Fail-closed (STD-ARCH-014): a repository definition that does not validate
    stops the orchestrator with the specific violations named. Running on a
    half-understood definition -- or silently falling back to the shipped file
    -- is exactly the quiet wrong answer the standard exists to prevent.
    """
    try:
        import jsonschema  # imported here: only the override path needs it
    except ImportError:
        log.error(
            "pipeline override %s cannot be validated: jsonschema is not installed "
            "(pip install jsonschema) -- refusing to run on an unvalidated pipeline",
            source,
        )
        sys.exit(1)
    try:
        with open(schema_path) as f:
            schema = json.load(f)
    except (OSError, json.JSONDecodeError) as exc:
        log.error("cannot read pipeline schema at %s: %s", schema_path, exc)
        sys.exit(1)
    errors = sorted(
        jsonschema.Draft7Validator(schema).iter_errors(raw),
        key=lambda e: list(e.absolute_path),
    )
    if errors:
        log.error(
            "pipeline override %s is not a valid pipeline definition — cannot start:",
            source,
        )
        for err in errors:
            log.error("  - %s: %s", "/".join(str(p) for p in err.absolute_path), err.message)
        sys.exit(1)


def _steps_from_flows(raw: dict) -> list[AgentDef]:
    """Flatten pipeline.json's flows into the ordered step list the tick walks.

    Every step carries its flow's name, trigger membership and naming with it
    (AgentDef.flow*), so eligibility and every branch/PR name are answered from
    the declaration rather than from anything hardcoded here.
    """
    agents: list[AgentDef] = []
    entitlement_groups = raw.get("entitlement_groups") or {}
    for flow_name, flow in (raw["flows"] or {}).items():
        flow_trigger = flow.get("trigger") or {}
        flow_naming = dict(flow.get("naming") or {})
        _kind = flow_trigger.get("kind")
        _pr_ids = {pr["id"] for pr in flow_naming.get("pull_requests", [])}
        for entry in flow["steps"]:
            _git_ops = entry.get("git_ops") or {}
            _commits_to = _git_ops.get("commits_to")
            if _commits_to is not None and _commits_to not in _pr_ids:
                raise ValueError(
                    f"step {entry.get('agent')!r} in flow {flow_name!r} commits_to "
                    f"{_commits_to!r}, which names no pull request declared in that "
                    f"flow's naming.pull_requests ({sorted(_pr_ids)})"
                )
            if _commits_to is None and len(_pr_ids) > 1 and _git_ops.get("commit_after"):
                raise ValueError(
                    f"step {entry.get('agent')!r} in flow {flow_name!r} commits but "
                    f"declares no git_ops.commits_to, and the flow declares more than "
                    f"one pull request ({sorted(_pr_ids)})"
                )
            if _git_ops.get("mark_ready_on_complete"):
                log.warning(
                    "pipeline.json: agent %r uses deprecated git_ops.mark_ready_on_complete; "
                    "migrate to post_steps: [\"scripts/mark-pr-ready.sh\"]",
                    entry.get("agent", "<unknown>"),
                )
            _budgets = entry.get("budgets") or {}
            agents.append(AgentDef(
                agent=entry["agent"],
                phase=entry["phase"],
                # A step's object kind is the flow's: the flow says what kind
                # of work it is, so the step never restates it.
                objects=[_kind] if _kind else [],
                trigger=entry["trigger"],
                dependencies=entry.get("dependencies", []),
                human_gate_after=entry.get("human_gate_after", False),
                human_gate_label=entry.get("human_gate_label"),
                description=entry["description"],
                step_type=entry.get("type", "agent"),
                script_path=entry.get("script"),
                max_retries=int(entry.get("max_retries", 0)),
                session_scope=entry.get("session", {}).get("scope", "per_issue"),
                session_id_pattern=entry.get("session", {}).get("id_pattern"),
                session_resume=bool(entry.get("session", {}).get("resume", True)),
                post_steps=list(entry.get("post_steps", [])),
                review_gate=bool(entry.get("review_gate", False)),
                commit_after=bool(_git_ops.get("commit_after", False)),
                resolve_pr_number=bool(entry.get("resolve_pr_number", False)),
                flow=flow_name,
                flow_route_budget=int(flow.get("route_budget", 10)),
                flow_naming=flow_naming,
                flow_labels=list(flow_trigger.get("labels") or []),
                flow_classifications=list(flow_trigger.get("classification") or []),
                flow_schedule=flow_trigger.get("schedule"),
                flow_schedule_timezone=flow_trigger.get("timezone", ""),
                flow_event=flow_trigger.get("event") or None,
                commits_to=_commits_to,
                unit=entry.get("unit", "item"),
                exclude_classifications=list(entry.get("exclude_classifications", [])),
                exclude_labels=list(entry.get("exclude_labels", [])),
                review_loop=entry.get("review_loop"),
                outcome_policy=entry.get("outcome_policy"),
                # A script step's wall-clock budget is budgets.max_wall_seconds,
                # the same field an agent step uses (the schema: "for every step,
                # agent or script"). A script declaring none keeps the script
                # default rather than the much longer agent default.
                script_timeout_seconds=int(
                    _budgets.get("max_wall_seconds") or SCRIPT_TIMEOUT_SECONDS
                ),
                self_gates=bool(entry.get("self_gates", False)),
                extra_allowedTools=_allowed_tools_from_entry(entry, entitlement_groups),
                denied_tools=list(dict.fromkeys(
                    _denied_tools_from_entry(entry, entitlement_groups)
                    + _deny_patterns_for_path_rules(entry.get("path_rules") or [])
                )),
                model=entry.get("model"),
                max_turns=_budgets.get("max_turns"),
                max_wall_seconds=_budgets.get("max_wall_seconds"),
                expected_effect=dict(entry.get("expected_effect") or {}),
                allowed_labels=dict(entry.get("allowed_labels") or {}),
                stop_on_level=int(entry.get("stopOnLevel", 1)),
                epic_integration_after=bool(entry.get("epic_integration_after", False)),
                skip_if=entry.get("skip_if") or None,
                outcomes=list(entry.get("outcomes") or []),
                parameters={
                    **((raw.get("defaults") or {}).get("parameters") or {}),
                    **(entry.get("parameters") or {}),
                },
                path_rules=list(entry.get("path_rules") or []),
            ))
    return agents


def load_pipeline(path: Path) -> tuple[list[AgentDef], list[str]]:
    """Parse pipeline.json once and return (agents, default_extra_tools).

    The file declares flows, not a flow (PRODUCT.md, "The pipeline defines
    flows, not a flow"): every step lives inside a named flow, and the list
    returned here is those flows' steps flattened in declaration order.

    A consuming repository's own pipeline/pipeline.json, when present, is the
    complete definition used instead of the shipped file -- precedence is per
    file, not per flow (PRODUCT.md, AS-1). Nothing is merged: its presence
    means it decides everything, its absence means the shipped default
    decides everything. It is validated against the live schema on its own
    before use.

    default_extra_tools comes from defaults.extra_allowedTools plus
    defaults.allow_groups resolved against entitlement_groups (issue #523),
    and is prepended to every agent's own extra_allowedTools at invocation
    time.
    """
    try:
        override_path = repo_pipeline_override_path(Path(path))
        if override_path is not None:
            with open(override_path) as f:
                raw = json.load(f)
            _validate_pipeline_definition(
                raw, Path(__file__).parent / "schemas" / "pipeline.schema.json",
                override_path,
            )
            log.info(
                "pipeline: using repository definition %s in full, in place of "
                "shipped %s (flows: %s)",
                override_path, path,
                ", ".join(sorted((raw.get("flows") or {}).keys())) or "none",
            )
        else:
            with open(path) as f:
                raw = json.load(f)

        agents = _steps_from_flows(raw)

        _entitlement_groups = raw.get("entitlement_groups") or {}
        _defaults = raw.get("defaults", {})

        default_extra_tools: list[str] = list(dict.fromkeys(
            _coerce_tools(_defaults.get("extra_allowedTools"))
            + _resolve_pattern_groups(
                _defaults.get("allow_groups"), _entitlement_groups, "defaults.allow_groups"
            )
        ))

        _default_denied: list[str] = list(dict.fromkeys(
            _coerce_tools(_defaults.get("deniedTools"))
            + _resolve_pattern_groups(
                _defaults.get("deny_groups"), _entitlement_groups, "defaults.deny_groups"
            )
            + _deny_patterns_for_path_rules(_defaults.get("path_rules") or [])
        ))
        for _agent in agents:
            _agent.denied_tools = list(dict.fromkeys(
                _default_denied + _agent.denied_tools
            ))

        _defaults_path_rules: list = list(_defaults.get("path_rules") or [])
        if _defaults_path_rules:
            for _agent in agents:
                _step_globs = {
                    r["glob"] for r in _agent.path_rules
                    if isinstance(r, dict) and "glob" in r
                }
                _agent.path_rules = _agent.path_rules + [
                    r for r in _defaults_path_rules
                    if isinstance(r, dict) and r.get("glob") not in _step_globs
                ]

        # Scripts the orchestrator runs around every agent invocation. Declared
        # here rather than named in this module because the pipeline describes
        # itself (STD-ARCH-035): a new lifecycle step is added by writing a
        # script and listing it, with no change to the orchestrator.
        #
        # Agent steps only. A script step is a process step in its own right --
        # it is not wrapped, and it is never handed a scratch directory, so an
        # "after" hook for one would tear down something it never received.
        _lifecycle = raw.get("defaults", {}).get("agent_lifecycle", {}) or {}
        _before = list(_lifecycle.get("before", []))
        _after = list(_lifecycle.get("after", []))
        for _agent in agents:
            if _agent.step_type == "agent":
                _agent.lifecycle_before = list(_before)
                _agent.lifecycle_after = list(_after)

        _default_schedule_tz = _defaults.get("schedule_timezone", "UTC")
        for _agent in agents:
            if _agent.flow_schedule is not None and not _agent.flow_schedule_timezone:
                _agent.flow_schedule_timezone = _default_schedule_tz

        # AS-1: pipeline.json's budgets is the sole source for these three
        # values -- they used to be hardcoded module constants. Mutating the
        # globals here (rather than threading a return value through every
        # caller) keeps every existing reference to DEFAULT_MAX_TURNS /
        # AGENT_TIMEOUT_SECONDS / MAX_LAUNCHES_PER_TICK unchanged; only their
        # source of truth moves.
        global DEFAULT_MAX_TURNS, AGENT_TIMEOUT_SECONDS, MAX_LAUNCHES_PER_TICK
        _budgets = raw["budgets"]
        DEFAULT_MAX_TURNS = int(_budgets["max_turns"])
        AGENT_TIMEOUT_SECONDS = int(_budgets["max_wall_seconds"])
        MAX_LAUNCHES_PER_TICK = int(_budgets.get("max_launches_per_tick", MAX_LAUNCHES_PER_TICK))

        return agents, default_extra_tools
    except (KeyError, TypeError, ValueError, OSError, json.JSONDecodeError) as exc:
        log.error("pipeline.json is malformed — cannot start: %s", exc)
        sys.exit(1)


# ---------------------------------------------------------------------------
# Flow naming (issue #406) -- a flow's branches and pull requests are declared
# in pipeline.json as token patterns and resolved here. Nothing in this module
# builds a branch name from parts; a flow that declares no naming has no
# branch, and every caller handles that (None) rather than inventing one.
# ---------------------------------------------------------------------------

_NAMING_TOKEN_RE = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")

PARENT_ISSUE_LABEL_PREFIX = "parent-issue:"


def _parent_issue_number(work_item: "WorkItem") -> Optional[int]:
    """The parent this item was decomposed from, per its parent-issue:{N} label."""
    for lbl in work_item.labels:
        if lbl.startswith(PARENT_ISSUE_LABEL_PREFIX):
            try:
                return int(lbl[len(PARENT_ISSUE_LABEL_PREFIX):].strip())
            except ValueError:
                continue
    return None


def resolve_naming_pattern(pattern: str, work_item: "WorkItem") -> str:
    """Resolve a naming token pattern (e.g. 'issue-{number}') for a work item.

    Tokens: {number} (the work item's own number) and {parent_number} (the
    number in its parent-issue:{N} label). An unknown token, or
    {parent_number} on an item with no parent, is a declaration error and
    raises -- a half-resolved branch name would silently point somewhere
    wrong (STD-ARCH-014, fail loud).
    """
    tokens: dict[str, object] = {"number": work_item.number}
    _parent = _parent_issue_number(work_item)
    if _parent is not None:
        tokens["parent_number"] = _parent

    def _sub(m: "re.Match") -> str:
        name = m.group(1)
        if name not in tokens:
            raise ValueError(
                f"naming pattern {pattern!r} uses unknown token {{{name}}} "
                f"(available: {', '.join(sorted(tokens))})"
            )
        return str(tokens[name])

    return _NAMING_TOKEN_RE.sub(_sub, pattern)


def flow_primary_branch(agent_def: "AgentDef", work_item: "WorkItem") -> Optional[str]:
    """This step's flow's primary branch for this item, or None when the flow
    declares no naming (a flow whose steps never commit has no branch)."""
    pattern = (agent_def.flow_naming or {}).get("branch")
    if not pattern:
        return None
    return resolve_naming_pattern(pattern, work_item)


def flow_base_branch(agent_def: "AgentDef", work_item: "WorkItem") -> Optional[str]:
    """The branch this flow's primary branch is created from, when declared.

    None means "the repository's default branch" -- the caller's fallback,
    which the schema also mandates when the computed base does not exist.

    When the pattern references {parent_number} but the item has no parent
    (no parent-issue:{N} label), returns None so standalone issues continue
    to branch from the repository default branch.
    """
    pattern = (agent_def.flow_naming or {}).get("base")
    if not pattern:
        return None
    if "{parent_number}" in pattern and _parent_issue_number(work_item) is None:
        return None
    return resolve_naming_pattern(pattern, work_item)


def _flow_pull_request(agent_def: "AgentDef", pr_id: str) -> Optional[dict]:
    for pr in (agent_def.flow_naming or {}).get("pull_requests", []):
        if pr.get("id") == pr_id:
            return pr
    return None


def step_branch(agent_def: "AgentDef", work_item: "WorkItem") -> Optional[str]:
    """The branch this step commits to / operates on for this item.

    The flow's naming.pull_requests entry named by git_ops.commits_to when the
    step declares one, otherwise the flow's primary branch. None when the flow
    declares no naming.
    """
    if agent_def.commits_to:
        pr = _flow_pull_request(agent_def, agent_def.commits_to)
        if pr is None:
            raise ValueError(
                f"step {agent_def.agent!r} commits_to {agent_def.commits_to!r}, "
                f"which names no pull request in flow {agent_def.flow!r}"
            )
        return resolve_naming_pattern(pr["branch"], work_item)
    return flow_primary_branch(agent_def, work_item)


# ---------------------------------------------------------------------------
# A trigger that looks outward (issue #406) -- "every child of this item is
# closed", and its mirror "while at least one child is open". Both read the
# same fact about an item's children (the issues labelled parent-issue:{N}),
# and both are evaluated as ordinary step eligibility, so any step in any flow
# can declare either without a line of new orchestrator code.
# ---------------------------------------------------------------------------

# Children fetched this tick, keyed by parent issue number. A tick evaluates
# many steps against the same item; without this each one would re-ask GitHub
# for the same list. Cleared per work item as the tick reaches it, so a step
# that closes a child does not leave a later step reading a stale answer.
_CHILDREN_CACHE: dict[int, list] = {}


def _invalidate_children_cache(issue_number: Optional[int] = None) -> None:
    if issue_number is None:
        _CHILDREN_CACHE.clear()
    else:
        _CHILDREN_CACHE.pop(issue_number, None)


def find_child_items(gh: "GitHubClient", issue_number: int) -> list:
    """State of every issue carrying this item's parent-issue:{N} label.

    Returns a list of {"number": N, "state": "open"|"closed"} dicts, oldest
    first. Returns an empty list on any API error, so a trigger that reads it
    simply finds the condition unmet rather than acting on a half-answer.
    PRs are excluded (they carry pull_request in the API response).
    """
    if issue_number in _CHILDREN_CACHE:
        return _CHILDREN_CACHE[issue_number]
    label = f"{PARENT_ISSUE_LABEL_PREFIX}{issue_number}"
    results: list = []
    page = 1
    try:
        while True:
            data = gh._get(
                f"/repos/{gh.repo}/issues",
                params={"labels": label, "state": "all", "per_page": 100, "page": page},
            )
            if not data:
                break
            for item in data:
                if "pull_request" not in item:
                    results.append({"number": item["number"], "state": item["state"]})
            if len(data) < 100:
                break
            page += 1
    except Exception as exc:
        log.warning("could not fetch children for #%d: %s", issue_number, exc)
        return []
    _CHILDREN_CACHE[issue_number] = results
    return results


def _open_children(children: list) -> list:
    return [c for c in children if str(c.get("state", "")).lower() == "open"]


def children_condition_met(condition: str, children: list) -> bool:
    """Whether a trigger.children condition holds for this item's children.

    all_closed -- there is at least one child and every one of them is closed.
      An item with no children has nothing to have finished, so the condition
      is not met (this is what kept the old epic sweep from closing a
      childless epic, preserved here as declared behaviour).
    any_open  -- at least one child is still open.
    """
    if condition == "all_closed":
        return bool(children) and not _open_children(children)
    if condition == "any_open":
        return bool(_open_children(children))
    raise ValueError(f"unknown trigger.children condition: {condition!r}")


def _step_reads_children(agent_def: "AgentDef") -> Optional[str]:
    """The trigger.children condition this step declares, if any."""
    return (agent_def.trigger or {}).get("children")


def select_sub_item(children: list) -> Optional[int]:
    """Which open child this invocation of a sub_item step is for.

    Lowest open child number first: deterministic, so a run is reproducible
    and the pieces are addressed in the order they were raised.
    """
    open_children = _open_children(children)
    if not open_children:
        return None
    return min(int(c["number"]) for c in open_children)


def _flow_context_env(
    agent_def: "AgentDef",
    work_item: "WorkItem",
    *,
    sub_item_number: Optional[int] = None,
    children: Optional[list] = None,
) -> dict[str, str]:
    """The flow-derived context every step is told about its own situation.

    A step learns its situation only from what it is told (PRODUCT.md): the
    flow it is running in, the branch and pull-request shape that flow
    declares, the piece of work this invocation is for, and -- for a step
    whose trigger reads the item's children -- what those children are. No
    step derives any of this for itself.
    """
    env: dict[str, str] = {
        "AI_AGILE_FLOW": agent_def.flow,
        "AI_AGILE_STEP": agent_def.agent,
    }
    if work_item.kind == "issue":
        _branch = step_branch(agent_def, work_item)
        if _branch:
            env["BRANCH"] = _branch
        _base = flow_base_branch(agent_def, work_item)
        if _base:
            env["BASE_BRANCH"] = _base
    _closes = step_pr_closes_issue(agent_def)
    if _closes is not None:
        env["PR_CLOSES_ISSUE"] = "true" if _closes else "false"
    if sub_item_number is not None:
        env["SUB_ITEM_NUMBER"] = str(sub_item_number)
    if children is not None:
        env["AI_AGILE_CHILDREN_TOTAL"] = str(len(children))
        env["AI_AGILE_CHILDREN_OPEN"] = str(
            sum(1 for c in children if str(c.get("state", "")).lower() == "open")
        )
    return env


def step_pr_closes_issue(agent_def: "AgentDef") -> Optional[bool]:
    """Whether the pull request this step operates on carries a Closes trailer.

    None when the step names no pull request (the flow declares no naming, or
    the step declares no commits_to) -- the caller decides what that means.
    """
    if not agent_def.commits_to:
        return None
    pr = _flow_pull_request(agent_def, agent_def.commits_to)
    if pr is None:
        return None
    return bool(pr.get("closes_issue", True))


def pipeline_by_name(agents: list[AgentDef]) -> dict[str, AgentDef]:
    return {a.agent: a for a in agents}


def _work_item_components(work_item: WorkItem) -> frozenset[str]:
    """The `component:` labels a work item carries.

    Empty means untagged -- PRODUCT.md: an untagged item claims everything.
    """
    return frozenset(lbl for lbl in work_item.labels if lbl.startswith(COMPONENT_LABEL_PREFIX))


def _is_in_flight(work_item: WorkItem) -> bool:
    """True if the item carries any agent's :wip status label."""
    return any(lbl.endswith(f":{STATUS_WIP}") for lbl in work_item.labels)


def _seed_component_claims(work_items: list[WorkItem]) -> ComponentClaims:
    """Settled component-claim state at headless tick start.

    Every item already carrying some agent's :wip label (left running by a
    prior tick) has its components claimed, so this tick's eligibility checks
    account for them from the first item evaluated.
    """
    claims = ComponentClaims()
    for wi in work_items:
        if _is_in_flight(wi):
            comps = _work_item_components(wi)
            reason = "in-flight :wip, no component: label" if not comps else "in-flight :wip"
            claims.claim(comps, claimant=(wi.number, reason))
    return claims


def _fresh_component_claims(gh: "GitHubClient", exclude_number: int) -> ComponentClaims:
    """Interactive mode: read every OTHER in-flight item's component labels
    fresh from GitHub.

    Interactive is genuinely several unserialised processes (PRODUCT.md, "A
    component label lets unrelated work run at once") -- a settled in-memory
    snapshot from this process's own tick start could miss a sibling
    `/maos-{agent}` invocation that started after that snapshot was taken, so
    this reads the current label state directly instead of trusting it.

    Fail-closed (STD-ARCH-014, MI-7 pattern): an API error refuses every
    claim (claims_everything=True) rather than silently proceeding as if
    nothing were in flight, since the latter could commit two runs onto the
    same component. The caller sees "no claim available" and the item is
    simply re-checked next time.
    """
    claims = ComponentClaims()
    try:
        items = gh.list_open_issues(kind="all")
    except Exception as exc:
        log.warning(
            "could not fetch fresh component claims (%s) — refusing to claim "
            "(fail-closed)", exc,
        )
        claims.claims_everything = True
        return claims
    for item in items:
        if item.number == exclude_number:
            continue
        if _is_in_flight(item):
            comps = _work_item_components(item)
            reason = "in-flight :wip, no component: label" if not comps else "in-flight :wip"
            claims.claim(comps, claimant=(item.number, reason))
    return claims


# ---------------------------------------------------------------------------
# GitHub helpers
# ---------------------------------------------------------------------------

class GitHubClient:
    # HTTP retry configuration. Honoured for transient errors:
    # 429 (rate limit), 502/503/504 (transient server), and connection
    # errors. Retry-After header is honoured when present.
    _REQUEST_TIMEOUT_SECONDS = 30
    _MAX_RETRIES = 4
    _RETRYABLE_STATUSES = {429, 500, 502, 503, 504}

    def __init__(self, repo: str, token: str):
        self.repo = repo
        self.token = token
        self.base = "https://api.github.com"
        self.session = requests.Session()
        self.session.headers.update({
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        })

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        json_body: dict | None = None,
    ) -> requests.Response:
        """Issue an HTTP request with timeout and retry-with-backoff.

        Retries on 429 / 5xx (transient) and connection errors with
        delays of 2s, 4s, 8s, 16s. Honours `Retry-After` on 429. After
        the final attempt, raises the underlying error.
        """
        url = f"{self.base}{path}"
        last_exc: Exception | None = None
        for attempt in range(self._MAX_RETRIES + 1):
            try:
                r = self.session.request(
                    method,
                    url,
                    params=params,
                    json=json_body,
                    timeout=self._REQUEST_TIMEOUT_SECONDS,
                )
            except (requests.ConnectionError, requests.Timeout) as exc:
                last_exc = exc
                if attempt == self._MAX_RETRIES:
                    raise
                delay = 2 ** (attempt + 1)
                log.warning(
                    "  HTTP %s %s — connection error (%s); retrying in %ds (attempt %d/%d)",
                    method, path, exc, delay, attempt + 1, self._MAX_RETRIES,
                )
                time.sleep(delay)
                continue

            # Non-retryable success or non-retryable error → return.
            if r.status_code not in self._RETRYABLE_STATUSES:
                return r

            # Retryable status. Honour Retry-After if provided.
            if attempt == self._MAX_RETRIES:
                return r  # caller will raise_for_status

            retry_after = r.headers.get("Retry-After")
            if retry_after and retry_after.isdigit():
                delay = min(int(retry_after), 60)  # cap at 60s per attempt
            else:
                delay = 2 ** (attempt + 1)
            log.warning(
                "  HTTP %s %s — %d; retrying in %ds (attempt %d/%d)",
                method, path, r.status_code, delay, attempt + 1, self._MAX_RETRIES,
            )
            time.sleep(delay)

        # Defensive: should not reach here.
        if last_exc:
            raise last_exc
        raise RuntimeError("retry loop exited without a response")

    def _get(self, path: str, params: dict = None) -> dict | list:
        r = self._request("GET", path, params=params)
        r.raise_for_status()
        return r.json()

    def _post(self, path: str, body: dict) -> dict:
        r = self._request("POST", path, json_body=body)
        r.raise_for_status()
        return r.json()

    def _delete(self, path: str) -> None:
        r = self._request("DELETE", path)
        if r.status_code not in (200, 204):
            r.raise_for_status()

    def get_issue_labels(self, number: int) -> set[str]:
        data = self._get(f"/repos/{self.repo}/issues/{number}/labels")
        return {lbl["name"] for lbl in data}

    def get_pr_reviews(self, pr_number: int) -> list:
        return self._get(f"/repos/{self.repo}/pulls/{pr_number}/reviews")

    def add_label(self, number: int, label: str) -> None:
        self._ensure_label_exists(label)
        self._post(f"/repos/{self.repo}/issues/{number}/labels", {"labels": [label]})

    def remove_label(self, number: int, label: str) -> None:
        try:
            self._delete(f"/repos/{self.repo}/issues/{number}/labels/{requests.utils.quote(label, safe='')}")
        except requests.HTTPError as e:
            if e.response.status_code == 404:
                pass  # label wasn't on the issue
            else:
                raise

    def transition_label(self, number: int, agent: str, from_status: str, to_status: str) -> None:
        """Remove agent:from_status and add agent:to_status atomically."""
        old = f"{agent}:{from_status}"
        new = f"{agent}:{to_status}"
        self.remove_label(number, old)
        self.add_label(number, new)

    def list_open_issues(self, kind: str = "all") -> list[WorkItem]:
        """Return open issues and/or PRs. kind: 'issues', 'prs', or 'all'."""
        items = []

        if kind in ("issues", "all"):
            page = 1
            while True:
                data = self._get(
                    f"/repos/{self.repo}/issues",
                    params={"state": "open", "per_page": 100, "page": page}
                )
                if not data:
                    break
                for item in data:
                    if "pull_request" not in item:
                        items.append(WorkItem(
                            number=item["number"],
                            kind="issue",
                            title=item["title"],
                            labels={lbl["name"] for lbl in item["labels"]},
                            url=item["html_url"],
                            is_closed=item["state"] == "closed",
                        ))
                page += 1

        if kind in ("prs", "all"):
            page = 1
            while True:
                data = self._get(
                    f"/repos/{self.repo}/pulls",
                    params={"state": "open", "per_page": 100, "page": page}
                )
                if not data:
                    break
                for item in data:
                    items.append(WorkItem(
                        number=item["number"],
                        kind="pr",
                        title=item["title"],
                        labels={lbl["name"] for lbl in item["labels"]},
                        url=item["html_url"],
                        is_merged=item.get("merged", False),
                    ))
                page += 1

        return items

    def _ensure_label_exists(self, label: str) -> None:
        """Create the label if it doesn't exist, with an appropriate colour."""
        try:
            self._get(f"/repos/{self.repo}/labels/{requests.utils.quote(label, safe='')}")
        except requests.HTTPError as e:
            # e.response can be None if the failure was connection-level
            # rather than HTTP; in that case re-raise rather than silently
            # treating it as 404.
            if e.response is None or e.response.status_code != 404:
                raise
            # Standalone labels (no colon) use their declared colour; suffix-based
            # labels derive colour from the status name after the last colon.
            if label in STANDALONE_LABEL_COLOURS:
                colour = STANDALONE_LABEL_COLOURS[label]
            else:
                suffix = label.split(":")[-1] if ":" in label else "complete"
                colour = LABEL_COLOURS.get(suffix, "EDEDED")
            try:
                self._post(f"/repos/{self.repo}/labels", {
                    "name": label,
                    "color": colour,
                    "description": f"Orchestrator: {label}",
                })
                log.debug("Created label: %s", label)
            except requests.HTTPError as create_err:
                # Race condition — another process created it first
                if create_err.response is not None and create_err.response.status_code == 422:
                    pass
                else:
                    raise

    def post_comment(self, number: int, body: str) -> None:
        self._post(f"/repos/{self.repo}/issues/{number}/comments", {"body": body})
        # The comment list for this item is now out of date. Dropping it here
        # rather than only between ticks means a cached read can never answer
        # with a list that predates a comment this run has already posted.
        # Same key the read uses -- see _TICK_COMMENTS.
        _TICK_COMMENTS.pop(_tick_comment_key(self.repo, number), None)

    def create_issue(self, title: str, body: str, labels: Optional[list] = None) -> int:
        """Raise a new work item and return its number.

        The orchestrator is the only writer (PRODUCT.md, "What a step must
        never do"): a step returns what it produced, and this is the
        orchestrator writing it. The body it is given already carries the
        provenance stamp naming the step and flow that produced it.
        """
        payload: dict = {"title": title, "body": body}
        if labels:
            payload["labels"] = list(labels)
        data = self._post(f"/repos/{self.repo}/issues", payload)
        return int(data["number"])

    def list_comment_bodies(self, number: int) -> list[str]:
        """Return every comment body on an issue or PR, oldest first, paginated."""
        bodies: list[str] = []
        page = 1
        while True:
            data = self._get(
                f"/repos/{self.repo}/issues/{number}/comments",
                params={"per_page": 100, "page": page},
            )
            if not data:
                break
            bodies.extend(c.get("body") or "" for c in data)
            page += 1
        return bodies

    def get_body(self, number: int) -> str:
        """Return the current body text of an issue or PR.

        A PR is an issue as far as this endpoint is concerned (same as
        post_comment above), so one method covers both. Never None -- an
        issue/PR with no body returns "".
        """
        data = self._get(f"/repos/{self.repo}/issues/{number}")
        return data.get("body") or ""

    def update_body(self, number: int, body: str, title: Optional[str] = None) -> None:
        """Replace an issue's or PR's body, and optionally its title.

        Full replace only -- callers that need a partial update (issue #401's
        section-scoped todos patch) read the current body via get_body,
        compute the new full body themselves, and pass that here.
        """
        payload: dict = {"body": body}
        if title is not None:
            payload["title"] = title
        r = self._request("PATCH", f"/repos/{self.repo}/issues/{number}", json_body=payload)
        r.raise_for_status()

    def close_issue(self, number: int) -> None:
        r = self._request(
            "PATCH",
            f"/repos/{self.repo}/issues/{number}",
            json_body={"state": "closed", "state_reason": "completed"},
        )
        r.raise_for_status()

    def mark_pr_ready(self, pr_number: int) -> None:
        """Convert a draft PR to ready-for-review. Safe to call if already ready (GitHub returns 200)."""
        r = self._request("PATCH", f"/repos/{self.repo}/pulls/{pr_number}",
                          json_body={"draft": False})
        r.raise_for_status()

    def find_pr_by_branch(self, branch: str) -> Optional[int]:
        """Return the number of the first open PR whose head is *branch*, or None."""
        owner = self.repo.split("/")[0]
        data = self._get(
            f"/repos/{self.repo}/pulls",
            params={"head": f"{owner}:{branch}", "state": "open", "per_page": 1},
        )
        return data[0]["number"] if data else None

    def find_pr_by_label(self, label: str) -> Optional[int]:
        """Return the number of the first open PR that has *label*, or None.

        Uses the issues API (which includes PRs) since the pulls API does not
        support label filtering directly.
        """
        data = self._get(
            f"/repos/{self.repo}/issues",
            params={"labels": label, "state": "open", "per_page": 100},
        )
        for item in data:
            if "pull_request" in item:
                return item["number"]
        return None

    def _put(self, path: str, body: dict) -> requests.Response:
        """Issue a PUT request; returns the raw response so callers can inspect 409."""
        return self._request("PUT", path, json_body=body)


# ---------------------------------------------------------------------------
# Audit event emission (stdout JSON lines)
# ---------------------------------------------------------------------------

def _make_audit_event(
    session_id: str,
    event: str,
    repo: str,
    work_item: Optional[WorkItem] = None,
    agent: Optional[str] = None,
    outcome_status: str = "ok",
    outcome_detail: Optional[str] = None,
    duration_ms: Optional[int] = None,
) -> dict:
    """Build one audit event per the schema in docs/product/orchestrator/PRODUCT.md, MI-6 'The shape of one record'."""
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    obj: Optional[dict] = None
    if work_item is not None:
        obj = {"kind": work_item.kind, "id": work_item.number, "repo": repo}
    return {
        "ts": ts,
        "event": event,
        "session_id": session_id,
        "issue": obj["id"] if obj and obj.get("kind") == "issue" else None,
        "status": outcome_status,
        "detail": outcome_detail,
        "object": obj,
        "agent": agent,
        "actor": {
            "kind": "orchestrator",
            "id": "github-actions" if _HEADLESS else "interactive",
            "human": None if _HEADLESS else True,
        },
        "ref": None,
        "duration_ms": duration_ms,
    }


def _emit_audit_event(event: dict) -> None:
    """Print one audit event as a compact JSON line to stdout."""
    try:
        print(json.dumps(event, separators=(",", ":")), flush=True)
    except Exception as exc:
        log.warning("could not emit audit event: %s", exc)


# ---------------------------------------------------------------------------
# Per-cycle metrics capture
# ---------------------------------------------------------------------------

METRICS_BRANCH = "ai-agile/metrics"
METRICS_RECORDS_FILE = "records.jsonl"
METRICS_SCHEMA_FILE = "schema.json"

# Required-minimum JSON Schema for metrics records, loaded from its own file
# (pipeline/schemas/metrics.schema.json) rather than kept as an inline dict,
# matching pr-review.schema.json/standards.schema.json's pattern -- the
# schema file is the single source of truth, both for what gets published to
# ai-agile/metrics as schema.json and for any future human-readable
# reference generated from it. additionalProperties: true ensures future CLI
# fields are not rejected. Null is accepted for every AI-specific field so
# scripted-step records (which set those fields to null) pass validation
# without a separate schema.
METRICS_SCHEMA: dict = json.loads(
    (Path(__file__).parent / "schemas" / "metrics.schema.json").read_text()
)

# Fields from system/init and result events that are explicitly mapped to
# canonical names — excluded from the "extra" pass-through so they don't
# appear twice in the record.
_INIT_ENVELOPE: frozenset = frozenset({
    "type", "subtype", "session_id", "model", "cwd",
    "permissionMode", "tools", "mcp_servers",
})
_RESULT_ENVELOPE: frozenset = frozenset({
    "type", "subtype", "is_error", "duration_ms", "duration_api_ms",
    "num_turns", "usage", "total_cost_usd", "result", "session_id", "cost_usd",
})


def _build_agent_metrics(
    agent_def: "AgentDef",
    work_item: "WorkItem",
    result: "AgentRunResult",
    timestamp_start: str,
    timestamp_end: str,
    cycle_id: str,
    *,
    is_error_override: Optional[bool] = None,
) -> dict:
    """Build a complete per-cycle metrics record from a completed agent run.

    Extra fields from system/init and result events (beyond the PRD-enumerated
    minimum) are included at their original CLI names so no field is silently
    dropped. Known canonical fields override any same-named extra field.

    Stays inline per ADR-002 (STD-ARCH-035 exception): takes AgentDef/
    WorkItem/AgentRunResult directly and calls other orchestrator-internal
    functions, unlike todos_patch.py's clean pure-function extraction.
    """
    init = result.init_event or {}
    result_ev = result.result_event or {}
    usage = result_ev.get("usage") or {}
    server_tool_use = usage.get("server_tool_use") or {}

    # Pass through any extra fields from both events that are not already
    # captured by the canonical mapping, preserving their original names.
    extra: dict = {}
    for k, v in init.items():
        if k not in _INIT_ENVELOPE:
            extra[k] = v
    for k, v in result_ev.items():
        if k not in _RESULT_ENVELOPE:
            extra[k] = v

    tools = init.get("tools", [])
    tools_str: Optional[str] = None
    if isinstance(tools, list) and tools:
        tools_str = ",".join(
            t.get("name", str(t)) if isinstance(t, dict) else str(t)
            for t in tools
        )

    mcps = init.get("mcp_servers", [])
    mcp_str: Optional[str] = None
    if isinstance(mcps, list) and mcps:
        mcp_str = ",".join(
            f"{m.get('name', '?')}:{m.get('status', '?')}"
            for m in mcps
            if isinstance(m, dict)
        )

    try:
        _ts = timestamp_start.rstrip("Z") + "+00:00"
        _te = timestamp_end.rstrip("Z") + "+00:00"
        _dur = (datetime.fromisoformat(_te) - datetime.fromisoformat(_ts)).total_seconds()
        duration_ms = max(0, int(_dur * 1000))
    except (ValueError, AttributeError):
        duration_ms = int(result_ev.get("duration_ms") or 0)

    github_issue_number: Optional[int] = work_item.number if work_item.kind == "issue" else None
    pr_id: Optional[int] = work_item.number if work_item.kind == "pr" else None
    branch_id: Optional[str] = (
        step_branch(agent_def, work_item) if work_item.kind == "issue" else None
    )

    is_error = (
        is_error_override
        if is_error_override is not None
        else result_ev.get("is_error")
    )

    known: dict = {
        "timestamp_start": timestamp_start,
        "timestamp_end": timestamp_end,
        "github_issue_number": github_issue_number,
        "agent_id": agent_def.agent,
        "flow": agent_def.flow,
        "branch_id": branch_id,
        "pr_id": pr_id,
        "cycle_id": cycle_id,
        "session_id": init.get("session_id"),
        "model": init.get("model"),
        "cwd": init.get("cwd"),
        "permission_mode": init.get("permissionMode"),
        "tools_available": tools_str,
        "mcp_servers": mcp_str,
        "subtype": result_ev.get("subtype"),
        "is_error": is_error,
        "duration_ms": duration_ms,
        "duration_api_ms": int(result_ev.get("duration_api_ms") or 0),
        "num_turns": int(result_ev.get("num_turns") or 0),
        "input_tokens": int(usage.get("input_tokens") or 0),
        "output_tokens": int(usage.get("output_tokens") or 0),
        "cache_creation_input_tokens": int(usage.get("cache_creation_input_tokens") or 0),
        "cache_read_input_tokens": int(usage.get("cache_read_input_tokens") or 0),
        "web_search_requests": int(server_tool_use.get("web_search_requests") or 0),
        "service_tier": usage.get("service_tier"),
        "total_cost_usd": float(result_ev.get("total_cost_usd") or 0),
        "retry_count": result.retry_count,
        "retry_errors": list(result.retry_errors),
        "classification": get_work_item_classification(work_item),
    }

    # Known canonical fields override any same-named extra fields.
    return {**extra, **known}


def _build_scripted_metrics(
    agent_def: "AgentDef",
    work_item: "WorkItem",
    is_error: bool,
    timestamp_start: str,
    timestamp_end: str,
    cycle_id: str,
) -> dict:
    """Build a metrics record for a scripted (non-AI) pipeline step.

    AI-specific fields are set to their zero values (null/0/[]) as required
    by the PRD so every pipeline step leaves exactly one record regardless
    of step type. The zero-value block signals 'deterministic step' without
    a missing or broken record.
    """
    try:
        _ts = timestamp_start.rstrip("Z") + "+00:00"
        _te = timestamp_end.rstrip("Z") + "+00:00"
        _dur = (datetime.fromisoformat(_te) - datetime.fromisoformat(_ts)).total_seconds()
        duration_ms = max(0, int(_dur * 1000))
    except (ValueError, AttributeError):
        duration_ms = 0

    github_issue_number: Optional[int] = work_item.number if work_item.kind == "issue" else None
    pr_id: Optional[int] = work_item.number if work_item.kind == "pr" else None
    branch_id: Optional[str] = (
        step_branch(agent_def, work_item) if work_item.kind == "issue" else None
    )

    return {
        "timestamp_start": timestamp_start,
        "timestamp_end": timestamp_end,
        "github_issue_number": github_issue_number,
        "agent_id": agent_def.agent,
        "flow": agent_def.flow,
        "branch_id": branch_id,
        "pr_id": pr_id,
        "cycle_id": cycle_id,
        "session_id": None,
        "model": None,
        "cwd": None,
        "permission_mode": None,
        "tools_available": None,
        "mcp_servers": None,
        "subtype": "script",
        "is_error": is_error,
        "duration_ms": duration_ms,
        "duration_api_ms": 0,
        "num_turns": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 0,
        "web_search_requests": 0,
        "service_tier": None,
        "total_cost_usd": 0,
        "retry_count": 0,
        "retry_errors": [],
        "classification": get_work_item_classification(work_item),
    }


def _build_step_metrics(
    agent_def: "AgentDef",
    work_item: "WorkItem",
    result: "AgentRunResult",
    timestamp_start: str,
    timestamp_end: str,
    cycle_id: str,
    *,
    is_error_override: Optional[bool] = None,
    violation_count: Optional[int] = None,
) -> dict:
    """Dispatch to the correct metrics builder based on step type."""
    if agent_def.step_type == "script":
        is_error = is_error_override if is_error_override is not None else (not result.success)
        record = _build_scripted_metrics(
            agent_def, work_item, is_error, timestamp_start, timestamp_end, cycle_id
        )
    else:
        record = _build_agent_metrics(
            agent_def, work_item, result, timestamp_start, timestamp_end, cycle_id,
            is_error_override=is_error_override,
        )
    if violation_count is not None:
        record["violation_count"] = violation_count
    return record


def _post_metrics_comment(
    gh: "GitHubClient",
    work_item: "WorkItem",
    record: dict,
) -> None:
    """Post a structured metrics comment on the work item."""
    comment = (
        "<!-- ai-agile/metrics/v1 -->\n"
        "<details><summary>Pipeline step metrics</summary>\n\n"
        "```json\n"
        f"{json.dumps(record, indent=2)}\n"
        "```\n\n"
        "</details>"
    )
    try:
        gh.post_comment(work_item.number, comment)
    except Exception as exc:
        log.warning("could not post metrics comment on #%d: %s", work_item.number, exc)


def _ensure_metrics_branch(gh: "GitHubClient", repo: str) -> None:
    """Create the ai-agile/metrics branch in *repo* if it does not exist.

    Initialises the branch from the repo's default branch and pushes the
    JSON schema file. A concurrent creation race is handled by swallowing
    the 422 response from GitHub.

    Stays inline per ADR-002 (STD-ARCH-035 exception): uses GitHubClient's
    retry-with-backoff HTTP machinery, which a bash `gh api` rewrite would
    lose or have to non-trivially reimplement, for a code path that runs at
    most once per repository.
    """
    try:
        gh._get(f"/repos/{repo}/git/refs/heads/{METRICS_BRANCH}")
        return  # already exists
    except requests.HTTPError as exc:
        if exc.response is None or exc.response.status_code != 404:
            raise

    # Determine default branch SHA to branch from.
    try:
        repo_data = gh._get(f"/repos/{repo}")
        default_branch = repo_data.get("default_branch", "main")
        ref_data = gh._get(f"/repos/{repo}/git/refs/heads/{default_branch}")
        sha = ref_data["object"]["sha"]
    except Exception as exc:
        log.warning("metrics branch: could not get default branch SHA for %s — %s", repo, exc)
        return

    try:
        gh._post(f"/repos/{repo}/git/refs", {
            "ref": f"refs/heads/{METRICS_BRANCH}",
            "sha": sha,
        })
        log.info("metrics branch: created %s in %s", METRICS_BRANCH, repo)
    except requests.HTTPError as exc:
        if exc.response is not None and exc.response.status_code == 422:
            return  # concurrent creation — branch now exists
        raise

    schema_b64 = base64.b64encode(
        (json.dumps(METRICS_SCHEMA, indent=2) + "\n").encode()
    ).decode()
    try:
        gh._put(f"/repos/{repo}/contents/{METRICS_SCHEMA_FILE}", {
            "message": "metrics: initialize schema for ai-agile/metrics branch",
            "content": schema_b64,
            "branch": METRICS_BRANCH,
        })
        log.info("metrics branch: schema pushed to %s", METRICS_BRANCH)
    except Exception as exc:
        log.warning("metrics branch: could not push schema — %s", exc)


# STD-SEC-022 — git plumbing (read-tree, update-index, write-tree): purely local
# object-store ops; no network, no auth token needed. GIT_INDEX_FILE is set explicitly.
_GIT_PLUMBING_ENV_VARS = ("PATH", "HOME")

# The declared script that owns the metrics ledger append (AS-2, issue #407).
_METRICS_APPEND_SCRIPT = "scripts/append-metrics-record.sh"

# STD-SEC-022 — env for append-metrics-record.sh. It runs the same git plumbing
# _GIT_PLUMBING_ENV_VARS covers, plus `git fetch`/`git push` against the metrics
# branch, so it also needs a git credential and the network vars every other
# push site gets. It builds its own auth header from these; the orchestrator's
# own GIT_CONFIG_* header (which embeds a token) is deliberately never
# forwarded to a script.
#
# AI_AGILE_BOT_TOKEN is on this list because the ledger is a system action on
# GitHub and MI-7 wants those made by one dedicated identity rather than the
# generic identity a CI run gets by default. The script prefers it and falls
# back to GITHUB_TOKEN, so a repo without the PAT keeps working.
_METRICS_APPEND_ENV_VARS = _GIT_PLUMBING_ENV_VARS + (
    "LANG", "LC_ALL", "LC_CTYPE",
    "AI_AGILE_BOT_TOKEN", "GH_TOKEN", "GITHUB_TOKEN",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "no_proxy",
    "NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE", "SSL_CERT_DIR",
    "CURL_CA_BUNDLE", "REQUESTS_CA_BUNDLE",
)


def _append_metrics_record(
    gh: "GitHubClient",
    repo: str,
    record: dict,
    *,
    _retries: int = 2,
) -> None:
    """Append one metrics record to records.jsonl on the ai-agile/metrics branch.

    The orchestrator decides WHAT the record says -- it knows the step, the
    outcome and the timing -- and hands the finished line to
    scripts/append-metrics-record.sh, which owns the git plumbing that
    puts it on the branch. Committing is not coordination (AS-2, issue #407),
    so the fetch/hash-object/commit-tree/push-with-retry sequence that used to
    live here is a script now, invoked as a subprocess with its own named env
    allowlist.

    Raises RuntimeError when the append did not land, so a caller cannot read a
    failure as a success (STD-ARCH-014).

    gh.token is injected into the subprocess env as GITHUB_TOKEN/GH_TOKEN,
    overriding whatever (if anything) those names carry in os.environ
    (issue #711): os.environ is this process's own ambient state, which can
    legitimately differ by call site and by how deep into a long headless
    tick this call lands, while gh.token is the one credential this run
    authenticated with from the start -- resolved once in _wake() and never
    stale for the run's duration. Using it here removes the dependency on
    os.environ still holding a usable copy of the same token by the time a
    scheduled flow's claim (the last thing a tick does) runs.
    """
    script = _orchestration_script_path(_METRICS_APPEND_SCRIPT)
    if not script.exists():
        raise RuntimeError(f"{_METRICS_APPEND_SCRIPT} not found at {script}")

    record_line = json.dumps(record, separators=(",", ":")) + "\n"
    commit_message = (
        f"metrics: {record.get('agent_id', 'step')} "
        f"on #{record.get('github_issue_number')}"
    )

    with tempfile.NamedTemporaryFile(
        "w", suffix=".jsonl", delete=False, encoding="utf-8",
    ) as record_file:
        record_file.write(record_line)
        record_path = record_file.name
    try:
        env = {  # STD-SEC-022
            **{k: os.environ[k] for k in _METRICS_APPEND_ENV_VARS if k in os.environ},
            "AI_AGILE_METRICS_BRANCH": METRICS_BRANCH,
            "AI_AGILE_METRICS_FILE": METRICS_RECORDS_FILE,
            "AI_AGILE_METRICS_COMMIT_MESSAGE": commit_message,
            "AI_AGILE_METRICS_RETRIES": str(_retries),
        }
        if gh is not None and getattr(gh, "token", None):
            env["GITHUB_TOKEN"] = gh.token
            env["GH_TOKEN"] = gh.token
        result = subprocess.run(
            ["bash", str(script), record_path],
            env=env, capture_output=True, text=True, timeout=300,
        )
    finally:
        try:
            os.unlink(record_path)
        except OSError:  # pragma: no cover -- best-effort
            pass

    if result.returncode != 0:
        raise RuntimeError(
            f"{_METRICS_APPEND_SCRIPT} exited {result.returncode}: "
            f"{(result.stderr or result.stdout).strip()[:500]}"
        )


# ---------------------------------------------------------------------------
# Scheduled flows (issue #406)
#
# A scheduled flow has no work item, so it has nowhere to carry a label -- and
# labels are the state. Both things it needs are therefore read from the record
# itself (PRODUCT.md, "A scheduled flow derives its own due-ness from the
# record"):
#
#   due-ness   every completed step appends a timestamped entry to the metrics
#              branch, so "when did this flow last run" is a read of that log.
#              A flow with no entry has never run, which is the same answer as
#              overdue. There is no last-run table anywhere.
#   its mutex  :wip is a label on a work item and there is no work item, so a
#              scheduled flow claims itself by appending a claim record to the
#              same append-only log. That append is already a compare-and-swap
#              (it pushes onto a fetched tip and retries on rejection), so a
#              claim whose push loses the race IS the mutex failure. A claim
#              older than its lease has been stranded by a runner that died,
#              and is reclaimed on age -- the same shape as reclaiming a
#              stranded :wip by its wall-clock budget.
# ---------------------------------------------------------------------------

SCHEDULE_CLAIM_EVENT = "schedule.claim"
SCHEDULE_RELEASE_EVENT = "schedule.release"

# How long a claim stays valid without a matching release. Beyond this the
# runner that took it cannot still be legitimately running, so the claim is
# reclaimable rather than wedging the schedule forever.
SCHEDULE_CLAIM_LEASE_SECONDS = 3 * 3600


def read_metrics_records(repo: str) -> list[dict]:
    """Every record on the metrics branch, oldest first.

    Read with the same git plumbing _append_metrics_record writes with, so the
    log is one mechanism read and written the same way. Returns [] when the
    branch or the file does not exist yet -- a pipeline that has never run has
    no record, which every caller reads as "nothing has happened yet".
    """
    try:
        subprocess.run(
            ["git", "fetch", "origin", METRICS_BRANCH],
            check=True, capture_output=True,
        )
        show = subprocess.run(
            ["git", "show", f"origin/{METRICS_BRANCH}:{METRICS_RECORDS_FILE}"],
            capture_output=True, text=True,
        )
    except Exception as exc:
        log.warning("metrics: could not read %s: %s", METRICS_RECORDS_FILE, exc)
        return []
    if show.returncode != 0:
        return []
    records: list[dict] = []
    for line in show.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(entry, dict):
            records.append(entry)
    return records


def _parse_record_time(value: object) -> Optional[datetime]:
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.rstrip("Z") + "+00:00")
    except ValueError:
        return None


def flow_last_run(records: list, flow: str) -> Optional[datetime]:
    """When this flow's steps last appended an entry, or None if never.

    Claim and release records are this mechanism's own bookkeeping, not a
    step's work, so they never count as a run.
    """
    latest: Optional[datetime] = None
    for entry in records:
        if entry.get("flow") != flow:
            continue
        if entry.get("event") in (SCHEDULE_CLAIM_EVENT, SCHEDULE_RELEASE_EVENT):
            continue
        ts = _parse_record_time(entry.get("timestamp_end") or entry.get("timestamp_start"))
        if ts is not None and (latest is None or ts > latest):
            latest = ts
    return latest


def _cron_field_matches(field: str, value: int, *, low: int, high: int) -> bool:
    """One cron field against one value: '*', 'a', 'a-b', '*/n', 'a-b/n', lists."""
    for part in field.split(","):
        part = part.strip()
        if not part:
            return False
        step = 1
        if "/" in part:
            part, _, step_text = part.partition("/")
            try:
                step = int(step_text)
            except ValueError:
                return False
            if step < 1:
                return False
        if part in ("*", "?"):
            start, end = low, high
        elif "-" in part:
            start_text, _, end_text = part.partition("-")
            try:
                start, end = int(start_text), int(end_text)
            except ValueError:
                return False
        else:
            try:
                start = end = int(part)
            except ValueError:
                return False
        if start <= value <= end and (value - start) % step == 0:
            return True
    return False


def cron_matches(expression: str, when: datetime, tz: str = "UTC") -> bool:
    """Whether a 5-field cron expression fires at this minute in the given timezone.

    Fields: minute hour day-of-month month day-of-week (0 or 7 = Sunday).
    Day-of-month and day-of-week are OR'd when both are restricted, matching
    cron's own long-standing behaviour.

    *when* is expected to be UTC (or timezone-aware). When *tz* differs from
    UTC, *when* is converted to that zone before extracting hour/minute/weekday,
    so the expression is evaluated against wall-clock time in the target zone.
    """
    if tz and tz != "UTC":
        when = when.astimezone(ZoneInfo(tz))
    fields = expression.split()
    if len(fields) != 5:
        raise ValueError(f"cron expression must have 5 fields, got {expression!r}")
    minute, hour, dom, month, dow = fields
    if not _cron_field_matches(minute, when.minute, low=0, high=59):
        return False
    if not _cron_field_matches(hour, when.hour, low=0, high=23):
        return False
    if not _cron_field_matches(month, when.month, low=1, high=12):
        return False
    _weekday = (when.weekday() + 1) % 7  # Monday=0 -> cron Sunday=0
    _dom_restricted = dom.strip() not in ("*", "?")
    _dow_restricted = dow.strip() not in ("*", "?")
    _dom_ok = _cron_field_matches(dom, when.day, low=1, high=31)
    _dow_ok = (
        _cron_field_matches(dow, _weekday, low=0, high=6)
        or _cron_field_matches(dow, 7 if _weekday == 0 else _weekday, low=0, high=7)
    )
    if _dom_restricted and _dow_restricted:
        return _dom_ok or _dow_ok
    if _dom_restricted:
        return _dom_ok
    if _dow_restricted:
        return _dow_ok
    return True


# How far back a due-ness check looks for the schedule's last firing time. A
# cadence that has not come round in this long is due whatever its expression
# says, so a pathological expression cannot make the search unbounded.
_CRON_LOOKBACK_MINUTES = 366 * 24 * 60


def previous_fire_time(expression: str, now: datetime, tz: str = "UTC") -> Optional[datetime]:
    """The most recent minute at or before *now* that this cadence fires."""
    candidate = now.replace(second=0, microsecond=0)
    for _ in range(_CRON_LOOKBACK_MINUTES):
        if cron_matches(expression, candidate, tz=tz):
            return candidate
        candidate -= timedelta(minutes=1)
    return None


def schedule_is_due(
    expression: str, last_run: Optional[datetime], now: datetime, tz: str = "UTC",
) -> bool:
    """Whether a scheduled flow is due, given when it last ran.

    A flow that has never run has no entry in the record, which is the same
    answer as overdue. Otherwise it is due when the cadence has come round
    again since that entry. A cadence that cannot be parsed raises here rather
    than being read as "always due" -- a broken declaration must not silently
    run a sweep every tick (STD-ARCH-014).

    *tz* is a timezone name understood by zoneinfo (e.g. "America/New_York").
    The cron expression's hour/minute/weekday fields are evaluated in that zone.
    Defaults to "UTC" for backward compatibility.
    """
    if len(expression.split()) != 5:
        raise ValueError(f"cron expression must have 5 fields, got {expression!r}")
    if last_run is None:
        return True
    fired = previous_fire_time(expression, now, tz=tz)
    if fired is None:
        return True
    return last_run < fired


def _schedule_bookkeeping_record(flow: str, event: str, now: datetime) -> dict:
    """A claim or release entry, shaped like every other record in the log."""
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "timestamp_start": stamp,
        "timestamp_end": stamp,
        "github_issue_number": None,
        "agent_id": f"schedule/{flow}",
        "flow": flow,
        "event": event,
        "cycle_id": str(uuid.uuid4()),
        "duration_ms": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "retry_count": 0,
        "retry_errors": [],
    }


def schedule_claim_is_held(records: list, flow: str, now: datetime) -> bool:
    """Whether another runner currently holds this flow's claim.

    A claim with no release after it holds until its lease expires; past that
    it was stranded by a runner that died mid-flight and is reclaimable, so a
    dead runner cannot wedge the schedule forever.
    """
    latest: Optional[tuple] = None
    for entry in records:
        if entry.get("flow") != flow:
            continue
        event = entry.get("event")
        if event not in (SCHEDULE_CLAIM_EVENT, SCHEDULE_RELEASE_EVENT):
            continue
        ts = _parse_record_time(entry.get("timestamp_start"))
        if ts is None:
            continue
        if latest is None or ts >= latest[0]:
            latest = (ts, event)
    if latest is None or latest[1] != SCHEDULE_CLAIM_EVENT:
        return False
    return (now - latest[0]).total_seconds() < SCHEDULE_CLAIM_LEASE_SECONDS


def claim_schedule(
    gh: "GitHubClient", repo: str, flow: str, *, now: Optional[datetime] = None,
) -> bool:
    """Take this flow's mutex, or report that someone else holds it.

    Two runners racing both append a claim onto the same fetched tip; the
    append is a compare-and-swap, so exactly one push lands and the other is
    rejected -- the rejection IS the mutex failure, with no second locking
    mechanism invented for it.
    """
    now = now or _now_utc()
    records = read_metrics_records(repo)
    if schedule_claim_is_held(records, flow, now):
        log.info("schedule %s: claim held by another runner -- skipping", flow)
        return False
    try:
        _ensure_metrics_branch(gh, repo)
        _append_metrics_record(
            gh, repo, _schedule_bookkeeping_record(flow, SCHEDULE_CLAIM_EVENT, now),
            _retries=0,
        )
    except Exception as exc:
        log.info("schedule %s: could not take the claim (%s) -- skipping", flow, exc)
        return False
    return True


def release_schedule(
    gh: "GitHubClient", repo: str, flow: str, *, now: Optional[datetime] = None,
) -> None:
    """Give the claim back. Never raises -- an unreleased claim expires anyway."""
    try:
        _append_metrics_record(
            gh, repo,
            _schedule_bookkeeping_record(flow, SCHEDULE_RELEASE_EVENT, now or _now_utc()),
        )
    except Exception as exc:
        log.warning(
            "schedule %s: could not release the claim (%s) -- it expires in %ds",
            flow, exc, SCHEDULE_CLAIM_LEASE_SECONDS,
        )


def _post_cycle_metrics(
    gh: "GitHubClient",
    repo: str,
    work_item: "WorkItem",
    record: dict,
    dry_run: bool,
) -> None:
    """Post metrics comment on the work item and append to the metrics branch.

    Both outputs carry identical field sets from the shared *record* dict.
    Skipped in dry_run mode. All failures are logged as warnings and never
    propagated — metrics must never halt the pipeline.
    """
    if dry_run:
        return
    _post_metrics_comment(gh, work_item, record)
    try:
        _ensure_metrics_branch(gh, repo)
        _append_metrics_record(gh, repo, record)
    except Exception as exc:
        log.warning(
            "could not push metrics record for #%d: %s",
            work_item.number, exc,
        )


# ---------------------------------------------------------------------------
# Status helpers
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Rate-limit pause handling
# ---------------------------------------------------------------------------

def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def is_pipeline_paused() -> tuple[bool, Optional[str], Optional[datetime]]:
    """Return (paused, reason, until). Auto-clears expired markers.

    The pause marker is a JSON file at PAUSE_MARKER_PATH containing:
        { "until": "<ISO-8601>", "reason": "...", "paused_at": "<ISO-8601>" }

    Safe against TOCTOU: a concurrent process may delete or rewrite
    the marker between our existence check and read; either is
    treated as "not paused" for this run.
    """
    try:
        raw = PAUSE_MARKER_PATH.read_text()
    except FileNotFoundError:
        return False, None, None
    except OSError as exc:
        log.warning(
            "Pause marker at %s could not be read (%s); ignoring.",
            PAUSE_MARKER_PATH, exc,
        )
        return False, None, None

    try:
        marker = json.loads(raw)
        until = datetime.fromisoformat(marker["until"])
    except (json.JSONDecodeError, KeyError, ValueError) as exc:
        log.warning(
            "Pause marker at %s is malformed (%s); ignoring.",
            PAUSE_MARKER_PATH, exc,
        )
        return False, None, None

    if _now_utc() < until:
        return True, marker.get("reason", "pipeline paused"), until

    # Expired — clear it so the next agent failure can write a fresh marker.
    try:
        PAUSE_MARKER_PATH.unlink(missing_ok=True)
    except OSError as exc:
        log.debug("Could not unlink expired pause marker: %s", exc)
    log.info("Pause marker expired (was until %s); cleared.", until.isoformat())
    return False, None, None


def pause_pipeline(seconds: int, reason: str) -> datetime:
    """Write the pause marker. Returns the until-time."""
    seconds = max(1, min(seconds, MAX_PAUSE_SECONDS))
    until = _now_utc() + timedelta(seconds=seconds)
    payload = {
        "until": until.isoformat(),
        "reason": reason,
        "paused_at": _now_utc().isoformat(),
        "seconds": seconds,
    }
    tmp = PAUSE_MARKER_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2))
    tmp.replace(PAUSE_MARKER_PATH)
    log.warning(
        "Pipeline paused for %d seconds (until %s): %s",
        seconds, until.isoformat(), reason,
    )
    return until


def clear_pause() -> bool:
    """Manually clear the pause marker. Returns True if a marker was cleared."""
    if PAUSE_MARKER_PATH.exists():
        PAUSE_MARKER_PATH.unlink()
        log.info("Pause marker cleared.")
        return True
    return False


def is_pipeline_stopped() -> tuple[int, str]:
    """Return (active_level, reason). Level 0 means not stopped; 1-3 means stopped at that level.

    The stop marker is a JSON file at STOP_MARKER_PATH containing:
        { "stopped_at": "<ISO-8601>", "reason": "...", "stopped_by": "github-actions" }
    and optionally:
        { "level": 2 }  -- tier at which the stop applies (default: 3)

    A marker with no level field is treated as level 3, stopping everything
    as before. Unlike the pause marker, the stop marker has no time field and
    is never auto-cleared. It persists until an owner clears it -- by deleting
    the committed marker (git rm .pipeline-stop) or running --clear-stop.
    """
    try:
        raw = STOP_MARKER_PATH.read_text()
    except FileNotFoundError:
        return 0, ""
    except OSError as exc:
        log.warning(
            "Stop marker at %s could not be read (%s); ignoring.",
            STOP_MARKER_PATH, exc,
        )
        return 0, ""

    try:
        marker = json.loads(raw)
        reason = marker.get("reason", "pipeline stopped")
        level = int(marker.get("level", 3))
    except (json.JSONDecodeError, ValueError, TypeError):
        return 3, "pipeline stopped (malformed marker)"

    if level not in (1, 2, 3):
        # Fail-safe: an out-of-range level (including 0, which is falsy and
        # would otherwise make every caller treat this as "not stopped")
        # means the marker itself is malformed. Treat it as a full stop
        # rather than silently disabling the one thing it was written to do.
        return 3, f"pipeline stopped (invalid level {level!r} in marker; treated as 3)"

    return level, reason


def clear_stop() -> bool:
    """Clear the emergency stop marker. Returns True if a marker was cleared.

    # Mirrors clear_pause() — one call site is expected for this operator-only flag.
    """
    try:
        STOP_MARKER_PATH.unlink()
        log.info("Stop marker cleared.")
        return True
    except FileNotFoundError:
        return False


def _check_controls(repo: str) -> Literal["run", "pause"]:
    """Check repository-level pause signal.

    Called once per work item at the entry of process_work_item(). Returns
    "pause" if a rate-limit pause marker is active, or "run" if the pipeline
    should proceed. Stop is now evaluated per-step in _should_run() so that
    a tiered stop level can block only the steps at or below that level.

    repo is accepted for future multi-repo extensibility but unused in the
    current file-based implementation.
    """
    paused, _pause_reason, _until = is_pipeline_paused()
    if paused:
        return "pause"
    return "run"


def detect_rate_limit(output: str) -> tuple[bool, int]:
    """Inspect agent subprocess output for rate-limit indicators.

    Returns (is_rate_limited, retry_after_seconds). retry_after_seconds is
    DEFAULT_PAUSE_SECONDS when no specific value can be parsed from the
    output, capped at MAX_PAUSE_SECONDS.
    """
    if not output:
        return False, 0

    haystack = output.lower()
    if not any(re.search(pat, haystack) for pat in RATE_LIMIT_PATTERNS):
        return False, 0

    # Try to parse a specific retry-after value.
    for pat in RETRY_AFTER_PATTERNS:
        m = re.search(pat, haystack)
        if m:
            try:
                seconds = int(m.group(1))
                return True, min(seconds, MAX_PAUSE_SECONDS)
            except (ValueError, IndexError):
                continue

    return True, DEFAULT_PAUSE_SECONDS


def _terminate_subprocess(proc: subprocess.Popen) -> None:
    """Kill a subprocess and reap it so it does not become a zombie.

    Tries SIGTERM first, then SIGKILL after a short grace period.
    Always calls wait() so the OS can free the process slot.
    """
    if proc.poll() is not None:
        return  # already exited
    try:
        proc.terminate()
        try:
            proc.wait(timeout=5)
            return
        except subprocess.TimeoutExpired:
            pass
        proc.kill()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            log.warning("Subprocess pid=%d did not exit after SIGKILL", proc.pid)
    except (ProcessLookupError, OSError) as exc:
        log.debug("Could not terminate subprocess pid=%d: %s", proc.pid, exc)


def _probe_kind(gh: "GitHubClient", number: int) -> str:
    """Determine whether a numeric ID refers to an issue or a PR.

    GitHub's REST API treats every PR as an issue (they share number-space
    in the issues endpoint), but PRs have an additional `pull_request` key
    on the issues payload. We probe by fetching the issue and inspecting
    that key.
    """
    try:
        data = gh._get(f"/repos/{gh.repo}/issues/{number}")
        return "pr" if "pull_request" in data else "issue"
    except Exception as exc:
        log.warning("Could not probe kind for #%d: %s — defaulting to 'issue'", number, exc)
        return "issue"


def agent_status(labels: set[str], agent: str) -> Optional[str]:
    """Return the current status of an agent from the label set, or None."""
    for status in ALL_STATUSES:
        if f"{agent}:{status}" in labels:
            return status
    return None


def _get_review_cycle(labels: set[str]) -> int:
    """Return the current review-loop cycle count from review-cycle:N labels."""
    for label in labels:
        if label.startswith("review-cycle:"):
            try:
                return int(label.split(":")[-1])
            except ValueError:
                pass
    return 0


def _get_route_cycle_count(labels: set[str], step_key: str, outcome_key: str) -> int:
    """Return the current cycle count for a (step, outcome_key) route from labels."""
    prefix = f"{ROUTE_CYCLE_LABEL_PREFIX}{step_key}.{outcome_key}:"
    for label in labels:
        if label.startswith(prefix):
            try:
                return int(label[len(prefix):])
            except ValueError:
                pass
    return 0


def _get_route_budget_spent(labels: set[str], flow_name: str) -> int:
    """Return the total route budget consumed by this flow from labels."""
    prefix = f"{ROUTE_BUDGET_LABEL_PREFIX}{flow_name}:"
    for label in labels:
        if label.startswith(prefix):
            try:
                return int(label[len(prefix):])
            except ValueError:
                pass
    return 0


def _is_manual_trigger(agent_def: "AgentDef", labels: set[str]) -> bool:
    """True if a person applied {agent}:requested.

    Checked directly against the label set rather than via agent_status()
    (which resolves ties by priority and would report a coexisting terminal
    or halt status instead) so the override is not silently lost.
    """
    return agent_def.status_label(STATUS_REQUESTED) in labels


def _is_review_loop_reinvoke_target(
    agent_def: "AgentDef", pipeline_map: dict[str, "AgentDef"]
) -> bool:
    """True if some pipeline step's review_loop.re_invoke names agent_def."""
    return any(
        ad.review_loop and ad.review_loop.get("re_invoke") == agent_def.agent
        for ad in pipeline_map.values()
    )


def _is_outcome_route_target(
    agent_def: "AgentDef", pipeline_map: dict[str, "AgentDef"]
) -> bool:
    """True if some pipeline step's outcomes[].route.re_invoke names agent_def."""
    return any(
        any(
            e.get("route", {}).get("re_invoke") == agent_def.agent
            for e in ad.outcomes
        )
        for ad in pipeline_map.values()
    )


def _find_route_for_outcome_key(agent_def: "AgentDef", outcome_key: str) -> Optional[dict]:
    """Return the route dict if outcome_key matches a declared route entry, else None."""
    for entry in agent_def.outcomes:
        if entry.get("key") == outcome_key and "route" in entry:
            return entry["route"]
    return None


def _outcome_key_is_declared_without_route(agent_def: "AgentDef", outcome_key: str) -> bool:
    """True when outcome_key names a declared key whose entry carries no route.

    Such a key is valid (not malformed) but gives the orchestrator nothing to
    route on, so the step behaves as if it had emitted no outcome_key.
    """
    declared = [e for e in agent_def.outcomes if e.get("key") == outcome_key]
    return bool(declared) and not any("route" in e for e in declared)


def _fetch_routing_reason(
    gh: "GitHubClient",
    work_item: "WorkItem",
    agent_def: "AgentDef",
    pipeline_map: dict[str, "AgentDef"],
) -> str:
    """Fetch the routing reason from the most recent routing artefact comment.

    Scans the work item's comments in reverse order for the artefact marker
    posted by any step that declares an outcomes route targeting agent_def.
    Returns the comment content after the marker, or "" on any failure.
    """
    routing_step_names = {
        ad.agent
        for ad in pipeline_map.values()
        if any(
            e.get("route", {}).get("re_invoke") == agent_def.agent
            for e in ad.outcomes
        )
    }
    if not routing_step_names:
        return ""
    try:
        bodies = gh.list_comment_bodies(work_item.number)
    except Exception as exc:
        log.debug("could not fetch comments for routing reason on #%d: %s", work_item.number, exc)
        return ""
    for body in reversed(bodies):
        for step_name in routing_step_names:
            marker = f"<!-- ai-agile/artefact/v1 by {step_name} -->"
            if marker in body:
                return body.split(marker, 1)[1].strip()
    return ""


NO_COMMIT_REVIEW_NOTE = (
    "No commit was made in this review cycle, so the blocking findings that "
    "triggered it are probably still open."
)


def _review_cycle_no_commit_note(
    agent_def: "AgentDef",
    pipeline_map: dict[str, "AgentDef"],
    labels: set[str],
    pushed_sha: Optional[str],
) -> str:
    """Say so when a review-cycle re-invocation of a committing step pushed nothing (#871).

    A re-invoked step runs in cycle 2 or later (the initial build is cycle 1),
    and it only runs because a review blocked. Pushing nothing then is not a
    quiet success: the coder on #801 did exactly that twice and the loop went
    on to review the same commit again, with nothing in the record to say why.
    """
    if (
        agent_def.commit_after
        and not pushed_sha
        and _is_review_loop_reinvoke_target(agent_def, pipeline_map)
        and _get_review_cycle(labels) >= 2
    ):
        return NO_COMMIT_REVIEW_NOTE
    return ""


def _handle_review_loop(
    gh: "GitHubClient",
    agent_def: "AgentDef",
    work_item: "WorkItem",
    labels: set[str],
    pipeline_map: dict[str, "AgentDef"],
    *,
    skip_cycle_increment: bool = False,
    human_reviews: Optional[list] = None,
) -> set[str]:
    """Called when a review-loop agent completes with :review status.

    Normal path (skip_cycle_increment=False):
      If cycles < max_cycles: clears the reviewer's :review and the target
      agent's :complete, increments the review-cycle counter, and posts a
      comment so the next orchestrator tick re-invokes the target.
      If cycles >= max_cycles: leaves :review in place and posts a human-
      escalation comment explaining that the loop has reached its limit.
      Cleans up HUMAN_REVIEW_PENDING_LABEL if present from a prior free cycle.

    Human-review free re-invoke (skip_cycle_increment=True):
      Clears :review and target :complete (same as normal), but does NOT
      advance the review-cycle counter. Instead, applies HUMAN_REVIEW_PENDING_LABEL
      so the coder enters Mode B and the once-only guard is set for subsequent ticks.
      The max_cycles limit is NOT checked — the free re-invoke is always allowed.
      human_reviews (list of review dicts) is included in the loop comment when set.

    Returns the updated in-memory label set.
    """
    loop = agent_def.review_loop or {}
    re_invoke_name = loop.get("re_invoke", "")
    max_cycles = int(loop.get("max_cycles", 3))

    target_def = pipeline_map.get(re_invoke_name)
    if target_def is None:
        log.error(
            "review_loop re_invoke '%s' not found in pipeline — leaving :review",
            re_invoke_name,
        )
        return labels

    current_cycle = _get_review_cycle(labels)
    next_cycle = current_cycle + 1

    if not skip_cycle_increment and next_cycle > max_cycles:
        log.info(
            "  LOOP    %-38s  %d/%d cycles — escalating to human",
            agent_def.agent, next_cycle, max_cycles,
        )
        try:
            gh.post_comment(
                work_item.number,
                (
                    f"**Review loop reached {next_cycle} cycle(s) — human review required.**\n\n"
                    f"`{agent_def.agent}` has requested changes {next_cycle} time(s) and "
                    f"`{re_invoke_name}` has not reached an APPROVE.\n\n"
                    f"Please review the open findings, apply any fixes manually, then remove "
                    f"the `{agent_def.review_label}` label to re-trigger the review."
                ),
            )
        except Exception as exc:
            log.warning("could not post loop-escalation comment on #%d: %s", work_item.number, exc)
        return labels  # leave :review intact — human must act

    if skip_cycle_increment:
        log.info(
            "  LOOP    %-38s  human-review free re-invoke — re-invoking %s",
            agent_def.agent, re_invoke_name,
        )
    else:
        log.info(
            "  LOOP    %-38s  re-invoking %s (counter advances at dispatch)",
            agent_def.agent, re_invoke_name,
        )

    if skip_cycle_increment:
        # Apply HUMAN_REVIEW_PENDING_LABEL to signal Mode B to the coder and
        # prevent a second free re-invoke.
        try:
            gh.add_label(work_item.number, HUMAN_REVIEW_PENDING_LABEL)
            labels.add(HUMAN_REVIEW_PENDING_LABEL)
        except Exception as exc:
            log.warning(
                "could not apply %s on #%d: %s", HUMAN_REVIEW_PENDING_LABEL, work_item.number, exc
            )
            return labels  # guard not set; abort free re-invoke to preserve once-only semantics
    else:
        # Clean up HUMAN_REVIEW_PENDING_LABEL if present from a prior free cycle —
        # the normal automated review cycle supersedes it.
        if HUMAN_REVIEW_PENDING_LABEL in labels:
            try:
                gh.remove_label(work_item.number, HUMAN_REVIEW_PENDING_LABEL)
                labels.discard(HUMAN_REVIEW_PENDING_LABEL)
            except Exception as exc:
                log.debug(
                    "could not remove %s on #%d: %s",
                    HUMAN_REVIEW_PENDING_LABEL, work_item.number, exc,
                )

    # Clear reviewer's :review so the pipeline is no longer halted
    try:
        gh.remove_label(work_item.number, agent_def.review_label)
        labels.discard(agent_def.review_label)
    except Exception as exc:
        log.warning(
            "could not remove %s on #%d: %s", agent_def.review_label, work_item.number, exc
        )

    # Clear target's :complete (or :skipped if it was bypassed) so it can be re-triggered.
    for lbl in (target_def.complete_label, target_def.skipped_label):
        if lbl not in labels:
            continue
        try:
            gh.remove_label(work_item.number, lbl)
            labels.discard(lbl)
        except Exception as exc:
            log.warning(
                "could not remove %s on #%d: %s", lbl, work_item.number, exc
            )

    # Clear any intermediate steps that must re-run (e.g. ci-gate between coder and pr-reviewer)
    also_cleared: list[str] = []
    for also_name in loop.get("also_clear", []):
        also_def = pipeline_map.get(also_name)
        if also_def is None:
            log.warning("review_loop also_clear '%s' not found in pipeline — skipping", also_name)
            continue
        cleared_any = False
        for lbl in (also_def.complete_label, also_def.skipped_label):
            if lbl not in labels:
                continue
            try:
                gh.remove_label(work_item.number, lbl)
                labels.discard(lbl)
                cleared_any = True
            except Exception as exc:
                log.warning(
                    "could not remove %s on #%d: %s", lbl, work_item.number, exc
                )
        if cleared_any:
            also_cleared.append(also_name)

    also_suffix = (
        f" (also cleared: {', '.join(f'`{n}`' for n in also_cleared)})" if also_cleared else ""
    )

    if skip_cycle_increment:
        reviewers = [r.get("user", {}).get("login", "") for r in (human_reviews or [])]
        reviewer_info = (
            f" Reviewer(s) with open REQUEST_CHANGES: "
            f"{', '.join(f'@{r}' for r in reviewers if r)}."
            if reviewers
            else ""
        )
        comment_text = (
            f"**Human review: free re-invoke of `{re_invoke_name}`** "
            f"(does not count toward the {max_cycles - 1}-cycle limit).{reviewer_info} "
            f"`{agent_def.agent}` approved the code quality, but unresolved human "
            f"`REQUEST_CHANGES` reviews remain. `{re_invoke_name}` will address them."
            f"{also_suffix}"
        )
    else:
        comment_text = (
            f"**Review cycle {next_cycle}/{max_cycles - 1}:** "
            f"`{agent_def.agent}` requested changes — re-invoking `{re_invoke_name}`."
            f"{also_suffix}"
        )

    try:
        gh.post_comment(work_item.number, comment_text)
    except Exception as exc:
        log.warning("could not post loop comment on #%d: %s", work_item.number, exc)

    return labels


def _handle_outcome_route(
    gh: "GitHubClient",
    agent_def: "AgentDef",
    work_item: "WorkItem",
    labels: set[str],
    pipeline_map: dict[str, "AgentDef"],
    route: dict,
    outcome_key: str,
    summary: str,
) -> set[str]:
    """Execute the routing action for a matched outcome_key on a :review result.

    Checks per-route cycle limit (route.max_cycles) and per-flow route_budget
    before routing. When either limit is reached the routing step stays at
    :review with a human-readable comment. Otherwise clears the routing step's
    :review, clears also_clear steps' :complete and gate labels, applies
    {target}:requested and outcome-routed:pending, increments both counters,
    and posts an artefact comment.

    Returns the updated in-memory label set.
    """
    re_invoke_name = route.get("re_invoke", "")
    target_def = pipeline_map.get(re_invoke_name)
    if target_def is None:
        log.error(
            "outcome route re_invoke '%s' not found in pipeline — leaving :review",
            re_invoke_name,
        )
        return labels

    # Check per-route cycle limit.
    max_cycles = int(route.get("max_cycles", 1))
    step_key = agent_def.label_key
    current_cycle = _get_route_cycle_count(labels, step_key, outcome_key)
    next_cycle = current_cycle + 1
    if next_cycle > max_cycles:
        log.info(
            "  ROUTE   %-38s  outcome_key=%r cycle %d/%d — halting at :review",
            agent_def.agent, outcome_key, current_cycle, max_cycles,
        )
        cycle_counter_label = (
            f"{ROUTE_CYCLE_LABEL_PREFIX}{step_key}.{outcome_key}:{current_cycle}"
        )
        try:
            gh.post_comment(
                work_item.number,
                (
                    f"**Route `{outcome_key}` reached {current_cycle} cycle(s) of {max_cycles} "
                    f"— human review required.**\n\n"
                    f"`{agent_def.agent}` has fired route `{outcome_key}` "
                    f"{current_cycle} time(s). Please fix the underlying issue that causes "
                    f"route `{outcome_key}` to be returned, then remove the "
                    f"`{agent_def.review_label}` label to re-trigger. "
                    f"If the same outcome is returned again the route will halt here again. "
                    f"To reset the cycle counter without fixing the root cause, also remove "
                    f"the `{cycle_counter_label}` label before re-triggering."
                ),
            )
        except Exception as exc:
            log.warning(
                "could not post route-cycle-limit comment on #%d: %s", work_item.number, exc
            )
        return labels

    # Check per-flow route budget.
    flow_route_budget = agent_def.flow_route_budget
    budget_spent = _get_route_budget_spent(labels, agent_def.flow)
    if budget_spent + 1 > flow_route_budget:
        log.info(
            "  ROUTE   %-38s  flow route_budget %d spent — halting at :review",
            agent_def.agent, flow_route_budget,
        )
        budget_counter_label = (
            f"{ROUTE_BUDGET_LABEL_PREFIX}{agent_def.flow}:{budget_spent}"
        )
        try:
            gh.post_comment(
                work_item.number,
                (
                    f"**Flow route budget of {flow_route_budget} spent "
                    f"— human review required.**\n\n"
                    f"The `{agent_def.flow}` flow has exhausted its `route_budget` of "
                    f"{flow_route_budget} routing transition(s). Please fix the underlying "
                    f"issue causing repeated routing before re-triggering. "
                    f"Remove the `{agent_def.review_label}` label to re-trigger once resolved. "
                    f"If routing continues to cycle the flow will halt here again. "
                    f"To reset the budget counter without fixing the root cause, also remove "
                    f"the `{budget_counter_label}` label before re-triggering."
                ),
            )
        except Exception as exc:
            log.warning(
                "could not post route-budget-spent comment on #%d: %s", work_item.number, exc
            )
        return labels

    log.info(
        "  ROUTE   %-38s  outcome_key=%r -> %s (cycle %d/%d, budget %d/%d)",
        agent_def.agent, outcome_key, re_invoke_name,
        next_cycle, max_cycles, budget_spent + 1, flow_route_budget,
    )

    # Apply {target}:requested first. If this fails the routing step's :review
    # remains in place and a later tick can retry cleanly.
    try:
        gh.add_label(work_item.number, target_def.status_label(STATUS_REQUESTED))
        labels.add(target_def.status_label(STATUS_REQUESTED))
    except Exception as exc:
        log.warning(
            "could not apply %s on #%d: %s",
            target_def.status_label(STATUS_REQUESTED), work_item.number, exc,
        )
        return labels

    # Apply the routing-pending signal so dispatch detects review mode.
    # On failure, undo :requested and leave :review in place for a clean retry.
    try:
        gh.add_label(work_item.number, OUTCOME_ROUTED_PENDING_LABEL)
        labels.add(OUTCOME_ROUTED_PENDING_LABEL)
    except Exception as exc:
        log.error(
            "could not apply %s on #%d: %s -- undoing :requested to allow clean retry",
            OUTCOME_ROUTED_PENDING_LABEL, work_item.number, exc,
        )
        try:
            gh.remove_label(work_item.number, target_def.status_label(STATUS_REQUESTED))
            labels.discard(target_def.status_label(STATUS_REQUESTED))
        except Exception as rollback_exc:
            log.error(
                "could not undo %s on #%d after failed %s apply: %s",
                target_def.status_label(STATUS_REQUESTED), work_item.number,
                OUTCOME_ROUTED_PENDING_LABEL, rollback_exc,
            )
        return labels

    # Clear routing step's :review so the pipeline is no longer halted.
    # Done after both add_label calls succeed so any add failure leaves :review
    # intact for a clean retry.
    try:
        gh.remove_label(work_item.number, agent_def.review_label)
        labels.discard(agent_def.review_label)
    except Exception as exc:
        log.error(
            "could not remove %s on #%d: %s -- undoing the route so counters stay accurate",
            agent_def.review_label, work_item.number, exc,
        )
        for _undo in (target_def.status_label(STATUS_REQUESTED), OUTCOME_ROUTED_PENDING_LABEL):
            try:
                gh.remove_label(work_item.number, _undo)
                labels.discard(_undo)
            except Exception as rollback_exc:
                log.error(
                    "could not undo %s on #%d: %s", _undo, work_item.number, rollback_exc,
                )
        return labels

    # Clear also_clear steps' :complete and gate labels (:skipped is not part of the spec).
    for also_name in route.get("also_clear", []):
        also_def = pipeline_map.get(also_name)
        if also_def is None:
            log.warning("outcome route also_clear '%s' not found in pipeline — skipping", also_name)
            continue
        if also_def.complete_label in labels:
            try:
                gh.remove_label(work_item.number, also_def.complete_label)
                labels.discard(also_def.complete_label)
            except Exception as exc:
                log.warning("could not remove %s on #%d: %s", also_def.complete_label, work_item.number, exc)
        if also_def.human_gate_label and also_def.human_gate_label in labels:
            try:
                gh.remove_label(work_item.number, also_def.human_gate_label)
                labels.discard(also_def.human_gate_label)
            except Exception as exc:
                log.warning(
                    "could not remove gate label %s on #%d: %s",
                    also_def.human_gate_label, work_item.number, exc,
                )

    # Increment route cycle counter label for this (step, key) pair.
    old_cycle_label = f"{ROUTE_CYCLE_LABEL_PREFIX}{step_key}.{outcome_key}:{current_cycle}"
    new_cycle_label = f"{ROUTE_CYCLE_LABEL_PREFIX}{step_key}.{outcome_key}:{next_cycle}"
    # Apply the new counter first and drop the old one only once it is in place,
    # so a failed add leaves the old counter on the item instead of resetting it.
    try:
        gh.add_label(work_item.number, new_cycle_label)
        labels.add(new_cycle_label)
        added = True
    except Exception as exc:
        added = False
        log.warning(
            "could not apply %s on #%d: %s", new_cycle_label, work_item.number, exc
        )
    if added and current_cycle > 0 and old_cycle_label in labels:
        try:
            gh.remove_label(work_item.number, old_cycle_label)
        except Exception as exc:
            log.warning(
                "could not remove %s on #%d: %s", old_cycle_label, work_item.number, exc
            )
        labels.discard(old_cycle_label)

    # Increment flow route budget label.
    old_budget_label = f"{ROUTE_BUDGET_LABEL_PREFIX}{agent_def.flow}:{budget_spent}"
    new_budget_label = f"{ROUTE_BUDGET_LABEL_PREFIX}{agent_def.flow}:{budget_spent + 1}"
    # Apply the new counter first and drop the old one only once it is in place,
    # so a failed add leaves the old counter on the item instead of resetting it.
    try:
        gh.add_label(work_item.number, new_budget_label)
        labels.add(new_budget_label)
        added = True
    except Exception as exc:
        added = False
        log.warning(
            "could not apply %s on #%d: %s", new_budget_label, work_item.number, exc
        )
    if added and budget_spent > 0 and old_budget_label in labels:
        try:
            gh.remove_label(work_item.number, old_budget_label)
        except Exception as exc:
            log.warning(
                "could not remove %s on #%d: %s", old_budget_label, work_item.number, exc
            )
        labels.discard(old_budget_label)

    # Post artefact comment: heading = "{outcome_key} -- {routing_step_name}", body = summary
    artefact_body = (
        f"<!-- ai-agile/artefact/v1 by {agent_def.agent} -->\n\n"
        f"{outcome_key} -- {agent_def.agent}\n\n"
        f"{summary}"
    )
    try:
        gh.post_comment(work_item.number, artefact_body)
    except Exception as exc:
        log.warning(
            "could not post routing artefact comment on #%d: %s", work_item.number, exc
        )

    return labels


def _fetch_unresolved_human_review_requests(gh: "GitHubClient", pr_number: int) -> list[dict]:
    """Return reviews where the latest review from each human (non-bot) is CHANGES_REQUESTED.

    Uses the PR reviews REST endpoint. A reviewer's state is their latest review
    ordered by submitted_at. DISMISSED reviews count as resolved. Bot accounts
    (user.type == 'Bot') are excluded per the acceptance criteria in issue #100.
    Returns an empty list on any API or parse error so callers can safely skip
    the edge-case path without failing the run.
    """
    try:
        reviews = gh.get_pr_reviews(pr_number)
    except Exception as exc:
        log.warning("could not fetch PR reviews for #%d: %s", pr_number, exc)
        return []
    if not isinstance(reviews, list):
        return []

    latest_by_reviewer: dict[str, dict] = {}
    for review in reviews:
        user = review.get("user") or {}
        if user.get("type", "").lower() == "bot":
            continue
        login = user.get("login", "")
        if not login:
            continue
        existing = latest_by_reviewer.get(login)
        submitted = review.get("submitted_at")
        if not submitted:
            continue
        if existing is None or submitted > existing.get("submitted_at", ""):
            latest_by_reviewer[login] = review

    return [r for r in latest_by_reviewer.values() if r.get("state") == "CHANGES_REQUESTED"]


def normalize_skipped_labels(
    labels: set[str],
    pipeline_map: dict[str, AgentDef],
) -> set[str]:
    """Return a copy of labels with :complete synthesized for every :skipped agent.

    Downstream eligibility checks (dependencies_complete, trigger_label_present)
    only need to test for :complete — the "is done?" concept lives here, once.
    """
    normalized = set(labels)
    for adef in pipeline_map.values():
        if adef.skipped_label in labels:
            normalized.add(adef.complete_label)
    return normalized


def _gate_label_human_applied(gh, repo, work_item_number, gate_label) -> bool:
    """Return True only if the gate label was verifiably applied by a human.

    A prompt-injected agent can self-approve its own gate by applying its
    ``{agent}:approved`` label. Since PR #262 agents run with the repo-scoped
    GITHUB_TOKEN, so an agent-applied label is authored by a bot account
    (``actor.type == "Bot"`` and/or a login ending in ``[bot]``). A genuine
    human approval is authored by a real user login.

    This inspects the issue's ``labeled`` events (paginated -- see below),
    finds the most recent one for ``gate_label``, and returns True only when
    that actor is positively a human (``actor.type == "User"``, login not
    ``[bot]``-suffixed).

    FAIL-CLOSED (STD-ARCH-014; PRODUCT.md MI-7 -- "An approval the
    orchestrator cannot establish a person stood behind is refused"): every
    inconclusive case -- an API error, an unexpected payload shape, no
    matching labeled event found, or an actor that isn't determinably human
    -- refuses (returns False). A transient API error now halts the gate
    rather than silently admitting an unverified approval; that tradeoff is
    the point (MI-7's "no amount of actor-checking" note is about interactive
    mode's transcription path, not about weakening this check).

    Paginated: an issue with many label transitions can have its gate's
    ``labeled`` event beyond the API's default single page, which would
    silently read as "no matching event" -- harmless under the old fail-open
    behaviour, but a false refusal of a genuine approval under fail-closed.
    """
    events: list = []
    page = 1
    try:
        while True:
            batch = gh._get(
                f"/repos/{repo}/issues/{work_item_number}/events",
                params={"per_page": 100, "page": page},
            )
            if not isinstance(batch, list):
                log.warning(
                    "  unexpected events payload for #%s verifying gate '%s' -"
                    " refusing (fail-closed)",
                    work_item_number, gate_label,
                )
                return False
            if not batch:
                break
            events.extend(batch)
            if len(batch) < 100:
                break
            page += 1
    except Exception as exc:
        log.warning(
            "  could not fetch events for #%s to verify gate '%s' applier: %s"
            " - refusing (fail-closed)",
            work_item_number, gate_label, exc,
        )
        return False

    labeled = [
        e for e in events
        if isinstance(e, dict)
        and e.get("event") == "labeled"
        and isinstance(e.get("label"), dict)
        and e["label"].get("name") == gate_label
    ]
    if not labeled:
        log.warning(
            "  no 'labeled' event found for gate '%s' on #%s - refusing (fail-closed)",
            gate_label, work_item_number,
        )
        return False

    actor = labeled[-1].get("actor")
    if not isinstance(actor, dict):
        log.warning(
            "  could not determine actor for gate '%s' on #%s - refusing (fail-closed)",
            gate_label, work_item_number,
        )
        return False

    actor_type = actor.get("type")
    actor_login = actor.get("login") or ""
    if actor_type == "User" and not actor_login.endswith("[bot]"):
        return True

    log.warning(
        "  gate '%s' on #%s was applied by non-human actor '%s' (type=%s) -"
        " NOT treating gate as satisfied (self-approval guard, fail-closed)",
        gate_label, work_item_number, actor_login or "?", actor_type,
    )
    return False


def dependencies_complete(
    labels: set[str],
    agent_def: AgentDef,
    pipeline_map: dict[str, AgentDef],
    gh=None,
    repo: str = "",
    work_item_number: Optional[int] = None,
) -> bool:
    """Return True if every dependency's :complete label is present and its human gate is satisfied.

    ``labels`` must already be normalized via :func:`normalize_skipped_labels` before
    this call — a skipped dependency's synthesized ``:complete`` label must be present
    for it to be treated as done.

    When ``gh`` and ``work_item_number`` are provided, a present gate label is
    additionally verified to have been applied by a human (see
    :func:`_gate_label_human_applied`); a bot-self-applied gate does not satisfy
    the gate. When ``gh`` is None the verification is skipped (allow), so
    pure-unit callers are unaffected.
    """
    for dep_name in agent_def.dependencies:
        dep = pipeline_map.get(dep_name)
        if dep is None:
            log.warning("Unknown dependency: %s (required by %s)", dep_name, agent_def.agent)
            return False

        if dep.complete_label not in labels:
            return False

        # Human gate only applies when the dep actually ran — a skipped dep
        # never ran, so its gate label was never applied. self_gates deps
        # decide their own gate (see _resolve_applied_status): if one reached
        # :complete directly (no :review), the gate label was never meant to
        # be required. A self_gates dep that legitimately needs review is
        # still blocked above — it never reaches :complete until a human
        # applies the gate label and promote_gated_agents promotes it.
        dep_skipped = dep.skipped_label in labels
        if not dep_skipped and dep.human_gate_after and dep.human_gate_label and not dep.self_gates:
            if dep.human_gate_label not in labels:
                log.debug(
                    "  %s complete but human gate '%s' not yet applied",
                    dep_name, dep.human_gate_label
                )
                return False
            # The gate label is present, but a prompt-injected agent could have
            # self-applied it. When we have a gh client, require a human applier.
            if (
                gh is not None
                and work_item_number is not None
                and not _gate_label_human_applied(gh, repo, work_item_number, dep.human_gate_label)
            ):
                log.warning(
                    "  %s complete but human gate '%s' was not human-applied - treating as unmet",
                    dep_name, dep.human_gate_label,
                )
                return False

    return True


def trigger_label_present(labels: set[str], agent_def: AgentDef) -> bool:
    """Return True if the label trigger for this agent is satisfied."""
    if "label" not in agent_def.trigger:
        # Event and schedule triggers are handled externally (GitHub Actions).
        # When running interactively, treat them as always-eligible.
        return True
    label = agent_def.trigger["label"]
    if not isinstance(label, str):
        log.warning(
            "agent %s has non-string trigger label %r — treating as ineligible",
            agent_def.agent, label,
        )
        return False
    return label in labels


_CLASSIFICATION_TYPES = {"security", "bug", "enhancement", "tech-debt", "spike"}


def get_work_item_classification(work_item: WorkItem) -> Optional[str]:
    """
    Return the issue classification (security/bug/enhancement/tech-debt/spike),
    or None if not determinable.

    Detection order:
      1. A 'classification: {type}' label applied by issue-classifier.
      2. A '[TYPE]' title prefix (e.g. '[SPIKE] - ...') as a fallback when
         the label could not be created (e.g. label not pre-created in repo).
    """
    for label in work_item.labels:
        if label.startswith("classification: "):
            cls = label.split(": ", 1)[1].strip().lower()
            if cls in _CLASSIFICATION_TYPES:
                return cls

    m = re.match(r"^\[([A-Z][A-Z-]*)\]", work_item.title)
    if m:
        cls = m.group(1).lower()
        if cls in _CLASSIFICATION_TYPES:
            return cls

    return None


# ---------------------------------------------------------------------------
# Agent execution
# ---------------------------------------------------------------------------

STATUS_SH = SUBMODULE_ROOT / "scripts/status.sh"

# Shared agent context — every agent reads this before starting. It
# distils the principles, lifecycle, status contract, and "must not"
# rules from the design docs into a single page agents can ingest at
# runtime. The orchestrator exports its path so agents reference it
# without hardcoding the location.
AI_AGILE_CONTEXT = SUBMODULE_ROOT / ".claude" / "AGENTS.md"

# Rate-limit pause marker. When the Claude API returns a 429 / usage-limit
# error, the orchestrator writes this file with a JSON payload describing
# how long to back off. Subsequent runs check this file before doing
# anything; if the until-time has not yet passed, the orchestrator logs
# the wait and exits cleanly. The next scheduled tick (or a manual
# workflow_dispatch with --clear-pause) resumes work.
PAUSE_MARKER_PATH = Path(os.environ.get("AI_AGILE_ROOT", str(SUBMODULE_ROOT))) / ".pipeline-pause"

# Emergency stop marker. Written by the pipeline-emergency-stop workflow when an
# operator halts the pipeline manually. Unlike the rate-limit pause, this marker
# is never auto-cleared -- it persists until an owner clears it (git rm the
# committed marker, or run --clear-stop locally).
STOP_MARKER_PATH = Path(os.environ.get("AI_AGILE_ROOT", str(SUBMODULE_ROOT))) / ".pipeline-stop"

# Fixed UUID v5 namespace for deterministic session ID generation.
# The claude CLI requires a valid UUID for --session-id; we derive one
# deterministically from our human-readable session key so the same
# (agent, scope, work-item) triple always maps to the same UUID across runs.
#
# WARNING: do not change this value once deployed. Changing it would silently
# assign a different UUID to every existing live session, breaking session
# continuity for in-flight agents. Treat it as append-only infrastructure.
_SESSION_NAMESPACE = uuid.UUID("a15a91e5-a191-5001-b001-000000000001")

# Default pause duration if the API response does not name one. Five
# minutes is short enough that a transient burst recovers quickly; long
# enough that we don't hammer the API after a real per-minute exhaust.
DEFAULT_PAUSE_SECONDS = 300

# Maximum pause duration. Caps any retry-after we honour from the API
# so a misbehaving server cannot pause us indefinitely. One hour is
# longer than any documented Anthropic per-minute limit reset and
# shorter than any reasonable manual response time.
MAX_PAUSE_SECONDS = 3600

# Default max turns for steps that do not declare their own budgets.max_turns
# in pipeline.json. 30 is enough for complex agents; simple ones (classifier)
# declare a lower per-step override.
# Default only -- load_pipeline() overwrites this from pipeline.json's
# budgets.max_turns once the pipeline definition is loaded (AS-1).
DEFAULT_MAX_TURNS = 30

# Patterns in agent subprocess output that indicate a rate-limit /
# usage-limit error rather than a logic failure. Case-insensitive match.
RATE_LIMIT_PATTERNS = [
    r"rate[_\s-]?limit",
    r"\b429\b",
    r"usage limit",
    r"quota (exceeded|exhausted)",
    r"tokens? per minute",
    r"daily token limit",
    r"too many requests",
    r"overloaded_error",
]

# Patterns to extract a retry-after value (in seconds) from the output.
# Matches: "retry-after: 120", "retry after 60s", "wait 30 seconds".
RETRY_AFTER_PATTERNS = [
    r"retry[-_\s]?after[:\s=]+(\d+)",
    r"retry after (\d+)\s*s",
    r"wait\s+(\d+)\s*seconds?",
]


def _strip_frontmatter(text: str) -> str:
    """Return the body of a markdown file with the YAML frontmatter block removed."""
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        return text
    for i, line in enumerate(lines[1:], start=1):
        if line.strip() == "---":
            return "".join(lines[i + 1:]).lstrip("\n")
    return text


def parse_frontmatter(text: str) -> dict:
    """Parse YAML-like frontmatter between --- delimiters.

    Handles simple scalars (key: value) and inline lists (key: [a, b, c]).
    Block scalars (key: >) and indented continuation lines are ignored.
    Returns {} when no frontmatter is found or the format is unrecognised.
    """
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    end = None
    for i, line in enumerate(lines[1:], start=1):
        if line.strip() == "---":
            end = i
            break
    if end is None:
        return {}
    result: dict = {}
    for line in lines[1:end]:
        if ":" not in line or line.startswith(" "):
            continue  # skip indented continuation lines of block scalars
        key, _, raw = line.partition(":")
        key = key.strip()
        raw = raw.strip()
        if not key or not raw or raw == ">":
            continue
        if raw.startswith("[") and raw.endswith("]"):
            result[key] = [x.strip() for x in raw[1:-1].split(",") if x.strip()]
        else:
            result[key] = raw
    return result


def _captured_tail(lines: list[str], max_lines: int = 50, max_chars: int = 4000) -> str:
    """Return the tail of agent output, capped for inclusion in a comment.

    Picks at most max_lines from the end; trims further if the result
    exceeds max_chars (GitHub comments tolerate more, but we want
    failure comments to stay readable in the timeline).
    """
    if not lines:
        return ""
    tail = lines[-max_lines:]
    text = "".join(tail).rstrip()
    if len(text) > max_chars:
        text = "…(truncated)…\n" + text[-max_chars:]
    return text


# ---------------------------------------------------------------------------
# Sentinel parsing and status application (shared by agent and script paths)
# ---------------------------------------------------------------------------

# Matches the AI_AGILE_STATUS: sentinel that agents and scripts emit.
# Only the last 5 lines of output are searched to prevent crafted content
# in an issue body (echoed earlier in the run) from spoofing the sentinel.
_SENTINEL_RE = re.compile(
    r"^AI_AGILE_STATUS:\s+(complete|review|blocked)(?:\s+\"([^\"]*)\")?",
    re.MULTILINE,
)


def _parse_agent_sentinel(captured_tail: str) -> tuple[Optional[str], str]:
    """Scan the last 5 lines of captured output for the agent status sentinel.

    Only the tail is searched — the sentinel must be the final meaningful
    output. Restricting the search window prevents crafted issue body
    content (reflected in stdout when the agent reads the issue) from
    being mistaken for a legitimate sentinel.

    Returns (status, message) where status is one of complete/review/blocked,
    or (None, "") if no sentinel is found.
    """
    last_lines = "\n".join(captured_tail.splitlines()[-5:]) if captured_tail else ""
    matches = list(_SENTINEL_RE.finditer(last_lines))
    if not matches:
        return None, ""
    m = matches[-1]
    return m.group(1), (m.group(2) or "")


# ---------------------------------------------------------------------------
# Step result file (issue #400) — agent-type steps only. Script-type steps
# (invoke_script) still use the AI_AGILE_STATUS stdout sentinel above; that
# migration is out of scope here (a script "meets the contract by
# construction", per PRODUCT.md — it cannot improvise past a refusal or
# replay a stale answer the way a non-deterministic agent can).
# ---------------------------------------------------------------------------

_RESULT_FILENAME = "result.json"
_VALID_OUTCOMES = (STATUS_COMPLETE, STATUS_REVIEW, STATUS_BLOCKED)


@dataclass
class StepResult:
    """One step's structured return, read from $AI_AGILE_SCRATCH/result.json.

    Mirrors PRODUCT.md's "What a step must return" table. outcome/summary/
    undone are required; message/output/expected_effect/label_requests
    default to empty when the step omits them (e.g. a `complete` outcome
    with nothing to report beyond the summary).

    body_write (issue #401) is one of two shapes, or {} for no body write:
      {"target": "issue"|"pr", "mode": "replace", "body": str, "title": str?}
      {"target": "issue"|"pr", "mode": "patch", "subsection": str, "content": str}
    A step never writes the body itself (PRODUCT.md, "What a step must
    return"): "replace" is a full-body rewrite (prd-writer); "patch" is a
    section-scoped update inside the todos block (see _apply_todos_patch),
    retried on conflict by the orchestrator.
    """
    outcome: str                    # complete | review | blocked
    summary: str                    # the step's own account, including "did nothing"
    undone: str = ""                # what's left; empty when nothing was left
    message: str = ""               # short message for review/blocked (what a person must act on)
    output: str = ""                # artefact content; the orchestrator posts this, the step doesn't
    verdict: str = ""               # "" | "APPROVE" | "REQUEST CHANGES" -- structured, issue #512; a review_gate step's own outcome checked against this field, never prose in `output`
    review: dict = field(default_factory=dict)             # {} = none; {"head_sha": str, "findings": [...]} -- issue #512 Part 2, validated against a step's declared outcome_policy.schema; see _apply_outcome_policy
    expected_effect: dict = field(default_factory=dict)   # the step's own belief about what it changed this run
    label_requests: list = field(default_factory=list)    # [{"issue": int|None, "add": [...], "remove": [...]}]
    body_write: dict = field(default_factory=dict)        # {} = none; see _read_step_result for the two shapes
    creates_issue: dict = field(default_factory=dict)     # {} = none; {"title": str, "body": str, "labels": [str]} -- a new work item for the orchestrator to raise and stamp
    outcome_key: str = ""                                 # optional routing key; when non-empty and outcome is "review", the orchestrator routes to the declared re_invoke target (issue #886)


def _result_file_path(scratch_dir: str) -> Path:
    """Sole definition of the result-file path formula, matching _scratch_path."""
    return Path(scratch_dir) / _RESULT_FILENAME


def _read_step_result(scratch_dir: str) -> tuple[Optional[StepResult], str]:
    """Read and validate the step's result file.

    Returns (StepResult, "") on success, or (None, reason) when the file is
    missing, unreadable, not a JSON object, or missing/malformed a required
    field. Any of these is treated as "returned something malformed" — the
    same bucket PRODUCT.md puts a crash and an empty return in ("A step
    returns exactly one of five outcomes": failed is set by the orchestrator
    when a step "crashed, returned nothing, or returned something
    malformed"). No outcome is inferred from a clean process exit alone.
    """
    if not scratch_dir:
        return None, "no scratch directory for this run"
    path = _result_file_path(scratch_dir)
    if not path.is_file():
        return None, f"no result file at {path}"
    try:
        raw = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        return None, f"result file could not be read/parsed: {exc}"
    if not isinstance(raw, dict):
        return None, "result file is not a JSON object"

    outcome = raw.get("outcome")
    if outcome not in _VALID_OUTCOMES:
        return None, f"result.outcome must be one of {_VALID_OUTCOMES}, got {outcome!r}"

    summary = raw.get("summary")
    if not isinstance(summary, str):
        return None, "result.summary must be a string"

    for _field in ("undone", "message", "output", "verdict"):
        _val = raw.get(_field, "")
        if not isinstance(_val, str):
            return None, f"result.{_field} must be a string"

    verdict = raw.get("verdict", "")
    if verdict and verdict not in ("APPROVE", "REQUEST CHANGES"):
        return None, f'result.verdict must be "APPROVE" or "REQUEST CHANGES" when present, got {verdict!r}'

    review = raw.get("review", {})
    if not isinstance(review, dict):
        return None, "result.review must be an object"

    expected_effect = raw.get("expected_effect", {})
    if not isinstance(expected_effect, dict):
        return None, "result.expected_effect must be an object"

    label_requests = raw.get("label_requests", [])
    if not isinstance(label_requests, list):
        return None, "result.label_requests must be an array"
    for lr in label_requests:
        if not isinstance(lr, dict):
            return None, "each result.label_requests entry must be an object"
        _issue = lr.get("issue")
        if _issue is not None and not isinstance(_issue, int):
            return None, "result.label_requests[].issue must be an integer or null"
        for _key in ("add", "remove"):
            _labels = lr.get(_key, [])
            if not isinstance(_labels, list) or not all(isinstance(x, str) for x in _labels):
                return None, f"result.label_requests[].{_key} must be an array of strings"

    body_write = raw.get("body_write", {})
    if not isinstance(body_write, dict):
        return None, "result.body_write must be an object"
    if body_write:
        if body_write.get("target") not in ("issue", "pr"):
            return None, 'result.body_write.target must be "issue" or "pr"'
        _mode = body_write.get("mode")
        if _mode == "replace":
            if not isinstance(body_write.get("body"), str):
                return None, "result.body_write.body must be a string when mode is \"replace\""
            _title = body_write.get("title")
            if _title is not None and not isinstance(_title, str):
                return None, "result.body_write.title must be a string or absent"
        elif _mode == "patch":
            if not isinstance(body_write.get("subsection"), str) or not body_write.get("subsection"):
                return None, "result.body_write.subsection must be a non-empty string when mode is \"patch\""
            if not isinstance(body_write.get("content"), str):
                return None, "result.body_write.content must be a string when mode is \"patch\""
        else:
            return None, 'result.body_write.mode must be "replace" or "patch"'

    creates_issue = raw.get("creates_issue", {})
    if not isinstance(creates_issue, dict):
        return None, "result.creates_issue must be an object"
    if creates_issue:
        if not isinstance(creates_issue.get("title"), str) or not creates_issue["title"].strip():
            return None, "result.creates_issue.title must be a non-empty string"
        if not isinstance(creates_issue.get("body"), str):
            return None, "result.creates_issue.body must be a string"
        _ci_labels = creates_issue.get("labels", [])
        if not isinstance(_ci_labels, list) or not all(isinstance(x, str) for x in _ci_labels):
            return None, "result.creates_issue.labels must be an array of strings"

    outcome_key = raw.get("outcome_key", "")
    if outcome_key != "" and outcome_key is not None:
        if not isinstance(outcome_key, str):
            return None, "result.outcome_key must be a string"
        if outcome == STATUS_BLOCKED:
            return None, "result.outcome_key must not be set when outcome is 'blocked'"
    else:
        outcome_key = ""

    return StepResult(
        outcome=outcome,
        summary=summary,
        undone=raw.get("undone", ""),
        message=raw.get("message", ""),
        output=raw.get("output", ""),
        verdict=verdict,
        review=review,
        expected_effect=expected_effect,
        label_requests=label_requests,
        body_write=body_write,
        creates_issue=creates_issue,
        outcome_key=outcome_key,
    ), ""


def _is_exhausted(result: "AgentRunResult") -> bool:
    """True when the run hit a budget wall rather than crashing or finishing.

    Two independent signals: the orchestrator's own wall-clock timer fired
    (result.timed_out), or the CLI itself reports exhausting --max-turns via
    the result event's subtype (already captured into metrics as
    result_event["subtype"] — see _build_agent_metrics).
    """
    if result.timed_out:
        return True
    return (result.result_event or {}).get("subtype") == "error_max_turns"


def _label_pattern_matches(pattern: str, label: str) -> bool:
    """Same glob convention as extra_allowedTools: '*' spans any characters."""
    return fnmatch.fnmatchcase(label, pattern)


def _filter_allowed_label_requests(agent_def: "AgentDef", label_requests: list) -> list:
    """Filter requested label add/remove ops down to what allowed_labels permits.

    Returns a flat list of (issue_number_or_None, "add"|"remove", label)
    tuples that clear the check. Everything else is silently dropped
    (PRODUCT.md: "the orchestrator checks each request against the step's
    declared allowed_labels and applies only what clears, silently dropping
    the rest") — a step with no declared allowed_labels may request nothing.
    """
    allowed_add = agent_def.allowed_labels.get("add", []) or []
    allowed_remove = agent_def.allowed_labels.get("remove", []) or []
    cleared: list = []
    for lr in label_requests:
        issue_num = lr.get("issue")
        for lbl in lr.get("add", []) or []:
            if any(_label_pattern_matches(p, lbl) for p in allowed_add):
                cleared.append((issue_num, "add", lbl))
        for lbl in lr.get("remove", []) or []:
            if any(_label_pattern_matches(p, lbl) for p in allowed_remove):
                cleared.append((issue_num, "remove", lbl))
    return cleared


def _apply_label_requests(
    gh: "GitHubClient", agent_def: "AgentDef", work_item: "WorkItem", label_requests: list,
) -> None:
    """Apply every label request that clears allowed_labels. Never raises."""
    for issue_num, op, lbl in _filter_allowed_label_requests(agent_def, label_requests):
        target = issue_num if issue_num is not None else work_item.number
        try:
            if op == "add":
                gh.add_label(target, lbl)
            else:
                gh.remove_label(target, lbl)
            log.info("  LABEL   %-38s  %s %r on #%d", agent_def.agent, op, lbl, target)
        except Exception as exc:
            log.warning(
                "  could not %s label %r on #%d (requested by %s): %s",
                op, lbl, target, agent_def.agent, exc,
            )


# ---------------------------------------------------------------------------
# The orchestrator stamps what it creates (issue #406)
#
# A step returns what it produced and the orchestrator writes it; when what it
# produced is a new work item, the orchestrator also records which step and
# which flow produced it. That provenance is what lets a flow find its own
# earlier output and raise only what is new since (PRODUCT.md).
# ---------------------------------------------------------------------------

def provenance_stamp(agent_def: "AgentDef") -> str:
    """The marker recording which step, in which flow, produced a work item.

    Same convention as the orchestrator's other markers (announcement,
    artefact, snapshot): an HTML comment carrying the version and the author.
    """
    return (
        f"<!-- ai-agile/provenance/v1 step={agent_def.agent} "
        f"flow={agent_def.flow or 'none'} -->"
    )


def stamped_issue_body(agent_def: "AgentDef", body: str, work_item: "WorkItem") -> str:
    """A created work item's body, with its provenance stamp and origin."""
    return (
        f"{provenance_stamp(agent_def)}\n\n"
        f"{body.rstrip()}\n\n"
        f"---\n"
        f"_Raised by `{agent_def.agent}` (flow `{agent_def.flow or 'none'}`) "
        f"while working on #{work_item.number}._"
    )


def expected_effect_disagreement(
    agent_def: "AgentDef", *, requested_issue: bool,
) -> Optional[str]:
    """MI-6: does what the step declared match what it actually asked for?

    A step declaring expected_effect.creates_issues that raises nothing, or
    raising one having declared it would not, disagrees with itself, and the
    disagreement is surfaced rather than buried. Note that a step which raises
    issues with its own granted `gh issue create` rather than through the
    result contract also reads as "declared but did not request" here, until
    it moves to returning the request.
    """
    declared = bool((agent_def.expected_effect or {}).get("creates_issues", False))
    if requested_issue and not declared:
        return (
            "requested a new work item but declares expected_effect."
            "creates_issues: false"
        )
    if declared and not requested_issue:
        return (
            "declares expected_effect.creates_issues: true but requested no "
            "work item"
        )
    return None


def _create_requested_issue(
    gh: "GitHubClient",
    agent_def: "AgentDef",
    work_item: "WorkItem",
    step_result: Optional["StepResult"],
) -> Optional[int]:
    """Raise the work item this step's result asked for, stamped. Never raises.

    Refused, not silently created, when the step never declared
    expected_effect.creates_issues -- the same enforced-not-discouraged
    relationship allowed_labels has with label requests. Returns the new
    issue number, or None when nothing was created.
    """
    request = (step_result.creates_issue if step_result else {}) or {}
    disagreement = expected_effect_disagreement(
        agent_def, requested_issue=bool(request),
    )
    if disagreement:
        log.warning(
            "  MI-6    %-38s  %s", agent_def.agent, disagreement,
        )
    if not request:
        return None
    if not bool((agent_def.expected_effect or {}).get("creates_issues", False)):
        log.warning(
            "  refusing to raise a work item for %s: it declares "
            "expected_effect.creates_issues: false",
            agent_def.agent,
        )
        return None
    try:
        number = gh.create_issue(
            request["title"],
            stamped_issue_body(agent_def, request.get("body", ""), work_item),
            request.get("labels") or None,
        )
    except Exception as exc:
        log.warning(
            "  could not raise the work item requested by %s on #%d: %s",
            agent_def.agent, work_item.number, exc,
        )
        return None
    log.info(
        "  RAISED  %-38s  #%d (stamped: step=%s flow=%s)",
        agent_def.agent, number, agent_def.agent, agent_def.flow or "none",
    )
    return number


def _post_artefact_if_present(
    gh: "GitHubClient", agent_def: "AgentDef", work_item: "WorkItem", step_result: Optional[StepResult],
) -> bool:
    """Post the step's output as a structured artefact comment, if it produced one.

    The step never posts its own comments (P-10/P-14, PRODUCT.md "What a
    step must never do"); this is the orchestrator doing that on its behalf,
    the same way it already owns the opening/closing announcements.

    Returns False only when posting was attempted and failed -- True both
    when it succeeded and when there was nothing to post (no step_result,
    no output). A step whose outcome is `review` with no other durable
    record (no body_write) depends entirely on this comment existing for a
    human to act on; its caller checks this return value and fails the step
    rather than gate on content nobody can see (issue #539). A step that
    already completed its real work (`complete`) is unaffected -- losing an
    FYI comment doesn't erase that work, so this still swallows the failure
    for every other case, same as before.
    """
    if not step_result or not step_result.output:
        return True
    body = f"<!-- ai-agile/artefact/v1 by {agent_def.agent} -->\n\n{step_result.output}"
    try:
        gh.post_comment(work_item.number, body)
        return True
    except Exception as exc:
        log.warning(
            "  could not post artefact comment for %s on #%d: %s",
            agent_def.agent, work_item.number, exc,
        )
        return False


def _review_outcome_needs_its_posted_artefact(step_result: Optional[StepResult]) -> bool:
    """True when a `review` outcome has no durable record besides the
    artefact comment -- no body_write -- so a human asked to act on it has
    nothing to see if that comment never posted (issue #539)."""
    return (
        step_result is not None
        and step_result.outcome == STATUS_REVIEW
        and not step_result.body_write
    )


def _review_outcome_lacks_durable_artefact(
    step_result: Optional[StepResult], posted_ok: bool,
) -> bool:
    """True when a `review` outcome with no body_write ends this run with
    nothing a human can actually act on.

    `_post_artefact_if_present` returns True both when posting succeeded and
    when there was nothing to post (step_result.output empty) -- a correct
    contract for its other callers, but on its own insufficient here: a
    `review` outcome with no body_write AND no output is just as stranded a
    human gate as one whose post_comment call raised (issue #539 PR review).
    Requires an actual durable artefact -- body_write, or output that was
    both present and successfully posted -- not merely that posting (if
    attempted at all) didn't raise.
    """
    if not _review_outcome_needs_its_posted_artefact(step_result):
        return False
    return not (posted_ok and bool(step_result.output))


# ---------------------------------------------------------------------------
# Body writes (issue #401) — a step never writes an issue/PR body itself
# (PRODUCT.md, "What a step must return" / "What a step must never do");
# it returns what the new body or section should say, in StepResult's
# body_write field, and the orchestrator applies it here.
# ---------------------------------------------------------------------------

_BODY_WRITE_MAX_ATTEMPTS = 3


def _resolve_pr_number(gh: "GitHubClient", agent_def: "AgentDef", work_item: "WorkItem") -> Optional[int]:
    """The one place that resolves which PR a step's work item concerns:
    work_item.number directly for a PR-kind invocation, or a branch/label
    lookup (this step's own branch, from its flow's naming -- issue #406;
    falling back to the source-issue:{N} label every coder-created PR
    carries) for an issue-kind one. None when not applicable or nothing
    resolves -- every caller already has its own way to log or handle that.

    The canonical Python-side version of what $PR_NUMBER already gives a
    step's own shell environment (_related_work_item_env, resolve_pr_number,
    issue #431/#433): resolved once, here, and reused -- not re-derived by
    each of body_write, the human-review override, mark-pr-ready, and
    outcome_policy independently.
    """
    if work_item.kind == "pr":
        return work_item.number
    if work_item.kind != "issue":
        return None
    try:
        branch = step_branch(agent_def, work_item)
        pr_number = gh.find_pr_by_branch(branch) if branch else None
        if pr_number is None:
            pr_number = gh.find_pr_by_label(f"source-issue:{work_item.number}")
        return pr_number
    except Exception:
        return None


def _resolve_body_write_target(
    gh: "GitHubClient", agent_def: "AgentDef", work_item: "WorkItem", target: str,
) -> Optional[int]:
    """Resolve body_write's declared target ("issue" or "pr") to a real
    number. For "pr", this is _resolve_pr_number -- the same lookup
    review-gate promotion and the human-review override use.
    """
    if target == "issue":
        return work_item.number if work_item.kind == "issue" else None
    return _resolve_pr_number(gh, agent_def, work_item)


def _fetch_pr_head_sha(gh: "GitHubClient", pr_number: int) -> Optional[str]:
    """The PR's current head commit SHA, or None on any failure (issue #512
    Part 3). A fresh read every call -- callers needing a live value (the
    require_head_match check) must not cache this across a run."""
    try:
        return gh._get(f"/repos/{gh.repo}/pulls/{pr_number}")["head"]["sha"] or None
    except Exception:
        return None


def _related_work_item_env(
    gh: "GitHubClient",
    agent_def: "AgentDef",
    work_item: "WorkItem",
    include_head_sha: bool = True,
) -> dict[str, str]:
    """Whichever of ISSUE_NUMBER/PR_NUMBER/PR_HEAD_SHA this invocation's own
    subject identity (WORK_ITEM_NUMBER) does not already give it (PRODUCT.md,
    "A step learns its situation only from what it's told") -- additive
    context, not a replacement for that subject identity. Resolves
    ISSUE_NUMBER and PR_NUMBER independently of work-item kind, so a step
    reads either bare name directly instead of re-deriving it -- coder and
    pr-reviewer each re-derived this themselves via up to six sequential gh
    api/gh pr list attempts before this existed (issue #431); same lookup as
    _resolve_pr_number.

    Issue-kind (PR_NUMBER, PR_HEAD_SHA): declared per-step in pipeline.json
    via resolve_pr_number (AS-2: the orchestrator names no step of its own)
    -- not extended to every issue-kind step by default: most run before any
    PR exists, so attempting the lookup would just burn an API call for
    nothing. PR_HEAD_SHA (issue #512 Part 3) is a convenience export only --
    a step copying it into its own result (e.g. pr-reviewer's review.head_sha)
    is still describing the commit it actually reviewed; the orchestrator's
    own require_head_match check re-fetches the live head at apply time
    rather than trusting this dispatch-time snapshot.

    PR-kind (ISSUE_NUMBER always; PR_HEAD_SHA gated the same as above):
    ISSUE_NUMBER is always attempted (issue #433) -- no equivalent cost
    concern, since a PR-kind invocation is already the exceptional,
    manually-dispatched case rather than a scheduled flow step. Parses the
    PR's own head branch against the issue-{N} pattern, falling back to the
    source-issue:{N} label already applied to every coder-created PR.

    Empty when not applicable or nothing resolves -- a step reading it falls
    back to its own lookup rather than failing.

    include_head_sha=False skips the PR_HEAD_SHA fetch entirely -- for a
    caller that only needs ISSUE_NUMBER/PR_NUMBER (e.g. _invoke_post_steps,
    whose hooks never read PR_HEAD_SHA), fetching it would just be a wasted
    API call.
    """
    if work_item.kind == "issue":
        if not agent_def.resolve_pr_number:
            return {}
        pr_number = _resolve_pr_number(gh, agent_def, work_item)
        if pr_number is None:
            return {}
        env = {"PR_NUMBER": str(pr_number)}
        if include_head_sha:
            head_sha = _fetch_pr_head_sha(gh, pr_number)
            if head_sha:
                env["PR_HEAD_SHA"] = head_sha
        return env

    if work_item.kind == "pr":
        env: dict[str, str] = {}
        issue_number: Optional[int] = None
        _pr: Optional[dict] = None
        try:
            _pr = gh._get(f"/repos/{gh.repo}/pulls/{work_item.number}")
        except Exception:
            _pr = None
        if _pr is not None:
            try:
                _match = re.match(r"^issue-(\d+)", _pr.get("head", {}).get("ref") or "")
                if _match:
                    issue_number = int(_match.group(1))
            except Exception:
                pass
        if issue_number is None:
            for _label in work_item.labels:
                if _label.startswith("source-issue:"):
                    issue_number = int(_label.removeprefix("source-issue:"))
                    break
        if issue_number is not None:
            env["ISSUE_NUMBER"] = str(issue_number)
        if include_head_sha and agent_def.resolve_pr_number and _pr is not None:
            head_sha = _pr.get("head", {}).get("sha")
            if head_sha:
                env["PR_HEAD_SHA"] = head_sha
        return env

    return {}


def _snapshot_body_if_first_replace(gh: "GitHubClient", agent_def: "AgentDef", number: int) -> None:
    """Post the pre-write body as a snapshot comment, once, before the first
    full-body replace this agent makes on this target (PRODUCT.md: "snapshot
    ... Human-authored content preserved verbatim before a step rewrote it").
    Idempotent -- checks for a prior `ai-agile/snapshot/v1 by {agent}`
    comment first, so a re-run never re-snapshots (P-11).
    """
    marker = f"<!-- ai-agile/snapshot/v1 by {agent_def.agent} -->"
    if any(marker in existing for existing in gh.list_comment_bodies(number)):
        return
    current_body = gh.get_body(number)
    gh.post_comment(number, f"{marker}\n\n{current_body}")


def _apply_body_write(
    gh: "GitHubClient", agent_def: "AgentDef", work_item: "WorkItem", step_result: Optional[StepResult],
) -> None:
    """Apply the step's requested body write (issue #401), if any. Never raises.

    "replace": a full-body rewrite, snapshotted first (see
    _snapshot_body_if_first_replace).

    "patch": a section-scoped todos-block update, retried up to
    _BODY_WRITE_MAX_ATTEMPTS times on a verified conflict -- read the
    current body, compute the patch, write it, then re-read to confirm the
    write landed as intended. The Issues API has no ETag/If-Match for body
    PATCHes, so this is an application-level optimistic-retry loop, not a
    server-enforced one (PRODUCT.md: "retrying if another write landed
    first is post-action plumbing").
    """
    if not step_result or not step_result.body_write:
        return
    bw = step_result.body_write
    target_number = _resolve_body_write_target(gh, agent_def, work_item, bw["target"])
    if target_number is None:
        log.warning(
            "  could not resolve body_write target (%s) for %s on #%d",
            bw["target"], agent_def.agent, work_item.number,
        )
        return

    if bw["mode"] == "replace":
        try:
            _snapshot_body_if_first_replace(gh, agent_def, target_number)
            gh.update_body(target_number, bw["body"], title=bw.get("title"))
            log.info("  BODY    %-38s  replaced #%d", agent_def.agent, target_number)
        except Exception as exc:
            log.warning(
                "  could not replace body for %s on #%d: %s",
                agent_def.agent, target_number, exc,
            )
        return

    # mode == "patch"
    subsection, content = bw["subsection"], bw["content"]
    sub_start, sub_end = _todos_subsection_markers(subsection)
    expected_fragment = f"{sub_start}\n{content}\n{sub_end}"
    for attempt in range(1, _BODY_WRITE_MAX_ATTEMPTS + 1):
        try:
            current_body = gh.get_body(target_number)
            new_body, refusal = _apply_todos_patch(current_body, subsection, content)
            if refusal:
                log.warning(
                    "  refused body_write patch for %s on #%d: %s",
                    agent_def.agent, target_number, refusal,
                )
                return
            gh.update_body(target_number, new_body)
            # Verify the write landed as intended -- a concurrent write
            # between our read and our write would otherwise go undetected.
            if expected_fragment in gh.get_body(target_number):
                log.info(
                    "  BODY    %-38s  patched %s on #%d (attempt %d)",
                    agent_def.agent, subsection, target_number, attempt,
                )
                return
        except Exception as exc:
            log.warning(
                "  body_write patch attempt %d for %s on #%d failed: %s",
                attempt, agent_def.agent, target_number, exc,
            )
    log.warning(
        "  could not apply body_write patch for %s on #%d after %d attempt(s) -- conflicting writes",
        agent_def.agent, target_number, _BODY_WRITE_MAX_ATTEMPTS,
    )


def _should_emit_stream_line(line: str, verbose: bool) -> bool:
    """Return True when line should be forwarded to stderr from the agent read loop.

    verbose=False (default): only result-type events and non-JSON lines.
    verbose=True  (--verbose): all non-system events and non-JSON lines.
    """
    try:
        ev = json.loads(line)
        event_type = ev.get("type")
        if event_type == "system":
            return False
        return verbose or event_type == "result"
    except (json.JSONDecodeError, AttributeError):
        return True


def _extract_text_from_stream_event(event: dict) -> str:
    """Extract human-readable text from a stream-json CLI event.

    Handles two event types that carry agent text output:
    - "assistant": collects text from all text-type content blocks.
    - "result": returns the result field (the agent's final text output).

    Returns "" for all other event types (system, user, etc.).
    """
    if not isinstance(event, dict):
        return ""
    event_type = event.get("type", "")

    if event_type == "assistant":
        message = event.get("message")
        if not isinstance(message, dict):
            return ""
        content = message.get("content")
        if not isinstance(content, list):
            return ""
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                text = block.get("text", "")
                if isinstance(text, str) and text:
                    parts.append(text)
        return "\n".join(parts)

    if event_type == "result":
        result_text = event.get("result", "")
        return result_text if isinstance(result_text, str) else ""

    return ""


def _extract_usage_from_result_event(event: dict) -> tuple[Optional[int], Optional[int]]:
    """Extract (input_tokens, output_tokens) from a stream-json result event.

    Returns (None, None) if the event is not a result event, if usage data
    is absent, or if any token count is not a valid non-negative integer.
    """
    if not isinstance(event, dict) or event.get("type") != "result":
        return None, None
    usage = event.get("usage")
    if not isinstance(usage, dict):
        return None, None
    try:
        raw_input = usage.get("input_tokens")
        raw_output = usage.get("output_tokens")
        input_tok = int(raw_input) if raw_input is not None else None
        output_tok = int(raw_output) if raw_output is not None else None
        if input_tok is not None and input_tok < 0:
            raise ValueError("negative input_tokens")
        if output_tok is not None and output_tok < 0:
            raise ValueError("negative output_tokens")
    except (ValueError, TypeError):
        return None, None
    return input_tok, output_tok


class _StreamAccumulator:
    """Accumulates agent text, token usage, and metrics events from stream-json CLI lines.

    A single line at a time is fed via ``feed()``. Both the live
    ``invoke_agent`` read loop and the batch ``_accumulate_stream_text``
    helper drive the same ``feed()`` logic, so tests that exercise the
    batch form cover the exact parsing the production loop uses.
    """

    __slots__ = (
        "text_parts", "input_tokens", "output_tokens",
        "init_event", "retry_count", "retry_errors", "result_event",
    )

    def __init__(self) -> None:
        self.text_parts: list[str] = []
        self.input_tokens: Optional[int] = None
        self.output_tokens: Optional[int] = None
        self.init_event: Optional[dict] = None
        self.retry_count: int = 0
        self.retry_errors: list[str] = []
        self.result_event: Optional[dict] = None

    def feed(self, line: str) -> None:
        """Parse one stream-json line, collecting text, tokens, and metrics events.

        Blank lines are ignored. A non-JSON line is kept as plain text so
        CLI startup messages remain visible in diagnostics.
        """
        stripped = line.strip()
        if not stripped:
            return
        try:
            event = json.loads(stripped)
        except json.JSONDecodeError:
            self.text_parts.append(line.rstrip("\n"))
            return

        # Capture events needed for per-cycle metrics.
        event_type = event.get("type", "")
        event_subtype = event.get("subtype", "")
        if event_type == "system":
            if event_subtype == "init":
                self.init_event = event
            elif event_subtype == "api_retry":
                self.retry_count += 1
                error = event.get("error")
                if error is not None:
                    self.retry_errors.append(str(error))
        elif event_type == "result":
            self.result_event = event

        text = _extract_text_from_stream_event(event)
        if text:
            self.text_parts.append(text)
        inp, out = _extract_usage_from_result_event(event)
        if inp is not None:
            self.input_tokens = inp
        if out is not None:
            self.output_tokens = out

    @property
    def text(self) -> str:
        return "\n".join(self.text_parts)


def _accumulate_stream_text(
    lines: list[str],
) -> tuple[str, Optional[int], Optional[int]]:
    """Batch form of the ``invoke_agent`` stream-json accumulation loop.

    Parses each line as a stream-json event and returns
    ``(agent_text, input_tokens, output_tokens)``. Shares ``feed()`` with
    the live loop so it is a faithful stand-in for testing.
    """
    acc = _StreamAccumulator()
    for line in lines:
        acc.feed(line)
    return acc.text, acc.input_tokens, acc.output_tokens


def _build_opening_announcement(
    agent_def: AgentDef,
    work_item: WorkItem,
    session_id: str,
) -> str:
    """Stays inline per ADR-002 (STD-ARCH-035 exception): takes AgentDef/
    WorkItem directly and calls step_branch, unlike todos_patch.py's clean
    pure-function extraction."""
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    payload = {
        "session_id": session_id,
        "agent": agent_def.agent,
        "phase": "start",
        "started_at": now,
        "intent": agent_def.description[:120],
    }
    _branch = step_branch(agent_def, work_item) if work_item.kind == "issue" else None
    if _branch:
        payload["branch"] = _branch
    return (
        f"<!-- ai-agile/announcement/v1 by {agent_def.agent} -->\n"
        f"```json\n"
        f"{json.dumps(payload, indent=2)}\n"
        f"```"
    )


def _build_closing_announcement(
    agent_def: AgentDef,
    work_item: WorkItem,
    session_id: str,
    outcome: str,
    summary: str,
    expected_effect: Optional[dict] = None,
    subject: Optional[str] = None,
) -> str:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    payload = {
        "session_id": session_id,
        "agent": agent_def.agent,
        "phase": "end",
        "ended_at": now,
        "outcome": outcome,
        "summary": summary,
    }
    # The step's declared expected effect (pipeline.json, MI-6) — recorded
    # here so it's visible in the audit trail alongside the outcome it
    # produced. Comparing it against what actually changed is a follow-up;
    # this records the declared half of that comparison.
    if expected_effect:
        payload["expected_effect"] = expected_effect
    # What this conclusion was reached against (PRODUCT.md, "A record that can
    # be superseded says what it was about"). Without it, "this describes a
    # commit that is no longer the head" is not decidable and a stale
    # :complete stops the step running instead of prompting it to run again.
    if subject:
        payload["subject"] = subject
    _branch = step_branch(agent_def, work_item) if work_item.kind == "issue" else None
    if _branch:
        payload["branch"] = _branch
    return (
        f"<!-- ai-agile/announcement/v1 by {agent_def.agent} -->\n"
        f"```json\n"
        f"{json.dumps(payload, indent=2)}\n"
        f"```"
    )


def _apply_terminal_status(
    gh: GitHubClient,
    agent_def: AgentDef,
    work_item: WorkItem,
    status: str,
) -> None:
    """Clear all non-terminal status labels and apply the given terminal status.

    Mirrors _apply_failed's cleanup so the work item always ends with exactly
    one status label regardless of which non-terminal state the step left behind.
    Includes STATUS_REQUESTED so a failed :requested-removal earlier in the
    invocation path cannot leave a stale :requested alongside the terminal label.
    """
    for stale in (STATUS_WIP, STATUS_REVIEW, STATUS_BLOCKED, STATUS_REQUESTED):
        try:
            gh.remove_label(work_item.number, agent_def.status_label(stale))
        except Exception as exc:
            log.debug(
                "could not remove :%s for %s on #%d: %s",
                stale, agent_def.agent, work_item.number, exc,
            )
    try:
        gh.add_label(work_item.number, agent_def.status_label(status))
    except Exception as exc:
        log.error(
            "could not apply :%s for %s on #%d: %s — re-applying :wip to restore a recoverable state",
            status, agent_def.agent, work_item.number, exc,
        )
        try:
            gh.add_label(work_item.number, agent_def.status_label(STATUS_WIP))
        except Exception as inner:
            log.error(
                "could not re-apply :wip for %s on #%d: %s — item has no status label",
                agent_def.agent, work_item.number, inner,
            )


# ---------------------------------------------------------------------------
# Script invocation (type: script pipeline steps)
# ---------------------------------------------------------------------------

# STD-SEC-022 -- env vars passed to bash script-type pipeline steps (create-pr.sh,
# create-docs-pr.sh, merge-docs-pr.sh, ci-gate.sh). These scripts invoke gh/git
# but not Claude CLI, so no ANTHROPIC_API_KEY. Work-item context vars (REPO,
# ISSUE_NUMBER, etc.) are set explicitly below, not passed through.
#
# CI_GATE_EXCLUDE_JOB_NAMES and GITHUB_RUN_ID are read by ci-gate.sh to exclude
# the orchestrator's own in-flight job from the checks it waits on. Without them
# the exclusion list is empty and the gate counts its own run, stalling on
# :blocked. Neither is a credential.
_SCRIPT_AGENT_ENV_VARS = (
    "PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE",
    "AI_AGILE_BOT_TOKEN", "GH_TOKEN", "GITHUB_TOKEN",
    "CI_GATE_EXCLUDE_JOB_NAMES", "GITHUB_RUN_ID",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "no_proxy",
    "NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE", "SSL_CERT_DIR",
    "CURL_CA_BUNDLE", "REQUESTS_CA_BUNDLE",
)

# Until issue #407, AI_AGILE_BOT_TOKEN went only to the three PR-writing
# scripts (create-pr.sh, create-docs-pr.sh, merge-docs-pr.sh) and the
# now-retired commit extraction script, on the reasoning that a classic PAT
# with repo+workflow scopes is the broadest credential the orchestrator holds
# and should reach only the steps that demonstrably use it.
#
# MI-7 asks for something that reasoning cannot give: "Everything the system
# does on GitHub acts as a dedicated identity of its own, never a person's
# account or the generic identity a CI run gets by default." Splitting the
# grant made the same logical actor appear on an issue as two identities
# depending on which step wrote, and MI-7 needs "a person applied this label"
# to be a fact rather than a guess. So every script that talks to GitHub is
# handed the same credential and resolves it through one place --
# scripts/lib/github-identity.sh -- falling back to GITHUB_TOKEN in a
# repository that configures no PAT.
#
# The narrowing that remains is which variables a script is handed at all
# (these lists) and what each script is written to do. The tradeoff is stated
# in full in lib/github-identity.sh.


def _script_step_env_vars(script_path: Optional[str]) -> tuple[str, ...]:
    """Env allowlist for a script-type step, per STD-SEC-022.

    One list for every script step: the identity a system action uses is not a
    per-script decision (MI-7). script_path is kept so a future step-specific
    grant has somewhere to live.
    """
    return _SCRIPT_AGENT_ENV_VARS


def invoke_script(
    agent_def: AgentDef,
    work_item: WorkItem,
    dry_run: bool,
    repo: str,
    *,
    cwd: Optional[str] = None,
    flow_env: Optional[dict] = None,
) -> AgentRunResult:
    """Invoke a script-type pipeline step directly via bash.

    The script receives the same environment variables as an agent
    ($REPO, $ISSUE_NUMBER, $PR_NUMBER, etc.) and must
    emit AI_AGILE_STATUS: complete|review|blocked as the last output line.
    The orchestrator reads the sentinel and applies the matching label.

    cwd (#373): for a commit_after step, the isolated worktree the script
    should run in instead of the orchestrator's own working directory. None
    for every other step.

    No Claude CLI is invoked. Rate-limit detection is not applicable.
    """
    if not agent_def.script_path:
        log.warning("    Script step %s has no script path — skipping", agent_def.agent)
        return AgentRunResult(
            success=False,
            captured_tail=f"pipeline.json entry '{agent_def.agent}' has type:script but no script field.",
        )

    script_file = SUBMODULE_ROOT / agent_def.script_path
    if not script_file.exists():
        log.warning("    Script not found: %s — skipping", script_file)
        return AgentRunResult(
            success=False,
            captured_tail=f"Script not found at {script_file}.",
        )

    if dry_run:
        log.info(
            "    [DRY RUN] script: %s | script_file: %s",
            agent_def.agent, script_file,
        )
        return AgentRunResult(success=True)

    log.info("    Invoking script: %s on %s #%d", agent_def.agent, work_item.kind, work_item.number)
    log.debug("    script_file: %s", script_file)

    _step_env_vars = _script_step_env_vars(agent_def.script_path)
    agent_env = {  # STD-SEC-022
        **{k: os.environ[k] for k in _step_env_vars if k in os.environ},
        "STATUS_SH":        str(STATUS_SH),
        # cwd (#373): a commit_after script step's isolated worktree, so a
        # script that reads AI_AGILE_ROOT operates on the same tree it was
        # actually spawned in rather than the orchestrator's own checkout.
        "AI_AGILE_ROOT":    cwd or os.environ.get("AI_AGILE_ROOT", str(SUBMODULE_ROOT)),
        "AI_AGILE_CONTEXT": str(AI_AGILE_CONTEXT),
        "REPO":             repo,
        # SESSION_ID / SESSION_SCOPE are not meaningful for script steps (no
        # Claude CLI session), but are exported so scripts can reference them
        # in announcement output without having to special-case the env.
        "SESSION_ID":       f"script-{agent_def.agent}-{work_item.number}",
        "SESSION_SCOPE":    "per_issue",
    }
    if work_item.kind == "issue":
        agent_env["ISSUE_NUMBER"] = str(work_item.number)
    elif work_item.kind == "pr":
        agent_env["PR_NUMBER"] = str(work_item.number)
    # A scheduled step has no work item at all, so it is told neither.
    agent_env.update(
        flow_env if flow_env is not None else _flow_context_env(agent_def, work_item)
    )
    # AI_AGILE_PARAM_ prefix is reserved: strip any such key that may have
    # arrived via flow_env or the allowlist, then inject exactly the declared
    # parameters so undeclared inherited values cannot bleed through.
    for k in [k for k in agent_env if k.startswith("AI_AGILE_PARAM_")]:
        del agent_env[k]
    for key, value in agent_def.parameters.items():
        env_key = key.upper().replace("-", "_")
        agent_env[f"AI_AGILE_PARAM_{env_key}"] = (
            str(value).lower() if isinstance(value, bool) else str(value)
        )

    MAX_SCRIPT_CAPTURED_LINES = 500
    captured_lines: list[str] = []

    proc: subprocess.Popen | None = None
    try:
        proc = subprocess.Popen(
            ["bash", str(script_file)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env=agent_env,
            cwd=cwd,
        )
        deadline = time.monotonic() + agent_def.script_timeout_seconds
        try:
            if proc.stdout is None:
                raise RuntimeError("subprocess stdout pipe unexpectedly None")
            for line in proc.stdout:
                sys.stderr.write(line)
                if len(captured_lines) < MAX_SCRIPT_CAPTURED_LINES:
                    captured_lines.append(line)
                # Deadline is checked at line boundaries; a script that holds
                # stdout open without emitting a newline can run slightly over
                # the configured timeout before the raise fires.
                if time.monotonic() > deadline:
                    raise subprocess.TimeoutExpired(["bash", str(script_file)], agent_def.script_timeout_seconds)
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            log.error("    Script %s timed out on #%d", agent_def.agent, work_item.number)
            _terminate_subprocess(proc)
            return AgentRunResult(
                success=False,
                returncode=proc.returncode,
                captured_tail=(
                    f"Script timed out after {agent_def.script_timeout_seconds}s.\n\n"
                    f"Last output:\n{_captured_tail(captured_lines)}"
                ),
            )

        success = proc.returncode == 0
        return AgentRunResult(
            success=success,
            returncode=proc.returncode,
            captured_tail=_captured_tail(captured_lines),
        )

    except FileNotFoundError:
        log.error("    'bash' not found — cannot run script step")
        return AgentRunResult(success=False, captured_tail="bash not found in PATH.")
    finally:
        # Guard against unexpected exceptions leaving a zombie subprocess.
        if proc is not None:
            _terminate_subprocess(proc)


def _compute_agent_session_id(agent_def: AgentDef, work_item: WorkItem, repo: str) -> str:
    """Return the human-readable session ID the orchestrator will pass to the agent.

    Deterministic for a given (agent, work_item, repo) triple so the same
    session ID is reused across separate orchestrator invocations for the same
    work item (providing Claude-level conversation continuity). Retries within
    a single invocation append a '-r{N}' suffix via the caller.
    """
    owner, _, repo_name = repo.partition("/")
    safe_agent = re.sub(r"[^a-z0-9-]", "-", agent_def.agent.lower()).strip("-")
    safe_phase  = re.sub(r"[^a-z0-9-]", "-", agent_def.phase.lower()).strip("-")
    safe_repo   = re.sub(r"[^a-z0-9-]", "-", repo.lower()).strip("-")

    session_tokens: dict[str, str] = {
        "agent":      agent_def.agent,
        "safe_agent": safe_agent,
        "phase":      agent_def.phase,
        "safe_phase": safe_phase,
        "number":     str(work_item.number),
        "kind":       work_item.kind,
        "owner":      owner,
        "repo_name":  repo_name,
        "safe_repo":  safe_repo,
    }

    def _scope_default() -> str:
        if agent_def.session_scope == "global":
            return f"ais-v1-{safe_agent}"
        return f"ais-v1-{safe_agent}-issue-{work_item.number}"

    if agent_def.session_id_pattern:
        _tok_re = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")
        try:
            if re.search(r"\{[^}]*[.\[][^}]*\}", agent_def.session_id_pattern):
                raise ValueError("unsafe attribute/index access in id_pattern")
            sid = _tok_re.sub(
                lambda m: session_tokens[m.group(1)],
                agent_def.session_id_pattern,
            )
        except (KeyError, ValueError) as exc:
            log.warning("Bad id_pattern for %s (%s); using scope default", agent_def.agent, exc)
            sid = _scope_default()
    else:
        sid = _scope_default()

    _sid_re = re.compile(r"^[a-z0-9][a-z0-9-]*[a-z0-9]$")
    if not _sid_re.match(sid):
        sanitised = re.sub(r"[^a-z0-9-]", "-", sid.lower()).strip("-")
        log.warning("Session ID %r for %s contains invalid chars; sanitised to %r",
                    sid, agent_def.agent, sanitised)
        sid = sanitised
    return sid


# Explicit allowlist of environment variables passed through from the
# orchestrator's own environment into each Claude agent subprocess.
#
# We deliberately do NOT hand the agent `{**os.environ}`: agents read UNTRUSTED
# issue/PR content and a prompt-injected agent can read its own
# /proc/self/environ. If the full environment were inherited, the agent could
# exfiltrate any secret the orchestrator holds. In particular this list MUST
# NOT contain AI_AGILE_BOT_TOKEN (workflow-scope push token) nor the
# GIT_CONFIG_COUNT / GIT_CONFIG_KEY_0 / GIT_CONFIG_VALUE_0 git-auth header set
# by _wake (that base64 header embeds GITHUB_TOKEN). Only process essentials,
# the agent's own API key, and a gh token for the agent's read/comment calls
# are passed through here. ANTHROPIC_API_KEY is then dropped again for
# interactive runs, which inherit the session's own auth instead (issue #346);
# see _build_agent_env. INTERACTIVE_SESSION_AUTH_VARS below covers the same
# interactive-auth intent for containers where that inheritance needs explicit
# vars (issue #584). Work-item context vars (AI_AGILE_ROOT, REPO,
# ISSUE_NUMBER, etc.) are set explicitly in _build_agent_env, not passed through.
AGENT_ENV_PASSTHROUGH = (
    "PATH",
    "HOME",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "ANTHROPIC_API_KEY",   # the agent's Claude CLI auth
    "GH_TOKEN",            # the agent's gh read/comment calls
    "GITHUB_TOKEN",
    # Network reachability (non-secret): let the agent's Claude CLI and gh reach
    # the API through a proxy / custom CA when the runner requires one. Harmless
    # on GitHub-hosted runners where these are unset.
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "no_proxy",
    "NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE", "SSL_CERT_DIR",
    "CURL_CA_BUNDLE", "REQUESTS_CA_BUNDLE",
)

# Session-ingress auth vars (issue #584), passed through on the interactive
# path only -- never headless/CI, which authenticates with ANTHROPIC_API_KEY
# via a secret and has no session to inherit. On some interactive containers
# the Claude CLI authenticates via session-ingress tokens rather than via a
# credentials file under HOME or ANTHROPIC_API_KEY, neither of which
# AGENT_ENV_PASSTHROUGH's other entries cover; without these, "interactive
# runs inherit the session's own auth" (issue #346) silently stops being true
# on such a container and every agent subprocess gets "Not logged in".
# Deliberately excludes CLAUDE_CODE_MESSAGING_SOCKET/CLAUDE_CODE_MESSAGING_TOKEN:
# confirmed unnecessary for CLI auth, and they look like they grant control
# over the session itself -- not something a pipeline agent (running
# LLM-driven tool calls against untrusted issue/PR content) should receive.
INTERACTIVE_SESSION_AUTH_VARS = (
    "CLAUDE_CODE_REMOTE",
    "CLAUDE_CODE_REMOTE_SDK_URL",
    "SESSION_INGRESS_URL",
    "CLAUDE_SESSION_INGRESS_TOKEN_FILE",
    "CLAUDE_CODE_SESSION_ID",
    "CLAUDE_CODE_REMOTE_SESSION_ID",
)

# The env keys resolve-only mode (--print-prompt) may print. That output goes to
# stdout and /maos-{agent}-i captures it inside an interactive session, so it is built
# by naming exactly what may be exported -- never by subtracting known-bad keys
# from the full env. A denylist would start leaking the moment a new credential
# joined AGENT_ENV_PASSTHROUGH; this list stays silent about anything it does not
# name. These are the agent-facing context vars documented in AGENTS.md. Host
# plumbing inherited from the ambient environment (PATH, HOME, proxy and CA
# settings, and every credential) is deliberately absent: it is not part of the
# agent contract, and a consumer that needs it already has it. invoke_agent's
# real subprocess env is unaffected.
PRINT_PROMPT_ENV_KEYS = (
    "AI_AGILE_ROOT",
    "AI_AGILE_CONTEXT",
    "AI_AGILE_EXECUTION_MODE",
    "REPO",
    "SESSION_ID",
    "SESSION_SCOPE",
    # Each resolved independently when the orchestrator can (issue #433),
    # never gated on a separate kind flag -- a step's own identity already
    # determines which bare name it reads. See _related_work_item_env.
    "ISSUE_NUMBER",
    "PR_NUMBER",
    # Derived from SESSION_ID, which is already here -- a path, not a secret.
    # Without it /maos-{agent}-i has nothing to export and every hand-run agent
    # falls through ${AI_AGILE_SCRATCH:-/tmp} to a shared directory with fixed
    # filenames, so the isolation the orchestrator path guarantees is absent
    # exactly where a human is watching (issue #321). /maos-{agent}-i runs
    # scratch-setup.sh on this path before the agent starts; the two changes
    # only work together -- exporting a directory nothing creates is worse than
    # not exporting one, because the agent is told not to create it itself.
    "AI_AGILE_SCRATCH",
)


# Warned-once flag for the untrusted-workspace check below.
_WORKSPACE_TRUST_WARNED = False


def _warn_if_grants_dropped() -> int:
    """Log the `permissions.allow` entries the CLI will discard, and count them.

    The Claude CLI ignores every `permissions.allow` entry in
    `.claude/settings.json` unless the workspace carries
    `projects[<root>].hasTrustDialogAccepted: true` in the CLI's own config.
    It says so on stderr and then runs with narrower permissions than the repo
    configured, which is invisible to the orchestrator and to the agent -- the
    agent just sees an Edit denial on a path the repo explicitly granted
    (issue #362).

    Headless runs are largely insulated because the orchestrator grants
    `Edit`/`Write` outright through `--allowedTools`, which is not subject to
    the trust gate. The `/maos-{agent}-i` path is not: it has no `--allowedTools`
    of its own and leans on the session's resolved permissions. Either way the
    drop is a fact about the run, so name it once instead of letting it scroll
    past in a subprocess's stderr.

    Returns the number of entries that will be dropped (0 when none are, or
    when neither file can be read).
    """
    global _WORKSPACE_TRUST_WARNED

    settings_file = SUBMODULE_ROOT / ".claude/settings.json"
    try:
        allow = json.loads(settings_file.read_text()).get("permissions", {}).get("allow", [])
    except (OSError, ValueError):
        return 0
    if not allow:
        return 0

    # HOME is passed straight through to the agent subprocess
    # (AGENT_ENV_PASSTHROUGH), so this process's config is the agent's config.
    config_dir = os.environ.get("CLAUDE_CONFIG_DIR") or os.environ.get("HOME")
    if not config_dir:
        return 0
    try:
        projects = json.loads((Path(config_dir) / ".claude.json").read_text()).get("projects", {})
    except (OSError, ValueError):
        return 0

    root = os.environ.get("AI_AGILE_ROOT") or str(SUBMODULE_ROOT)
    if projects.get(str(Path(root).resolve()), projects.get(root, {})).get("hasTrustDialogAccepted"):
        return 0

    if not _WORKSPACE_TRUST_WARNED:
        _WORKSPACE_TRUST_WARNED = True
        log.warning(
            "  %d permissions.allow entr%s in .claude/settings.json will be "
            "DROPPED: %s. The workspace %s is not trusted in %s/.claude.json, "
            "so the CLI ignores them. Agents will be denied these grants with "
            "no error of their own. Remedy: accept the trust dialog once "
            "interactively in that directory, or set "
            "projects[%r].hasTrustDialogAccepted to true.",
            len(allow), "y" if len(allow) == 1 else "ies",
            ", ".join(allow), root, config_dir, root,
        )
    return len(allow)


# How long the auth probe below waits for the CLI to answer a trivial prompt.
CLAUDE_PROBE_TIMEOUT_SECONDS = 90

# Probe results, keyed by whether the probed env carried an ANTHROPIC_API_KEY.
# The probe spawns a CLI process, so each distinct case runs at most once per
# orchestrator run.
_CLAUDE_CLI_PROBE: dict[bool, bool] = {}


def _claude_cli_usable(env: Mapping[str, str]) -> bool:
    """True when the Claude CLI can actually authenticate using ``env``.

    Determined by running the CLI, not by guessing from where credentials
    happen to be stored. The previous check tested for
    ``$HOME/.claude/.credentials.json``, which is only one of the ways the CLI
    can be authenticated: inside a Claude Code session the CLI is authenticated
    by the harness with no API key and no credentials file, so the file test
    false-negatived and refused spawns that would have succeeded (issue #346).

    ``env`` is the environment the agent subprocess will actually receive, so a
    successful probe means that spawn can authenticate -- not merely that this
    process could. Cached per run; failures are cached too, since a static
    environment will not start working on a retry.
    """
    key = env.get("ANTHROPIC_API_KEY") is not None
    if key not in _CLAUDE_CLI_PROBE:
        try:
            probe = subprocess.run(
                ["claude", "-p", "Reply with exactly: ok"],
                env=dict(env),
                capture_output=True,
                text=True,
                timeout=CLAUDE_PROBE_TIMEOUT_SECONDS,
            )
            _CLAUDE_CLI_PROBE[key] = probe.returncode == 0
            if probe.returncode != 0:
                log.debug(
                    "  claude CLI auth probe failed (rc=%d): %s",
                    probe.returncode, (probe.stderr or "").strip()[:300],
                )
        except Exception as exc:
            log.debug("  claude CLI auth probe could not run: %s", exc)
            _CLAUDE_CLI_PROBE[key] = False
    return _CLAUDE_CLI_PROBE[key]


# STD-SEC-022 -- env for the agent-lifecycle scripts declared in
# defaults.agent_lifecycle. The rule, not an observation about today's two
# scripts: a lifecycle script prepares the environment an agent runs in, so it
# touches the filesystem and never GitHub, and no credential is passed. A script
# that needs one is doing process work and belongs in post_steps, which has its
# own allowlist. AI_AGILE_SCRATCH and AGENT_NAME are added per call by
# _run_lifecycle_scripts.
#
# AI_AGILE_ROOT is on the list, not a credential: sweep-repo-root.sh resolves
# the repository root from it (issue #407) exactly as the inline Python it
# replaced did, so a tick started from a subdirectory still acts on the root.
_LIFECYCLE_SCRIPT_ENV_VARS = (
    "PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "AI_AGILE_ROOT",
)


def _scratch_path(agent_session_id: str) -> str:
    """The per-run scratch directory for a session id.

    Sole definition of the formula -- every caller derives the path from here
    rather than rebuilding it. Two callers exist: _build_agent_env, which
    exports it for the agent, and _run_agent, which needs it for teardown after
    invoke_agent's env has gone out of scope. Both pass the same session id, so
    both get the same path.
    """
    return f"/tmp/{agent_session_id}"


def _run_lifecycle_scripts(
    scripts: list, scratch_dir: str, agent_name: str = "",
) -> None:
    """Run the agent-lifecycle scripts declared in pipeline.json. Never raises.

    The third kind of script in the pipeline, alongside script steps and
    post_steps, and the only one that is not a process step in its own right:
    these wrap an agent invocation, emit no `AI_AGILE_STATUS:` sentinel, take no
    label, and cannot fail a run. See
    docs/product/orchestrator/PRODUCT.md, "Every step has the same four parts".

    The work lives in scripts/ and the list lives in pipeline.json, so
    the orchestrator neither performs the work nor names the scripts (P-14,
    STD-ARCH-035). Failure is logged and swallowed: the "before" scripts are
    idempotent, so a missed "after" self-heals on the next run and must never
    fail an agent.
    """
    for script_rel in scripts:
        script = SUBMODULE_ROOT / script_rel
        if not script.is_file():
            log.warning("lifecycle: %s not found; skipping", script_rel)
            continue
        env = {k: os.environ[k] for k in _LIFECYCLE_SCRIPT_ENV_VARS if k in os.environ}
        env["AI_AGILE_SCRATCH"] = scratch_dir
        # Names the step in the sweep's warning, so a leaked root file is
        # attributable the same way the inline sweep made it (issue #376).
        env["AGENT_NAME"] = agent_name
        try:
            res = subprocess.run(
                ["bash", str(script)], env=env, capture_output=True, text=True, timeout=30,
            )
            if res.returncode != 0:
                log.warning(
                    "lifecycle: %s exited %d: %s",
                    script_rel, res.returncode, (res.stderr or "").strip()[:200],
                )
        except Exception as exc:  # pragma: no cover -- best-effort
            log.warning("lifecycle: %s could not run: %s", script_rel, exc)


def _build_agent_env(
    base_env: Mapping[str, str],
    repo: str,
    work_item: WorkItem,
    agent_session_id: str,
    session_scope: str,
    *,
    ai_agile_root: Optional[str] = None,
    flow_env: Optional[Mapping[str, str]] = None,
) -> dict[str, str]:
    """Build the environment for a Claude agent subprocess.

    Starts from an explicit allowlist of `base_env` keys (AGENT_ENV_PASSTHROUGH)
    rather than the full environment, so orchestrator-only secrets
    (AI_AGILE_BOT_TOKEN, GIT_CONFIG_* git-auth header) are never inherited by a
    potentially prompt-injected agent. The work-item context vars are then set
    explicitly, matching what agents document in AGENTS.md.

    ai_agile_root (#373): for a commit_after step, the isolated worktree the
    agent should treat as its repo root -- agent prompts document `cd
    $AI_AGILE_ROOT && <command>` as the idiom for a granted Bash command that
    needs to run repo-relative, so this must point at the same directory the
    subprocess itself is spawned in (its `cwd`); otherwise that idiom would
    `cd` an agent straight out of its isolated worktree and back onto the
    orchestrator's own shared checkout, defeating the isolation. None for
    every other step (falls back to base_env's AI_AGILE_ROOT / SUBMODULE_ROOT).
    """
    agent_env = {k: base_env[k] for k in AGENT_ENV_PASSTHROUGH if k in base_env}
    # Issue #584: an interactive run's session-ingress auth vars, when the
    # container needs them to authenticate the agent's Claude CLI (see
    # INTERACTIVE_SESSION_AUTH_VARS). Added before the ANTHROPIC_API_KEY probe
    # below so that probe sees the same env the agent subprocess will.
    if not _HEADLESS:
        agent_env.update(
            {k: base_env[k] for k in INTERACTIVE_SESSION_AUTH_VARS if k in base_env}
        )
    # Export resolved paths so the agent prompt's bash snippets work regardless
    # of CWD or where this repo is mounted in the consuming repo. ISSUE_NUMBER
    # and PR_NUMBER are each set independently when the orchestrator can
    # resolve them (issue #433) -- a step's own subject is not named by a
    # separate kind flag; each step's own identity already determines which
    # bare name it reads (a step scoping work to an issue uses ISSUE_NUMBER; a
    # step reviewing a PR uses PR_NUMBER; a step needing both already has
    # both).
    agent_env["AI_AGILE_ROOT"] = ai_agile_root or base_env.get("AI_AGILE_ROOT", str(SUBMODULE_ROOT))
    agent_env["AI_AGILE_CONTEXT"] = str(AI_AGILE_CONTEXT)
    agent_env["REPO"] = repo
    agent_env["SESSION_ID"] = agent_session_id
    agent_env["SESSION_SCOPE"] = session_scope
    if work_item.kind == "issue":
        agent_env["ISSUE_NUMBER"] = str(work_item.number)
    elif work_item.kind == "pr":
        agent_env["PR_NUMBER"] = str(work_item.number)
    # A scheduled step has no work item at all, so it is told neither.
    # The other of ISSUE_NUMBER/PR_NUMBER, when resolvable, arrives via
    # flow_env (_related_work_item_env), merged in below.
    # Axis B: every orchestrator-spawned subprocess is always headless/opaque,
    # regardless of whether the tick itself was triggered by cron or interactively.
    agent_env["AI_AGILE_EXECUTION_MODE"] = "headless"
    # Flow context (issue #406): which flow and step this is, the branch its
    # flow's naming declares, and -- for a sub_item step -- which piece of work
    # this invocation is for. Computed by the caller when it knows the piece;
    # otherwise derived from the step's own declaration here.
    agent_env.update(dict(flow_env) if flow_env is not None else {})
    # Per-run scratch directory under /tmp — outside the working tree, so it
    # can never appear in git status or be swept into a commit. Creation and
    # removal are done by scripts/scratch-{setup,teardown}.sh, which
    # the orchestrator runs around each agent invocation.
    agent_env["AI_AGILE_SCRATCH"] = _scratch_path(agent_session_id)
    # An interactive run authenticates its agents the same way the surrounding
    # session is authenticated, never with a separate API key (issue #346). Only
    # the headless/CI path, which has no session to inherit, uses
    # ANTHROPIC_API_KEY. The key is kept as a fallback when the session's own
    # auth turns out not to work, so a developer running interactively with only
    # an API key is not locked out.
    if not _HEADLESS and "ANTHROPIC_API_KEY" in agent_env:
        _session_auth_env = {
            k: v for k, v in agent_env.items() if k != "ANTHROPIC_API_KEY"
        }
        if _claude_cli_usable(_session_auth_env):
            del agent_env["ANTHROPIC_API_KEY"]
    return agent_env


# Scoped base tool allowlist granted to every Claude agent -- now declared in
# pipeline.json's defaults.extra_allowedTools (AS-1: pipeline.json is the sole
# source of entitlements; JSON cannot carry inline comments, so the rationale
# for each pattern is kept here instead). Each entry is a glob the bash
# command must match; keeping these narrow blocks a prompt-injected agent from
# reaching secrets/settings/branches. NOTE: the orchestrator owns the label
# lifecycle (AGENTS.md P-10/P-14). `gh pr edit` is NOT granted -- no agent has
# a legitimate use for it, and it would let an injected agent add a PR gate
# label. `gh issue edit` IS granted broadly because issue-classifier applies the
# routing `classification: {type}` label and sizer applies `epic,blocked` at
# runtime; narrowing it to specific --add-label globs is unsafe (a positive glob
# cannot permit those legitimate labels while denying gate labels like
# `prd-writer:approved` without risking the routing labels). The residual
# self-approval vector (via `gh issue edit` OR the REST issue-write grant below,
# which reaches PRs too since PRs are issues) is closed ORCHESTRATOR-SIDE: the
# gate check rejects any `{agent}:approved` label not applied by a human (#263).
#
#   "Bash(gh issue view *)"       -- read issue body / labels
#   "Bash(gh issue comment *)"    -- post artefact comments
#   "Bash(gh issue edit *)"       -- prd-writer/sizer body rewrites + classifier/sizer routing labels
#   "Bash(gh issue list *)"       -- cross-issue reads (impact-assessor etc.)
#   "Bash(gh pr view *)"          -- PR-side agents read PR
#   "Bash(gh pr comment *)"       -- PR-side agents post comments
#   "Bash(gh pr list *)"
#   "Bash(gh pr diff *)"          -- pr-reviewer reads the diff
#   "Bash(gh api repos/*/issues/*)"  -- narrow direct API; only issue/PR endpoints
#   "Bash(gh api repos/*/pulls/*)"
#   "Bash(gh api repos/*/issues*)"   -- REST reads incl. list/query forms (issues?labels=...)
#   "Bash(gh api repos/*/pulls*)"    -- REST reads incl. list/query forms (pulls?head=...)
#
# Quoted-URL counterparts of the four patterns above. Permission-rule matching
# is literal-text prefix matching (a `*` spans characters, not shell tokens), so
# an agent that quotes its URL argument (idiomatic, defensively-reasonable shell
# style -- e.g. `gh api "repos/o/r/issues/1"`) needs its own pattern; the
# unquoted pattern's literal ` repos/` never appears in that command's text
# (issue #326):
#
#   "Bash(gh api \"repos/*/issues/*)"
#   "Bash(gh api \"repos/*/pulls/*)"
#   "Bash(gh api \"repos/*/issues*)"
#   "Bash(gh api \"repos/*/pulls*)"
#
# REST WRITES on issues only (labels/comments/body) -- the in-session
# equivalent of `gh issue edit`, needed because that command is GraphQL and
# 403s in a restricted session. It carries the SAME gate-label self-approval
# vector as `gh issue edit` (a positive glob cannot permit routing labels
# while denying gate labels), which is closed ORCHESTRATOR-SIDE by the
# human-actor gate check (#263). No `--method` grant on /pulls: agents never
# write PRs (merge/ready/close are the orchestrator's/driver's job), so
# granting it would hand an injected agent merge/close/retarget power.
#
#   "Bash(gh api --method * repos/*/issues*)"
#   "Bash(gh api --method * \"repos/*/issues*)"  -- quoted-URL counterpart (#326)
#   "Bash(cat *)"                 -- read prompt-side files
#   "Bash(grep *)"
#   "Bash(find *)"
#
# Scope checking splits a command into its sub-commands and requires every one
# of them to be granted (#362), so the idiomatic `cd $AI_AGILE_ROOT &&
# <granted command>` needs `cd` granted in its own right. Without it the
# leading `cd` sinks the whole call, which is how a granted `sed` was refused
# on #321. `cd` reads and writes nothing.
#
#   "Bash(cd *)"
#   "Read", "Glob", "Grep"


@dataclass
class ResolvedInvocation:
    """The fully-resolved parameters for one agent invocation, before spawning.

    env is not included: callers build it via _build_agent_env and set
    AI_AGILE_EXECUTION_MODE according to their context (headless for real
    subprocess spawns, interactive for the resolve-only /maos-{agent}-i path).
    """
    prompt: str
    allowed_tools: list[str]
    denied_tools: list[str]
    model: Optional[str]
    max_turns: int
    session_id: str


def _resolve_agent_invocation(
    agent_def: AgentDef,
    work_item: WorkItem,
    repo: str,
    agent_text_override: Optional[str] = None,
    default_extra_tools: Optional[list[str]] = None,
    *,
    cwd: Optional[str] = None,
    invocation_mode: Optional[str] = None,
    routing_reason: str = "",
) -> Optional["ResolvedInvocation"]:
    """Resolve an agent invocation's prompt and tool allowlist without spawning.

    Returns a ResolvedInvocation, or None when the agent file cannot be found.
    This is the single source of truth for prompt assembly and tool allowlist
    construction -- both invoke_agent (real spawn) and the resolve-only
    --print-prompt path call this so the two can never drift apart.

    cwd (#373): for a commit_after step, the isolated worktree this
    invocation will run in -- the prompt's own `AI_AGILE_ROOT=` line must
    match it (see _build_agent_env's ai_agile_root docstring for why). None
    for every other step.

    invocation_mode (#871): a re_invoke target's AI_AGILE_INVOCATION_MODE.
    It is also exported in the agent's environment, but a step in a resumed
    session does not look there: the coder on #801 read two review-cycle
    prompts identical to its first, took them for a re-run of the build, and
    never read the review. The prompt's Runtime context states it, so the mode
    is in front of the agent on every invocation.
    """
    agent_file = SUBMODULE_ROOT / ".claude/agents" / f"{agent_def.agent}.md"

    if agent_text_override is not None:
        agent_text = agent_text_override
    elif not agent_file.exists():
        log.warning("    Agent file not found: %s", agent_file)
        return None
    else:
        agent_text = agent_file.read_text()

    # Model and max_turns come from agent_def (pipeline.json) only -- not the
    # agent's frontmatter, which declares just name and description (AS-1).
    agent_model: Optional[str] = agent_def.model
    extra_tools = list(dict.fromkeys(
        list(default_extra_tools or []) +
        list(agent_def.extra_allowedTools)
    ))
    max_turns = agent_def.max_turns or DEFAULT_MAX_TURNS

    agents_md = AI_AGILE_CONTEXT.read_text() if AI_AGILE_CONTEXT.exists() else ""
    agent_body = _strip_frontmatter(agent_text)
    num_var = "ISSUE_NUMBER" if work_item.kind == "issue" else "PR_NUMBER"
    kind_label = "Issue" if work_item.kind == "issue" else "PR"
    agent_session_id = _compute_agent_session_id(agent_def, work_item, repo)
    mode_line = f"AI_AGILE_INVOCATION_MODE={invocation_mode}\n" if invocation_mode else ""
    routing_reason_flat = routing_reason.replace("\n", " | ") if routing_reason else ""
    routing_reason_line = f"AI_AGILE_ROUTING_REASON={routing_reason_flat}\n" if routing_reason else ""
    routing_reason_section = f"\n## Routing reason\n\n{routing_reason}\n" if routing_reason else ""
    params_lines = "".join(
        f"AI_AGILE_PARAM_{key.upper().replace('-', '_')}="
        f"{str(value).lower() if isinstance(value, bool) else value}\n"
        for key, value in agent_def.parameters.items()
    )

    prompt = (
        f"{agents_md}\n\n"
        f"---\n\n"
        f"## Your instructions\n\n"
        f"{agent_body}\n\n"
        f"---\n\n"
        f"## This run\n\n"
        f"Agent: {agent_def.agent}\n"
        f"{kind_label}: #{work_item.number} in {repo}\n"
        f"URL: {work_item.url}\n\n"
        f"## Runtime context\n\n"
        f"REPO={repo.strip()}\n"
        f"{num_var}={work_item.number}\n"
        f"SESSION_ID={agent_session_id.strip()}\n"
        f"SESSION_SCOPE={agent_def.session_scope.strip()}\n"
        f"AI_AGILE_ROOT={(cwd or os.environ.get('AI_AGILE_ROOT', str(SUBMODULE_ROOT))).strip()}\n"
        f"AI_AGILE_CONTEXT={str(AI_AGILE_CONTEXT).strip()}\n"
        f"AI_AGILE_SCRATCH={_scratch_path(agent_session_id).strip()}\n"
        f"{mode_line}"
        f"{routing_reason_line}"
        f"{params_lines}"
        f"{routing_reason_section}\n"
        f"Before exiting, write your result to {_scratch_path(agent_session_id).strip()}/{_RESULT_FILENAME} "
        f"(the resolved AI_AGILE_SCRATCH path above — use the Write tool with this literal path; "
        f"see AGENTS.md's \"How you communicate\" for why). "
        f"A JSON object with these fields:\n"
        f"  outcome           (required) one of \"complete\", \"review\", \"blocked\"\n"
        f"  summary           (required) your own account of what you did, in plain words,\n"
        f"                    including when you did nothing\n"
        f"  undone            what you left, if anything — empty string when you finished it all\n"
        f"  message           short message for \"review\"/\"blocked\": what a person must act on\n"
        f"  output            the artefact you produced (a review, a PRD, a plan) — the\n"
        f"                    orchestrator posts this as a comment; you do not post it yourself\n"
        f"  expected_effect   what you believe you changed this run, e.g. {{\"commits\": true}}\n"
        f"  label_requests    [{{\"issue\": null, \"add\": [...], \"remove\": [...]}}] — \"issue\" null\n"
        f"                    means this work item; only requests matching your declared\n"
        f"                    allowed_labels are applied, the rest are silently dropped\n"
        f"  creates_issue     {{\"title\": ..., \"body\": ..., \"labels\": [...]}} — a new work item\n"
        f"                    for the orchestrator to raise on your behalf and stamp with the\n"
        f"                    step and flow that produced it; only honoured when this step\n"
        f"                    declares expected_effect.creates_issues\n"
        f"Do not print an AI_AGILE_STATUS sentinel — that mechanism is retired for agent-type "
        f"steps. The orchestrator reads the result file, applies the matching label, posts the "
        f"closing announcement and any artefact/label changes on your behalf."
    )

    return ResolvedInvocation(
        prompt=prompt,
        allowed_tools=extra_tools,
        denied_tools=list(agent_def.denied_tools),
        model=agent_model,
        max_turns=max_turns,
        session_id=agent_session_id,
    )


def invoke_agent(
    agent_def: AgentDef,
    work_item: WorkItem,
    dry_run: bool,
    repo: str,
    attempt: int = 0,
    agent_text_override: Optional[str] = None,
    default_extra_tools: Optional[list[str]] = None,
    *,
    cwd: Optional[str] = None,
    flow_env: Optional[dict] = None,
) -> AgentRunResult:
    """
    Invoke the agent via claude CLI.

    cwd (#373): for a commit_after step, the isolated worktree the agent
    should run in instead of the orchestrator's own working directory. None
    for every other step.

    Agents signal their outcome by writing one structured result to
    $AI_AGILE_SCRATCH/result.json (issue #400) -- see _read_step_result and
    the "Before exiting, write your result" text _resolve_agent_invocation
    injects into the prompt. The orchestrator reads that file, applies the
    matching label, and posts the closing announcement and any artefact
    comment / label changes on the agent's behalf. Agents must NOT call
    status.sh for ceremony -- set-wip, opening/closing announcements, and
    final label transitions are all handled here. :failed is applied by the
    orchestrator when the agent exits without a valid result after all
    retries are exhausted; :exhausted is applied when it ran out of its
    turn or wall-clock budget first (never retried).

    Returns an AgentRunResult with success/returncode/captured_tail and
    a rate_limited flag (set when a pause was written). Caller MUST NOT
    apply :failed when rate_limited is True -- the agent never got a fair
    run.
    """
    resolved = _resolve_agent_invocation(
        agent_def, work_item, repo, agent_text_override, default_extra_tools,
        cwd=cwd,
        invocation_mode=(flow_env or {}).get("AI_AGILE_INVOCATION_MODE"),
        routing_reason=(flow_env or {}).get("AI_AGILE_ROUTING_REASON", ""),
    )
    if resolved is None:
        agent_file = SUBMODULE_ROOT / ".claude/agents" / f"{agent_def.agent}.md"
        return AgentRunResult(
            success=False,
            captured_tail=f"Agent prompt file not found at {agent_file}.",
        )

    prompt = resolved.prompt
    agent_model = resolved.model
    max_turns = resolved.max_turns
    agent_session_id = resolved.session_id
    # Build env with headless execution mode -- every orchestrator-spawned
    # subprocess is axis-B headless regardless of the tick's trigger source.
    # _build_agent_env already sets AI_AGILE_EXECUTION_MODE="headless".
    # ai_agile_root=cwd keeps AI_AGILE_ROOT consistent with the subprocess's
    # actual working directory (#373) -- see _build_agent_env's docstring.
    agent_env = _build_agent_env(
        os.environ, repo, work_item, agent_session_id, agent_def.session_scope,
        ai_agile_root=cwd,
        flow_env=flow_env if flow_env is not None else _flow_context_env(agent_def, work_item),
    )

    # Run the declared "before" scripts. Inside invoke_agent, so each retry gets
    # its own setup -- an attempt must never read the previous attempt's files.
    scratch_dir = agent_env.get("AI_AGILE_SCRATCH", "")
    if scratch_dir and not dry_run:
        _run_lifecycle_scripts(
            agent_def.lifecycle_before, scratch_dir, agent_def.agent,
        )

    if dry_run:
        log.info(
            "    [DRY RUN] %s | model: %s | max_turns: %d | session: %s (uuid: %s) | prompt: %d chars",
            agent_def.agent, agent_model or "default", max_turns,
            agent_session_id, str(uuid.uuid5(_SESSION_NAMESPACE, agent_session_id)), len(prompt),
        )
        return AgentRunResult(success=True)

    # The claude CLI requires a valid UUID for --session-id.
    # Derive one deterministically from our human-readable key via UUID v5.
    # On retries (attempt > 0) we append "-r{attempt}" to the seed so each
    # retry gets a fresh UUID — avoids "Session ID already in use" when a
    # previous run's session was not cleaned up (e.g. CI job killed mid-run).
    session_uuid_seed = agent_session_id if attempt == 0 else f"{agent_session_id}-r{attempt}"
    agent_session_uuid = str(uuid.uuid5(_SESSION_NAMESPACE, session_uuid_seed))

    # The session id is deterministic on purpose: an agent REUSES the same Claude
    # conversation across orchestrator runs (continuity managed through the CLI).
    # But passing --session-id for an id that already exists errors ("Session ID
    # already in use") -- which strands re-runs in a persistent environment.
    # Resume the session when it already exists; create it (--session-id) only
    # when it does not (first run, or a fresh -r{attempt} retry id).
    #
    # Two separate questions, and the merge of #439 and #450 keeps both.
    #
    # WHETHER to resume is the step's own declaration, not an accident of which
    # transcripts happen to be on disk. A step that re-derives everything it
    # needs carries nothing worth resuming, and a resumed one answers from what
    # it concluded last time instead of re-checking -- cheap, fast and wrong
    # (issue #450). Such a step declares session.resume false and gets a
    # distinct id per invocation, so "already in use" cannot arise either.
    #
    # WHETHER A SESSION EXISTS is a question about the filesystem, and the
    # obvious way to ask it is wrong (issue #439). The CLI encodes the
    # subprocess cwd into its project-directory path, and a worktree-based
    # agent's cwd is not the orchestrator's, so a path rebuilt from
    # os.getcwd() never matches the real transcript location -- making
    # --resume unreachable for exactly the steps that run in worktrees. Glob
    # across all project dirs instead, which is correct whatever the cwd or
    # path-encoding scheme.
    #
    # Keeping only one of these would be a silent regression: the declaration
    # without the glob means a step that asked to resume never can.
    if not agent_def.session_resume:
        agent_session_uuid = str(uuid.uuid4())
        _session_flag = "--session-id"
    else:
        _claude_config_root = (
            os.environ.get("CLAUDE_CONFIG_DIR")
            or os.environ.get("HOME")
            or os.path.expanduser("~")
        )
        _projects_dir = Path(_claude_config_root) / ".claude" / "projects"
        _session_flag = "--session-id"
        if _projects_dir.is_dir() and any(
            _projects_dir.glob(f"*/{agent_session_uuid}.jsonl")
        ):
            _session_flag = "--resume"

    log.info("    Invoking agent: %s on %s #%d", agent_def.agent, work_item.kind, work_item.number)
    log.info("    session: %s (uuid: %s, scope=%s)", agent_session_id, agent_session_uuid, agent_def.session_scope)
    if agent_model:
        log.debug("    model: %s", agent_model)
    log.debug("    max_turns: %d | prompt: %d chars", max_turns, len(prompt))

    cmd = [
        "claude",
        "--allowedTools", ",".join(resolved.allowed_tools),
        # Pipeline agents do their work with the allowlisted tools only; they must
        # NOT spawn sub-agents or invoke skills/slash-commands. In a trusted
        # workspace the CLI exposes Task/Agent/Skill even though they are absent
        # from --allowedTools, which let prd-writer recursively re-invoke itself
        # via the maos-{agent}-i command (a ~440s nested sub-agent). Deny them explicitly.
        # Step-level deniedTools (resolved.denied_tools) are appended after the fixed
        # set; deny takes precedence over allow when both match a command string.
        "--disallowedTools", ",".join(["Task", "Agent", "Skill"] + resolved.denied_tools),
        "--output-format", "stream-json",
        "--verbose",                    # required alongside stream-json in --print mode
        "--max-turns", str(max_turns),
        _session_flag, agent_session_uuid,
    ]
    if agent_model:
        cmd += ["--model", agent_model]
    cmd += ["-p", prompt]

    # Preflight: the agent's Claude CLI needs some usable auth. Normally that is
    # ANTHROPIC_API_KEY (CI secret); when it is absent the CLI can still be
    # authenticated via a logged-in session (subscription / OAuth) whose
    # credentials live under $HOME (passed through in AGENT_ENV_PASSTHROUGH).
    # Only fail when NEITHER is available -- an unauthenticated launch otherwise
    # produces an auth-error the stream-json parser may misread as a rate-limit
    # pause, leaving the work item stuck in :wip.
    _warn_if_grants_dropped()

    if not _claude_cli_usable(agent_env):
        log.error(
            "  invoke_agent: the Claude CLI cannot authenticate with the agent's "
            "environment for %s on %s #%d. An interactive run inherits the "
            "session's own auth; a headless run needs ANTHROPIC_API_KEY or a "
            "logged-in CLI (`claude login`). Fix the auth, then retry.",
            agent_def.agent, work_item.kind, work_item.number,
        )
        return AgentRunResult(
            success=False,
            captured_tail=(
                "Configuration error: the Claude CLI cannot authenticate with "
                "the agent's environment. Interactive runs use this session's "
                "auth; headless runs need ANTHROPIC_API_KEY or `claude login`."
            ),
        )

    # Capture the stream-json output line-by-line. Each line is a JSON event;
    # we parse it immediately to extract agent text (for sentinel/rate-limit
    # detection) and token usage (from the result event). We also retain the
    # raw lines (capped) so the tail can appear in diagnostic comments.
    MAX_CAPTURED_LINES = 5000
    captured_lines: list[str] = []       # raw NDJSON lines (for diagnostics)
    acc = _StreamAccumulator()           # agent text + token usage from events

    # Per-step override of the pipeline-wide wall-clock budget (budgets.max_wall_seconds
    # in pipeline.json), same shape as max_turns above.
    wall_seconds = agent_def.max_wall_seconds or AGENT_TIMEOUT_SECONDS

    proc: subprocess.Popen | None = None
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env=agent_env,
            cwd=cwd,
        )
        deadline = time.monotonic() + wall_seconds
        # Wall-clock timer fires unconditionally — unlike the per-line check
        # below, it also fires when the agent hangs without emitting output.
        # _timed_out lets the loop raise TimeoutExpired with a clear message
        # even when stdout goes silent (no lines arrive to trigger the check).
        _timed_out = threading.Event()

        def _timer_callback() -> None:
            _timed_out.set()
            _terminate_subprocess(proc)
        _kill_timer = threading.Timer(wall_seconds, _timer_callback)
        _kill_timer.daemon = True
        _kill_timer.start()
        try:
            if proc.stdout is None:
                raise RuntimeError("subprocess stdout pipe unexpectedly None")
            for line in proc.stdout:
                # Mirror to our stderr so the subprocess log is visible in the
                # orchestrator's CI output. Verbosity controlled by _VERBOSE:
                # default emits only result-type events; --verbose emits all
                # non-system events. Non-JSON lines are always forwarded.
                if _should_emit_stream_line(line, _VERBOSE):
                    sys.stderr.write(line)
                if len(captured_lines) < MAX_CAPTURED_LINES:
                    captured_lines.append(line)
                # Shared with _accumulate_stream_text so tests cover this path.
                acc.feed(line)
                if time.monotonic() > deadline or _timed_out.is_set():
                    raise subprocess.TimeoutExpired(cmd, wall_seconds)
            # Timer may have fired and drained stdout without triggering the
            # per-line check above (process died between lines). Raise here so
            # the timeout path is always taken when the timer fired.
            if _timed_out.is_set():
                raise subprocess.TimeoutExpired(cmd, wall_seconds)
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            log.error("    Agent %s timed out on #%d", agent_def.agent, work_item.number)
            _terminate_subprocess(proc)
            agent_text = acc.text
            agent_tail = _captured_tail([l + "\n" for l in agent_text.splitlines()])
            return AgentRunResult(
                success=False,
                returncode=proc.returncode,
                captured_tail=(
                    f"Agent timed out after {wall_seconds}s.\n\n"
                    f"Last output:\n{agent_tail}"
                ),
                input_tokens=acc.input_tokens,
                output_tokens=acc.output_tokens,
                init_event=acc.init_event,
                result_event=acc.result_event,
                retry_count=acc.retry_count,
                retry_errors=list(acc.retry_errors),
                timed_out=True,
            )
        finally:
            _kill_timer.cancel()

        # Build the agent's text output for sentinel and rate-limit detection.
        # Text is accumulated from assistant message events (incremental) and
        # the result event (final); the sentinel appears at the end of this text.
        agent_text = acc.text
        agent_tail = _captured_tail([l + "\n" for l in agent_text.splitlines()])

        # On non-zero exit, check whether the cause was a rate-limit
        # error from the Anthropic API. If so, pause the pipeline so
        # subsequent runs back off rather than burning more requests.
        if proc.returncode != 0:
            is_limited, retry_after = detect_rate_limit(agent_text)
            if is_limited:
                until = pause_pipeline(
                    retry_after,
                    reason=(
                        f"Anthropic API rate limit while invoking "
                        f"{agent_def.agent} on {work_item.kind} #{work_item.number}"
                    ),
                )
                log.error(
                    "    Rate limit detected. Pipeline paused until %s.",
                    until.isoformat(),
                )
                return AgentRunResult(
                    success=False,
                    returncode=proc.returncode,
                    rate_limited=True,
                    captured_tail=agent_tail,
                    input_tokens=acc.input_tokens,
                    output_tokens=acc.output_tokens,
                    init_event=acc.init_event,
                    result_event=acc.result_event,
                    retry_count=acc.retry_count,
                    retry_errors=list(acc.retry_errors),
                )
            return AgentRunResult(
                success=False,
                returncode=proc.returncode,
                captured_tail=agent_tail,
                input_tokens=acc.input_tokens,
                output_tokens=acc.output_tokens,
                init_event=acc.init_event,
                result_event=acc.result_event,
                retry_count=acc.retry_count,
                retry_errors=list(acc.retry_errors),
            )

        return AgentRunResult(
            success=True,
            returncode=0,
            captured_tail=agent_tail,
            input_tokens=acc.input_tokens,
            output_tokens=acc.output_tokens,
            init_event=acc.init_event,
            result_event=acc.result_event,
            retry_count=acc.retry_count,
            retry_errors=list(acc.retry_errors),
        )

    except FileNotFoundError:
        log.error("    'claude' CLI not found. Install: npm install -g @anthropic-ai/claude-code")
        return AgentRunResult(
            success=False,
            captured_tail="claude CLI not found. Install with: npm install -g @anthropic-ai/claude-code",
        )


# ---------------------------------------------------------------------------
# Gate promotion
# ---------------------------------------------------------------------------

def promote_gated_agents(
    labels: set[str],
    agents: list[AgentDef],
    work_item: WorkItem,
    gh: GitHubClient,
    *,
    session_id: str = "",
    repo: str = "",
) -> set[str]:
    """Find every gated agent currently in :review whose gate label is
    now present, and transition it from :review to :complete.

    Why this exists. Both mid-run blocks (agent emits AI_AGILE_STATUS: review)
    and post-completion human gates (human_gate_after: true — orchestrator
    applies :review on the agent's behalf after it emits :complete) land the
    work item in :review. When the human applies the gate label
    (e.g. prd-writer:approved or prd-docs-updater:approved), no event reaches
    the agent — the orchestrator is the actor that closes the loop.

    Promotion only fires when the agent is **actually in :review**. If
    the human applies the gate label before the agent has run, the
    agent has no `:review` (or any other) status; we leave it alone so
    the agent runs first, applies `:review`, and is promoted on the
    next tick. If the agent is in any non-`:review` non-terminal state
    (`:wip`, `:blocked`, `:failed`), promotion is also skipped — those
    states each need their own resolution.

    Order of operations is **add :complete BEFORE remove :review** so
    that a crash mid-promotion leaves the work item with both labels
    rather than no agent status. The next tick observes `:complete`
    (terminal) and treats the agent as done; the stale `:review` is
    cleaned up by this same function on the next call.

    Returns the updated label set so the caller can use it for the
    per-agent eligibility loop without re-fetching from GitHub.
    """
    updated = set(labels)
    for agent_def in agents:
        if not agent_def.human_gate_after or not agent_def.human_gate_label:
            continue
        if work_item.kind not in agent_def.objects:
            continue

        review_label = agent_def.review_label
        complete_label = agent_def.complete_label
        gate_label = agent_def.human_gate_label
        requested_label = agent_def.status_label(STATUS_REQUESTED)

        # A gate label only counts when a human applied it. A prompt-injected
        # agent that self-applied its own {agent}:approved label (a bot actor
        # since PR #262) must NOT promote itself past the gate. Fail-closed on
        # any API error or inconclusive check (see _gate_label_human_applied,
        # MI-7). Short-circuit avoids the events lookup entirely when the
        # label is absent.
        gate_present = gate_label in updated and _gate_label_human_applied(
            gh, repo or gh.repo, work_item.number, gate_label,
        )
        review_present = review_label in updated
        complete_present = complete_label in updated
        requested_present = requested_label in updated

        # Rejection: human commented and applied :requested while the agent
        # is in :review. Remove :review so :requested is the highest-priority
        # status on the next pass, triggering a re-run in the per-agent loop.
        if review_present and requested_present and not gate_present and not complete_present:
            try:
                gh.remove_label(work_item.number, review_label)
                updated.discard(review_label)
                log.info(
                    "  REJECT  %-38s  :requested while in :review → clearing :review for re-run",
                    agent_def.agent,
                )
                if session_id:
                    _emit_audit_event(_make_audit_event(
                        session_id, "gate.rejected", repo or gh.repo,
                        work_item=work_item, agent=agent_def.agent,
                        outcome_status="requested",
                        outcome_detail="human applied :requested — agent will re-run and read feedback",
                    ))
            except Exception as exc:
                log.error(
                    "  could not clear :review for rejection of %s on #%d: %s — pipeline state may be inconsistent",
                    agent_def.agent, work_item.number, exc,
                )
            continue

        # Standard promotion: gate applied while agent is in :review.
        if gate_present and review_present:
            try:
                # Add :complete first so a crash between add and remove
                # leaves the issue with both labels; the next tick sees
                # :complete and treats the agent as done regardless of
                # :review still being present.
                if not complete_present:
                    gh.add_label(work_item.number, complete_label)
                    updated.add(complete_label)
                gh.remove_label(work_item.number, review_label)
                updated.discard(review_label)
                # Clean up a stale :requested that arrived simultaneously with
                # :approved — promotion wins but :requested must not linger.
                if requested_label in updated:
                    try:
                        gh.remove_label(work_item.number, requested_label)
                        updated.discard(requested_label)
                    except Exception:
                        pass  # best-effort; stale label is cosmetic only
                log.info(
                    "  PROMOTE %-38s  %s applied → :review → :complete",
                    agent_def.agent, gate_label,
                )
                if session_id:
                    _emit_audit_event(_make_audit_event(
                        session_id, "gate.approved", repo or gh.repo,
                        work_item=work_item, agent=agent_def.agent,
                        outcome_status="complete",
                        outcome_detail=f"{gate_label} applied by human",
                    ))
            except Exception as exc:
                log.error(
                    "  could not promote %s on #%d: %s — pipeline state may be inconsistent",
                    agent_def.agent, work_item.number, exc,
                )
            continue

        # All other states (gate present without :review; gate present
        # with :wip / :blocked / :failed; gate not present at all) are
        # left alone. The agent runs / re-runs / is unblocked through
        # its normal flow; promotion only applies to the explicit
        # :review → :complete handoff.
    return updated


# ---------------------------------------------------------------------------
# Failure handling
# ---------------------------------------------------------------------------

def _apply_failed(
    gh: GitHubClient,
    agent_def: AgentDef,
    work_item: WorkItem,
    result: AgentRunResult,
    *,
    reason: str = "",
    heading: str = "",
) -> None:
    """Apply :failed for an agent, clear any other non-terminal status it
    left behind, and post a diagnostic comment that includes the tail
    of the agent's captured output.

    Each step is wrapped in its own try/except so a partial failure
    (e.g. comment post fails after label was applied) is logged but
    never silently masks the :failed signal.

    Args:
        reason: Optional human-readable cause override for the comment footer.
            When set (and heading is not), it also changes the default heading
            from "exited with an error" to "completed — post-run step failed",
            implying the agent itself succeeded but a subsequent orchestrator
            step failed. Pass an explicit heading= to override this behaviour.
        heading: Optional heading override. When set it replaces the default
            heading so callers can distinguish retry-exhaustion failures from
            generic non-zero exits.
    """
    # Clear any non-terminal status the agent may have left behind so
    # the work item has exactly one status label after this. We only
    # touch this agent's labels — humans manage their own (skipped).
    for stale in (STATUS_WIP, STATUS_REVIEW, STATUS_BLOCKED, STATUS_REQUESTED):
        try:
            gh.remove_label(work_item.number, agent_def.status_label(stale))
        except Exception as exc:  # pragma: no cover — best-effort cleanup
            log.debug(
                "  could not remove %s during failed transition: %s",
                agent_def.status_label(stale), exc,
            )

    # Apply the :failed label. This is the load-bearing signal — if
    # everything else fails, the label is still on the issue and the
    # pipeline will halt.
    try:
        gh.add_label(work_item.number, agent_def.failed_label)
    except Exception as exc:
        log.error(
            "  could not apply %s on #%d: %s — pipeline state may be inconsistent",
            agent_def.failed_label, work_item.number, exc,
        )

    # Post the diagnostic comment. Wrapped because a comment-post
    # failure (rate limit, transient API blip, missing scope) must not
    # crash the orchestrator — the :failed label above is what gates
    # the pipeline.
    detail = result.captured_tail or "(no captured output)"
    footer = (
        reason
        if reason
        else "_Posted by the orchestrator after the agent subprocess exited non-zero "
             "without one of the three terminal status calls (set-complete / set-review / set-blocked)._"
    )
    heading = (
        heading
        if heading
        else (
            f"### `{agent_def.agent}` completed — post-run step failed"
            if reason
            else f"### `{agent_def.agent}` exited with an error"
        )
    )
    body_parts = [
        heading,
        "",
        f"Return code: `{result.returncode if result.returncode is not None else 'unknown'}`",
        "",
        "**Last output (tail):**",
        "",
        "```",
        detail,
        "```",
        "",
        "**To recover:**",
        f"- Fix the underlying error, then **remove** the `{agent_def.failed_label}` label to retry, or",
        f"- Apply the `{agent_def.skipped_label}` label to bypass this agent on this item.",
        "",
        footer,
    ]
    body = "\n".join(body_parts)
    try:
        gh.post_comment(work_item.number, body)
    except Exception as exc:
        log.error(
            "  could not post failure comment on #%d (%s); :failed label is still applied. "
            "Detail follows in this log:\n%s",
            work_item.number, exc, body,
        )


def _apply_exhausted(
    gh: "GitHubClient", agent_def: AgentDef, work_item: WorkItem, result: AgentRunResult,
    *, salvage: Optional[dict] = None,
) -> None:
    """Apply :exhausted -- the step ran out of turn or wall-clock budget
    before it could write a result. Distinct from :failed (a crash): the
    step didn't break, it just didn't finish inside the budget it was
    given, so the recovery instruction is "raise the budget or shrink the
    step", not "read the logs" (PRODUCT.md, "A step returns exactly one of
    five outcomes"). Mirrors _apply_failed's structure and best-effort
    error handling.

    `salvage`, when given (see _salvage_exhausted_worktree), describes
    partial work pushed from the run's worktree before it was torn down
    (issue #445): {"sha": ..., "commits": ..., "stray": [...]}. When
    present, this also applies {agent}:exhausted-partial alongside
    {agent}:exhausted and names it (and any stray root-level files) in the
    recovery comment, so a human reviewing the exhaustion knows there is
    something to inspect rather than starting from zero.
    """
    for stale in (STATUS_WIP, STATUS_REVIEW, STATUS_BLOCKED, STATUS_REQUESTED):
        try:
            gh.remove_label(work_item.number, agent_def.status_label(stale))
        except Exception as exc:  # pragma: no cover — best-effort cleanup
            log.debug(
                "  could not remove %s during exhausted transition: %s",
                agent_def.status_label(stale), exc,
            )

    try:
        gh.add_label(work_item.number, agent_def.exhausted_label)
    except Exception as exc:
        log.error(
            "  could not apply %s on #%d: %s — pipeline state may be inconsistent",
            agent_def.exhausted_label, work_item.number, exc,
        )

    # Cleared unconditionally first so a prior exhaustion's partial-work
    # label never survives describing a worktree this run already discarded.
    _partial_label = f"{agent_def.label_key}:exhausted-partial"
    try:
        gh.remove_label(work_item.number, _partial_label)
    except Exception as exc:  # pragma: no cover — best-effort cleanup
        log.debug(
            "  could not remove stale %s during exhausted transition: %s",
            _partial_label, exc,
        )
    if salvage:
        try:
            gh.add_label(work_item.number, _partial_label)
        except Exception as exc:
            log.error(
                "  could not apply %s on #%d: %s",
                _partial_label, work_item.number, exc,
            )

    _which_budget = "wall-clock" if result.timed_out else "turn"
    detail = result.captured_tail or "(no captured output)"
    body_parts = [
        f"### `{agent_def.agent}` exhausted its {_which_budget} budget",
        "",
        f"Return code: `{result.returncode if result.returncode is not None else 'unknown'}`",
        "",
    ]
    if salvage:
        _stray_note = (
            f" **{len(salvage['stray'])} file(s) landed at the repository root: "
            f"{', '.join(salvage['stray'])}.**" if salvage.get("stray") else ""
        )
        body_parts += [
            f"**Partial work was recovered.** {salvage['commits']} commit(s) left in the "
            f"worktree were pushed to the branch (`{salvage['sha'][:12]}`) before it was "
            f"torn down, labeled `{_partial_label}`. This is unreviewed -- the step never "
            f"reached its own self-review (Step 6/validate) or wrote a result -- inspect "
            f"before building on it or opening a PR from it.{_stray_note}",
            "",
        ]
    body_parts += [
        "**Last output (tail):**",
        "",
        "```",
        detail,
        "```",
        "",
        "**To recover:**",
        f"- Raise this step's `{'max_wall_seconds' if result.timed_out else 'max_turns'}` budget "
        f"in pipeline.json, or make the step smaller, then **remove** the "
        f"`{agent_def.exhausted_label}` label to retry, or",
        f"- Apply the `{agent_def.skipped_label}` label to bypass this agent on this item.",
        "",
        "_Posted by the orchestrator — this run is never retried automatically, "
        "since the budget itself does not change between runs._",
    ]
    body = "\n".join(body_parts)
    try:
        gh.post_comment(work_item.number, body)
    except Exception as exc:
        log.error(
            "  could not post exhaustion comment on #%d (%s); :exhausted label is still applied. "
            "Detail follows in this log:\n%s",
            work_item.number, exc, body,
        )


# ---------------------------------------------------------------------------
# Core orchestration logic
# ---------------------------------------------------------------------------

# Per-run git worktree isolation (issue #373, #404). Each commit_after run
# checks out its issue branch into its own worktree here rather than the
# orchestrator's own shared checkout, so a concurrent run on a different
# issue cannot move this run's HEAD out from under it. Placed under
# AI_AGILE_ROOT/.worktrees/orchestrator/ (outside the framework-managed
# .claude/ tree so the .claude/ read-only lock from issue #446 does not
# prevent git worktree add from creating new subdirectories here).
# Falls back to SUBMODULE_ROOT when AI_AGILE_ROOT is not set (self-hosting).
_WORKTREE_ROOT = (
    Path(os.environ.get("AI_AGILE_ROOT", str(SUBMODULE_ROOT)))
    / ".worktrees"
    / "orchestrator"
)


def _run_worktree_path(issue_branch: str) -> Path:
    """Deterministic worktree directory for one issue branch."""
    _safe = re.sub(r"[^A-Za-z0-9._-]", "-", issue_branch)
    return _WORKTREE_ROOT / _safe


def _recover_unpushed_commits(issue_branch: str) -> None:
    """Push commits a previous run committed but never got to push, before
    the branch is reset for a fresh worktree.

    PRODUCT.md, "What lands in git": a later tick pushes a branch left ahead
    of its remote, recovering by reading what is actually there rather than
    what a record claims. Complements _salvage_exhausted_worktree, which
    covers the same already-committed case immediately at exhaustion, before
    the worktree is torn down, rather than waiting for a next run of this
    branch to happen.

    The actual git work (best-effort by design -- see the script) runs as a
    standalone script per STD-ARCH-035 (issue #495):
    scripts/recover-unpushed-commits.sh. This function only resolves
    the script, invokes it, and relays its diagnostic output -- never raises.

    Invoked with no env= override (STD-SEC-022 exception, ADR-003): the
    GIT_CONFIG_COUNT/GIT_CONFIG_KEY_N/GIT_CONFIG_VALUE_N git-push auth
    header main() sets up is a dynamically-numbered family, not a fixed set
    of names -- a static allowlist naming only *_0 silently produces a
    broken, inconsistent git config whenever more entries are present (this
    is not hypothetical: it broke this exact function's own tests, since
    this repo's sandboxed dev environment sets three GIT_CONFIG_* entries of
    its own for git's github.com routing). Same shape as
    _salvage_exhausted_worktree's call to salvage-exhausted-worktree.sh.
    """
    script = _orchestration_script_path("scripts/recover-unpushed-commits.sh")
    if not script.exists():
        log.warning(
            "recover-unpushed-commits.sh not found at %s -- skipping recovery for %s",
            script, issue_branch,
        )
        return
    try:
        proc = subprocess.run(
            ["bash", str(script), issue_branch],
            capture_output=True, text=True, timeout=60,
        )
    except subprocess.TimeoutExpired:
        log.warning("recover-unpushed-commits.sh timed out for %s", issue_branch)
        return
    except FileNotFoundError:
        log.warning("bash not found in PATH -- skipping recovery for %s", issue_branch)
        return

    for line in proc.stderr.splitlines():
        if line.strip():
            log.warning("  worktree: %s", line.strip())


def _release_branch_from_main_checkout(issue_branch: str) -> None:
    """Detach the main checkout when it holds `issue_branch` (issue #822).

    `git worktree add -B <branch>` cannot reset a branch another working tree has
    checked out, and the step setup then fails. A step that ran git in the shared
    checkout (docs or PR creation) can leave it on the issue branch. When the
    holder is the main checkout and it is clean, detach it so this run's own
    worktree can take the branch. A branch held by any other worktree (another
    run's own) is left alone, and a dirty main checkout is never touched: it
    raises with the cause and the fix. Does nothing if git lists no holder.
    """
    listing = subprocess.run(
        ["git", "worktree", "list", "--porcelain"],
        check=False, capture_output=True, text=True,
    )
    out = listing.stdout if isinstance(listing.stdout, str) else ""
    entries = []
    for block in out.strip().split("\n\n"):
        fields = dict(
            line.partition(" ")[::2] for line in block.splitlines() if line.strip()
        )
        if fields:
            entries.append(fields)
    if not entries:
        return
    main_path = entries[0].get("worktree")  # git lists the main working tree first
    for entry in entries:
        if entry.get("branch") != f"refs/heads/{issue_branch}":
            continue
        holder = entry.get("worktree")
        if not holder or holder != main_path:
            continue
        status = subprocess.run(
            ["git", "-C", holder, "status", "--porcelain"],
            check=False, capture_output=True, text=True,
        )
        if isinstance(status.stdout, str) and status.stdout.strip():
            raise RuntimeError(
                f"branch {issue_branch} is checked out in the main checkout "
                f"({holder}), which has uncommitted changes, so this step cannot "
                f"take it into its own worktree. Commit or stash them, or run "
                f"`git -C {holder} switch --detach`; then remove the step's "
                f":failed label and drive the issue again."
            )
        subprocess.run(
            ["git", "-C", holder, "checkout", "--quiet", "--detach"],
            check=True, capture_output=True, text=True,
        )
        log.info(
            "  worktree: detached the main checkout (%s) from %s so the run can "
            "use its own worktree (#822)", holder, issue_branch,
        )


def _create_run_worktree(issue_branch: str) -> str:
    """Create an isolated git worktree checked out to `issue_branch`.

    Fetches the branch, then `git worktree add`s it into its own directory
    (rather than checking it out in the orchestrator's own shared working
    tree) so a concurrent run on a different issue cannot move this run's
    HEAD (#373). Raises on any failure -- the caller must fail the run
    loudly rather than fall back to the shared working tree.

    Stays inline per ADR-002 (STD-ARCH-035 exception): load-bearing with no
    fallback -- a step cannot run at all without its worktree, so this must
    not depend on a script being resolvable on the current branch (the same
    reasoning that keeps _push_step_branch inline).
    """
    _WORKTREE_ROOT.mkdir(parents=True, exist_ok=True)
    path = _run_worktree_path(issue_branch)
    if path.exists():
        # Debris from a run killed mid-flight -- a prior worktree may still
        # be registered here regardless of how that run ended (issue #495:
        # this is the sole cleanup path now, not a fallback behind a signal
        # handler). Clear it before adding a fresh one rather than colliding
        # with it.
        subprocess.run(
            ["git", "worktree", "remove", "--force", str(path)],
            check=False, capture_output=True,
        )
        shutil.rmtree(path, ignore_errors=True)
    subprocess.run(["git", "worktree", "prune"], check=False, capture_output=True)
    try:
        subprocess.run(
            ["git", "fetch", "origin", issue_branch],
            check=True, capture_output=True, text=True,
        )
        _recover_unpushed_commits(issue_branch)
        _release_branch_from_main_checkout(issue_branch)
        subprocess.run(
            ["git", "worktree", "add", "--force", "-B", issue_branch, str(path), f"origin/{issue_branch}"],
            check=True, capture_output=True, text=True,
        )
    except subprocess.CalledProcessError as exc:
        # str(CalledProcessError) omits stderr even though capture_output=True
        # captured it -- without this, the :failed diagnostic comment a human
        # reads never shows the actual git error.
        _stderr = (exc.stderr or "").strip()
        _hint = ""
        if "used by worktree" in _stderr:
            _hint = (
                " -- another working tree has this branch checked out; free it "
                "(git switch --detach in that tree), then remove the step's "
                ":failed label and drive the issue again"
            )
        raise RuntimeError(f"{exc}: {_stderr}{_hint}") from exc
    return str(path)


def _remove_run_worktree(path: str) -> None:
    """Tear down a worktree created by _create_run_worktree. Best-effort --
    cleanup must never raise, since it runs on every break path after the
    run's own outcome has already been decided.

    Stays inline per ADR-002 (STD-ARCH-035 exception), grouped with
    _create_run_worktree as its teardown counterpart."""
    if not path:
        return
    try:
        subprocess.run(
            ["git", "worktree", "remove", "--force", path],
            check=False, capture_output=True,
        )
        shutil.rmtree(path, ignore_errors=True)
    except Exception as exc:
        log.warning("could not remove worktree %s: %s", path, exc)


def _evaluate_skip_if(
    agent_def: AgentDef,
    work_item: WorkItem,
    repo: str,
    gh: "GitHubClient",
) -> tuple[str, str]:
    """Evaluate the step's skip_if script in a read-only throwaway worktree.

    Returns a (verdict, reason) pair where verdict is one of:
      "skip"    -- script exited 0; reason is the script's last output line
      "run"     -- script exited 1; reason is ""
      "blocked" -- script missing, timed out, or exited with any other code;
                   reason names the cause

    The worktree is checked out detached at the branch head so the script has
    read access to the branch's current state without being able to advance any
    branch ref. It is removed before this function returns, whether or not the
    script succeeded.

    Only issue-kind work items are supported; a PR-kind item with skip_if
    declared will return blocked with 'no branch resolved for this step'.
    """
    skip_if = agent_def.skip_if
    if not skip_if:
        return ("run", "")

    script_rel = skip_if.get("script", "")
    if not script_rel:
        return ("blocked", "skip_if.script is missing or empty")

    # Defense-in-depth: reject absolute paths and traversal segments even when
    # validate.py has already enforced these constraints at config load time.
    _script_path_check = Path(script_rel)
    if _script_path_check.is_absolute() or ".." in _script_path_check.parts:
        return ("blocked", "skip_if.script must be a repo-relative path without traversal")

    issue_branch = step_branch(agent_def, work_item) if work_item.kind == "issue" else None
    if not issue_branch:
        return ("blocked", "skip_if: no branch resolved for this step")

    worktree_path: str = ""
    try:
        try:
            subprocess.run(
                ["git", "fetch", "origin", issue_branch],
                check=True, capture_output=True, text=True, timeout=60,
            )
        except subprocess.CalledProcessError as exc:
            log.warning("skip_if: could not fetch branch %s: %s", issue_branch, exc.stderr.strip())
            return ("blocked", f"skip_if: could not fetch branch {issue_branch} (see orchestrator log)")
        except subprocess.TimeoutExpired:
            return ("blocked", f"skip_if: fetch timed out for branch {issue_branch}")

        # Resolve the branch's current HEAD SHA from the remote ref.
        try:
            sha_result = subprocess.run(
                ["git", "rev-parse", f"origin/{issue_branch}"],
                check=True, capture_output=True, text=True, timeout=10,
            )
            branch_sha = sha_result.stdout.strip()
        except Exception:
            branch_sha = ""

        # Check out the branch HEAD detached — read-only, no branch ref advanced.
        wt_dir = Path(tempfile.mkdtemp(prefix="ai-agile-skipif-"))
        worktree_path = str(wt_dir)
        try:
            subprocess.run(
                ["git", "worktree", "add", "--detach", worktree_path, f"origin/{issue_branch}"],
                check=True, capture_output=True, text=True, timeout=60,
            )
        except subprocess.CalledProcessError as exc:
            log.warning("skip_if: worktree setup failed: %s", exc.stderr.strip())
            return ("blocked", "skip_if: worktree setup failed (see orchestrator log)")
        except subprocess.TimeoutExpired:
            return ("blocked", "skip_if: worktree setup timed out")

        script_path = Path(worktree_path) / script_rel
        if not script_path.exists():
            return ("blocked", f"skip_if: script missing: {script_rel}")

        # Resolve PR number for environment.
        pr_number: Optional[int] = None
        try:
            pr_number = _resolve_pr_number(gh, agent_def, work_item)
        except Exception:
            pass

        env: dict[str, str] = {k: os.environ[k] for k in _SCRIPT_AGENT_ENV_VARS if k in os.environ}
        env["REPO"] = repo
        env["AI_AGILE_ISSUE"] = str(work_item.number)
        env["AI_AGILE_PR"] = str(pr_number) if pr_number is not None else ""
        env["AI_AGILE_BRANCH_SHA"] = branch_sha
        env["ISSUE_NUMBER"] = str(work_item.number)
        if pr_number is not None:
            env["PR_NUMBER"] = str(pr_number)
        env.update(_flow_context_env(agent_def, work_item))

        try:
            proc = subprocess.run(
                ["bash", str(script_path)],
                cwd=worktree_path,
                env=env,
                capture_output=True,
                text=True,
                timeout=SCRIPT_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired:
            return ("blocked", "skip_if: script timed out")
        except FileNotFoundError:
            return ("blocked", "skip_if: bash not found")

        last_line = proc.stdout.strip().splitlines()[-1].strip() if proc.stdout.strip() else ""

        if proc.returncode == 0:
            return ("skip", last_line)
        elif proc.returncode == 1:
            return ("run", "")
        else:
            reason = f"skip_if: script exited {proc.returncode}"
            if last_line:
                reason = f"{reason}: {last_line}"
            return ("blocked", reason)

    finally:
        if worktree_path:
            try:
                subprocess.run(
                    ["git", "worktree", "remove", "--force", worktree_path],
                    check=False, capture_output=True, timeout=30,
                )
                shutil.rmtree(worktree_path, ignore_errors=True)
            except Exception:
                pass


def _should_run(
    agent_def: AgentDef,
    work_item: WorkItem,
    labels: set,
    pipeline_map: dict,
    concurrency: Optional[ComponentClaims],
    gh=None,
    repo: str = "",
    manual_override: bool = False,
    active_stop_level: int = 0,
    skip_dependency_check: bool = False,
) -> Optional[bool]:
    """Evaluate whether an agent should be dispatched for a work item.

    Returns True to dispatch, False to skip (continue to next agent),
    or None to stop processing agents for this work item (per-tick launch
    budget hit).
    """
    # A schedule-triggered step declares no "kind" in its trigger, so
    # agent_def.objects is empty -- `work_item.kind not in []` is always
    # True, which would refuse every work_item.kind unconditionally and
    # make manual_override below unreachable. Guard the same way the
    # --print-prompt resolve path already does (see the agent_def.objects
    # check a few hundred lines down in the CLI's prompt-resolution branch):
    # an empty objects list means "no kind restriction", not "no kind
    # matches".
    if agent_def.objects and work_item.kind not in agent_def.objects:
        return False

    # A scheduled flow has no work item to be eligible against; its steps are
    # dispatched by cadence (see _run_scheduled_flows), never by this loop.
    # manual_override bypasses this guard so --interactive-result can apply a
    # person-produced result for a schedule-triggered step to a specific issue.
    if agent_def.flow_schedule and not manual_override:
        log.info(
            "  skip %-40s  [schedule-triggered; pass --manual-override to apply interactively]",
            agent_def.agent,
        )
        return False

    # An event-triggered flow (e.g. pull_request.closed) has no work item;
    # its steps are dispatched by _run_pr_merge_flows, never by this loop.
    if agent_def.flow_event and not manual_override:
        log.info(
            "  skip %-40s  [event-triggered (%s); dispatched by _run_pr_merge_flows]",
            agent_def.agent, agent_def.flow_event,
        )
        return False

    # Flow membership (issue #406): the flow says what makes an item its own.
    # A step is only reachable on an item that entered its flow.
    if agent_def.flow_labels and not set(agent_def.flow_labels).issubset(labels):
        log.debug(
            "  skip %-40s  [flow %r requires labels: %s]",
            agent_def.agent, agent_def.flow, ", ".join(sorted(agent_def.flow_labels)),
        )
        return False

    if agent_def.flow_classifications and work_item.kind == "issue":
        _classification = get_work_item_classification(work_item)
        if _classification not in agent_def.flow_classifications:
            log.debug(
                "  skip %-40s  [flow %r requires classification: %s]",
                agent_def.agent, agent_def.flow, ", ".join(sorted(agent_def.flow_classifications)),
            )
            return False

    # trigger.labels: additional labels that must ALL be present for this step,
    # beyond whatever fires it -- what lets steps inside one flow vary by a
    # dimension (e.g. size) without becoming a separate flow. Enforced even for
    # a :requested manual override: it scopes what the step is for, and
    # :requested bypasses only the trigger-label sequencing check.
    _required_labels = (agent_def.trigger or {}).get("labels") or []
    if _required_labels and not set(_required_labels).issubset(labels):
        log.debug(
            "  skip %-40s  [trigger.labels not all present: %s]",
            agent_def.agent, ", ".join(sorted(_required_labels)),
        )
        return False

    if agent_def.exclude_classifications and work_item.kind == "issue":
        _classification = get_work_item_classification(work_item)
        if _classification and _classification in agent_def.exclude_classifications:
            log.debug(
                "  skip %-40s  [classification '%s' excluded]",
                agent_def.agent, _classification,
            )
            return False

    if agent_def.exclude_labels:
        _blocking_label = next(
            (lbl for lbl in agent_def.exclude_labels if lbl in labels), None
        )
        if _blocking_label:
            log.debug(
                "  skip %-40s  [label '%s' excludes this agent]",
                agent_def.agent, _blocking_label,
            )
            return False

    # Per-step stop level check. In headless runs, block the step when the
    # active stop level covers it (stop_on_level <= active_stop_level).
    # active_stop_level is computed once by the caller (process_work_item)
    # to avoid repeated file reads and to keep this function testable without
    # file system mocks. Interactive runs do not receive a non-zero
    # active_stop_level from process_work_item (the _HEADLESS gate there
    # handles the log-and-ignore behaviour).
    if _HEADLESS and active_stop_level > 0 and agent_def.stop_on_level <= active_stop_level:
        log.info(
            "  stop %-40s  [stop level %d covers stop_on_level %d]",
            agent_def.agent, active_stop_level, agent_def.stop_on_level,
        )
        return False

    current_status = agent_status(labels, agent_def.label_key)

    # A step that finishes its own work in pieces (unit: sub_item) is done with
    # ONE piece when it completes, not with the item: while any child of its own
    # remains open it becomes eligible again on a later tick, one piece per
    # invocation, each committed as it goes (PRODUCT.md, "The unit of work
    # shrinks; the contract does not").
    if (
        current_status == STATUS_COMPLETE
        and agent_def.unit == "sub_item"
        and work_item.kind == "issue"
        and gh is not None
        and select_sub_item(find_child_items(gh, work_item.number)) is not None
    ):
        log.debug(
            "  again %-40s  [unit: sub_item, open child remains]", agent_def.agent,
        )
        current_status = None

    # A :complete recording a subject that is no longer the current one is
    # superseded: it has not become false, it has become about something else
    # (PRODUCT.md, "Superseded is not the same as wrong"). The step runs again
    # and replaces its own record -- which is the step correcting itself, not a
    # repair of anything it does not own.
    #
    # Both sides must be established for that to hold. An unrecorded subject,
    # an unreadable one, or a step with no subject at all leaves the record
    # alone: not knowing is not evidence of staleness.
    if current_status == STATUS_COMPLETE and gh is not None:
        _recorded = _recorded_subject(gh, agent_def, work_item)
        if _recorded is not None:
            _current = step_subject(gh, agent_def, work_item)
            if _current is not None and _current != _recorded:
                log.info(
                    "  again %-40s  [superseded: recorded %s, now %s]",
                    agent_def.agent, _recorded[:12], _current[:12],
                )
                current_status = None

    # :requested is a person's own instruction to run this step now (PRODUCT.md,
    # "Run this step on this item now, whatever its normal trigger would say").
    # agent_status() resolves ties by priority, so a coexisting terminal or halt
    # label -- the common case, since the override is usually applied on top of
    # a step that already finished -- would otherwise win and the override would
    # never be seen below. Checked directly against the label set rather than
    # current_status for that reason. The one label it must not override is
    # :wip: a run is already in flight, and starting a second one would race it.
    if (
        _is_manual_trigger(agent_def, labels)
        and current_status != STATUS_IN_PROGRESS
    ):
        current_status = STATUS_REQUESTED

    if current_status in (STATUS_COMPLETE, STATUS_FAILED, STATUS_EXHAUSTED, STATUS_SKIPPED):
        log.debug("  skip %-40s  [%s]", agent_def.agent, current_status)
        return False

    if current_status == STATUS_IN_PROGRESS:
        log.info("  wait %-40s  [wip]", agent_def.agent)
        return False

    # :review means awaiting a gate label or human reject; :blocked means
    # human intervention required. Re-invoking without human action would
    # loop indefinitely or duplicate the artefact.
    if current_status in HALT_STATUSES:
        log.info("  halt %-40s  [%s]", agent_def.agent, current_status)
        return False

    # :requested is a manual override — bypass trigger check.
    _manual_trigger = (current_status == STATUS_REQUESTED)

    if not _manual_trigger and not trigger_label_present(labels, agent_def):
        log.debug(
            "  skip %-40s  [trigger not met: %s]",
            agent_def.agent,
            agent_def.trigger.get("label", "event/schedule"),
        )
        return False

    if not dependencies_complete(
        labels, agent_def, pipeline_map,
        gh=gh, repo=repo, work_item_number=work_item.number,
    ):
        if not skip_dependency_check:
            log.debug("  skip %-40s  [dependencies unmet]", agent_def.agent)
            return False
        # An explicit, single-step, single-issue request to run anyway (issue
        # #708): a person who has judged the prerequisites unnecessary for this
        # run, e.g. a hotfix. Say so loudly so what this run produces is never
        # mistaken for the output of the normal gated sequence.
        log.warning(
            "  run  %-40s  [dependencies unmet -- BYPASSED by --skip-dependency-check; "
            "this step is not running through the normal gated sequence]",
            agent_def.agent,
        )

    # A condition about the item's other work (issue #406): "every child is
    # closed" for a coordinating step that has been waiting, or "at least one
    # child is open" for a step that finishes its own work in pieces. Read
    # here, with every other eligibility condition, so declaring one takes no
    # new orchestrator code.
    _children_condition = _step_reads_children(agent_def)
    if _children_condition or agent_def.unit == "sub_item":
        if work_item.kind != "issue" or gh is None:
            return False
        _children = find_child_items(gh, work_item.number)
        if _children_condition and not children_condition_met(_children_condition, _children):
            log.debug(
                "  skip %-40s  [children %s not met: %d open of %d]",
                agent_def.agent, _children_condition,
                len(_open_children(_children)), len(_children),
            )
            return False
        if agent_def.unit == "sub_item" and select_sub_item(_children) is None:
            log.debug(
                "  skip %-40s  [unit: sub_item with no open child to address]",
                agent_def.agent,
            )
            return False

    if concurrency is not None:
        _components = _work_item_components(work_item)
        # Headless is one process at a time (only one tick ever runs, per
        # PRODUCT.md's own concurrency guarantee), so its settled in-memory
        # claims are trustworthy. Interactive is genuinely several
        # unserialised processes, so it reads GitHub's labels fresh instead
        # of trusting this process's own possibly-stale snapshot.
        _claims = concurrency if _HEADLESS else _fresh_component_claims(gh, work_item.number)
        if not _claims.can_claim(_components):
            log.info(
                "  wait %-40s  [component claim unavailable: %s]",
                agent_def.agent, _claims.block_description(_components),
            )
            return False
        # Per-tick launch budget: stop the loop when hit.
        if concurrency.tick_launch_count >= MAX_LAUNCHES_PER_TICK:
            log.info(
                "  ceiling %-38s  [max launches per tick: %d/%d launched this tick]",
                agent_def.agent, concurrency.tick_launch_count, MAX_LAUNCHES_PER_TICK,
            )
            return None

    return True


# ---------------------------------------------------------------------------
# Stale :wip reclaim (MI-4, issue #407)
#
# A step can just stop existing: the machine running it is lost, or the process
# is killed outright. Nothing is returned and the :wip it held stays where it
# is, blocking the item forever. No in-process handler can help here -- kill
# -9, an OOM kill and a lost host all bypass one, and issue #495 removed the
# SIGTERM/SIGINT handler that used to make the graceful-kill case faster,
# since it only ever raced this same reclaim rather than covering ground this
# doesn't.
#
# So the reclaim is something a LATER tick does, by looking at the label rather
# than the run: a :wip older than what that step could legitimately still be
# spending cannot still be running, so the orchestrator takes the lock back,
# records the step as failed, and says why.
# ---------------------------------------------------------------------------

LOCK_RECLAIMED_EVENT = "lock.reclaimed"

# Slack on top of a step's own allowance before its :wip is called stranded.
# The claim comment is posted before the step starts and the mutex is still
# held while the orchestrator runs the step's post_steps and git_ops, so the
# label legitimately outlives the step's compute budget by a little.
WIP_RECLAIM_GRACE_SECONDS = 300

_ANNOUNCEMENT_JSON_RE = re.compile(r"```json\s*\n(.*?)\n```", re.DOTALL)


def _wip_lease_seconds(agent_def: AgentDef) -> int:
    """How long this step's :wip can legitimately be held.

    Its wall-clock budget bounds ONE attempt; the mutex is held across the
    whole retry allowance, so a step with max_retries: 1 holds it for up to two
    budgets. Reclaiming on a single budget would take the lock off a step that
    is still legitimately on its second attempt.
    """
    wall = agent_def.max_wall_seconds or AGENT_TIMEOUT_SECONDS
    return (agent_def.max_retries + 1) * int(wall) + WIP_RECLAIM_GRACE_SECONDS


def _announcement_payload(body: str) -> Optional[dict]:
    """The JSON object inside an announcement comment, or None if unreadable."""
    match = _ANNOUNCEMENT_JSON_RE.search(body)
    if not match:
        return None
    try:
        payload = json.loads(match.group(1))
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None


# Comment bodies read during one tick. The supersession check runs for every
# :complete step declaring resolve_pr_number, and each call would otherwise walk
# the item's whole comment list again -- paginated at 100, uncached, several
# requests per step on a long-running issue, purely to decide nothing changed.
#
# Keyed by (repo, number), not by number alone. An issue number is only unique
# within a repository, and the orchestrator is written to run against more than
# one (see _check_controls's `repo` parameter, documented there as "accepted
# for future multi-repo extensibility"). Keyed on the number alone,
# #42 in one repository would be answered with #42's comments from another --
# and _recorded_subject would then decide supersession from a record belonging
# to different work, failing toward "not superseded" and silently skipping a
# step that should have run again. That is the failure the supersession check
# exists to remove, so the cache that makes it cheap must not reintroduce it.
#
# INVALIDATION: GitHubClient.post_comment drops this item's entry, so a cached
# read can never answer with a list predating a comment this run has posted.
# That call site and this definition are far apart in the file and must change
# together. Also cleared per tick by _reset_tick_caches, which bounds how long
# any entry can live.
_TICK_COMMENTS: dict[tuple[str, int], list[str]] = {}


def _tick_comment_key(repo: str, number: int) -> tuple[str, int]:
    """The cache key. One helper so the read, the write and the invalidation
    cannot drift into disagreeing about what identifies a work item."""
    return (repo or "", number)


def _reset_tick_caches() -> None:
    """Drop per-tick caches. Called once at the start of each evaluation."""
    _TICK_COMMENTS.clear()


def _tick_comment_bodies(gh: "GitHubClient", number: int) -> list[str]:
    """Comment bodies for one work item, read at most once per tick."""
    key = _tick_comment_key(gh.repo, number)
    cached = _TICK_COMMENTS.get(key)
    if cached is None:
        cached = gh.list_comment_bodies(number)
        _TICK_COMMENTS[key] = cached
    return cached


def step_subject(
    gh: "GitHubClient", agent_def: AgentDef, work_item: WorkItem,
) -> Optional[str]:
    """What this step's conclusion is reached against, if it has a subject.

    PRODUCT.md, "A record that can be superseded says what it was about": a
    record naming no subject cannot be superseded at all, only repeated or
    trusted indefinitely.

    One subject exists today -- the head commit of the PR the step works
    against -- and it belongs to the steps that already declare they need that
    PR (`resolve_pr_number`), rather than to a list of step names kept here
    (AS-2). A step with no PR in play has no subject, and is never treated as
    superseded.

    None on any failure: unable to establish a subject is not evidence that
    the record is stale, and must not be read as such.
    """
    if not agent_def.resolve_pr_number:
        return None
    try:
        if work_item.kind == "pr":
            pr_number: Optional[int] = work_item.number
        else:
            _branch = step_branch(agent_def, work_item)
            pr_number = gh.find_pr_by_branch(_branch) if _branch else None
            if pr_number is None:
                pr_number = gh.find_pr_by_label(f"source-issue:{work_item.number}")
        if pr_number is None:
            return None
        return gh._get(f"/repos/{gh.repo}/pulls/{pr_number}")["head"]["sha"] or None
    except Exception:
        return None


def _recorded_subject(
    gh: "GitHubClient", agent_def: AgentDef, work_item: WorkItem,
) -> Optional[str]:
    """The subject this step's own last closing record named, or None.

    Read from the trail rather than from a label: a status label is a bare
    fact about a step with no subject attached, which is why it cannot answer
    "is this still about the same thing".

    None means no subject was recorded -- an older record written before
    subjects existed, a step that has none, or comments that could not be
    read. In every one of those cases the caller leaves the record alone.
    """
    marker = f"<!-- ai-agile/announcement/v1 by {agent_def.agent} -->"
    try:
        bodies = _tick_comment_bodies(gh, work_item.number)
    except Exception:
        return None
    latest: Optional[str] = None
    for body in bodies or []:
        if not body or marker not in body:
            continue
        payload = _announcement_payload(body)
        if payload is None or payload.get("phase") != "end":
            continue
        recorded = payload.get("subject")
        if recorded:
            latest = str(recorded)
    return latest


def _wip_held_since(
    gh: "GitHubClient", agent_def: AgentDef, work_item: WorkItem,
) -> Optional[datetime]:
    """When this step last announced it was taking the mutex, or None.

    The opening announcement IS the claim marker -- the orchestrator posts it
    in the same breath as applying :wip -- so "how long has this been held" is
    a read of the item's own trail, not of a run nobody can see any more.

    None means the evidence could not be established: the comments could not be
    read, no opening announcement is there, or its timestamp does not parse.
    The caller must not reclaim on that (STD-ARCH-014).
    """
    marker = f"<!-- ai-agile/announcement/v1 by {agent_def.agent} -->"
    try:
        bodies = gh.list_comment_bodies(work_item.number)
    except Exception as exc:
        log.warning(
            "  reclaim: could not read comments on #%d (%s) -- leaving %s's :wip alone",
            work_item.number, exc, agent_def.agent,
        )
        return None
    latest: Optional[datetime] = None
    for body in bodies or []:
        if not body or marker not in body:
            continue
        payload = _announcement_payload(body)
        if payload is None or payload.get("phase") != "start":
            continue
        started = _parse_record_time(payload.get("started_at"))
        if started is None:
            continue
        if latest is None or started > latest:
            latest = started
    return latest


def _reclaim_stale_wip(
    gh: "GitHubClient",
    agents: list,
    work_item: WorkItem,
    labels: set,
    repo: str,
    session_id: str,
    *,
    now: Optional[datetime] = None,
) -> set:
    """Take back any :wip on this item that has outlived its step's allowance.

    Returns the (possibly updated) label set. A reclaim is recorded exactly the
    way a crash is -- :wip off, :failed on, the same diagnostic comment, the
    orchestrator's own closing announcement -- because that is what it is: an
    attempt that produced nothing. It therefore draws from the retry budget the
    hardest way the budget can be drawn, landing directly on the :failed a
    person must clear, so a step that hangs the same way every time cannot
    reclaim and hang indefinitely (MI-4).
    """
    now = now or _now_utc()
    for agent_def in agents:
        if agent_status(labels, agent_def.label_key) != STATUS_WIP:
            continue

        lease = _wip_lease_seconds(agent_def)
        held_since = _wip_held_since(gh, agent_def, work_item)

        if held_since is None:
            # Fail closed: with no readable claim there is no age, and a reclaim
            # on a guess would take the lock off a step that is still running.
            # This is not a permanent stall -- eligibility is evaluated fresh
            # every tick, so a transient read failure resolves itself on the
            # next one. If the claim comment is genuinely gone the warning
            # repeats every tick until a person removes the label by hand,
            # which is the documented exit for it.
            log.warning(
                "  reclaim: %s holds :wip on #%d with no readable claim comment; "
                "not reclaiming on a guess. If this repeats, remove %s by hand.",
                agent_def.agent, work_item.number,
                agent_def.status_label(STATUS_WIP),
            )
            continue

        age = int((now - held_since).total_seconds())
        if age <= lease:
            continue

        summary = (
            f"stale `:wip` reclaimed after {age}s, exceeding this step's "
            f"{lease}s wall-clock allowance -- treated as a crashed/lost run"
        )
        log.error(
            "  RECLAIM %-38s  :wip held %ds on #%d (allowance %ds)",
            agent_def.agent, age, work_item.number, lease,
        )
        _apply_failed(
            gh, agent_def, work_item,
            AgentRunResult(
                success=False,
                captured_tail=(
                    f"No result was ever returned. The claim was announced at "
                    f"{held_since.strftime('%Y-%m-%dT%H:%M:%SZ')} and the step "
                    f"has held its `:wip` for {age}s since."
                ),
            ),
            heading=f"### `{agent_def.agent}` failed — stale `:wip` reclaimed",
            reason=(
                f"The `:wip` was held for {age}s, longer than this step can "
                f"legitimately run ({lease}s: {agent_def.max_retries + 1} "
                f"attempt(s) of {agent_def.max_wall_seconds or AGENT_TIMEOUT_SECONDS}s "
                f"plus {WIP_RECLAIM_GRACE_SECONDS}s of grace). The machine "
                f"running it was lost or the process was killed outright, so "
                f"nothing was returned and no signal handler ran. This counts "
                f"as an attempt: fix the underlying cause, then remove "
                f"`{agent_def.failed_label}` to retry."
            ),
        )
        labels.discard(agent_def.status_label(STATUS_WIP))
        labels.add(agent_def.failed_label)
        work_item.labels = labels

        _announce_and_prompt(
            agent_def, work_item, session_id, STATUS_FAILED, summary, gh,
        )
        _emit_audit_event(_make_audit_event(
            session_id, LOCK_RECLAIMED_EVENT, repo,
            work_item=work_item, agent=agent_def.agent,
            outcome_status="failed",
            outcome_detail=summary,
            duration_ms=age * 1000,
        ))
    return labels


def _acquire_wip_and_announce(
    agent_def: AgentDef,
    work_item: WorkItem,
    dry_run: bool,
    manual_trigger: bool,
    repo: str,
    labels: set,
    concurrency: Optional[ComponentClaims],
    gh: "GitHubClient",
    pipeline_map: dict,
) -> None:
    """Pre-invocation ceremony: remove :requested, apply :wip, announce, cycle++.

    Applies the :wip status label and claims the item's components (live or
    dry-run), posts the opening announcement, and increments review-cycle:N
    for re_invoke targets. Mutates labels and work_item.labels in-place.
    """
    if not dry_run:
        # A sub_item step re-invoked for its next piece still carries the
        # :complete it earned for the previous one -- clear it first, so the
        # item never carries two status labels for the same step and
        # downstream dependencies see it as unfinished while it runs.
        if agent_def.unit == "sub_item" and agent_def.complete_label in labels:
            try:
                gh.remove_label(work_item.number, agent_def.complete_label)
                labels.discard(agent_def.complete_label)
            except Exception as exc:
                log.debug(
                    "  could not clear :complete for %s on #%d: %s",
                    agent_def.agent, work_item.number, exc,
                )
        # Remove :requested before applying :wip so the work item never
        # carries two status labels simultaneously.
        if manual_trigger:
            try:
                gh.remove_label(work_item.number, agent_def.status_label(STATUS_REQUESTED))
                labels.discard(agent_def.status_label(STATUS_REQUESTED))
            except Exception as exc:
                log.debug(
                    "  could not remove :requested for %s on #%d: %s",
                    agent_def.agent, work_item.number, exc,
                )
        try:
            gh.add_label(work_item.number, agent_def.status_label(STATUS_WIP))
            labels.add(agent_def.status_label(STATUS_WIP))
            work_item.labels = labels
            # Claim only on successful label application — a failed
            # add_label means no :wip was set so nothing is actually running.
            if concurrency is not None:
                _comps = _work_item_components(work_item)
                _reason = "in-flight :wip, no component: label" if not _comps else "in-flight :wip"
                concurrency.claim(_comps, claimant=(work_item.number, _reason))
                concurrency.tick_launch_count += 1
        except Exception as exc:
            log.error(
                "  could not apply :wip for %s on #%d: %s",
                agent_def.agent, work_item.number, exc,
            )
        try:
            # Use the agent's own deterministic session ID so the announcement
            # matches what the agent prints in its own start comment.
            _agent_sid = _compute_agent_session_id(agent_def, work_item, repo)
            gh.post_comment(
                work_item.number,
                _build_opening_announcement(agent_def, work_item, _agent_sid),
            )
        except Exception as exc:
            log.warning(
                "  could not post opening announcement for %s on #%d: %s",
                agent_def.agent, work_item.number, exc,
            )

        # Clear outcome-routed:pending once the target is dispatched, so the
        # signal is consumed and does not affect subsequent invocations.
        if OUTCOME_ROUTED_PENDING_LABEL in labels and _is_outcome_route_target(agent_def, pipeline_map):
            try:
                gh.remove_label(work_item.number, OUTCOME_ROUTED_PENDING_LABEL)
                labels.discard(OUTCOME_ROUTED_PENDING_LABEL)
            except Exception as exc:
                log.debug(
                    "could not remove %s on #%d: %s",
                    OUTCOME_ROUTED_PENDING_LABEL, work_item.number, exc,
                )

        # Increment review-cycle:N at dispatch for review_loop re_invoke targets.
        # The counter reflects the number of times this agent has started.
        _is_reinvoke_target = _is_review_loop_reinvoke_target(agent_def, pipeline_map)
        if _is_reinvoke_target:
            _rc_cur = _get_review_cycle(labels)
            _rc_next = _rc_cur + 1
            if _rc_cur > 0:
                try:
                    gh.remove_label(work_item.number, f"review-cycle:{_rc_cur}")
                    labels.discard(f"review-cycle:{_rc_cur}")
                except Exception as exc:
                    log.debug(
                        "could not remove review-cycle:%d on #%d: %s",
                        _rc_cur, work_item.number, exc,
                    )
            try:
                gh.add_label(work_item.number, f"review-cycle:{_rc_next}")
                labels.add(f"review-cycle:{_rc_next}")
                log.info(
                    "  CYCLE   %-38s  review-cycle:%d", agent_def.agent, _rc_next,
                )
            except Exception as exc:
                log.warning(
                    "could not apply review-cycle:%d on #%d: %s",
                    _rc_next, work_item.number, exc,
                )

    else:
        # dry_run: skip :wip ceremony but advance claims so simulated output
        # respects component-claim exclusion and the per-tick launch budget.
        if concurrency is not None:
            _comps = _work_item_components(work_item)
            _reason = "in-flight :wip, no component: label" if not _comps else "in-flight :wip"
            concurrency.claim(_comps, claimant=(work_item.number, _reason))
            concurrency.tick_launch_count += 1


def _invoke_with_retries(
    agent_def: AgentDef,
    work_item: WorkItem,
    dry_run: bool,
    repo: str,
    gh: "GitHubClient",
    default_extra_tools: Optional[list],
    agent_text_snapshot: Optional[str],
    *,
    cwd: Optional[str] = None,
    flow_env: Optional[dict] = None,
) -> tuple:
    """Invoke an agent, retrying on a crashed/malformed result up to max_retries.

    A run that hits its turn or wall-clock budget (_is_exhausted) is never
    retried, whatever attempt count it's on — the budget itself hasn't
    changed between runs, so retrying would just hit the same wall
    (PRODUCT.md, "A step returns exactly one of five outcomes"). Rate-limit
    events also break immediately without applying :failed or :exhausted;
    the run never got a fair try. Reads the step's result file after every
    attempt. Returns (result, step_result, exhausted, attempt).

    cwd (#373): for a commit_after step, the isolated worktree the agent
    should run in instead of the orchestrator's own working directory. None
    for every other step.
    """
    scratch_dir = _scratch_path(_compute_agent_session_id(agent_def, work_item, repo))
    step_result: Optional[StepResult] = None
    exhausted = False
    _attempt = 0
    # Resolved once, reused across retries (issue #431/#433) -- see
    # _related_work_item_env for which steps this applies to and why.
    flow_env = {**(flow_env or {}), **_related_work_item_env(gh, agent_def, work_item)}
    # Retry loop: re-invoke on a crashed/malformed result up to max_retries
    # times. Rate-limit and exhaustion events break immediately.
    result = invoke_agent(
        agent_def, work_item, dry_run, repo, attempt=0,
        agent_text_override=agent_text_snapshot,
        default_extra_tools=default_extra_tools,
        cwd=cwd, flow_env=flow_env,
    )
    while not dry_run:
        if result.rate_limited:
            break
        exhausted = _is_exhausted(result)
        step_result, _ = _read_step_result(scratch_dir)
        if step_result is not None or exhausted or _attempt >= agent_def.max_retries:
            break
        _attempt += 1
        _backoff = 5 * (2 ** (_attempt - 1))
        log.info(
            "  RETRY   %d/%d %-38s  (exit %d; sleeping %ds)",
            _attempt, agent_def.max_retries,
            agent_def.agent, result.returncode or -1, _backoff,
        )
        try:
            gh.post_comment(
                work_item.number,
                f"**`{agent_def.agent}` retry {_attempt}/{agent_def.max_retries}** — "
                f"attempt {_attempt} did not return a valid result "
                f"(exit {result.returncode if result.returncode is not None else 'unknown'}); "
                f"retrying automatically.",
            )
        except Exception as exc:
            log.warning("  could not post retry comment on #%d: %s", work_item.number, exc)
        time.sleep(_backoff)
        result = invoke_agent(
            agent_def, work_item, dry_run, repo, attempt=_attempt,
            agent_text_override=agent_text_snapshot,
            default_extra_tools=default_extra_tools,
            cwd=cwd, flow_env=flow_env,
        )
        if result.rate_limited:
            break

    return result, step_result, exhausted, _attempt


def _run_agent(
    agent_def: AgentDef,
    work_item: WorkItem,
    dry_run: bool,
    repo: str,
    labels: set,
    session_id: str,
    default_extra_tools: Optional[list],
    concurrency: Optional[ComponentClaims],
    gh: "GitHubClient",
    pipeline_map: dict,
    *,
    interactive_result: bool = False,
) -> tuple:
    """Pre-invocation ceremony, agent/script dispatch, and retry loop.

    Applies :wip, posts the opening announcement, manages the review-cycle
    counter, invokes the agent or script, and resolves its outcome.

    Agent-type steps resolve via the step's result file (issue #400):
    sentinel_status/sentinel_message are populated from step_result.outcome/
    message for compatibility with the rest of the pipeline, and the step's
    output (if any) is posted as an artefact comment here, by the
    orchestrator, before returning. Script-type steps are unaffected and
    still resolve via the AI_AGILE_STATUS stdout sentinel (out of scope for
    #400 — see _read_step_result's module comment).

    interactive_result (issue #402) applies to agent-type steps only: instead
    of spawning a subprocess, read the already-written result.json from the
    same scratch path a real run would use — produced by a person and the
    chat-AI working through the step's instructions under --print-prompt.
    A missing or invalid file resolves exactly like a crashed subprocess
    (step_result is None -> :failed at _apply_result, never silently
    skipped). The commit_after pre-dispatch worktree setup below is skipped
    in this mode: it exists to stage a subprocess onto the right branch, in
    its own isolated tree, before it starts editing, and running it here —
    after a person has already made their edits directly in their own
    session — would fetch and hard-reset onto origin's copy of the branch,
    discarding that work.

    A commit_after run operates in its own git worktree, not the
    orchestrator's own shared checkout (#373): two concurrent runs on
    different issues each get their own working directory, so neither can
    move the other's HEAD. Worktree setup failure fails the run loudly
    (returns a failure result with no sentinel, which _apply_result resolves
    as :failed) rather than falling back to running on whatever branch the
    orchestrator's own tree happens to be on.

    Modifies labels and work_item.labels in-place (review-cycle tracking).

    Returns: (result, sentinel_status, sentinel_message,
              pre_agent_worktree, invoked_at, attempt, exhausted, step_result,
              pr_number)

    pr_number is resolved once here (_resolve_pr_number), whenever the
    agent's own step would resolve PR_NUMBER for its shell environment
    (resolve_pr_number, or a PR-kind work item) -- the caller passes it to
    _apply_result so outcome_policy/human-review-override/mark-pr-ready
    reuse it instead of each re-deriving it.
    """
    log.info("  TRIGGER %-38s  [%s]", agent_def.agent, agent_def.step_type)

    # :requested is a manual override — detect before removing the label below.
    # Checked directly against the label set, not via agent_status() (which
    # resolves ties by priority and would report the coexisting terminal
    # status instead): _should_run already decided to dispatch on the same
    # basis, and a False here would leave :requested uncleared indefinitely.
    _manual_trigger = _is_manual_trigger(agent_def, labels)

    # Determine invocation mode for re_invoke targets before _acquire_wip_and_announce
    # increments the review-cycle counter, so the injected value reflects the mode
    # the agent is actually entering. None for steps that are not re_invoke targets.
    _is_reinvoke_target = _is_review_loop_reinvoke_target(agent_def, pipeline_map)
    _is_outcome_route = (
        not _is_reinvoke_target
        and _is_outcome_route_target(agent_def, pipeline_map)
        and OUTCOME_ROUTED_PENDING_LABEL in labels
    )
    if _is_reinvoke_target:
        _pre_rc = _get_review_cycle(labels)
        _invocation_mode: Optional[str] = (
            "review"
            if HUMAN_REVIEW_PENDING_LABEL in labels or _pre_rc >= 1
            else "initial"
        )
    elif _is_outcome_route:
        _invocation_mode = "review"
    else:
        _invocation_mode = None

    _acquire_wip_and_announce(
        agent_def, work_item, dry_run, _manual_trigger,
        repo, labels, concurrency, gh, pipeline_map,
    )

    if session_id and not dry_run:
        _emit_audit_event(_make_audit_event(
            session_id, "agent.invoked", repo,
            work_item=work_item, agent=agent_def.agent,
            outcome_status="started",
            outcome_detail=(
                f"mode={agent_def.step_type} "
                f"grants_dropped={_warn_if_grants_dropped()}"
            ),
        ))
    _invoked_at = time.monotonic()

    # Snapshot the agent file before any branch checkout below so agent
    # definitions always reflect the orchestrator's branch, not the issue branch.
    _agent_file_path = SUBMODULE_ROOT / ".claude/agents" / f"{agent_def.agent}.md"
    _agent_text_snapshot: Optional[str] = (
        _agent_file_path.read_text() if _agent_file_path.exists() else None
    )

    # The piece of work this invocation is for (issue #406). A step declaring
    # unit: sub_item addresses one open child per invocation -- the orchestrator
    # picks it (deterministically, lowest number first) and tells the step which
    # via SUB_ITEM_NUMBER; the step stays eligible while any child remains open,
    # so the item is finished across several invocations, each of them committed.
    _children: Optional[list] = None
    _sub_item: Optional[int] = None
    if gh is not None and work_item.kind == "issue" and (
        _step_reads_children(agent_def) or agent_def.unit == "sub_item"
    ):
        _children = find_child_items(gh, work_item.number)
        if agent_def.unit == "sub_item":
            _sub_item = select_sub_item(_children)
            if _sub_item is not None:
                log.info(
                    "  SUBITEM %-38s  addressing child #%d (%d open of %d)",
                    agent_def.agent, _sub_item,
                    len(_open_children(_children)), len(_children),
                )
    _flow_env = _flow_context_env(
        agent_def, work_item, sub_item_number=_sub_item, children=_children,
    )
    if _invocation_mode is not None:
        _flow_env["AI_AGILE_INVOCATION_MODE"] = _invocation_mode
    if _is_outcome_route and gh is not None:
        _routing_reason = _fetch_routing_reason(gh, work_item, agent_def, pipeline_map)
        if _routing_reason:
            _flow_env["AI_AGILE_ROUTING_REASON"] = _routing_reason

    # Resolved once per run, for every invocation mode (issue #512
    # code-review): the same lookup _related_work_item_env's PR_NUMBER
    # injection uses for the agent's own shell environment. _apply_result
    # passes this through to outcome_policy/human-review-override/
    # mark-pr-ready so none of them re-derives it independently.
    _pr_number = (
        _resolve_pr_number(gh, agent_def, work_item)
        if (agent_def.resolve_pr_number or work_item.kind == "pr") else None
    )

    # For commit_after agents, check out the issue branch into its own
    # isolated worktree before invoking, so the agent reads accumulated state
    # without disturbing (or being disturbed by) a concurrent run on a
    # different issue (#373). The agent commits there itself; the orchestrator
    # pushes that branch afterwards. Guard: only for issue work items
    # (ISSUE_NUMBER required). Skipped under interactive_result — see this
    # function's docstring.
    _pre_agent_worktree: str = ""
    _agent_cwd: Optional[str] = None
    if not dry_run and agent_def.commit_after and work_item.kind == "issue" and not interactive_result:
        _issue_branch = step_branch(agent_def, work_item)
        if not _issue_branch:
            log.error(
                "  %s commits but its flow %r declares no naming.branch — "
                "failing the run rather than inventing a branch name (#406)",
                agent_def.agent, agent_def.flow,
            )
            return (
                AgentRunResult(
                    success=False,
                    captured_tail=(
                        f"step {agent_def.agent} declares git_ops.commit_after but "
                        f"flow {agent_def.flow!r} declares no naming.branch"
                    ),
                ),
                None, "", "", _invoked_at, 0, False, None, _pr_number,
            )
        try:
            _pre_agent_worktree = _create_run_worktree(_issue_branch)
            _agent_cwd = _pre_agent_worktree
            log.info(
                "  pre-agent: worktree for %s checked out at %s for %s",
                _issue_branch, _pre_agent_worktree, agent_def.agent,
            )
        except Exception as _pre_exc:
            log.error(
                "  pre-agent worktree setup failed for %s on #%d: %s — "
                "failing the run rather than falling back to the shared "
                "working tree (#373)",
                agent_def.agent, work_item.number, _pre_exc,
            )
            return (
                AgentRunResult(
                    success=False,
                    captured_tail=f"pre-agent worktree setup failed: {_pre_exc}",
                ),
                None, "", "", _invoked_at, 0, False, None, _pr_number,
            )

    sentinel_status: Optional[str] = None
    sentinel_message: str = ""
    step_result: Optional[StepResult] = None
    exhausted = False
    _attempt = 0

    if agent_def.step_type == "script":
        result = invoke_script(
            agent_def, work_item, dry_run, repo, cwd=_agent_cwd, flow_env=_flow_env,
        )
        if not dry_run:
            sentinel_status, sentinel_message = _parse_agent_sentinel(result.captured_tail)
    elif interactive_result:
        # No subprocess: read the result a person and the chat-AI already
        # wrote to the same scratch path a real run would use. A missing or
        # invalid file is not a silent no-op — step_result stays None and
        # _apply_result's existing "no valid result file" path applies
        # :failed, exactly as a crashed subprocess would.
        _scratch_dir = _scratch_path(_compute_agent_session_id(agent_def, work_item, repo))
        step_result, _read_err = _read_step_result(_scratch_dir)
        if step_result is None:
            log.error(
                "  interactive-result: no valid result.json for %s on #%d (%s): %s",
                agent_def.agent, work_item.number, _scratch_dir, _read_err,
            )
        result = AgentRunResult(
            success=step_result is not None,
            # Surfaces in the :failed diagnostic comment's "Last output" --
            # otherwise the actual reason only ever reaches this log line,
            # and the person who needs to fix result.json never sees it.
            captured_tail=(
                "" if step_result is not None
                else f"result.json at {_scratch_dir}: {_read_err}"
            ),
        )
        # _attempt stays at its initial 0 (set above): there is no retry loop
        # here, so a non-zero value would make _finalize_run_failure post a
        # false "retry limit exhausted -- failed N time(s)" message.
        if step_result is not None:
            sentinel_status, sentinel_message = step_result.outcome, step_result.message
        # outcome_policy steps post the orchestrator's own rendered comment,
        # computed from result.review, once _apply_result has resolved the
        # verdict (issue #512 Part 2) -- never the model's raw output here.
        # STATUS_BLOCKED has no verdict to compute (_apply_outcome_policy is
        # never reached for it), so its own diagnostic output is posted here
        # same as any other step's, or a legitimate block would go unreported.
        if not agent_def.outcome_policy or sentinel_status == STATUS_BLOCKED:
            _posted = _post_artefact_if_present(gh, agent_def, work_item, step_result)
            if _review_outcome_lacks_durable_artefact(step_result, _posted):
                sentinel_status = STATUS_FAILED
                sentinel_message = (
                    f"{agent_def.agent} reported outcome 'review' but left no durable "
                    f"record of what it found -- "
                    + ("its artefact comment could not be posted"
                       if step_result and step_result.output
                       else "it wrote no output and no body_write")
                    + "; a human gate cannot approve content nobody can see"
                )
    else:
        result, step_result, exhausted, _attempt = _invoke_with_retries(
            agent_def, work_item, dry_run, repo, gh,
            default_extra_tools, _agent_text_snapshot, cwd=_agent_cwd,
            flow_env=_flow_env,
        )
        if step_result is not None:
            sentinel_status, sentinel_message = step_result.outcome, step_result.message
        if not agent_def.outcome_policy or sentinel_status == STATUS_BLOCKED:
            _posted = _post_artefact_if_present(gh, agent_def, work_item, step_result)
            if _review_outcome_lacks_durable_artefact(step_result, _posted):
                sentinel_status = STATUS_FAILED
                sentinel_message = (
                    f"{agent_def.agent} reported outcome 'review' but left no durable "
                    f"record of what it found -- "
                    + ("its artefact comment could not be posted"
                       if step_result and step_result.output
                       else "it wrote no output and no body_write")
                    + "; a human gate cannot approve content nobody can see"
                )

    # Run the declared "after" scripts once all retries are done, whatever the
    # outcome. load_pipeline leaves these empty for script steps, which are
    # never handed a scratch directory, so the pairing with "before" holds
    # without the orchestrator deciding anything.
    #
    # The repo-root sweep (issue #376) is one of these scripts now, not inline
    # Python here: what a step leaves behind is cleaned up by a declared
    # post-action, not by the coordinator (AS-2, issue #407).
    if not dry_run and agent_def.lifecycle_after:
        _run_lifecycle_scripts(
            agent_def.lifecycle_after,
            _scratch_path(_compute_agent_session_id(agent_def, work_item, repo)),
            agent_def.agent,
        )

    return (
        result, sentinel_status, sentinel_message, _pre_agent_worktree,
        _invoked_at, _attempt, exhausted, step_result, _pr_number,
    )


# ---------------------------------------------------------------------------
# Orchestration-script resolution (issue #196)
#
# The orchestrator's own helper scripts (mark-pr-ready.sh, create-pr.sh,
# ...) are infrastructure that ships with the orchestrator, not work-item
# content. A commit_after agent checks out the issue branch before committing;
# when that branch is stale (cut from an old main that predates a script), the
# script is ABSENT from the checked-out tree and the step hard-fails even
# though the agent's work is complete (orchestrator run #1207, issue #143).
#
# Resolution is working-tree-first, main-fallback:
#   - If the script is present in the working tree, use it. This is the common
#     case -- a healthy issue branch, or any agent (e.g. pr-reviewer) that never
#     checked out an issue branch and is still on main. No network, no shadowing.
#   - If the script is ABSENT (the stale-branch failure), read its blob from
#     origin/main and materialize it into a temp dir. The returned path lives
#     outside any work-item tree, so a stale branch cannot remove it. If
#     origin/main is also unavailable, return the (missing) working-tree path
#     and let the caller's existence check report the real problem.
#
# Mode-agnostic: cwd is SUBMODULE_ROOT (this repo in source mode, the pinned
# submodule dir in submodule mode), so origin/main is always this framework's
# main, never the consuming repo's issue branch.
# ---------------------------------------------------------------------------
_ORCH_SCRIPT_CACHE: dict[str, Path] = {}
_ORCH_SCRIPT_DIR: Optional[Path] = None
_ORCH_MAIN_FETCHED = False


def _orchestration_script_path(rel_path: str) -> Path:
    """Resolve an orchestration helper script to an executable path, recovering
    from origin/main when a stale issue branch lacks it. See the block comment
    above for the working-tree-first, main-fallback contract."""
    global _ORCH_SCRIPT_DIR, _ORCH_MAIN_FETCHED
    working_tree_path = SUBMODULE_ROOT / rel_path

    # Fast path: script present on the checked-out tree (healthy branch, or on
    # main). No network, no interference with a stale-branch recovery.
    if working_tree_path.exists():
        return working_tree_path

    if rel_path in _ORCH_SCRIPT_CACHE:
        return _ORCH_SCRIPT_CACHE[rel_path]

    # Recovery path: the checked-out (stale) branch is missing this script.
    # Fetch origin/main once per process, then read the script's blob from it.
    if not _ORCH_MAIN_FETCHED:
        _ORCH_MAIN_FETCHED = True
        try:
            subprocess.run(
                ["git", "fetch", "--quiet", "origin", "main"],
                cwd=SUBMODULE_ROOT, capture_output=True, text=True, timeout=120,
            )
        except Exception as exc:
            log.debug("  orchestration-script: could not fetch origin/main: %s", exc)

    try:
        blob = subprocess.run(
            ["git", "show", f"origin/main:{rel_path}"],
            cwd=SUBMODULE_ROOT, capture_output=True, text=True, check=True, timeout=30,
        ).stdout
    except Exception as exc:
        log.debug(
            "  orchestration-script: origin/main:%s unavailable (%s) -- using working tree %s",
            rel_path, exc, working_tree_path,
        )
        return working_tree_path

    if _ORCH_SCRIPT_DIR is None:
        _ORCH_SCRIPT_DIR = Path(tempfile.mkdtemp(prefix="ai-agile-orch-scripts-"))
    dest = _ORCH_SCRIPT_DIR / rel_path
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(blob)
    _ORCH_SCRIPT_CACHE[rel_path] = dest
    log.info(
        "  orchestration-script: %s missing on checked-out branch -- recovered from origin/main",
        rel_path,
    )
    return dest


def _git_in(cwd: str, *args: str) -> subprocess.CompletedProcess:
    """Run one git command inside a step's worktree.

    Inherits the orchestrator's own environment, which is where the push
    credential lives (set once in main()). The step's subprocess never sees
    it -- that asymmetry is what makes "the orchestrator owns pushing" a
    property of the environment rather than a rule in prose.
    """
    try:
        return subprocess.run(
            ["git", *args], cwd=cwd, capture_output=True, text=True, timeout=300,
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(
            args, 1, "", f"git {args[0]} timed out after 300s",
        )
    except FileNotFoundError:
        return subprocess.CompletedProcess(args, 1, "", "git not found in PATH")


def _root_additions(cwd: str, base: str) -> list:
    """Files a step's commits added at the repository root.

    Working files belong under $AI_AGILE_SCRATCH, and every agent prompt says
    so. Instruction is not enforcement: a bare filename resolves against the
    repo root because that is the working directory, which is how
    pr_review_328.txt reached a commit on issue-316 (issue #321).

    The check moved here when committing moved into the step. It can no
    longer unstage the file before the commit is written, so it does not try:
    it reports, and the caller pushes anyway. Discarding a commit to punish a
    stray file would throw away the work the commit exists to protect.

    Fails open by choice, and says so when it does: reporting a violation it
    could not substantiate would fail a step over a guess. A git failure here
    is logged rather than swallowed, so "the guard did not run" is never
    indistinguishable from "the guard found nothing".
    """
    proc = _git_in(cwd, "diff", "--name-only", "--diff-filter=A", f"{base}..HEAD")
    if proc.returncode != 0:
        log.warning(
            "  commit-after: could not check for repo-root additions on %s: %s "
            "-- the guard did not run for this push",
            base, (proc.stderr or proc.stdout).strip()[:300],
        )
        return []
    return [f for f in proc.stdout.splitlines() if f and "/" not in f]


_SIZER_DECOMPOSED_MARKER = "Sizing: decomposed into"
_SIZER_CONFIRMED_MARKER = "Sizing: decomposition confirmed"


def _create_epic_integration_branch(branch_name: str, default_branch: str) -> Optional[str]:
    """Create the epic integration branch from the remote default branch.

    Uses git push rather than the GitHub REST git/refs endpoint, which is
    refused in restricted sessions (issue #823). The orchestrator runs with
    the push credential in its environment, so this succeeds where an agent
    sandbox cannot.

    Returns None on success (including when the branch already exists), or
    a human-readable error string with the exact recovery command on failure.
    """
    cwd = str(SUBMODULE_ROOT)

    # Check existence without a full fetch: ls-remote lists remote heads cheaply.
    ls = subprocess.run(
        ["git", "ls-remote", "--heads", "origin", branch_name],
        capture_output=True, text=True, timeout=30, cwd=cwd,
    )
    if ls.returncode != 0:
        err = (ls.stderr or ls.stdout).strip()[:500]
        return f"Could not check remote for branch {branch_name!r}: {err}."
    if ls.stdout.strip():
        log.info("  epic setup: branch %r already exists -- skipping creation", branch_name)
        return None

    # Ensure the local remote-tracking ref is current before pushing from it.
    fetch = subprocess.run(
        ["git", "fetch", "origin", default_branch],
        capture_output=True, text=True, timeout=60, cwd=cwd,
    )
    if fetch.returncode != 0:
        err = (fetch.stderr or fetch.stdout).strip()[:500]
        return f"Could not fetch {default_branch!r} from origin: {err}."

    push = subprocess.run(
        ["git", "push", "origin", f"origin/{default_branch}:refs/heads/{branch_name}"],
        capture_output=True, text=True, timeout=60, cwd=cwd,
    )
    if push.returncode != 0:
        err = (push.stderr or push.stdout).strip()[:500]
        return f"Could not create integration branch {branch_name!r}: {err}."

    log.info("  epic setup: created integration branch %r from %r", branch_name, default_branch)
    return None


def _post_sizer_epic_setup(
    gh: "GitHubClient",
    work_item: "WorkItem",
    step_result: "StepResult",
    repo: str,
) -> Optional[str]:
    """Create the epic integration branch and apply epic+blocked labels after
    the sizer decomposes an issue (issue #823).

    Called for 00_ondemand/sizer when the output signals a decomposition
    (Step 4) or a confirmed decomposition (Step 5). Returns None when
    everything succeeded (or was already in place); returns a formatted
    comment body for the caller to post when branch creation fails.

    Label application is idempotent: labels already present are not duplicated.
    """
    output = (step_result.output or "") if step_result else ""
    is_decomposition = _SIZER_DECOMPOSED_MARKER in output
    is_confirmed = _SIZER_CONFIRMED_MARKER in output
    if not is_decomposition and not is_confirmed:
        return None

    # Resolve the default branch from GitHub.
    try:
        repo_data = gh._get(f"/repos/{repo}")
        default_branch = repo_data.get("default_branch", "main")
    except Exception as exc:
        log.warning("  epic setup: could not resolve default branch for %s: %s", repo, exc)
        default_branch = "main"

    branch_name = f"issue-{work_item.number}"
    branch_error = _create_epic_integration_branch(branch_name, default_branch)
    if branch_error:
        recovery_cmd = f"git push origin origin/{default_branch}:refs/heads/{branch_name}"
        # Step 4 (decomposition) runs before sizer:approved is applied; Step 5
        # (confirmed) runs because it was, so the instruction differs.
        if is_confirmed:
            next_step = "Create the branch manually, then re-run the sizer to complete epic setup:"
        else:
            next_step = "Create the branch manually before applying `sizer:approved`:"
        return (
            f"**Epic integration branch creation failed for #{work_item.number}.**\n\n"
            f"{branch_error}\n\n"
            f"{next_step}\n\n"
            f"```bash\n{recovery_cmd}\n```"
        )

    # Apply epic+blocked idempotently.
    current_labels = gh.get_issue_labels(work_item.number)
    for label in ("epic", "blocked"):
        if label not in current_labels:
            try:
                gh.add_label(work_item.number, label)
                log.info("  epic setup: applied label %r to #%d", label, work_item.number)
            except Exception as exc:
                return (
                    f"**Epic label application failed for #{work_item.number}.**\n\n"
                    f"Could not apply label {label!r}: {exc}\n\n"
                    f"Apply the label manually: `gh issue edit {work_item.number} --add-label {label}`"
                )
        else:
            log.info("  epic setup: label %r already present on #%d -- skipping", label, work_item.number)

    return None


def _apply_epic_integration(
    gh: "GitHubClient",
    agent_def: "AgentDef",
    work_item: "WorkItem",
    step_result: Optional["StepResult"],
    repo: str,
    applied_status: str,
) -> str:
    """Run the epic setup for a decomposition step and return the status to apply.

    Must run BEFORE the terminal status label is applied and the closing
    announcement is posted (issue #823, R2). If the integration branch or the
    epic labels cannot be set up, a `:complete` step ends `:blocked` instead:
    nothing has been committed yet, so there is no `:complete` label to remove
    and no "complete" announcement to retract, and the status the caller goes on
    to apply and record is the one that is true. A step already at `:review` is
    gated and needs no change. Never raises.
    """
    if not (agent_def.epic_integration_after and step_result):
        return applied_status
    failure = _post_sizer_epic_setup(gh, work_item, step_result, repo)
    if not failure:
        return applied_status
    try:
        gh.post_comment(work_item.number, failure)
    except Exception as exc:
        log.warning(
            "  epic setup: could not post failure comment on #%d: %s",
            work_item.number, exc,
        )
    if applied_status == STATUS_COMPLETE:
        log.warning(
            "  epic setup: %s ends :blocked, not :complete, on #%d "
            "(integration branch setup failed)",
            agent_def.agent, work_item.number,
        )
        return STATUS_BLOCKED
    return applied_status


def _interactive_push_cwd(
    agent_def: AgentDef,
    work_item: WorkItem,
    step_result: Optional[StepResult],
) -> tuple[Optional[str], Optional[str]]:
    """Where an interactive (`-i`) commit_after step's commits are pushed from.

    No worktree exists under --interactive-result: the person edits and
    commits in their own checkout. Returns (cwd, failure_reason). cwd is that
    checkout when it is on the step's issue branch. Otherwise there is nothing
    to push from: a result that claims commits is a failure naming both
    branches, one that does not is a clean no-op (#865).
    """
    _branch = step_branch(agent_def, work_item)
    _cwd = os.getcwd()
    _head = _git_in(_cwd, "rev-parse", "--abbrev-ref", "HEAD")
    _on = (_head.stdout or "").strip() if _head.returncode == 0 else ""
    if _branch and _on == _branch:
        return _cwd, None
    if step_result is not None and step_result.expected_effect.get("commits"):
        return None, (
            f"_{agent_def.agent} reported commits, but this checkout is on "
            f"{_on or 'no branch'}, not {_branch}. Check out {_branch} with those "
            f"commits and re-run --interactive-result._"
        )
    log.info(
        "  commit-after: %s ran interactively with this checkout on %s, not %s, "
        "and reported no commits -- nothing to push for #%d",
        agent_def.agent, _on or "no branch", _branch, work_item.number,
    )
    return None, None


def _push_step_branch(
    agent_def: AgentDef,
    work_item: WorkItem,
    *,
    cwd: Optional[str] = None,
    pushed: Optional[dict] = None,
) -> Optional[str]:
    """Move the branch ref to what the step committed in its own worktree.

    PRODUCT.md, "What lands in git": the step owns committing, inside the
    worktree it was given; the orchestrator owns the branch, pushing it, the
    PR lifecycle, and merging. A commit becomes durable when the ref moves --
    before that it lives only in a worktree that is about to be torn down.

    This replaces extracting the step's work after the fact (stash it, reset
    the branch to the remote, replay the stash, commit whatever appears).
    That approach failed in three directions at once: unrelated dirt dragged
    a no-op run through the whole path, a branch that moved between stash and
    replay conflicted with itself, and a step returning anything but success
    never reached the extraction at all (issue #448). Those were not defects
    in the script. They were properties of extracting work from a process
    instead of having the process commit it.

    Returns a human-readable failure reason, or None on success. A failure
    reason can be returned *after* a successful push: a branch carrying
    commits no longer implies the step succeeded, which is the deliberate
    consequence of letting partial work land.

    `pushed`, when given, receives {"sha": <the commit this push put on the
    branch>}. The step's record names that SHA as its subject rather than a
    fresh read of the pull request's head: GitHub is eventually consistent
    with a push it has just received, and a read that lags by a moment would
    record a subject that is already superseded -- making the next tick re-run
    a step for no reason.

    Stays inline per ADR-002 (STD-ARCH-035 exception): load-bearing with no
    fallback -- a step's commit is not durable until this pushes it, so
    routing this through the script-resolution mechanism used elsewhere in
    that issue (which degrades gracefully if a script is unresolvable) would
    reintroduce issue #196's exact regression class. See
    test_pushing_a_step_s_commits_needs_no_script_on_the_branch.
    """
    _branch = step_branch(agent_def, work_item)
    if not _branch:
        return (
            f"_step {agent_def.agent} commits but flow {agent_def.flow!r} declares "
            f"no naming.branch; nothing to commit to._"
        )
    if not cwd:
        return (
            f"_step {agent_def.agent} declares git_ops.commit_after but ran with no "
            f"isolated worktree, so there is nothing to push from._"
        )

    _base = f"origin/{_branch}"
    _ahead = _git_in(cwd, "rev-list", "--count", f"{_base}..HEAD")
    _count = (_ahead.stdout or "").strip() or "0"
    # Guarded exactly as _recover_unpushed_commits guards the same parse: git
    # returning 0 with anything non-numeric on stdout would otherwise raise
    # ValueError out of _apply_result and abort the tick, rather than failing
    # this one step with something a person can act on.
    if _ahead.returncode != 0 or not _count.isdigit():
        return (
            f"_could not read what {agent_def.agent} committed in its worktree: "
            f"{((_ahead.stderr or _ahead.stdout) or '').strip()[:500] or _count!r}_"
        )
    _n = int(_count)

    # Work the step left uncommitted dies with the worktree. Saying so is the
    # whole point of moving the commit into the step: a step that edited files
    # and returned complete without committing them has not delivered, however
    # cleanly it returned.
    _dirty = _git_in(cwd, "status", "--porcelain")
    _uncommitted = [ln for ln in _dirty.stdout.splitlines() if ln.strip()]

    if _n == 0:
        if _uncommitted:
            return (
                f"_{agent_def.agent} left {len(_uncommitted)} changed file(s) "
                f"uncommitted and committed nothing. A step's commit is its "
                f"deliverable; an uncommitted edit is discarded with the worktree. "
                f"First: {', '.join(ln[3:] for ln in _uncommitted[:5])}._"
            )
        log.info(
            "  commit-after: %s committed nothing on %s for #%d -- nothing to push",
            agent_def.agent, _branch, work_item.number,
        )
        return None

    log.info(
        "  commit-after: pushing %d commit(s) by %s to %s for #%d",
        _n, agent_def.agent, _branch, work_item.number,
    )
    _stray = _root_additions(cwd, _base)
    _push = _git_in(cwd, "push", "origin", f"HEAD:{_branch}")
    if _push.returncode != 0:
        _out = (_push.stderr or _push.stdout).strip()[:2000]
        log.error(
            "  commit-after: push of %s failed for %s on #%d\n%s",
            _branch, agent_def.agent, work_item.number, _out,
        )
        return (
            f"_{agent_def.agent} committed {_n} commit(s) but the push to {_branch} "
            f"failed. Its work is still in the worktree until that is cleaned up; a "
            f"later tick pushes a branch left ahead of its remote. Error: {_out[:500]}_"
        )
    log.info("  commit-after: %s is now at %s", _branch, _n)
    if pushed is not None:
        _head = _git_in(cwd, "rev-parse", "HEAD")
        if _head.returncode == 0 and _head.stdout.strip():
            pushed["sha"] = _head.stdout.strip()

    if _stray:
        log.error(
            "  commit-after: %s committed %d file(s) at the repo root: %s",
            agent_def.agent, len(_stray), ", ".join(_stray),
        )
        return (
            f"_{agent_def.agent} committed file(s) at the repository root: "
            f"{', '.join(_stray)}. Working files belong under $AI_AGILE_SCRATCH "
            f"(see .claude/AGENTS.md). The commits were pushed rather than "
            f"discarded -- the rest of the work is real -- so the fix is to "
            f"remove these paths on {_branch}._"
        )
    if _uncommitted:
        log.warning(
            "  commit-after: %s left %d file(s) uncommitted; discarded with the worktree",
            agent_def.agent, len(_uncommitted),
        )
        return (
            f"_{agent_def.agent} pushed {_n} commit(s) but left "
            f"{len(_uncommitted)} changed file(s) uncommitted, which are discarded "
            f"with the worktree. First: "
            f"{', '.join(ln[3:] for ln in _uncommitted[:5])}._"
        )
    return None


# STD-SEC-022 — env vars for post_steps hooks (e.g. mark-pr-ready.sh): gh API/CLI
# calls only, no git commits. REPO, AGENT_NAME, ISSUE/PR_NUMBER, and
# AI_AGILE_ROOT are set explicitly below. AI_AGILE_BOT_TOKEN is here because a
# post_step writes to GitHub and MI-7 wants one identity behind every system
# write (issue #407); the scripts resolve it through lib/github-identity.sh.
_POST_STEPS_ENV_VARS = (
    "PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE",
    "AI_AGILE_BOT_TOKEN", "GH_TOKEN", "GITHUB_TOKEN",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "no_proxy",
    "NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE", "SSL_CERT_DIR",
    "CURL_CA_BUNDLE", "REQUESTS_CA_BUNDLE",
)


def _invoke_post_steps(
    agent_def: AgentDef, work_item: WorkItem, repo: str, gh: "GitHubClient"
) -> Optional[str]:
    """Run an agent's post_steps completion hooks in order.

    Returns the first failure reason, or None if all hooks succeed. Each hook is
    a repo-relative bash script; a path escaping the repo root is rejected.
    """
    _ps_env = {  # STD-SEC-022
        **{k: os.environ[k] for k in _POST_STEPS_ENV_VARS if k in os.environ},
        "REPO": repo or gh.repo,
        "AGENT_NAME": agent_def.agent,
    }
    if work_item.kind == "issue":
        _ps_env["ISSUE_NUMBER"] = str(work_item.number)
    else:
        _ps_env["PR_NUMBER"] = str(work_item.number)
    _ps_env["AI_AGILE_ROOT"] = os.environ.get("AI_AGILE_ROOT", str(SUBMODULE_ROOT))
    # A post_step is told the same flow context the step itself was (issue
    # #406), so a hook that needs the branch or pull request reads the flow's
    # declared name rather than building one from the issue number. The other
    # of ISSUE_NUMBER/PR_NUMBER, when resolvable, is the same lookup the step
    # itself used (issue #433) -- e.g. mark-pr-ready.sh reads PR_NUMBER
    # directly instead of branching on work-item kind.
    _ps_env.update(_flow_context_env(agent_def, work_item))
    # include_head_sha=False -- no post_step script (e.g. mark-pr-ready.sh)
    # reads PR_HEAD_SHA, so fetching it here would be a wasted API call.
    _ps_env.update(_related_work_item_env(gh, agent_def, work_item, include_head_sha=False))
    for _ps_path_str in agent_def.post_steps:
        # Escape check on the DECLARED (working-tree) path: rejects a
        # pipeline.json entry that tries to point outside the repo root. This
        # must run before resolution-from-main, whose temp path legitimately
        # lives outside SUBMODULE_ROOT.
        _ps_declared = SUBMODULE_ROOT / _ps_path_str
        if not _ps_declared.resolve().is_relative_to(SUBMODULE_ROOT.resolve()):
            log.error(
                "  post_steps: path %s escapes repo root — blocked (agent %s on #%d)",
                _ps_path_str, agent_def.agent, work_item.number,
            )
            return (
                f"_post_steps path `{_ps_path_str}` escapes the repository root. "
                f"This is a configuration error in pipeline.json. "
                f"The agent is :complete; this post_step failure is surfaced as a "
                f"warning comment on the work item._"
            )
        # Resolve the execution path from origin/main (issue #196) so a stale
        # issue branch cannot shadow or remove the orchestrator's own scripts.
        _ps_file = _orchestration_script_path(_ps_path_str)
        if not _ps_file.exists():
            log.error(
                "  post_steps: %s not found at %s (agent %s on #%d)",
                _ps_path_str, _ps_file, agent_def.agent, work_item.number,
            )
            return (
                f"_post_steps script `{_ps_path_str}` not found. "
                f"Check that the script exists on the orchestrator branch. "
                f"The agent is :complete; this post_step failure is surfaced as a "
                f"warning comment on the work item._"
            )
        log.info(
            "  post_steps: running %s for %s on #%d",
            _ps_path_str, agent_def.agent, work_item.number,
        )
        try:
            _ps_result = subprocess.run(
                ["bash", str(_ps_file)],
                env=_ps_env, capture_output=True, text=True, timeout=300,
            )
        except subprocess.TimeoutExpired:
            log.error(
                "  post_steps: %s timed out for %s on #%d",
                _ps_path_str, agent_def.agent, work_item.number,
            )
            return (
                f"_post_steps script `{_ps_path_str}` timed out after 300s. "
                f"The agent is :complete; this post_step failure is surfaced as a "
                f"warning comment on the work item._"
            )
        except FileNotFoundError:
            log.error("  post_steps: bash not found in PATH")
            return (
                "_bash not found in PATH; post_steps script could not run. "
                "The agent is :complete; this post_step failure is surfaced as a "
                "warning comment on the work item._"
            )
        if _ps_result.returncode != 0:
            _ps_output = (_ps_result.stderr or _ps_result.stdout)[:2000]
            log.error(
                "  post_steps: %s exited %d for %s on #%d\n%s",
                _ps_path_str, _ps_result.returncode,
                agent_def.agent, work_item.number, _ps_output,
            )
            return (
                f"_post_steps script `{_ps_path_str}` exited {_ps_result.returncode}. "
                f"Check the orchestrator CI log for details. "
                f"The agent is :complete; this post_step failure is surfaced as a "
                f"warning comment on the work item._"
            )
        log.info(
            "  post_steps: %s completed for %s on #%d",
            _ps_path_str, agent_def.agent, work_item.number,
        )
    return None


def _finalize_run_failure(
    agent_def: AgentDef,
    work_item: WorkItem,
    result: AgentRunResult,
    attempt: int,
    invoked_at: float,
    gh: "GitHubClient",
    session_id: str,
    repo: str,
) -> None:
    """Apply :failed for a non-zero exit with no sentinel, and emit agent.failed.

    Covers the retry-exhausted and never-retried cases. The caller owns
    worktree cleanup and the early return.
    """
    # Non-zero exit, no sentinel — retries exhausted (or not configured).
    if attempt > 0:
        _exhaustion_reason = (
            f"Retry limit exhausted — `{agent_def.agent}` failed "
            f"{attempt + 1} time(s) (max_retries: {agent_def.max_retries}). "
            f"Human intervention is required: fix the underlying issue, "
            f"then remove `{agent_def.failed_label}` to retry."
        )
        _apply_failed(
            gh, agent_def, work_item, result,
            heading=f"### `{agent_def.agent}` failed — retry limit exhausted",
            reason=_exhaustion_reason,
        )
    else:
        _apply_failed(gh, agent_def, work_item, result)
    log.error(
        "  FAILED  %-38s  after %d attempt(s) on #%d",
        agent_def.agent, attempt + 1, work_item.number,
    )
    if session_id:
        _emit_audit_event(_make_audit_event(
            session_id, "agent.failed", repo,
            work_item=work_item, agent=agent_def.agent,
            outcome_status="failed",
            outcome_detail=(
                f"exit code {result.returncode} after {attempt + 1} attempt(s) "
                f"mode={agent_def.step_type}"
            ),
            duration_ms=int((time.monotonic() - invoked_at) * 1000),
        ))


def _salvage_exhausted_worktree(
    agent_def: AgentDef, work_item: WorkItem, cwd: str,
) -> Optional[dict]:
    """Best-effort push of whatever a budget-exhausted run left in its worktree.

    Exhaustion never writes a result, so the normal commit_after path
    (_apply_result -> _push_step_branch) never runs, and _remove_run_worktree
    discards the worktree -- committed or not -- unconditionally right after
    this returns (issue #445). Complements _recover_unpushed_commits (the
    deferred, next-retry path for the same already-committed case) by
    surfacing the recovery immediately.

    Eligibility and branch resolution are coordination decisions and stay
    here; the actual git/filesystem work (commit, push, stray-root-file
    check) runs in scripts/salvage-exhausted-worktree.sh per
    STD-ARCH-035 -- ADR-001 does not waive new process logic landing in this
    file (pr-reviewer finding SC-001, PR #493).

    Returns {"sha": <head after push>, "commits": <int>, "stray": [...]} on
    a successful push, or None when there is nothing to push or any step of
    this fails -- always best-effort, never raises.
    """
    if not (agent_def.commit_after and work_item.kind == "issue" and cwd):
        return None
    try:
        _branch = step_branch(agent_def, work_item)
    except ValueError:
        return None
    if not _branch:
        return None

    _script = _orchestration_script_path(
        "scripts/salvage-exhausted-worktree.sh"
    )
    if not _script.exists():
        log.warning(
            "  exhausted: salvage-exhausted-worktree.sh not found at %s -- "
            "skipping salvage for %s on #%d",
            _script, agent_def.agent, work_item.number,
        )
        return None

    try:
        _proc = subprocess.run(
            ["bash", str(_script), cwd, _branch, agent_def.agent],
            capture_output=True, text=True, timeout=300,
        )
    except subprocess.TimeoutExpired:
        log.warning(
            "  exhausted: salvage-exhausted-worktree.sh timed out for %s on #%d",
            agent_def.agent, work_item.number,
        )
        return None
    except FileNotFoundError:
        log.warning("  exhausted: bash not found in PATH -- skipping salvage")
        return None

    for _line in _proc.stderr.splitlines():
        if _line.strip():
            log.info("  exhausted: %s", _line.strip())

    if _proc.returncode != 0:
        log.warning(
            "  exhausted: salvage-exhausted-worktree.sh exited %d for %s on #%d",
            _proc.returncode, agent_def.agent, work_item.number,
        )
        return None

    _stdout = _proc.stdout.strip()
    if not _stdout:
        return None

    try:
        _salvage = json.loads(_stdout)
    except (json.JSONDecodeError, ValueError):
        log.warning(
            "  exhausted: could not parse salvage-exhausted-worktree.sh output "
            "for %s on #%d: %s",
            agent_def.agent, work_item.number, _stdout[:500],
        )
        return None

    log.info(
        "  exhausted: pushed %s commit(s) left by %s to %s for #%d",
        _salvage.get("commits"), agent_def.agent, _branch, work_item.number,
    )
    return _salvage


def _finalize_run_exhaustion(
    agent_def: AgentDef,
    work_item: WorkItem,
    result: AgentRunResult,
    invoked_at: float,
    gh: "GitHubClient",
    session_id: str,
    repo: str,
    worktree: str = "",
) -> Optional[int]:
    """Apply :exhausted and emit agent.exhausted. Never varies by attempt --
    exhaustion always breaks the retry loop on the first hit (_invoke_with_retries).

    Salvages whatever the worktree still holds before the terminal label is
    applied (issue #445) -- the caller removes that worktree unconditionally
    right after this returns, so this is the last chance to keep it.

    Path-rule supervision (issue #997): when path_rules are configured,
    check the worktree BEFORE salvaging. A violation blocks the push and
    ends the step :blocked instead of :exhausted; the worktree work is
    discarded without being pushed.
    """
    # Supervision runs before salvage so a violating worktree is never pushed.
    _salvage_violation_count: Optional[int] = None  # None = supervision did not run
    if agent_def.path_rules and worktree and agent_def.commit_after:
        try:
            _sv_branch = step_branch(agent_def, work_item) or ""
        except ValueError:
            _sv_branch = ""
            log.warning(
                "  commit-supervision: could not resolve branch for %s on #%d "
                "-- guard did not run",
                agent_def.agent, work_item.number,
            )
        if _sv_branch:
            _sv_violations: Optional[list[str]] = _check_path_rule_violations(
                worktree, agent_def.path_rules, f"origin/{_sv_branch}",
            )
            if _sv_violations is not None:
                _salvage_violation_count = len(_sv_violations)
        else:
            log.warning(
                "  commit-supervision: empty branch for %s on #%d "
                "-- guard did not run",
                agent_def.agent, work_item.number,
            )
            _sv_violations = None
        if _sv_violations is None:
            # git subprocess failed or branch was empty; guard could not run --
            # block salvage (STD-ARCH-014 fail-closed)
            log.warning(
                "  commit-supervision: salvage guard failed for %s on #%d "
                "-- blocking salvage push (STD-ARCH-014)",
                agent_def.agent, work_item.number,
            )
            _apply_terminal_status(gh, agent_def, work_item, STATUS_BLOCKED)
            try:
                gh.post_comment(
                    work_item.number,
                    (
                        f"<!-- ai-agile/announcement/v1 by {agent_def.agent} -->\n"
                        f"**`{agent_def.agent}` blocked: commit supervision guard "
                        f"failed (budget-exhausted salvage).**\n\n"
                        "Supervision could not run (a git subprocess failed or no branch "
                        "was available). The worktree was not pushed to preserve the "
                        "'read'/'none' path rule guarantee (STD-ARCH-014).\n\n"
                        "Check the orchestrator log for details. Once resolved, "
                        "re-trigger the step."
                    ),
                )
            except Exception as exc:
                log.warning(
                    "  could not post salvage-supervision guard-failed comment on #%d: %s",
                    work_item.number, exc,
                )
            if session_id:
                _emit_audit_event(_make_audit_event(
                    session_id, "agent.blocked", repo,
                    work_item=work_item, agent=agent_def.agent,
                    outcome_status=STATUS_BLOCKED,
                    outcome_detail="commit supervision guard failed during salvage",
                    duration_ms=int((time.monotonic() - invoked_at) * 1000),
                ))
            return None  # skip salvage and :exhausted path
        elif _sv_violations:
            log.warning(
                "  commit-supervision: salvage blocked for %s on #%d: %s",
                agent_def.agent, work_item.number, ", ".join(_sv_violations),
            )
            _apply_terminal_status(gh, agent_def, work_item, STATUS_BLOCKED)
            # Violation body includes paths checked for reporting (issue #998).
            _sv_detail = (
                "The step ran out of budget. Its uncommitted/committed work "
                "touches path(s) protected by a `read` or `none` path rule.\n\n"
                + _make_supervision_artefact_body(agent_def.path_rules, _sv_violations)
                + "\n\nThe work was not pushed. Human intervention is required."
            )
            _sv_viol_body = (
                "**Commit supervision blocked the salvage push -- protected path(s) modified.**\n\n"
                + _sv_detail
            )
            # Post artefact listing paths checked and violations (issue #998).
            _post_artefact_if_present(gh, agent_def, work_item, StepResult(
                outcome=STATUS_BLOCKED,
                summary="commit supervision: modified protected path(s) during salvage: "
                + ", ".join(_sv_violations),
                output=_sv_viol_body,
            ))
            try:
                gh.post_comment(
                    work_item.number,
                    (
                        f"<!-- ai-agile/announcement/v1 by {agent_def.agent} -->\n"
                        f"**`{agent_def.agent}` blocked by commit supervision "
                        f"(budget-exhausted salvage).**\n\n"
                        + _sv_detail
                    ),
                )
            except Exception as exc:
                log.warning(
                    "  could not post salvage-supervision blocked comment on #%d: %s",
                    work_item.number, exc,
                )
            if session_id:
                _emit_audit_event(_make_audit_event(
                    session_id, "agent.blocked", repo,
                    work_item=work_item, agent=agent_def.agent,
                    outcome_status=STATUS_BLOCKED,
                    outcome_detail=(
                        "commit supervision blocked salvage: "
                        + ", ".join(_sv_violations)
                    ),
                    duration_ms=int((time.monotonic() - invoked_at) * 1000),
                ))
            return len(_sv_violations)  # skip salvage and :exhausted path
    # Supervision ran on the salvage and found nothing: report the paths checked,
    # as the headless path does (issue #998 reporting).
    if _salvage_violation_count == 0 and _has_supervised_rules(agent_def.path_rules):
        _post_artefact_if_present(gh, agent_def, work_item, StepResult(
            outcome=STATUS_COMPLETE,
            summary="commit supervision: no violations found during salvage",
            output="**Commit supervision**\n\n"
            + _make_supervision_artefact_body(agent_def.path_rules, []),
        ))
    _salvage = _salvage_exhausted_worktree(agent_def, work_item, worktree)
    _apply_exhausted(gh, agent_def, work_item, result, salvage=_salvage)
    log.error(
        "  EXHAUSTED  %-35s  on #%d (%s budget)",
        agent_def.agent, work_item.number,
        "wall-clock" if result.timed_out else "turn",
    )
    if session_id:
        _emit_audit_event(_make_audit_event(
            session_id, "agent.exhausted", repo,
            work_item=work_item, agent=agent_def.agent,
            outcome_status="exhausted",
            outcome_detail=(
                f"{'wall-clock' if result.timed_out else 'turn'} budget exhausted "
                f"mode={agent_def.step_type}"
            ),
            duration_ms=int((time.monotonic() - invoked_at) * 1000),
        ))
    return _salvage_violation_count


def _compute_human_review_override(
    agent_def: AgentDef,
    work_item: WorkItem,
    final_status: str,
    labels: set,
    gh: "GitHubClient",
    pr_number: Optional[int] = None,
) -> tuple:
    """Resolve the issue-#100 human-review override.

    When pr-reviewer APPROVEs but unresolved human REQUEST_CHANGES reviews exist,
    override final_status to :review for a free coder re-invoke (once-only, guarded
    by HUMAN_REVIEW_PENDING_LABEL). On the second approve, clears the label.

    pr_number: resolved once by _run_agent (_resolve_pr_number) and passed
    in; re-derived here only when a caller didn't have it.

    Returns (final_status, human_review_override, human_review_list).
    """
    _human_review_override = False
    _human_review_list: list = []
    if (
        final_status == STATUS_COMPLETE
        and agent_def.review_gate
        and agent_def.review_loop
        and HUMAN_REVIEW_PENDING_LABEL not in labels
    ):
        _hr_pr_number = pr_number if pr_number is not None else _resolve_pr_number(gh, agent_def, work_item)
        if _hr_pr_number is None and work_item.kind == "issue":
            log.warning(
                "  could not look up PR for human review check on #%d",
                work_item.number,
            )
        if _hr_pr_number is not None:
            _human_review_list = _fetch_unresolved_human_review_requests(gh, _hr_pr_number)
            if _human_review_list:
                log.info(
                    "  HUMAN   %-38s  %d unresolved REQUEST_CHANGES — "
                    "overriding to :review for free re-invoke",
                    agent_def.agent, len(_human_review_list),
                )
                final_status = STATUS_REVIEW
                _human_review_override = True
    elif (
        HUMAN_REVIEW_PENDING_LABEL in labels
        and final_status == STATUS_COMPLETE
        and agent_def.review_gate
        and agent_def.review_loop
    ):
        # Free re-invoke already ran (label present) and pr-reviewer APPROVEs
        # again — remove the label before the PR is marked ready.
        _clear_human_review_pending_label(gh, work_item, labels)
    return final_status, _human_review_override, _human_review_list


def _clear_human_review_pending_label(gh: "GitHubClient", work_item: WorkItem, labels: set) -> None:
    """Remove HUMAN_REVIEW_PENDING_LABEL once its once-only free cycle is
    spent -- shared by _compute_human_review_override and
    _human_review_override_from_outcome_policy, whose cleanup step is
    otherwise identical."""
    try:
        gh.remove_label(work_item.number, HUMAN_REVIEW_PENDING_LABEL)
        labels.discard(HUMAN_REVIEW_PENDING_LABEL)
        work_item.labels = labels
    except Exception as exc:
        log.debug(
            "  could not remove %s on #%d: %s",
            HUMAN_REVIEW_PENDING_LABEL, work_item.number, exc,
        )


def _human_review_override_from_outcome_policy(
    work_item: WorkItem,
    final_status: str,
    labels: set,
    human_only_block: bool,
    human_blockers: list,
    gh: "GitHubClient",
) -> tuple:
    """Same issue-#100 once-only-free-re-invoke semantics as
    _compute_human_review_override, for an outcome_policy step -- driven by
    the PR/review data _apply_outcome_policy already fetched for the verdict
    itself, rather than a second independent lookup and
    _fetch_unresolved_human_review_requests call for the same fact.

    final_status here is already _apply_outcome_policy's computed status
    (STATUS_REVIEW when human_only_block is True) -- this does not need to
    override it the way _compute_human_review_override does; it only
    decides whether that STATUS_REVIEW gets the free-cycle exemption.

    Returns (final_status, human_review_override, human_review_list) --
    same shape as _compute_human_review_override so callers treat them
    identically.
    """
    if human_only_block and HUMAN_REVIEW_PENDING_LABEL not in labels:
        log.info(
            "  HUMAN   outcome_policy  %d unresolved REQUEST_CHANGES on #%d -- "
            "overriding to :review for free re-invoke",
            len(human_blockers), work_item.number,
        )
        return final_status, True, human_blockers
    if HUMAN_REVIEW_PENDING_LABEL in labels and final_status == STATUS_COMPLETE:
        # Free re-invoke already ran (label present) and the computed verdict
        # is clean again -- remove the label before the PR is marked ready.
        _clear_human_review_pending_label(gh, work_item, labels)
    return final_status, False, []


def _resolve_applied_status(
    agent_def: AgentDef,
    work_item: WorkItem,
    final_status: str,
    gh: "GitHubClient",
    *,
    step_result: Optional["StepResult"] = None,
) -> str:
    """Map final_status to the status label actually applied.

    An agent with a human gate completing applies :review (the "needs human
    action" state) instead of :complete. If self_gates is set, the agent's
    own emitted status is trusted verbatim instead -- :complete never gets
    force-overridden to :review. The agent decides per-run whether its work
    needs review by emitting AI_AGILE_STATUS: review itself;
    human_gate_after/human_gate_label still apply for promotion once the
    agent has emitted :review.

    A step with no human_gate_label cannot resolve a :review it raises itself:
    :review is defined as the gate status, promoted to :complete when the gate
    label is applied, and a step with nothing to gate has no label a human
    could apply (issue #380). Such a step's self-emitted :review is applied as
    :blocked instead -- :blocked already has a documented human-clears-it path
    (remove the label; the step re-runs on the next tick), where :review on a
    gateless step had none.

    Exception: a step with review_loop (e.g. pr-reviewer) already has its own
    automated resolution path for a self-emitted :review -- the caller reads
    applied_status == STATUS_REVIEW to trigger _handle_review_loop's re-invoke
    of the review_loop's target agent, no human or label involved. That
    :review is left untouched; only a step with neither a gate nor a review
    loop to clear its own :review is stranded.

    Similarly, a step with declared outcome routes (issue #886) has an
    automated resolution path via outcome-keyed routing, but only when the
    step actually emitted a non-empty outcome_key (meaning routing will fire).
    A step that emits :review with no outcome_key and no review_loop is still
    demoted to :blocked -- the declared routes were not used, so there is no
    automated resolution path for this :review.
    """
    _outcome_key = (step_result.outcome_key if step_result is not None else "") or ""
    applied_status = final_status
    if (
        final_status == STATUS_COMPLETE
        and agent_def.human_gate_after
        and agent_def.human_gate_label
        and not agent_def.self_gates
    ):
        applied_status = STATUS_REVIEW
    elif (
        final_status == STATUS_REVIEW
        and not agent_def.human_gate_label
        and not agent_def.review_loop
        and not (
            any("route" in e for e in agent_def.outcomes)
            and _outcome_key
            and not _outcome_key_is_declared_without_route(agent_def, _outcome_key)
        )
    ):
        applied_status = STATUS_BLOCKED
        log.info(
            "  %-38s  no human_gate_label -- applying :blocked instead of "
            ":review on #%d (issue #380)",
            agent_def.agent, work_item.number,
        )
    return applied_status


def _announce_and_prompt(
    agent_def: AgentDef,
    work_item: WorkItem,
    session_id: str,
    applied_status: str,
    sentinel_message: str,
    gh: "GitHubClient",
    pushed_sha: Optional[str] = None,
    summary: str = "",
) -> None:
    """Post the closing announcement and, if awaiting a gate, the gate prompt.

    summary: the step's own account from result.json (#871), recorded only when
    sentinel_message is empty. sentinel_message wins when set: it carries the
    orchestrator's own corrections and diagnostics and the review/blocked message,
    which the step's own account must not replace. A completing step has none, so
    its announcement used to record an empty summary.

    pushed_sha: the commit this run's own push put on the branch, when it
    pushed one. Preferred over re-reading the pull request's head, which is
    eventually consistent with a push just made -- see _push_step_branch.
    """
    try:
        gh.post_comment(
            work_item.number,
            _build_closing_announcement(
                agent_def, work_item, session_id, applied_status,
                sentinel_message or summary,
                expected_effect=agent_def.expected_effect,
                subject=pushed_sha or step_subject(gh, agent_def, work_item),
            ),
        )
    except Exception as exc:
        log.warning(
            "  could not post closing announcement for %s on #%d: %s",
            agent_def.agent, work_item.number, exc,
        )

    # If awaiting human sign-off, post the gate prompt immediately after the
    # closing announcement so the required action is clear.
    if applied_status == STATUS_REVIEW and agent_def.human_gate_after and agent_def.human_gate_label:
        try:
            gh.post_comment(
                work_item.number,
                (
                    f"<!-- ai-agile/gate-prompt/v1 by {agent_def.agent} -->\n"
                    f"**{agent_def.agent}** is complete.\n\n"
                    f"- Apply `{agent_def.human_gate_label}` to approve and advance the pipeline.\n"
                    f"- Add your feedback as a comment, then apply "
                    f"`{agent_def.status_label(STATUS_REQUESTED)}` to request changes "
                    f"(the agent will re-read your comments and revise).\n\n"
                    f"> **Note:** Applying `:requested` clears the current `:review` state. "
                    f"If you had already applied `{agent_def.human_gate_label}`, "
                    f"re-apply it after reviewing the revision."
                ),
            )
        except Exception as exc:
            log.warning(
                "  could not post gate comment for %s on #%d: %s",
                agent_def.agent, work_item.number, exc,
            )
        log.info(
            "  GATE    %-38s  waiting for: %s",
            agent_def.agent, agent_def.human_gate_label,
        )


def _emit_terminal_audit(
    agent_def: AgentDef,
    work_item: WorkItem,
    applied_status: str,
    invoked_at: float,
    session_id: str,
    repo: str,
    *,
    performed_by: str = "agent",
) -> None:
    """Emit the terminal agent.* audit event for the applied status.

    performed_by distinguishes a spawned-agent run from a person's own work
    applied via --interactive-result (PRODUCT.md, "Headless and interactive":
    "the orchestrator records that a person performed the activity rather
    than a spawned agent") — the mechanism that applies the result is
    otherwise identical either way (MI-3).
    """
    if not (session_id and applied_status):
        return
    _et_map = {
        STATUS_COMPLETE: "agent.complete",
        STATUS_REVIEW:   "agent.review",
        STATUS_BLOCKED:  "agent.blocked",
        STATUS_SKIPPED:  "agent.skipped",
    }
    _emit_audit_event(_make_audit_event(
        session_id, _et_map.get(applied_status, "agent.complete"), repo,
        work_item=work_item, agent=agent_def.agent,
        outcome_status=applied_status,
        outcome_detail=f"mode={agent_def.step_type} performed_by={performed_by}",
        duration_ms=int((time.monotonic() - invoked_at) * 1000),
    ))


def _mark_pr_ready_if_requested(
    agent_def: AgentDef,
    work_item: WorkItem,
    gh: "GitHubClient",
    pr_number: Optional[int] = None,
) -> None:
    """Locate the PR for a review_gate agent and mark it ready for review.

    pr_number: resolved once by _run_agent (_resolve_pr_number) and passed
    in; re-derived here only when a caller didn't have it.
    """
    _ready_pr_number = pr_number if pr_number is not None else _resolve_pr_number(gh, agent_def, work_item)
    if _ready_pr_number is None and work_item.kind == "issue":
        log.warning(
            "  could not look up PR for issue #%d",
            work_item.number,
        )

    if _ready_pr_number:
        try:
            gh.mark_pr_ready(_ready_pr_number)
            log.info(
                "  READY   %-38s  marked PR #%d ready for review",
                agent_def.agent, _ready_pr_number,
            )
        except Exception as exc:
            log.warning(
                "  could not mark PR #%d ready after %s: %s",
                _ready_pr_number, agent_def.agent, exc,
            )
    elif agent_def.review_gate:
        log.warning(
            "  review_gate set on %s but no PR found for #%d — skipped",
            agent_def.agent, work_item.number,
        )


def _check_review_verdict_consistency(final_status: str, verdict: str) -> str:
    """Issue #512 Part 1: a review_gate step's model-written `outcome` is
    trusted nowhere else in the pipeline -- catch the case where it disagrees
    with (or omits) the structured `result.verdict` field the same step
    wrote, so a REQUEST CHANGES review can never mark the PR ready as a
    `complete` outcome. `verdict` is a field of result.json, never prose
    parsed back out of `output` (PRODUCT.md, "What a step must return": "It
    does not announce its outcome in prose that something else has to parse
    back out").

    Returns a non-empty mismatch reason, or "" when consistent or not
    applicable. Only STATUS_COMPLETE/STATUS_REVIEW are checked -- a
    review_gate step has no verdict rule for STATUS_BLOCKED.
    """
    if final_status not in (STATUS_COMPLETE, STATUS_REVIEW):
        return ""
    if not verdict:
        return "result.verdict is missing -- a review_gate step must report APPROVE or REQUEST CHANGES"
    expected = STATUS_COMPLETE if verdict == "APPROVE" else STATUS_REVIEW
    if final_status != expected:
        return (
            f"result.outcome ({final_status!r}) disagrees with result.verdict "
            f"({verdict!r}, expected outcome {expected!r})"
        )
    return ""


def _load_adr_records() -> list[dict]:
    """adrs.json's own records -- an exception is verified against these,
    never trusted from a finding's own claim (review_outcome.py's
    adr_exception_index). A missing file means no ADRs exist yet; that is
    not a failure (issue #512 Part 2)."""
    path = Path(os.environ.get("AI_AGILE_ROOT", str(SUBMODULE_ROOT))) / "adrs" / "adrs.json"
    if not path.exists():
        return []
    try:
        return json.loads(path.read_text()).get("adrs", [])
    except (OSError, json.JSONDecodeError) as exc:
        log.warning("  could not load adrs.json for outcome_policy verdict computation: %s", exc)
        return []


def _load_standard_records() -> dict[str, dict]:
    """standards/*.json's own records, keyed by id -- adr_exception_index
    checks a cited standard's own adr_overridable flag against these before
    honoring an ADR's authorises_exception_to claim (docs/product/standards/
    14-standards.md: "adr_overridable: false -- always blocks; no exception
    is possible"). A missing directory means no standards exist yet; that is
    not a failure (mirrors _load_adr_records)."""
    standards_dir = Path(os.environ.get("AI_AGILE_ROOT", str(SUBMODULE_ROOT))) / "standards"
    if not standards_dir.exists():
        return {}
    by_id: dict[str, dict] = {}
    for path in sorted(standards_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError) as exc:
            log.warning("  could not load %s for outcome_policy verdict computation: %s", path, exc)
            continue
        for std in data.get("standards", []):
            std_id = std.get("id")
            if std_id:
                by_id[std_id] = std
    return by_id


def _apply_outcome_policy(
    gh: "GitHubClient",
    agent_def: "AgentDef",
    work_item: "WorkItem",
    step_result: StepResult,
    final_status: str,
    pr_number: Optional[int] = None,
) -> tuple[str, Optional[StepResult], str, bool, bool, list, bool, Optional[int]]:
    """Issue #512 Part 2: for a step declaring outcome_policy, validate
    result.review against its declared schema and compute the verdict from
    its findings via review_outcome.derive_review_verdict -- never the
    model's own outcome/verdict fields, which are advisory only. All actual
    decision and rendering logic lives in review_outcome.py (STD-ARCH-035);
    this function is dispatch only -- read structured data, call the pure
    functions, apply the GitHub side effect -- the same shape as
    _apply_body_write and _mark_pr_ready_if_requested.

    Also resolves the issue-#100 human-review free-re-invoke question
    (human_only_block, human_blockers) using the same PR/review data this
    function already fetched for the verdict itself, rather than let the
    caller re-derive it via a second _fetch_unresolved_human_review_requests
    call (see _apply_result, which skips _compute_human_review_override for
    an outcome_policy step for exactly this reason).

    Also enforces require_head_match (issue #512 Part 3): a step whose
    policy declares it can only reach :complete for the exact commit it
    reviewed. Checked here, against a fresh live-head fetch, rather than
    left to the general subject-supersession mechanism (_should_run/
    step_subject), because that mechanism only notices staleness on a
    *later* tick -- after this run's own APPROVE has already marked the PR
    ready for a commit nobody reviewed. This check exists to make that
    window unreachable in the first place.

    Returns (resolved_status, rendered_step_result, failure_reason,
    outcome_overridden, human_only_block, human_blockers, stale_head,
    resolved_pr_number):
      - failure_reason is non-empty when result.review is missing, fails its
        schema, or has duplicate finding ids -- the caller applies :failed
        and never marks the PR ready (Scenario: Invalid review object).
        rendered_step_result is None in this case; nothing is posted.
      - stale_head is True when the verdict computed APPROVE but
        review.head_sha does not provably still match the PR's live head --
        a push landed during or after this run, review.head_sha came back
        empty, or the live-head fetch itself failed. Any of those is treated
        the same way: fail closed, not open -- an APPROVE this check cannot
        actually verify is exactly the case require_head_match exists to
        catch, not a reason to let it through unchecked. rendered_step_result
        then carries a short note (not the full rendered review) as its
        output, and resolved_status is unchanged from the caller's own
        final_status: the caller must apply neither :complete nor any other
        terminal status, so the step is picked up again next tick
        undiminished (Scenario: Stale review is not approved).
      - Otherwise rendered_step_result is a copy of step_result with output
        replaced by the orchestrator's own rendered comment, ready to post
        via _post_artefact_if_present, and resolved_status is the computed
        verdict's status -- overriding the model's own final_status when
        they disagree (Scenario: Code-computed verdict overrides the model).
        Also carries creates_issue: when the step declares
        expected_effect.creates_issues, any complex-effort improvement
        findings are bundled into one follow-up issue request, computed
        here from the same findings the verdict used (issue #506) -- never
        left to the model to remember to ask for.
      - human_only_block is True when an unresolved human REQUEST_CHANGES
        review is the sole reason resolved_status is STATUS_REVIEW (the
        findings alone would have computed APPROVE) -- the caller grants
        the same once-only free re-invoke issue #100 established, instead
        of counting it against review_loop.max_cycles.
      - resolved_pr_number is this function's own resolution of pr_number
        (the passed-in value, or this call's own fallback resolution when
        that was None) -- the caller must reuse it for _mark_pr_ready_if_
        requested rather than let that function re-resolve independently,
        or a transient failure here (silently skipping this human-blocker
        and require_head_match protection) paired with success there would
        mark the PR ready with neither check having actually run.
    """
    review = step_result.review
    if not review:
        return final_status, None, "result.review is missing or empty", False, False, [], False, pr_number

    kind = agent_def.outcome_policy.get("kind")
    if kind != "review_findings":
        return final_status, None, f"outcome_policy.kind {kind!r} is not implemented", False, False, [], False, pr_number

    # SUBMODULE_ROOT, never AI_AGILE_ROOT: pipeline/schemas/ ships with the
    # orchestrator itself, and AI_AGILE_ROOT points at the consuming repo
    # root in a submodule install -- a different directory that has no
    # pipeline/ at all (see SUBMODULE_ROOT's own comment above).
    schema_path = SUBMODULE_ROOT / agent_def.outcome_policy["schema"]
    try:
        schema = json.loads(schema_path.read_text())
    except (OSError, json.JSONDecodeError) as exc:
        return final_status, None, f"could not load outcome_policy schema {schema_path}: {exc}", False, False, [], False, pr_number

    try:
        import jsonschema  # imported here: only outcome_policy steps need it, same as the pipeline-override validation path
    except ImportError as exc:
        return final_status, None, f"jsonschema is not installed: {exc}", False, False, [], False, pr_number
    validator = jsonschema.Draft7Validator(schema)
    errors = sorted(validator.iter_errors(review), key=lambda e: list(e.path))
    if errors:
        return final_status, None, f"result.review failed schema validation: {errors[0].message}", False, False, [], False, pr_number

    findings = review.get("findings", [])
    duplicates = _find_duplicate_finding_ids(findings)
    if duplicates:
        return final_status, None, f"result.review has duplicate finding ids: {duplicates}", False, False, [], False, pr_number

    # pr_number is resolved once by _run_agent (_resolve_pr_number) and
    # passed in; only re-derive here when a caller didn't have it (e.g. a
    # direct unit-test call).
    if pr_number is None:
        pr_number = _resolve_pr_number(gh, agent_def, work_item)
        if pr_number is None and work_item.kind == "issue":
            log.warning(
                "  outcome_policy: no PR found for #%d -- human-review check skipped, "
                "verdict computed from findings alone",
                work_item.number,
            )
    human_blockers: list = []
    if pr_number is not None:
        human_blockers = _fetch_unresolved_human_review_requests(gh, pr_number)

    adr_records = _load_adr_records()
    standards_by_id = _load_standard_records()
    verdict = _derive_review_verdict(findings, human_blockers, adr_records, standards_by_id)
    computed_status = STATUS_COMPLETE if verdict == _REVIEW_APPROVE else STATUS_REVIEW

    # issue #512 Part 3: an APPROVE must be about the exact commit reviewed.
    # Checked against a *fresh* fetch, never review.head_sha's own dispatch-
    # time snapshot or anything cached earlier in this call -- the race this
    # closes is a push landing between that snapshot and this very check.
    if (
        computed_status == STATUS_COMPLETE
        and agent_def.outcome_policy.get("require_head_match")
        and pr_number is not None
    ):
        _live_head_sha = _fetch_pr_head_sha(gh, pr_number)
        _reviewed_sha = review.get("head_sha", "")
        if not _reviewed_sha or not _live_head_sha or _live_head_sha != _reviewed_sha:
            if not _reviewed_sha:
                _log_reason = "review.head_sha is empty -- cannot confirm what was reviewed"
                _note_text = (
                    "This review reported no reviewed commit (review.head_sha "
                    "was empty). Re-running against the current head."
                )
            elif not _live_head_sha:
                _log_reason = f"could not fetch PR #{pr_number}'s live head"
                _note_text = (
                    f"Could not confirm PR #{pr_number}'s current head. "
                    "Re-running against the current head."
                )
            else:
                _log_reason = f"reviewed {_reviewed_sha[:12]} but head is now {_live_head_sha[:12]}"
                _note_text = (
                    f"Reviewed commit `{_reviewed_sha}` is no longer this PR's head "
                    f"(now `{_live_head_sha}`). Re-running against the current head."
                )
            log.info(
                "  STALE   %-38s  #%d: %s -- withholding :complete, re-dispatching",
                agent_def.agent, pr_number, _log_reason,
            )
            note = replace(step_result, output=_note_text)
            return final_status, note, "", False, False, [], True, pr_number

    # issue #100: a human blocker with otherwise-clean findings gets a free
    # re-invoke (not counted against review_loop.max_cycles) -- distinguish
    # that from findings themselves blocking, which is a normal cycle.
    findings_only_verdict = _derive_review_verdict(findings, [], adr_records, standards_by_id)
    human_only_block = (
        bool(human_blockers)
        and findings_only_verdict == _REVIEW_APPROVE
        and verdict != _REVIEW_APPROVE
    )

    outcome_overridden = computed_status != final_status
    if outcome_overridden:
        log.warning(
            "  outcome_overridden: %s wrote outcome %r but the computed verdict (%s) is %r on #%d",
            agent_def.agent, final_status, verdict, computed_status, work_item.number,
        )

    _prior_marker = f"<!-- ai-agile/artefact/v1 by {agent_def.agent}"
    try:
        _prior_rerun = any(b.startswith(_prior_marker) for b in gh.list_comment_bodies(work_item.number))
    except Exception as exc:
        log.warning(
            "  could not check for a prior artefact on #%d: %s -- rendering as a first run",
            work_item.number, exc,
        )
        _prior_rerun = False

    # issue #506: bundle any complex-effort improvement findings into a
    # single follow-up issue request -- orchestrator-computed from the same
    # findings the verdict itself used, never left to the model to remember
    # to ask for (P-14). Only when the step actually declared
    # expected_effect.creates_issues; otherwise a future outcome_policy step
    # that never opted in would get an unrequested creates_issue synthesized
    # here, disagreeing with its own declaration (MI-6) for no reason.
    _deferred_issue_request: dict = {}
    if bool((agent_def.expected_effect or {}).get("creates_issues", False)):
        _deferred_issue_request = _build_deferred_findings_issue(findings, pr_number)

    rendered = replace(
        step_result,
        output=_render_review_comment(
            verdict, review.get("head_sha", ""), findings, adr_records,
            standards_by_id=standards_by_id, human_blockers=human_blockers, prior_rerun=_prior_rerun,
        ),
        creates_issue=_deferred_issue_request,
    )
    return computed_status, rendered, "", outcome_overridden, human_only_block, human_blockers, False, pr_number


def _apply_result(
    agent_def: AgentDef,
    work_item: WorkItem,
    result: AgentRunResult,
    sentinel_status: Optional[str],
    sentinel_message: str,
    pre_agent_worktree: str,
    invoked_at: float,
    attempt: int,
    labels: set,
    concurrency: Optional[ComponentClaims],
    gh: "GitHubClient",
    session_id: str,
    repo: str,
    pipeline_map: dict,
    *,
    dry_run: bool = False,
    cycle_id: str = "",
    timestamp_start: str = "",
    timestamp_end: str = "",
    exhausted: bool = False,
    step_result: Optional[StepResult] = None,
    performed_by: str = "agent",
    pr_number: Optional[int] = None,
) -> bool:
    """Apply GitHub side-effects for a completed agent run.

    pr_number: resolved once by _run_agent (_resolve_pr_number), reused here
    by outcome_policy/human-review-override/mark-pr-ready instead of each
    re-deriving it via its own branch/label lookup.

    Handles rate-limit short-circuit, final status determination, commit-after
    invocation, human review override, terminal label application, closing
    announcement, gate prompt, requested label-change application, label
    refresh, audit event, PR ready promotion, and per-cycle metrics (issue #121).

    Calls _remove_run_worktree on every break path before returning True.
    The caller (process_work_item) calls _remove_run_worktree on the
    non-break path after this function returns False.

    Returns True if the agent loop should stop (break), False to continue.
    Updates work_item.labels after GitHub label refresh on the non-break path.
    """
    # Rate-limit short-circuit is handled by the caller (process_work_item) before
    # _apply_result is invoked, so result.rate_limited is always False here.
    if sentinel_status:
        final_status = sentinel_status
    elif exhausted:
        _exhaustion_violation_count = _finalize_run_exhaustion(
            agent_def, work_item, result, invoked_at, gh, session_id, repo,
            worktree=pre_agent_worktree,
        )
        _metrics_record = _build_step_metrics(
            agent_def, work_item, result,
            timestamp_start, timestamp_end, cycle_id,
            is_error_override=True,
            violation_count=_exhaustion_violation_count,
        )
        _post_cycle_metrics(gh, repo, work_item, _metrics_record, dry_run)
        _remove_run_worktree(pre_agent_worktree)
        return True
    elif agent_def.step_type == "script" and result.success:
        # Script-type steps are unaffected by issue #400 — they meet the
        # return contract "by construction" (PRODUCT.md) and still resolve
        # via the AI_AGILE_STATUS stdout sentinel; a clean exit with none is
        # inferred complete, unchanged from before #400.
        final_status = STATUS_COMPLETE
        sentinel_message = "completed (no sentinel; inferred from exit 0)"
    else:
        # Agent-type step with no valid result file (crashed, or exited 0
        # without writing one) — both are "malformed" per PRODUCT.md's
        # `failed` definition. No outcome is inferred from a clean exit alone.
        _finalize_run_failure(
            agent_def, work_item, result, attempt, invoked_at, gh, session_id, repo,
        )
        _metrics_record = _build_step_metrics(
            agent_def, work_item, result,
            timestamp_start, timestamp_end, cycle_id,
            is_error_override=True,
        )
        _post_cycle_metrics(gh, repo, work_item, _metrics_record, dry_run)
        _remove_run_worktree(pre_agent_worktree)
        return True

    # Issue #512: an outcome_policy step's outcome is code-computed from its
    # findings (Part 2), superseding Part 1's simpler consistency check,
    # which still applies to any other review_gate step. Either way, a
    # missing/inconsistent/invalid result fails the step closed rather than
    # let it reach _mark_pr_ready_if_requested below.
    # STATUS_BLOCKED is left untouched: a step that cannot proceed (ambiguous
    # spec, missing data) has nothing to compute a verdict from, and
    # outcome_policy must never turn that into a false APPROVE/REQUEST CHANGES.
    _outcome_overridden = False
    _outcome_policy_applied = False
    _human_only_block = False
    _human_blockers_from_policy: list = []
    if agent_def.outcome_policy and step_result is not None and final_status in (STATUS_COMPLETE, STATUS_REVIEW):
        (
            final_status, _rendered, _policy_failure, _outcome_overridden,
            _human_only_block, _human_blockers_from_policy, _stale_head, pr_number,
        ) = _apply_outcome_policy(
            gh, agent_def, work_item, step_result, final_status, pr_number,
        )
        # pr_number is now _apply_outcome_policy's own resolution (its
        # fallback when the caller's was None) -- reused below for
        # _mark_pr_ready_if_requested so that call can't independently
        # re-resolve to a different outcome than what this policy check
        # itself used (issue #512 Part 3 /code-review).
        if _policy_failure:
            _apply_failed(gh, agent_def, work_item, result, reason=_policy_failure)
            log.error(
                "  FAILED  %-38s  outcome_policy on #%d: %s",
                agent_def.agent, work_item.number, _policy_failure,
            )
            _metrics_record = _build_step_metrics(
                agent_def, work_item, result,
                timestamp_start, timestamp_end, cycle_id,
                is_error_override=True,
            )
            _post_cycle_metrics(gh, repo, work_item, _metrics_record, dry_run)
            _remove_run_worktree(pre_agent_worktree)
            return True
        if _stale_head:
            # issue #512 Part 3: an APPROVE for a commit that is no longer
            # the PR's head is not applied at all -- no terminal status, no
            # rendered review comment, just the short note
            # _apply_outcome_policy already put in step_result.output. Posted
            # as a plain comment, not through _post_artefact_if_present: its
            # ai-agile/artefact/v1 marker feeds _prior_rerun detection, and
            # this note is not the artefact a real review produces. Only :wip
            # comes off, so the step's own trigger label is still unconsumed
            # and _should_run picks it up again next tick, same as if it had
            # not run this cycle -- never :failed, and review_loop.max_cycles
            # is untouched (Scenario: Stale review is not approved).
            if _rendered and _rendered.output:
                try:
                    gh.post_comment(work_item.number, _rendered.output)
                except Exception as exc:
                    log.warning(
                        "  could not post stale-head note for %s on #%d: %s",
                        agent_def.agent, work_item.number, exc,
                    )
            try:
                gh.remove_label(work_item.number, agent_def.status_label(STATUS_WIP))
            except Exception as exc:
                log.debug(
                    "  could not remove :wip for %s on #%d: %s",
                    agent_def.agent, work_item.number, exc,
                )
            log.info(
                "  STALE   %-38s  #%d re-dispatched next tick, no terminal status applied",
                agent_def.agent, work_item.number,
            )
            # is_error_override=True to match every other "no terminal status
            # applied this cycle" branch in this function -- without it a
            # withheld, re-dispatched cycle reads as an ordinary successful
            # completion in metrics/dashboards built on this data.
            _metrics_record = _build_step_metrics(
                agent_def, work_item, result,
                timestamp_start, timestamp_end, cycle_id,
                is_error_override=True,
            )
            _post_cycle_metrics(gh, repo, work_item, _metrics_record, dry_run)
            _remove_run_worktree(pre_agent_worktree)
            return True
        step_result = _rendered
        _outcome_policy_applied = True
        _posted = _post_artefact_if_present(gh, agent_def, work_item, step_result)
        if _outcome_overridden:
            # Inlined rather than calling _review_outcome_lacks_durable_artefact():
            # that helper gates on step_result.outcome, the model's own
            # self-reported outcome -- which in this branch is exactly what
            # outcome_policy just overrode, so it is never STATUS_REVIEW here.
            # final_status (the code-computed verdict) is the only correct
            # thing to check.
            if (
                final_status == STATUS_REVIEW
                and step_result is not None
                and not step_result.body_write
                and not (_posted and bool(step_result.output))
            ):
                final_status = STATUS_FAILED
                sentinel_message = (
                    f"{agent_def.agent} outcome overridden to 'review' but left no durable "
                    f"record of what it found -- "
                    + ("its artefact comment could not be posted"
                       if step_result and step_result.output
                       else "it wrote no output and no body_write")
                    + "; a human gate cannot approve content nobody can see"
                )
            else:
                # sentinel_message still holds the model's own stale advisory
                # text (e.g. "Verdict (advisory): APPROVE.") -- without this,
                # the closing-announcement audit-trail comment would pair the
                # corrected outcome with that stale, now-wrong summary.
                sentinel_message = (
                    f"outcome_policy override: code-computed verdict is "
                    f"{final_status!r}, not the model's own report -- see the "
                    f"posted review comment for findings"
                )
    elif agent_def.review_gate and step_result is not None:
        _verdict_mismatch = _check_review_verdict_consistency(final_status, step_result.verdict)
        if _verdict_mismatch:
            _apply_failed(gh, agent_def, work_item, result, reason=_verdict_mismatch)
            log.error(
                "  FAILED  %-38s  verdict/outcome mismatch on #%d: %s",
                agent_def.agent, work_item.number, _verdict_mismatch,
            )
            _metrics_record = _build_step_metrics(
                agent_def, work_item, result,
                timestamp_start, timestamp_end, cycle_id,
                is_error_override=True,
            )
            _post_cycle_metrics(gh, repo, work_item, _metrics_record, dry_run)
            _remove_run_worktree(pre_agent_worktree)
            return True

    # commit-after: push what the step committed in its own worktree when
    # git_ops.commit_after: true. Guard: the branch is an issue branch, so only
    # for issue work items.
    # Also pushes on STATUS_REVIEW (issue #429): a step can legitimately
    # return "review" with real file edits worth keeping (e.g.
    # prd-docs-updater's docs/product/ path) -- checked against the agent's
    # own declared outcome (step_result.outcome), not final_status: the
    # latter can since be overridden to STATUS_FAILED when a `review` step
    # left no durable artefact (issue #539), and that override must not
    # silently discard commits the step already made. The pr-reviewer
    # human-review override runs later, below, and only applies to
    # review_loop steps, none of which set commit_after, so it never reaches
    # here either way.
    _declared_outcome = step_result.outcome if step_result is not None else final_status
    _pushed: dict = {}
    _supervision_violation_count: Optional[int] = None  # None = supervision did not run
    if _declared_outcome in (STATUS_COMPLETE, STATUS_REVIEW) and agent_def.commit_after and work_item.kind == "issue":
        _push_cwd = pre_agent_worktree or None
        _commit_fail_reason: Optional[str] = None
        if not _push_cwd and performed_by == "human":
            # --interactive-result (#865): no worktree was made, the person
            # committed in their own checkout, so push from there.
            _push_cwd, _commit_fail_reason = _interactive_push_cwd(
                agent_def, work_item, step_result,
            )
        # Path-rule supervision (issue #997/#998): check committed and uncommitted
        # changes against the step's path_rules before pushing. A violation
        # on a 'read' or 'none' rule blocks the push; the step is re-invoked
        # via its review_loop with a finding, or ended blocked when no loop
        # is configured or the cycle cap is reached.
        _path_violations: Optional[list[str]] = []
        if agent_def.path_rules and _push_cwd and not _commit_fail_reason:
            try:
                _sv_branch = step_branch(agent_def, work_item) or ""
            except ValueError:
                _sv_branch = ""
                log.warning(
                    "  commit-supervision: could not resolve branch for %s on #%d "
                    "-- guard did not run",
                    agent_def.agent, work_item.number,
                )
            if _sv_branch:
                _path_violations = _check_path_rule_violations(
                    _push_cwd, agent_def.path_rules, f"origin/{_sv_branch}",
                )
                if _path_violations is not None:
                    _supervision_violation_count = len(_path_violations)
            else:
                log.warning(
                    "  commit-supervision: empty branch for %s on #%d "
                    "-- guard did not run",
                    agent_def.agent, work_item.number,
                )
                _path_violations = None
        if _path_violations is None:
            # git subprocess failed; guard could not run -- block push (STD-ARCH-014)
            _guard_msg = (
                f"commit supervision guard could not run for `{agent_def.agent}` "
                f"(a git subprocess failed) -- blocking push to preserve the "
                f"'read'/'none' path rule guarantee (STD-ARCH-014)"
            )
            log.warning(
                "  commit-supervision: guard failed for %s on #%d -- blocking push",
                agent_def.agent, work_item.number,
            )
            _apply_terminal_status(gh, agent_def, work_item, STATUS_BLOCKED)
            try:
                gh.post_comment(
                    work_item.number,
                    (
                        f"<!-- ai-agile/announcement/v1 by {agent_def.agent} -->\n"
                        f"**`{agent_def.agent}` blocked: commit supervision guard failed.**\n\n"
                        f"{_guard_msg}\n\n"
                        "Check the orchestrator log for the git error. Once resolved, "
                        "re-trigger the step."
                    ),
                )
            except Exception as exc:
                log.warning(
                    "  could not post supervision guard-failed comment on #%d: %s",
                    work_item.number, exc,
                )
            _metrics_record = _build_step_metrics(
                agent_def, work_item, result,
                timestamp_start, timestamp_end, cycle_id,
                is_error_override=True,
            )
            _post_cycle_metrics(gh, repo, work_item, _metrics_record, dry_run)
            _remove_run_worktree(pre_agent_worktree)
            return True
        elif _path_violations:
            # _viol_body lists paths checked and violations (issue #998 reporting).
            _viol_body = (
                "**Commit supervision blocked the push -- protected path(s) modified.**\n\n"
                + _make_supervision_artefact_body(agent_def.path_rules, _path_violations)
                + "\n\nFix the commit to avoid modifying these paths."
            )
            log.warning(
                "  commit-supervision: %s violated protected path(s) on #%d: %s",
                agent_def.agent, work_item.number, ", ".join(_path_violations),
            )
            # A loop that has used all its cycles cannot re-invoke the step again:
            # the violation ends the step :blocked, not at :review.
            _loop_exhausted = bool(agent_def.review_loop) and (
                _get_review_cycle(gh.get_issue_labels(work_item.number)) + 1
                > int(agent_def.review_loop.get("max_cycles", 3))
            )
            if agent_def.review_loop and not _loop_exhausted:
                # Synthesize a :review result so _handle_review_loop fires below.
                final_status = STATUS_REVIEW
                step_result = StepResult(
                    outcome=STATUS_REVIEW,
                    summary="commit supervision: modified protected path(s): "
                    + ", ".join(_path_violations),
                    message="path_rules violation: "
                    + ", ".join(_path_violations),
                    output=_viol_body,
                )
                _post_artefact_if_present(gh, agent_def, work_item, step_result)
                # Push is skipped; fall through to the normal :review path.
            else:
                _apply_terminal_status(gh, agent_def, work_item, STATUS_BLOCKED)
                # Post artefact listing paths checked and violations (issue #998).
                _post_artefact_if_present(gh, agent_def, work_item, StepResult(
                    outcome=STATUS_BLOCKED,
                    summary="commit supervision: modified protected path(s): "
                    + ", ".join(_path_violations),
                    output=_viol_body,
                ))
                try:
                    gh.post_comment(
                        work_item.number,
                        (
                            f"<!-- ai-agile/announcement/v1 by {agent_def.agent} -->\n"
                            f"**`{agent_def.agent}` blocked by commit supervision.**\n\n"
                            + _viol_body
                            + (
                                "\n\nThe `review_loop` has used all its cycles and the "
                                "violation is still present."
                                if _loop_exhausted
                                else "\n\nNo `review_loop` is configured."
                            )
                            + " Human intervention is required: fix the branch, "
                            "then re-trigger the step."
                        ),
                    )
                except Exception as exc:
                    log.warning(
                        "  could not post supervision blocked comment on #%d: %s",
                        work_item.number, exc,
                    )
                _metrics_record = _build_step_metrics(
                    agent_def, work_item, result,
                    timestamp_start, timestamp_end, cycle_id,
                    is_error_override=True,
                    violation_count=_supervision_violation_count,
                )
                _post_cycle_metrics(gh, repo, work_item, _metrics_record, dry_run)
                _remove_run_worktree(pre_agent_worktree)
                return True
        elif _push_cwd or performed_by != "human":
            _commit_fail_reason = _push_step_branch(
                agent_def, work_item, cwd=_push_cwd, pushed=_pushed,
            )
        if _commit_fail_reason:
            _apply_failed(gh, agent_def, work_item, result, reason=_commit_fail_reason)
            final_status = STATUS_FAILED
            log.error(
                "  FAILED  %-38s  commit-after failed on #%d",
                agent_def.agent, work_item.number,
            )
            _metrics_record = _build_step_metrics(
                agent_def, work_item, result,
                timestamp_start, timestamp_end, cycle_id,
                is_error_override=True,
            )
            _post_cycle_metrics(gh, repo, work_item, _metrics_record, dry_run)
            _remove_run_worktree(pre_agent_worktree)
            return True
        # Supervision ran and found no violations: post the supervision artefact
        # listing the paths that were checked (issue #998 reporting).
        if _supervision_violation_count == 0 and _has_supervised_rules(agent_def.path_rules):
            _post_artefact_if_present(gh, agent_def, work_item, StepResult(
                outcome=STATUS_COMPLETE,
                summary="commit supervision: no violations found",
                output="**Commit supervision**\n\n"
                + _make_supervision_artefact_body(agent_def.path_rules, []),
            ))

    # Edge case (issue #100): pr-reviewer APPROVEs (STATUS_COMPLETE) but
    # unresolved human REQUEST_CHANGES reviews exist on the PR. Override
    # final_status to STATUS_REVIEW so _handle_review_loop triggers a free
    # coder re-invoke. HUMAN_REVIEW_PENDING_LABEL guards against a second
    # free cycle (once-only). An outcome_policy step already resolved this
    # above (_apply_outcome_policy folds human_blockers into the computed
    # verdict itself) -- reuse that data instead of a second independent
    # PR lookup and reviews fetch for the same fact.
    if _outcome_policy_applied:
        final_status, _human_review_override, _human_review_list = _human_review_override_from_outcome_policy(
            work_item, final_status, labels, _human_only_block, _human_blockers_from_policy, gh,
        )
    else:
        final_status, _human_review_override, _human_review_list = _compute_human_review_override(
            agent_def, work_item, final_status, labels, gh, pr_number,
        )

    # When an agent with a human gate completes, apply :review rather than
    # :complete so the "needs human action" state is visible consistently.
    # promote_gated_agents advances to :complete once the gate label is applied.
    applied_status = _resolve_applied_status(agent_def, work_item, final_status, gh, step_result=step_result)

    # A decomposition step creates the epic integration branch and applies
    # epic+blocked (issue #823) before its status is committed, so a failure
    # makes the step :blocked from the start (see _apply_epic_integration).
    applied_status = _apply_epic_integration(
        gh, agent_def, work_item, step_result, repo, applied_status,
    )

    # Validate outcome_key: an unknown or inapplicable key is malformed.
    # This check runs before any terminal status or announcement is written, so a
    # bad key fails the step without ever applying :review (the same shape as the
    # outcome_policy check above).
    _outcome_key_route: Optional[dict] = None
    if step_result is not None and step_result.outcome_key and applied_status == STATUS_REVIEW:
        _outcome_key_route = _find_route_for_outcome_key(agent_def, step_result.outcome_key)
        if _outcome_key_route is None and not _outcome_key_is_declared_without_route(
            agent_def, step_result.outcome_key,
        ):
            _ok_reason = (
                f"result.outcome_key {step_result.outcome_key!r} does not match any "
                f"declared route for step {agent_def.agent!r}"
            )
            _apply_failed(gh, agent_def, work_item, result, reason=_ok_reason)
            log.error(
                "  FAILED  %-38s  unknown outcome_key %r on #%d",
                agent_def.agent, step_result.outcome_key, work_item.number,
            )
            _metrics_record = _build_step_metrics(
                agent_def, work_item, result,
                timestamp_start, timestamp_end, cycle_id,
                is_error_override=True,
            )
            _post_cycle_metrics(gh, repo, work_item, _metrics_record, dry_run)
            _remove_run_worktree(pre_agent_worktree)
            return True

    _apply_terminal_status(gh, agent_def, work_item, applied_status)

    _own_summary = (step_result.summary if step_result is not None else "").strip()
    _no_commit_note = _review_cycle_no_commit_note(
        agent_def, pipeline_map, labels, _pushed.get("sha"),
    )
    _announce_and_prompt(
        agent_def, work_item, session_id, applied_status, sentinel_message, gh,
        pushed_sha=_pushed.get("sha"),
        summary=" ".join(p for p in (_own_summary, _no_commit_note) if p),
    )

    # Apply the step's requested label changes, filtered against its
    # declared allowed_labels (issue #400) — a step never writes labels
    # itself; this is the orchestrator applying only what clears.
    if step_result and step_result.label_requests:
        _apply_label_requests(gh, agent_def, work_item, step_result.label_requests)

    # Apply the step's requested body write, if any (issue #401) — a step
    # never writes the issue/PR body itself.
    _apply_body_write(gh, agent_def, work_item, step_result)

    # Raise the work item the step asked for, if any (issue #406) — stamped
    # with the step and flow that produced it, and compared against what the
    # step declared it would do (MI-6).
    _created_issue = _create_requested_issue(gh, agent_def, work_item, step_result)
    if _created_issue is not None:
        try:
            gh.post_comment(
                work_item.number,
                f"{provenance_stamp(agent_def)}\n"
                f"**`{agent_def.agent}`** raised #{_created_issue}.",
            )
        except Exception as exc:
            log.warning(
                "  could not note the raised work item on #%d: %s",
                work_item.number, exc,
            )

    # Refresh label set from GitHub after our writes.
    labels_refreshed = gh.get_issue_labels(work_item.number)
    work_item.labels = labels_refreshed

    log.info("  %-6s  %-38s", (applied_status or "?").upper(), agent_def.agent)

    _emit_terminal_audit(
        agent_def, work_item, applied_status, invoked_at, session_id, repo,
        performed_by=performed_by,
    )

    _metrics_record = _build_step_metrics(
        agent_def, work_item, result,
        timestamp_start, timestamp_end, cycle_id,
        violation_count=_supervision_violation_count,
    )
    if _outcome_overridden:
        # issue #512 Part 2: the model's own outcome disagreed with the
        # code-computed verdict, which won. Recorded as a metric, not just
        # a log line, so the pattern is visible across runs (Scenario:
        # Code-computed verdict overrides the model).
        _metrics_record["outcome_overridden"] = True
    _post_cycle_metrics(gh, repo, work_item, _metrics_record, dry_run)

    # Mark the PR ready-for-review if the agent declares it (P-16).
    # Only fires on true completion — not when awaiting a human gate.
    if applied_status == STATUS_COMPLETE and agent_def.review_gate:
        _mark_pr_ready_if_requested(agent_def, work_item, gh, pr_number)

    # post_steps: run per-agent completion hooks after the agent signals :complete.
    # Each hook is a repo-relative path to a bash script. A non-zero exit is
    # surfaced as a warning comment on the work item; :complete is preserved so
    # that a genuine agent success is not misrepresented by an auxiliary failure.
    if applied_status == STATUS_COMPLETE and agent_def.post_steps:
        _ps_fail_reason = _invoke_post_steps(agent_def, work_item, repo, gh)
        if _ps_fail_reason:
            log.warning(
                "  post_steps: failure after :complete on #%d — keeping :complete, posting warning",
                work_item.number,
            )
            _ps_warning = (
                f"<!-- ai-agile/announcement/v1 by orchestrator -->\n"
                f"**post_steps warning on #{work_item.number}** "
                f"(agent `{agent_def.agent}`):\n\n{_ps_fail_reason}\n\n"
                f"The agent's own work completed successfully; `:complete` is preserved. "
                f"The post_step failure is logged here for visibility."
            )
            try:
                gh.post_comment(work_item.number, _ps_warning)
            except Exception as exc:
                log.warning(
                    "  could not post post_steps warning comment on #%d: %s",
                    work_item.number, exc,
                )

    # Halt if blocked, awaiting review, or failed — stop dispatching further agents.
    if applied_status in (STATUS_BLOCKED, STATUS_REVIEW, STATUS_FAILED):
        if applied_status == STATUS_REVIEW:
            if _outcome_key_route is not None and step_result is not None:
                # Outcome-keyed routing: route to the declared earlier step.
                labels_refreshed = _handle_outcome_route(
                    gh, agent_def, work_item, labels_refreshed, pipeline_map,
                    _outcome_key_route, step_result.outcome_key, step_result.summary,
                )
                work_item.labels = labels_refreshed
            elif agent_def.review_loop:
                labels_refreshed = _handle_review_loop(
                    gh, agent_def, work_item, labels_refreshed, pipeline_map,
                    skip_cycle_increment=_human_review_override,
                    human_reviews=_human_review_list if _human_review_override else None,
                )
                work_item.labels = labels_refreshed
        _remove_run_worktree(pre_agent_worktree)
        return True

    return False


def _parse_blocking_issue_numbers(labels: set[str]) -> list[int]:
    """Extract the target issue numbers from every blockedby:{N} label.

    A malformed suffix (non-numeric) is logged and ignored rather than
    treated as blocking -- PRODUCT.md's blocking mechanism has no validated
    vocabulary (like component:), so a mistyped label must not silently
    wedge an item forever.
    """
    numbers = []
    for lbl in labels:
        if not lbl.startswith(BLOCKEDBY_LABEL_PREFIX):
            continue
        suffix = lbl[len(BLOCKEDBY_LABEL_PREFIX):]
        if not suffix.isdigit():
            log.warning("malformed %r label -- ignoring (not blocking)", lbl)
            continue
        numbers.append(int(suffix))
    return numbers


def _work_item_has_started(labels: set[str], agents: list[AgentDef]) -> bool:
    """True once any configured agent has any status on this item.

    blockedby: only gates the entry step, never a step mid-flow (PRODUCT.md)
    -- once anything has run, further blockedby:/blocks: changes have no
    effect on this item.
    """
    return any(agent_status(labels, a.label_key) is not None for a in agents)


def _issue_is_open(gh: "GitHubClient", number: int) -> Optional[bool]:
    """True if issue `number` is open, False if closed, None if indeterminate.

    None on any API error or unexpected payload -- callers treat this the
    same as "still blocking": an unverifiable block is never silently lifted
    (STD-ARCH-014 fail-closed).
    """
    try:
        data = gh._get(f"/repos/{gh.repo}/issues/{number}")
        state = data.get("state") if isinstance(data, dict) else None
        if state not in ("open", "closed"):
            return None
        return state == "open"
    except Exception as exc:
        log.warning("could not check state of blocking issue #%d: %s", number, exc)
        return None


def _clear_satisfied_blocks(
    gh: "GitHubClient", work_item: WorkItem, labels: set[str],
) -> set[str]:
    """Remove blockedby:{N} (here) and blocks:{this} (on N) once N has closed.

    PRODUCT.md: "once N closes on its own, both labels come off
    automatically." Runs every tick regardless of whether this item has
    started -- clearing a satisfied block is not itself entry-gated.
    """
    for number in _parse_blocking_issue_numbers(labels):
        if _issue_is_open(gh, number) is not False:  # open, or indeterminate
            continue
        _this_label = f"{BLOCKEDBY_LABEL_PREFIX}{number}"
        try:
            gh.remove_label(work_item.number, _this_label)
            labels.discard(_this_label)
            log.info(
                "  UNBLOCK  #%d: %s cleared (issue #%d closed)",
                work_item.number, _this_label, number,
            )
        except Exception as exc:
            log.warning("  could not remove %s on #%d: %s", _this_label, work_item.number, exc)
        try:
            gh.remove_label(number, f"{BLOCKS_LABEL_PREFIX}{work_item.number}")
        except Exception as exc:
            log.warning(
                "  could not remove %s%d on #%d: %s",
                BLOCKS_LABEL_PREFIX, work_item.number, number, exc,
            )
    return labels


def _is_blocked_from_starting(gh: "GitHubClient", labels: set[str]) -> bool:
    """True if any remaining blockedby:{N} names a still-open (or
    indeterminate) issue."""
    return any(
        _issue_is_open(gh, number) is not False
        for number in _parse_blocking_issue_numbers(labels)
    )


def process_work_item(
    work_item: WorkItem,
    agents: list[AgentDef],
    pipeline_map: dict[str, AgentDef],
    gh: GitHubClient,
    dry_run: bool,
    repo: str,
    *,
    session_id: str = "",
    default_extra_tools: Optional[list[str]] = None,
    concurrency: Optional[ComponentClaims] = None,
    interactive_result: bool = False,
    manual_override: bool = False,
    skip_dependency_check: bool = False,
) -> int:
    """Evaluate all agents against a single issue or PR.

    Thin orchestration wrapper: promotes gated agents, then for each agent
    calls _should_run(), _run_agent(), and _apply_result() in sequence.
    Returns the number of agents triggered.
    """
    ctrl = _check_controls(repo)
    if ctrl != "run":
        log.warning(
            "  CTRL    pipeline %s — skipping work item #%d",
            ctrl, work_item.number,
        )
        return 0

    triggered = 0
    labels = work_item.labels
    # Children are re-read for this item this tick: a child closed since the
    # last tick is exactly what a children trigger is watching for.
    _invalidate_children_cache(work_item.number)

    log.info(
        "%s #%d: %s",
        work_item.kind.upper(), work_item.number,
        work_item.title[:70] + ("…" if len(work_item.title) > 70 else ""),
    )

    # Gate promotion runs FIRST every tick so the eligibility loop sees a
    # consistent state for all gated agents.
    if not dry_run:
        labels = promote_gated_agents(
            labels, agents, work_item, gh,
            session_id=session_id, repo=repo,
        )
        work_item.labels = labels

    # Take back any :wip a lost machine or a killed process stranded here
    # (MI-4). Before the eligibility loop, so a step whose lock is reclaimed
    # this tick is seen as :failed by everything that follows rather than as
    # still running.
    if not dry_run:
        labels = _reclaim_stale_wip(
            gh, agents, work_item, labels, repo, session_id,
        )
        work_item.labels = labels

    # Synthesize :complete for every :skipped agent so downstream eligibility
    # checks express "is done?" as a single :complete test throughout.
    labels = normalize_skipped_labels(labels, pipeline_map)

    # Blocking eligibility (issue #405): clear blockedby:/blocks: pairs whose
    # blocking issue has closed, then gate entry -- never a step mid-flow --
    # if anything remains open. No dedicated "unblocker" agent or extra
    # GitHub Actions workflow: this reuses the same orchestrator tick that
    # already evaluates every other agent, by design (the pipeline
    # deliberately runs no scheduled jobs beyond the emergency-stop check and
    # the main orchestrator). Issues only -- blocking is issue-to-issue
    # ordering (PRODUCT.md), not a PR gate.
    if work_item.kind == "issue":
        if not dry_run:
            labels = _clear_satisfied_blocks(gh, work_item, labels)
            work_item.labels = labels
        if not _work_item_has_started(labels, agents) and _is_blocked_from_starting(gh, labels):
            log.info(
                "  BLOCKED #%d: blockedby %s still open -- no entry step dispatched",
                work_item.number, _parse_blocking_issue_numbers(labels),
            )
            return 0

    # Compute the active stop level once for this work item pass. Headless
    # runs use it to block individual steps below the active tier (per-step
    # eligibility, issue #615). Interactive runs log-and-ignore at every
    # level so a human driving a specific issue is never blocked by a stop
    # that was meant for scheduled automation.
    _item_stop_level, _item_stop_reason = is_pipeline_stopped()
    if _item_stop_level > 0:
        if _HEADLESS:
            log.info(
                "  stop    active level %d for #%d — steps at or below this level "
                "will be skipped (%s)",
                _item_stop_level, work_item.number, _item_stop_reason,
            )
        else:
            log.warning(
                "Interactive mode: ignoring stop level %d for #%d (%s).",
                _item_stop_level, work_item.number, _item_stop_reason,
            )
            _item_stop_level = 0  # interactive runs do not propagate the stop

    for agent_def in agents:
        should_run = _should_run(
            agent_def, work_item, labels, pipeline_map, concurrency,
            gh=gh, repo=repo, manual_override=manual_override,
            active_stop_level=_item_stop_level,
            skip_dependency_check=skip_dependency_check,
        )
        if should_run is None:
            break
        if not should_run:
            continue

        # Evaluate skip_if before running the step (issue #955, #956). Not on
        # --interactive-result: the operator already ran the step, and the
        # resolve-only phase evaluated skip_if before prompting.
        if dry_run and agent_def.skip_if:
            log.info(
                "DRY-RUN: %s declares skip_if; not evaluated in dry-run mode, "
                "so this preview may show a step that a real run would skip",
                agent_def.agent,
            )
        if not dry_run and agent_def.skip_if and not interactive_result:
            _skip_verdict, _skip_reason = _evaluate_skip_if(
                agent_def, work_item, repo, gh,
            )
            if _skip_verdict == "skip":
                log.info(
                    "  SKIP    %-38s  [skip_if exited 0: %s]",
                    agent_def.agent, _skip_reason or "(no reason)",
                )
                _apply_terminal_status(gh, agent_def, work_item, STATUS_SKIPPED)
                # Use the standard artefact marker so P-11 re-run detection finds this
                # comment as the agent's prior artefact and can head the next run "(Re-run)".
                # The agent did not execute, but the skip record IS its artefact for this cycle.
                _skip_prior_marker = f"<!-- ai-agile/artefact/v1 by {agent_def.agent}"
                try:
                    _skip_prior_rerun = any(
                        b.startswith(_skip_prior_marker)
                        for b in gh.list_comment_bodies(work_item.number)
                    )
                except Exception as _chk_exc:
                    log.warning(
                        "  could not check for a prior skip artefact on #%d: %s -- rendering as a first run",
                        work_item.number, _chk_exc,
                    )
                    _skip_prior_rerun = False
                _skip_body = (
                    ("(Re-run)\n\n" if _skip_prior_rerun else "")
                    + f"<!-- ai-agile/artefact/v1 by {agent_def.agent} -->\n\n"
                    f"Step skipped by skip_if evaluation.\n\n"
                    + (f"Reason: {_skip_reason}" if _skip_reason else "No reason provided.")
                )
                try:
                    gh.post_comment(work_item.number, _skip_body)
                except Exception as _post_exc:
                    log.warning(
                        "  could not post skip artefact for %s on #%d: %s",
                        agent_def.agent, work_item.number, _post_exc,
                    )
                work_item.labels = gh.get_issue_labels(work_item.number)
                labels = normalize_skipped_labels(work_item.labels, pipeline_map)
                triggered += 1
                continue
            elif _skip_verdict == "blocked":
                log.warning(
                    "  BLOCKED %-38s  [skip_if: %s]",
                    agent_def.agent, _skip_reason,
                )
                _apply_terminal_status(gh, agent_def, work_item, STATUS_BLOCKED)
                _blocked_prior_marker = f"<!-- ai-agile/artefact/v1 by {agent_def.agent}"
                try:
                    _blocked_prior_rerun = any(
                        b.startswith(_blocked_prior_marker)
                        for b in gh.list_comment_bodies(work_item.number)
                    )
                except Exception as _chk_exc:
                    log.warning(
                        "  could not check for a prior blocked artefact on #%d: %s -- rendering as a first run",
                        work_item.number, _chk_exc,
                    )
                    _blocked_prior_rerun = False
                _blocked_body = (
                    ("(Re-run)\n\n" if _blocked_prior_rerun else "")
                    + f"<!-- ai-agile/artefact/v1 by {agent_def.agent} -->\n\n"
                    f"**`{agent_def.agent}` blocked** by skip_if evaluation: {_skip_reason}"
                )
                try:
                    gh.post_comment(work_item.number, _blocked_body)
                except Exception as _post_exc:
                    log.warning(
                        "  could not post skip blocked comment for %s on #%d: %s",
                        agent_def.agent, work_item.number, _post_exc,
                    )
                break
            # verdict == "run": fall through to the normal _run_agent path.

        _cycle_id = str(uuid.uuid4())
        _timestamp_start = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        (
            result, sentinel_status, sentinel_message, pre_worktree, invoked_at,
            attempt, exhausted, step_result, pr_number,
        ) = _run_agent(
            agent_def, work_item, dry_run, repo, labels,
            session_id, default_extra_tools, concurrency, gh, pipeline_map,
            interactive_result=interactive_result,
        )

        _timestamp_end = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        if not dry_run:
            # Rate-limit short-circuit: the pause marker was written.
            # Do NOT mark :failed — the agent never got a fair run.
            # The next tick's _check_controls() call will detect the pause marker.
            if result.rate_limited:
                log.warning(
                    "  PAUSED  %-38s  rate-limited; next tick will check pause status",
                    agent_def.agent,
                )
                # Remove :wip so the next tick sees a clean state
                try:
                    gh.remove_label(work_item.number, agent_def.status_label(STATUS_WIP))
                except Exception:
                    pass
                # Roll back the in-memory claim: the :wip was removed, so the
                # component is free again. Without this the claim and the
                # per-tick launch budget would over-count for the rest of the tick.
                if concurrency is not None:
                    concurrency.unclaim(_work_item_components(work_item))
                    concurrency.tick_launch_count = max(0, concurrency.tick_launch_count - 1)
                _remove_run_worktree(pre_worktree)
                break

            stop = _apply_result(
                agent_def, work_item, result, sentinel_status, sentinel_message,
                pre_worktree, invoked_at, attempt, labels, concurrency,
                gh, session_id, repo, pipeline_map,
                dry_run=dry_run, cycle_id=_cycle_id,
                timestamp_start=_timestamp_start, timestamp_end=_timestamp_end,
                exhausted=exhausted, step_result=step_result,
                performed_by="human" if interactive_result else "agent",
                pr_number=pr_number,
            )
            labels = normalize_skipped_labels(work_item.labels, pipeline_map)  # re-normalize after _apply_result refresh
            if stop:
                break
                break

        _remove_run_worktree(pre_worktree)
        triggered += 1

    return triggered


# ---------------------------------------------------------------------------
# Helpers used by entry point
# ---------------------------------------------------------------------------

def _gh_auth_token_from_cli() -> str | None:
    """Return `gh auth token`'s trimmed stdout, or None if gh has no credential.

    Sole caller of the gh-CLI subprocess for token discovery -- both
    _discover_github_token() and _discover_human_github_token() call this
    rather than each invoking `gh auth token` themselves (issue #425 review,
    STD-ARCH-001/002: the second call site is what justifies the extraction).
    """
    try:
        result = subprocess.run(
            ["gh", "auth", "token"], capture_output=True, text=True, check=True
        )
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None
    return result.stdout.strip() or None


def _discover_github_token() -> str | None:
    """Return the GitHub token from env or gh CLI; None if unavailable."""
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        return token
    return _gh_auth_token_from_cli()


def _discover_human_github_token() -> str | None:
    """Return a token likely to be human-attributed on GitHub; None if unavailable.

    For --confirm-gate only (issue #425) -- never for agent-spawned work,
    which keeps using _discover_github_token()'s env-first resolution:
    agent-authored content is meant to attribute to the system identity
    (issue #51), so that priority is correct there and must not change.

    Opposite priority to _discover_github_token(): tries `gh auth token`
    first, the env vars ($GITHUB_TOKEN/$GH_TOKEN) only as a fallback when
    gh itself has no credential. A person running the orchestrator directly
    is unaffected either way -- their own shell typically has no such env
    vars set, so _discover_github_token() already falls through to the same
    `gh auth token`. The two diverge in an environment that injects a
    bot-flavored credential into the env ahead of an interactively
    human-authenticated `gh` -- a proxy-issued GitHub App token, for
    instance, which `gh api user` reports as the human account for reads
    but which GitHub's Events API attributes to the App's own bot identity
    for label/comment writes.
    """
    token = _gh_auth_token_from_cli()
    if token:
        return token
    return os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")


# STD-SEC-022 -- env for ensure-gh-cli.sh: PATH/HOME to run bash and
# apt-get, network/proxy/CA vars so `gh api user` and `apt-get` work in a
# restricted or proxied environment, GH_TOKEN/GITHUB_TOKEN for `gh` itself
# to authenticate with (the script never reads either directly -- `gh`
# does). No AI_AGILE_BOT_TOKEN or GIT_CONFIG_*: this runs before main()
# resolves either, and the script needs neither -- it never picks its own
# identity (see its MI-7 exemption in test_sec022_env_allowlists.py).
_ENSURE_GH_CLI_ENV_VARS = (
    "PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE",
    "GH_TOKEN", "GITHUB_TOKEN",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "no_proxy",
    "NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE", "SSL_CERT_DIR",
    "CURL_CA_BUNDLE", "REQUESTS_CA_BUNDLE",
)


def _ensure_gh_cli() -> None:
    """Ensure `gh` is on PATH and can make authenticated REST calls.

    The install/probe logic (apt-get bootstrap, `gh api user` verification)
    is filesystem/process work and runs as a standalone script per
    STD-ARCH-035 (issue #495): scripts/ensure-gh-cli.sh. This
    function only resolves the script and reports its result -- never
    raises, matches the coordination-only contract ADR-001 states.
    """
    script = _orchestration_script_path("scripts/ensure-gh-cli.sh")
    if not script.exists():
        log.warning("ensure-gh-cli.sh not found at %s -- skipping gh CLI check", script)
        return
    env = {k: os.environ[k] for k in _ENSURE_GH_CLI_ENV_VARS if k in os.environ}
    try:
        proc = subprocess.run(
            ["bash", str(script)], env=env, capture_output=True, text=True, timeout=150,
        )
    except subprocess.TimeoutExpired:
        log.warning("ensure-gh-cli.sh timed out")
        return
    except FileNotFoundError:
        log.warning("bash not found in PATH -- skipping gh CLI check")
        return

    for line in proc.stderr.splitlines():
        if line.strip():
            log.warning(line.strip())

    if proc.returncode == 0:
        for line in proc.stdout.splitlines():
            if line.strip():
                log.info(line.strip())


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="PDLC/SDLC pipeline orchestrator")
    p.add_argument(
        "--repo",
        default=os.environ.get("GITHUB_REPOSITORY"),
        help="GitHub repo in OWNER/REPO format (default: $GITHUB_REPOSITORY)",
    )
    p.add_argument(
        "--issue",
        type=int,
        default=None,
        help="Process only this issue/PR number (default: all open items)",
    )
    p.add_argument(
        "--kind",
        choices=["issue", "pr"],
        default=None,
        help="When --issue is given, declares whether the number is an issue or a PR. "
             "If omitted, the orchestrator probes the GitHub API to determine the kind.",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be triggered without invoking agents or modifying labels",
    )
    p.add_argument(
        "--pipeline",
        type=Path,
        default=PIPELINE_PATH,
        help=f"Path to pipeline.json (default: {PIPELINE_PATH})",
    )
    p.add_argument(
        "--clear-pause",
        action="store_true",
        help="Clear the rate-limit pause marker if set, then exit. "
             "Use this when you want to manually resume after a pause "
             "without waiting for it to expire naturally.",
    )
    p.add_argument(
        "--phases",
        default=None,
        metavar="PHASE[,PHASE...]",
        help=(
            "Comma-separated list of phases to process "
            "(e.g. '01_product_docs,02_design'). "
            "Default: all phases. "
            "Useful for manual or debug runs to scope the orchestrator to a "
            "subset of phases. Agents outside the allowed set are silently "
            "skipped for this run only; pipeline state is unchanged. The "
            "orchestrator workflow does not set this — it runs all phases."
        ),
    )
    p.add_argument(
        "--clear-stop",
        action="store_true",
        help="Clear the emergency stop marker if set, then exit. "
             "Use this when you want to resume after an emergency stop "
             "(the owner-run restart mechanism; there is no restart workflow).",
    )
    p.add_argument(
        "--verbose", "-v",
        action="store_true",
        help=(
            "Emit all non-system agent stream-json events to stderr. "
            "Default (without this flag): emit only the result-type summary "
            "event per agent invocation. Non-JSON lines are always forwarded "
            "regardless of this flag. Also enables debug-level logging."
        ),
    )
    p.add_argument(
        "--headless",
        action="store_true",
        help=(
            "Declare this as an unattended/scheduled invocation. "
            "Added unconditionally by ai_orchestrator.yml; omit for interactive "
            "runs (/maos-run, developer). Effects: (1) the audit actor field "
            "records the real trigger identity; (2) the .pipeline-stop check "
            "only halts headless runs -- an interactive run logs the marker "
            "but proceeds."
        ),
    )
    p.add_argument(
        "--agent",
        default=None,
        metavar="AGENT",
        help=(
            "Agent name override (e.g. '01_product_docs/prd-writer'). "
            "Required when using --print-prompt, --interactive-result, or "
            "--confirm-gate. Used on its own with --issue (no special flag), "
            "it narrows an ordinary run to that one step on that one issue/PR "
            "-- a real invocation, same eligibility checks as any other tick, "
            "just scoped to a single named step instead of every eligible one."
        ),
    )
    p.add_argument(
        "--print-prompt",
        action="store_true",
        help=(
            "Resolve-only mode: print the named agent's prompt text, tool "
            "allowlist, and env as JSON without spawning a subprocess or "
            "mutating any GitHub state (no label writes, no :wip). "
            "Used by /maos-{agent}-i to obtain the step's own instructions "
            "for a person and the chat-AI to work through directly. "
            "The printed env carries only the agent-facing context vars; every "
            "other key, credentials included, is omitted by name only under "
            "env_omitted_keys. "
            "Requires --agent and --issue (or --repo + --issue)."
        ),
    )
    p.add_argument(
        "--interactive-result",
        action="store_true",
        help=(
            "Apply mode: instead of spawning --agent as a subprocess, read its "
            "already-written $AI_AGILE_SCRATCH/result.json (produced by a "
            "person and the chat-AI working through the step's instructions "
            "under --print-prompt) and apply it exactly as a real run's "
            "result would be applied -- same eligibility check (including the "
            "dependencies_complete gate), same :wip/announcement/artefact/"
            "label/body-write/post_steps handling, so the audit trail and "
            "GitHub state cannot drift between the two paths (MI-3). The only "
            "difference recorded is attribution: the audit event's "
            "performed_by is 'human', not 'agent'. Requires --agent and "
            "--issue (or --repo + --issue). Second phase of /maos-{agent}-i, "
            "run after --print-prompt's first phase and the interactive work "
            "it enables."
        ),
    )
    p.add_argument(
        "--manual-override",
        action="store_true",
        help=(
            "Allow --interactive-result to apply a result for a "
            "schedule-triggered step to a specific issue. Without this flag, "
            "schedule-triggered steps are unconditionally skipped by the "
            "eligibility loop (they are dispatched by cadence, not by issue). "
            "Does not affect the step's own schedule cadence."
        ),
    )
    p.add_argument(
        "--skip-dependency-check",
        action="store_true",
        help=(
            "Run the one step named by --agent on the one --issue even if its "
            "pipeline dependencies are unmet (issue #708), for a person who has "
            "judged the prerequisites unnecessary for this run, such as a hotfix. "
            "Requires --agent and --issue, so it can never reach more than one "
            "step. Without it, unmet dependencies still skip the step, even for a "
            ":requested override. The bypass is logged as a warning."
        ),
    )
    p.add_argument(
        "--confirm-gate",
        action="store_true",
        help=(
            "Interactive gate-crossing (issue #403; PRODUCT.md MI-7): the "
            "orchestrator itself applies --agent's human_gate_label to "
            "--issue, having been told by the driver that a person "
            "confirmed the approval -- the driver never writes the gate "
            "label directly. Refuses if --agent has no human_gate_label, or "
            "if the label is already present (re-applying is a no-op that "
            "would not generate a fresh, attributable labeled event). "
            "Requires --agent and --issue (or --repo + --issue)."
        ),
    )
    return p.parse_args()


@dataclass
class RunContext:
    """Everything one orchestrator tick needs to do its work.

    Built once during _wake() from GitHub + pipeline config; consumed by
    _do_work() and _close_down(). Run-scoped and transient — it is NOT
    persisted between runs (P-1: GitHub labels remain the source of truth).
    """
    gh: "GitHubClient"
    agents: list
    pipeline_map: dict
    work_items: list
    concurrency: ComponentClaims
    repo: str
    session_id: str
    dry_run: bool
    default_extra_tools: Optional[list]
    interactive_result: bool = False
    manual_override: bool = False
    # Run the one --agent named even if its dependencies are unmet (issue #708).
    # Only ever set together with --agent and --issue, so it can reach one step.
    skip_dependency_check: bool = False
    # True when this tick was scoped to one work item (--issue). A scheduled
    # flow is about the repository, not that item, so a scoped tick leaves the
    # cadences to the unscoped ticks that own them.
    scoped_to_item: bool = False


def _read_pr_event_action() -> str:
    """Return the GitHub pull_request event action from GITHUB_EVENT_PATH.

    Reads the JSON event payload written by GitHub Actions. Returns the action
    string (e.g. "closed", "opened") or "" when unavailable (no env var,
    missing file, or malformed JSON). Never raises.
    """
    event_path = os.environ.get("GITHUB_EVENT_PATH", "")
    if not event_path:
        return ""
    try:
        with open(event_path) as f:
            data = json.load(f)
        return data.get("action", "")
    except (OSError, json.JSONDecodeError, ValueError):
        return ""


def _read_pr_event_merged() -> bool:
    """Return whether the GitHub pull_request event's PR was merged.

    Reads the JSON event payload written by GitHub Actions. Returns
    `pull_request.merged` (a bool), or False when unavailable (no env var,
    missing file, malformed JSON, or the field is absent). Never raises.
    """
    event_path = os.environ.get("GITHUB_EVENT_PATH", "")
    if not event_path:
        return False
    try:
        with open(event_path) as f:
            data = json.load(f)
        pull_request = data.get("pull_request")
        if not isinstance(pull_request, dict):
            return False
        return bool(pull_request.get("merged", False))
    except (OSError, json.JSONDecodeError, ValueError):
        return False


# STD-SEC-022 — env vars for delete-branch.sh: gh API only, no git commands.
# REPO and BRANCH are set explicitly below. Deleting a branch is a system write,
# so it carries the same identity as every other one (MI-7, issue #407).
_DELETE_BRANCH_ENV_VARS = (
    "PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE",
    "AI_AGILE_BOT_TOKEN", "GH_TOKEN", "GITHUB_TOKEN",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "no_proxy",
    "NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE", "SSL_CERT_DIR",
    "CURL_CA_BUNDLE", "REQUESTS_CA_BUNDLE",
)


def _call_delete_branch(repo: str, branch: str) -> None:
    """Invoke delete-branch.sh to remove a branch when a PR closes.

    Logs the outcome but never raises -- branch cleanup is best-effort and
    must not abort the orchestrator process on partial failure.
    """
    if not branch:
        log.warning("_call_delete_branch: BRANCH is empty -- skipping")
        return
    if not repo:
        log.warning("_call_delete_branch: REPO is empty -- skipping")
        return

    script = SUBMODULE_ROOT / "scripts/delete-branch.sh"
    if not script.exists():
        log.warning(
            "delete-branch.sh not found at %s -- branch '%s' not cleaned up",
            script, branch,
        )
        return

    env = {  # STD-SEC-022
        **{k: os.environ[k] for k in _DELETE_BRANCH_ENV_VARS if k in os.environ},
        "REPO": repo,
        "BRANCH": branch,
    }
    log.info("Deleting branch '%s' from %s (pull_request.closed)", branch, repo)
    try:
        result = subprocess.run(
            ["bash", str(script)],
            env=env,
            timeout=60,
            capture_output=True,
            text=True,
        )
        if result.stdout:
            log.info("delete-branch.sh stdout: %s", result.stdout.strip())
        if result.returncode != 0:
            log.warning(
                "delete-branch.sh exited %d for branch '%s': %s",
                result.returncode, branch, (result.stderr or "").strip(),
            )
    except subprocess.TimeoutExpired:
        log.warning("delete-branch.sh timed out for branch '%s'", branch)
    except OSError as exc:
        log.warning("delete-branch.sh could not run for branch '%s': %s", branch, exc)


def _run_print_prompt(args) -> None:
    """Resolve-only mode: resolve the named agent's prompt/tools/env and print as JSON.

    No labels are changed, no :wip is applied, and no GitHub API write calls
    are made. Called when --print-prompt is passed; used by /maos-{agent}-i to
    obtain authoritative invocation parameters from the orchestrator's own
    resolution logic instead of hand-parsing the agent file.

    The printed env is built by naming exactly the keys that may be exported
    (PRINT_PROMPT_ENV_KEYS), not by removing known-bad ones: this output is
    captured into an interactive session, unlike invoke_agent's env which is
    only ever handed to subprocess. Everything else, credentials included, is
    omitted by default; the omitted key names are reported under
    env_omitted_keys.
    """
    if not args.agent:
        log.error("--print-prompt requires --agent <agent-name>")
        sys.exit(1)
    if not args.issue:
        log.error("--print-prompt requires --issue <number>")
        sys.exit(1)
    if not args.repo:
        log.error("--print-prompt requires --repo <owner/repo>")
        sys.exit(1)

    token = _discover_github_token()
    if not token:
        log.error("No GitHub token found. Set $GITHUB_TOKEN or authenticate with `gh auth login`.")
        sys.exit(1)

    gh = GitHubClient(token, args.repo)
    # Probe rather than assume. Defaulting to "issue" made `--print-prompt
    # --agent 03_execute/coder --issue 360` resolve a PR number as an issue and
    # export WORK_ITEM_KIND=issue, so the agent read the wrong object with no
    # error anywhere (issue #356). The --issue path in main() already probes;
    # resolve-only must agree with it or /maos-{agent}-i silently diverges.
    kind = args.kind or _probe_kind(gh, args.issue)
    try:
        if kind == "pr":
            data = gh._get(f"/repos/{args.repo}/pulls/{args.issue}")
        else:
            data = gh._get(f"/repos/{args.repo}/issues/{args.issue}")
        work_item = WorkItem(
            number=data["number"],
            kind=kind,
            title=data["title"],
            labels={lbl["name"] for lbl in data.get("labels", [])},
            url=data["html_url"],
        )
    except Exception as exc:
        log.error("Could not load work item %s #%d: %s", kind, args.issue, exc)
        sys.exit(1)

    # Resolve the AgentDef the same way a real spawn does: from pipeline.json,
    # which is where essentially all tool grants live. Building a minimal
    # AgentDef from the agent file's frontmatter instead dropped
    # defaults.extra_allowedTools and the per-agent extra_allowedTools, so
    # resolve-only returned 24 tools where the real spawn gets 93 -- and the
    # predecessor of /maos-{agent}-i wrote that wrong list to the scope file
    # its (since-deleted, issue #402) enforcement hook read (issue #356).
    # --print-prompt already requires --repo and --issue, so loading the
    # pipeline spec adds no new inputs.
    agent_name = args.agent
    agent_file = SUBMODULE_ROOT / ".claude/agents" / f"{agent_name}.md"
    if not agent_file.exists():
        log.error("Agent file not found: %s", agent_file)
        sys.exit(1)

    agents, default_extra_tools = load_pipeline(args.pipeline)
    agent_def = pipeline_by_name(agents).get(agent_name)
    if agent_def is None:
        # An agent file exists but pipeline.json does not register it: on-demand
        # agents (00_ondemand/*) are invoked by label, not by a pipeline step.
        # Fall back to a bare AgentDef -- default_extra_tools (pipeline.json's
        # defaults.extra_allowedTools) still applies; there is nothing left to
        # read from frontmatter, which declares only name and description (AS-1).
        log.info(
            "  %s is not registered in %s; resolving with pipeline-wide defaults only",
            agent_name, args.pipeline,
        )
        agent_def = AgentDef(
            agent=agent_name,
            phase="",
            objects=[],
            trigger={},
            dependencies=[],
            human_gate_after=False,
            human_gate_label=None,
            description="",
        )

    if agent_def.objects and work_item.kind not in agent_def.objects:
        log.warning(
            "  %s runs on %s, not %s. Resolving #%d as a %s anyway, but the "
            "agent's prompt expects the other object kind -- pass --kind "
            "explicitly if this is deliberate.",
            agent_name, "/".join(agent_def.objects), work_item.kind,
            work_item.number, work_item.kind,
        )

    # Evaluate skip_if before printing the step prompt (issue #956).
    # This is resolve-only mode, so no GitHub labels or comments are written here.
    # skip_if is not re-evaluated on --interactive-result: the operator already ran
    # the step, so this resolve-only evaluation is the authoritative one.
    if agent_def.skip_if:
        _pp_verdict, _pp_reason = _evaluate_skip_if(agent_def, work_item, args.repo, gh)
        if _pp_verdict == "skip":
            log.info(
                "  SKIP    %-38s  [skip_if exited 0: %s]",
                agent_name, _pp_reason or "(no reason)",
            )
            # Compute session_id and scratch path so the caller's env extraction
            # works without conditionals (issue #956). The scratch directory is
            # set up and torn down by the caller but never used.
            _skip_session_id = _compute_agent_session_id(agent_def, work_item, args.repo)
            print(json.dumps({
                "agent": agent_name,
                "skipped": True,
                "skip_reason": _pp_reason or "",
                "session_id": _skip_session_id,
                "env": {"AI_AGILE_SCRATCH": _scratch_path(_skip_session_id)},
            }, indent=2))
            return
        elif _pp_verdict == "blocked":
            log.error(
                "  BLOCKED %-38s  [skip_if: %s]",
                agent_name, _pp_reason,
            )
            sys.exit(1)
        # verdict == "run": fall through to normal prompt resolution.

    resolved = _resolve_agent_invocation(
        agent_def, work_item, args.repo, default_extra_tools=default_extra_tools,
    )
    if resolved is None:
        log.error("Could not resolve invocation for agent %s", agent_name)
        sys.exit(1)

    # Build env with interactive mode -- this path is used by /maos-{agent}-i,
    # not by a real orchestrator subprocess spawn.
    env = _build_agent_env(
        os.environ, args.repo, work_item, resolved.session_id, agent_def.session_scope,
        flow_env={
            **_flow_context_env(agent_def, work_item),
            **_related_work_item_env(gh, agent_def, work_item),
        },
    )
    env["AI_AGILE_EXECUTION_MODE"] = "interactive"

    # Export only the named keys -- see PRINT_PROMPT_ENV_KEYS. The names of the
    # keys left out are still reported so a consumer can tell the difference
    # between "not needed" and "not shown"; only their values are withheld.
    printable_env = {k: env[k] for k in PRINT_PROMPT_ENV_KEYS if k in env}
    omitted = sorted(k for k in env if k not in printable_env)

    output = {
        "agent": agent_name,
        "session_id": resolved.session_id,
        "allowed_tools": resolved.allowed_tools,
        "denied_tools": resolved.denied_tools,
        "model": resolved.model,
        "max_turns": resolved.max_turns,
        "env": printable_env,
        "env_omitted_keys": omitted,
        "prompt": resolved.prompt,
    }
    print(json.dumps(output, indent=2))


def _run_confirm_gate(args) -> None:
    """Interactive gate-crossing (issue #403; PRODUCT.md MI-7).

    The orchestrator -- never the driver -- writes the human-gate label,
    having been told by the driver that a person confirmed the approval.
    Uses _discover_human_github_token() rather than the usual
    _discover_github_token(), so the label's GitHub-recorded actor is a
    human account whenever the environment's `gh` is itself interactively
    authenticated -- satisfying _gate_label_human_applied the same way a
    headless human-applied label does. Verified immediately after the write
    (see below), not assumed: an environment offering no human-attributed
    credential at all cannot make this mechanism succeed no matter how it
    resolves tokens (issue #425), so this fails loud on that write rather
    than reporting bare success and letting the next tick discover it.

    Refuses (never silently no-ops) when:
    - --agent has no human_gate_label: nothing for this mode to confirm.
    - the label is already present: gh.add_label on an already-present label
      is a GitHub no-op that generates no new labeled event, so re-adding it
      would silently leave a prior bot-authored event as the most recent one
      -- exactly the trap issue #377 named ("re-applying an existing label is
      a no-op"). If that prior application was already human-verified there
      is nothing to do; if not, the fix is removing it first, not papering
      over it here.
    - the label was just applied but its own labeled event is not
      human-attributed: same underlying cause as the "already present"
      case above, caught immediately instead of on the following tick.
    """
    if not args.agent:
        log.error("--confirm-gate requires --agent <agent-name>")
        sys.exit(1)
    if not args.issue:
        log.error("--confirm-gate requires --issue <number>")
        sys.exit(1)
    if not args.repo:
        log.error("--confirm-gate requires --repo <owner/repo>")
        sys.exit(1)

    token = _discover_human_github_token()
    if not token:
        log.error("No GitHub token found. Set $GITHUB_TOKEN or authenticate with `gh auth login`.")
        sys.exit(1)

    agents, _default_extra_tools = load_pipeline(args.pipeline)
    agent_def = pipeline_by_name(agents).get(args.agent)
    if agent_def is None:
        log.error("--confirm-gate: unknown --agent %r in %s", args.agent, args.pipeline)
        sys.exit(1)
    if not agent_def.human_gate_label:
        log.error(
            "--confirm-gate: %s declares no human_gate_label -- there is no gate to confirm",
            args.agent,
        )
        sys.exit(1)

    gh = GitHubClient(args.repo, token)
    gate_label = agent_def.human_gate_label
    try:
        current_labels = gh.get_issue_labels(args.issue)
    except Exception as exc:
        log.error("Could not read labels for #%s: %s", args.issue, exc)
        sys.exit(1)

    if gate_label in current_labels:
        if _gate_label_human_applied(gh, args.repo, args.issue, gate_label):
            log.info(
                "  %s is already present on #%s and was human-applied -- nothing to confirm",
                gate_label, args.issue,
            )
            return
        log.error(
            "  %s is already present on #%s but was not verifiably human-applied. "
            "Re-adding it would not change that -- remove it first "
            "(gh issue edit %s --repo %s --remove-label %r), then re-run --confirm-gate "
            "so a fresh, attributable labeled event is recorded.",
            gate_label, args.issue, args.issue, args.repo, gate_label,
        )
        sys.exit(1)

    try:
        gh.add_label(args.issue, gate_label)
    except Exception as exc:
        log.error("Could not apply %s to #%s: %s", gate_label, args.issue, exc)
        sys.exit(1)

    if not _gate_label_human_applied(gh, args.repo, args.issue, gate_label):
        log.error(
            "  %s was applied to #%s, but GitHub does not attribute the write to a "
            "human account -- this environment's resolved token authenticates writes "
            "as a bot even though it may read back as a human user. --confirm-gate "
            "cannot satisfy the self-approval guard here (issue #425); remove %s "
            "(gh issue edit %s --repo %s --remove-label %r) and apply it directly on "
            "GitHub instead, or supply a token from an interactively "
            "human-authenticated `gh auth login` before retrying.",
            gate_label, args.issue, gate_label, args.issue, args.repo, gate_label,
        )
        sys.exit(1)
    log.info("  CONFIRM %-38s  %s applied to #%s (relayed human confirmation)",
              args.agent, gate_label, args.issue)

    session_id = f"ais-v1-orch-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
    kind = args.kind or _probe_kind(gh, args.issue)
    _emit_audit_event(_make_audit_event(
        session_id, "gate.confirmed", args.repo,
        work_item=WorkItem(number=args.issue, kind=kind, title="", labels=set(), url=""),
        agent=args.agent,
        outcome_status="confirmed",
        outcome_detail=f"{gate_label} applied by orchestrator on a relayed human confirmation",
    ))


def _wake(args) -> "Optional[RunContext]":
    """Wake up: honour control flags, evaluate pause/stop, authenticate, load
    the pipeline, then fetch and priority-order the work.

    Returns a RunContext to act on, or None if this run should not proceed
    (a --clear-* invocation, or an active pause/stop). Exits the process on a
    fatal misconfiguration (missing --repo or token).
    """
    # Manual pause clear — short-circuit before doing anything else.
    if args.clear_pause:
        if clear_pause():
            log.info("Pause marker cleared. Re-run without --clear-pause to resume work.")
        else:
            log.info("No pause marker was set.")
        return None

    # Manual stop clear — short-circuit before doing anything else.
    if args.clear_stop:
        if clear_stop():
            log.info("Stop marker cleared. Re-run without --clear-stop to resume work.")
        else:
            log.info("No stop marker was set.")
        return None

    # Handle pull_request.closed (merged only): delete the branch and, when
    # the merge target is main, run the pr_merge pipeline flows.
    # Branch cleanup runs before pause/stop checks so merged-PR branches are
    # always cleaned up even when the pipeline is paused or stopped.
    # PR-merge flows fall through to the pause/stop checks below.
    # PRs closed without merging are ignored -- the branch may still hold work.
    _is_pr_merge_to_main = False
    if os.environ.get("GITHUB_EVENT_NAME") == "pull_request":
        _action = _read_pr_event_action()
        if _action == "closed" and _read_pr_event_merged():
            _branch = os.environ.get("GITHUB_HEAD_REF", "")
            _repo = args.repo or os.environ.get("GITHUB_REPOSITORY", "")
            log.info(
                "pull_request.closed (merged): cleaning up branch '%s' from %s", _branch, _repo
            )
            _call_delete_branch(_repo, _branch)
            _is_pr_merge_to_main = os.environ.get("GITHUB_BASE_REF", "") == "main"
            if not _is_pr_merge_to_main:
                return None

    # If a previous run hit an Anthropic rate limit and wrote the pause
    # marker, exit early. The scheduled tick will retry once the marker
    # has expired (or the operator clears it manually with --clear-pause).
    paused, reason, until = is_pipeline_paused()
    if paused:
        log.warning(
            "Pipeline is paused until %s — %s. Skipping this run. "
            "(Use `--clear-pause` to override.)",
            until.isoformat() if until else "<unknown>",
            reason or "no reason recorded",
        )
        return None

    # Emergency stop: an operator has halted the pipeline indefinitely.
    # Unlike the rate-limit pause, the stop marker is never auto-cleared.
    # Headless/scheduled runs respect the marker; interactive runs log it
    # and proceed (an operator stopping automation does not also halt themselves).
    # Level 3 (or a marker with no level field, which defaults to 3) is a full
    # stop -- no steps will run, so exit here. Level 1-2 stops are tiered:
    # per-step eligibility in _should_run() blocks only the affected steps;
    # the orchestrator loads the pipeline and lets unaffected steps proceed.
    stop_level, stop_reason = is_pipeline_stopped()
    if stop_level:
        if stop_level >= 3 and args.headless:
            log.warning(
                "Pipeline is STOPPED: %s. No agents will be invoked. "
                "(Clear the .pipeline-stop marker or use `--clear-stop` to resume.)",
                stop_reason or "no reason recorded",
            )
            _stop_session = f"ais-v1-orch-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
            _emit_audit_event(_make_audit_event(
                _stop_session, "system.emergency_stop", args.repo or "",
                outcome_status="stopped",
                outcome_detail=stop_reason or "no reason recorded",
            ))
            return None
        if not args.headless:
            log.warning("Operating in interactive mode, ignoring pipeline stop.")
        else:
            log.warning(
                "Pipeline stop level %d active: steps at or below this level will be "
                "blocked. Higher-priority steps proceed. (%s)",
                stop_level, stop_reason or "no reason recorded",
            )

    if not args.repo:
        log.error("--repo is required or set $GITHUB_REPOSITORY")
        sys.exit(1)

    _ensure_gh_cli()

    token = _discover_github_token()
    if not token:
        log.error(
            "No GitHub token found. Set $GITHUB_TOKEN or authenticate with `gh auth login`"
        )
        sys.exit(1)

    # Set GIT_CONFIG env vars so that git fetch / git checkout operations in
    # this process authenticate with GITHUB_TOKEN (contents:write scope).
    # The token is passed via env vars, never embedded in a URL, keeping it
    # out of `git remote -v`, `ps`, and CI logs.
    # NOTE: GITHUB_TOKEN cannot push .github/workflows/ files. Agent prompts
    # tell a step to write a proposed workflow under docs/workflow-proposals/
    # instead, so a person carries it the last step (see "The environment can
    # refuse more than the pipeline denies").
    _git_auth_token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if _git_auth_token:
        try:
            _git_auth_encoded = base64.b64encode(
                f"x-access-token:{_git_auth_token}".encode()
            ).decode()
            subprocess.run(
                ["git", "config", "--local", "--unset-all",
                 "http.https://github.com/.extraHeader"],
                check=False,
                capture_output=True,
            )
            # These GIT_CONFIG_* vars go into the process-global os.environ so
            # the orchestrator's OWN git subprocesses inherit them: the git
            # checkout/fetch calls run via subprocess.run with no env= argument,
            # so they read the header from here and authenticate.
            #
            # post_steps do NOT inherit these: since STD-SEC-022 they build
            # their env from a named allowlist (_POST_STEPS_ENV_VARS) that
            # deliberately omits GIT_CONFIG_*. Do not re-add it -- the hooks do
            # not need it, and it would hand the embedded token to every one.
            #
            # The --unset-all above is load-bearing for more than this process.
            # A step runs in a git worktree, and a worktree shares the
            # repository's config: any credential left in .git/config by the
            # checkout would be a credential the step could push with. Clearing
            # it and keeping the header in this process's env alone is what
            # makes "the orchestrator owns pushing" a property of the
            # environment rather than a rule in prose (PRODUCT.md, "What lands
            # in git").
            # SECURITY: this base64 header embeds GITHUB_TOKEN. It must NEVER be
            # added to AGENT_ENV_PASSTHROUGH -- agent subprocesses build env via
            # _build_agent_env, which does not pass GIT_CONFIG_* through, so a
            # prompt-injected agent cannot read the token from /proc/self/environ.
            os.environ["GIT_CONFIG_COUNT"] = "1"
            os.environ["GIT_CONFIG_KEY_0"] = "http.https://github.com/.extraHeader"
            os.environ["GIT_CONFIG_VALUE_0"] = f"Authorization: Basic {_git_auth_encoded}"
            log.info("git auth: GIT_CONFIG env vars set (contents:write scope)")
        except Exception as exc:
            log.warning("git auth: could not set GIT_CONFIG env vars — %s", exc)
    else:
        log.warning("git auth: no GITHUB_TOKEN found — git fetch/checkout may fail")

    agents, default_extra_tools = load_pipeline(args.pipeline)

    # Phase filter — restrict which agents this run is allowed to process.
    # Optional; used for manual or debug runs. The orchestrator workflow does
    # not set --phases, so it processes all phases in one pass. Agents outside
    # the allowed set are skipped silently; pipeline state is unchanged.
    if args.phases:
        allowed_phases = {p.strip() for p in args.phases.split(",") if p.strip()}
        before_count = len(agents)
        agents = [a for a in agents if a.phase in allowed_phases]
        log.info(
            "Phase filter: %s — %d/%d agents active",
            ", ".join(sorted(allowed_phases)), len(agents), before_count,
        )

    # pipeline_map is built from the full (phase-filtered) agent set so
    # dependency lookups always resolve, even when --interactive-result below
    # narrows the *iteration* list to one agent.
    pipeline_map = pipeline_by_name(agents)

    if args.skip_dependency_check and not (args.agent and args.issue):
        log.error(
            "--skip-dependency-check requires --agent and --issue: it bypasses "
            "dependencies for exactly one step on exactly one issue"
        )
        sys.exit(1)

    # --interactive-result: apply mode for /maos-{agent}-i's second phase.
    # Scope this tick's iteration to exactly the named agent so applying one
    # person-produced result never also spawns a real subprocess for some
    # other, unrelated eligible step (MI-3 — one mechanism, not a second one
    # that happens to run alongside the first). pipeline_map above stays full.
    if args.interactive_result:
        if not args.agent:
            log.error("--interactive-result requires --agent")
            sys.exit(1)
        if not args.issue:
            log.error("--interactive-result requires --issue")
            sys.exit(1)
        agents = [a for a in agents if a.agent == args.agent]
        if not agents:
            log.error("--interactive-result: unknown --agent %r", args.agent)
            sys.exit(1)

    # Plain targeted run: --agent given on its own (no --interactive-result,
    # --confirm-gate, or --print-prompt), for a manual re-run of one specific
    # step against one specific issue/PR -- e.g. the orchestrator workflow's
    # manual dispatch inputs. Unlike --interactive-result, this really spawns
    # the step (subprocess or script) rather than applying an already-written
    # result.json. Scoping to one agent here, same as above, keeps a targeted
    # run from also triggering some other, unrelated eligible step on the same
    # issue (MI-3). pipeline_map above stays full so dependency lookups still
    # resolve correctly for the narrowed agent.
    elif args.agent:
        if not args.issue:
            log.error("--agent requires --issue (unless combined with --interactive-result, --confirm-gate, or --print-prompt)")
            sys.exit(1)
        agents = [a for a in agents if a.agent == args.agent]
        if not agents:
            log.error("--agent: unknown agent %r", args.agent)
            sys.exit(1)

    gh = GitHubClient(repo=args.repo, token=token)

    session_id = f"ais-v1-orch-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"

    log.info("Pipeline: %d agents across %d phases",
             len(agents),
             len({a.phase for a in agents}))
    if default_extra_tools:
        log.debug("Pipeline defaults: extra_allowedTools=%s", default_extra_tools)
    log.info("Repository: %s", args.repo)
    log.info("Session: %s", session_id)
    if args.dry_run:
        log.info("DRY RUN — no labels will be changed, no agents will be invoked")

    # Fetch work items
    if args.issue:
        kind = args.kind or _probe_kind(gh, args.issue)
        labels = gh.get_issue_labels(args.issue)
        path = "pull" if kind == "pr" else "issues"
        work_items = [WorkItem(
            number=args.issue,
            kind=kind,
            title=f"{kind.upper()} #{args.issue}",
            labels=labels,
            url=f"https://github.com/{args.repo}/{path}/{args.issue}",
        )]
    else:
        work_items = gh.list_open_issues(kind="all")

    # Multi-tier priority ordering driven by statuses.json priority_ordering.
    # Each label in PRIORITY_LABEL_ORDERING forms one tier; items carrying an
    # earlier-listed label are evaluated before items carrying a later-listed
    # label, which are evaluated before items carrying none. Within each tier,
    # relative order from the GitHub API response is preserved.
    # Example: ["classification: security", "priority"] produces:
    #   security items -> priority items -> all other items.
    _tiers: list[list] = [[] for _ in PRIORITY_LABEL_ORDERING]
    _other_items: list = []
    for wi in work_items:
        placed = False
        for idx, lbl in enumerate(PRIORITY_LABEL_ORDERING):
            if lbl in wi.labels:
                _tiers[idx].append(wi)
                placed = True
                break
        if not placed:
            _other_items.append(wi)
    for idx, lbl in enumerate(PRIORITY_LABEL_ORDERING):
        if _tiers[idx]:
            log.info(
                "Priority tier %r: %d item(s) (will be evaluated first): %s",
                lbl,
                len(_tiers[idx]),
                [wi.number for wi in _tiers[idx]],
            )
    work_items = [wi for tier in _tiers for wi in tier] + _other_items

    log.info("Work items to evaluate: %d", len(work_items))
    _reset_tick_caches()

    if not args.dry_run:
        _emit_audit_event(_make_audit_event(
            session_id, "system.tick", args.repo,
            outcome_status="started",
            outcome_detail=f"evaluating {len(work_items)} work item(s)",
        ))

    # Seed component claims from labels fetched above: items already carrying
    # some agent's :wip label (left running by a prior tick) have their
    # components claimed before this tick evaluates anything. tick_launch_count
    # starts at 0 and accumulates launches within this tick against
    # MAX_LAUNCHES_PER_TICK.
    conc = _seed_component_claims(work_items)
    if conc.claimed or conc.claims_everything:
        log.info(
            "Running at tick start (prior-tick :wip): claimed=%s claims_everything=%s",
            sorted(conc.claimed), conc.claims_everything,
        )

    if _is_pr_merge_to_main:
        _pr_ctx = RunContext(
            gh=gh, agents=agents, pipeline_map=pipeline_map, work_items=[],
            concurrency=conc, repo=args.repo, session_id=session_id,
            dry_run=args.dry_run, default_extra_tools=default_extra_tools,
            interactive_result=args.interactive_result,
            manual_override=args.manual_override,
            scoped_to_item=False,
        )
        _run_pr_merge_flows(_pr_ctx)
        return None

    return RunContext(
        gh=gh, agents=agents, pipeline_map=pipeline_map, work_items=work_items,
        concurrency=conc, repo=args.repo, session_id=session_id,
        dry_run=args.dry_run, default_extra_tools=default_extra_tools,
        interactive_result=args.interactive_result,
        manual_override=args.manual_override,
        skip_dependency_check=args.skip_dependency_check,
        scoped_to_item=args.issue is not None,
    )


SCHEDULE_WORK_ITEM_KIND = "schedule"
PR_MERGE_WORK_ITEM_KIND = "pr_merge"


def _scheduled_flows(agents: list) -> dict:
    """The scheduled flows in the pipeline, as {flow name: (cron, tz, [steps])}.

    A scheduled flow is a flow like any other; the only difference is that its
    trigger is a cadence rather than an item, so its steps are never reached by
    the per-item loop and are dispatched here instead.
    """
    flows: dict = {}
    for agent_def in agents:
        if not agent_def.flow_schedule:
            continue
        cron, tz, steps = flows.setdefault(
            agent_def.flow,
            (agent_def.flow_schedule, agent_def.flow_schedule_timezone or "UTC", []),
        )
        steps.append(agent_def)
    return flows


def _schedule_work_item(flow: str) -> WorkItem:
    """The stand-in a scheduled step is invoked against.

    A scheduled flow has no work item -- this carries no number anyone can act
    on and no labels, precisely so nothing downstream mistakes it for one: its
    kind is neither issue nor pr, so no ISSUE_NUMBER/PR_NUMBER is exported, no
    branch is resolved, and its metrics record carries a null issue number.
    """
    return WorkItem(
        number=0, kind=SCHEDULE_WORK_ITEM_KIND,
        title=f"scheduled flow: {flow}", labels=set(), url="",
    )


def _run_scheduled_step(ctx: "RunContext", agent_def: AgentDef, work_item: WorkItem) -> None:
    """Invoke one step of a scheduled flow and record what it did.

    A scheduled step is a step: what it may do is its declared allowed commands
    and expected effect, never inferred from the fact that a schedule started
    it. With no work item there are no labels to move and no comments to post,
    so what it returns reaches the world two ways -- the work item it asks the
    orchestrator to raise (stamped with its provenance), and the entry it
    appends to the record, which is also what makes the flow's next due-ness
    computable.
    """
    _timestamp_start = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    _flow_env = _flow_context_env(agent_def, work_item)
    _trigger_kind = "pr_merge" if work_item.kind == PR_MERGE_WORK_ITEM_KIND else "scheduled"
    log.info("  TRIGGER %-38s  [%s: %s]", agent_def.agent, _trigger_kind, agent_def.flow)

    step_result: Optional[StepResult] = None
    if agent_def.step_type == "script":
        result = invoke_script(
            agent_def, work_item, ctx.dry_run, ctx.repo, flow_env=_flow_env,
        )
    else:
        result = invoke_agent(
            agent_def, work_item, ctx.dry_run, ctx.repo,
            default_extra_tools=ctx.default_extra_tools, flow_env=_flow_env,
        )
        if not ctx.dry_run:
            step_result, _ = _read_step_result(
                _scratch_path(_compute_agent_session_id(agent_def, work_item, ctx.repo))
            )
    if ctx.dry_run:
        return

    _create_requested_issue(ctx.gh, agent_def, work_item, step_result)

    _timestamp_end = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    _record = _build_step_metrics(
        agent_def, work_item, result, _timestamp_start, _timestamp_end, str(uuid.uuid4()),
        is_error_override=not result.success,
    )
    try:
        _ensure_metrics_branch(ctx.gh, ctx.repo)
        _append_metrics_record(ctx.gh, ctx.repo, _record)
    except Exception as exc:
        log.warning("schedule %s: could not append the run record: %s", agent_def.flow, exc)
    _emit_audit_event(_make_audit_event(
        ctx.session_id, "agent.complete" if result.success else "agent.failed", ctx.repo,
        agent=agent_def.agent,
        outcome_status=STATUS_COMPLETE if result.success else STATUS_FAILED,
        outcome_detail=f"mode={agent_def.step_type} flow={agent_def.flow} scheduled=true",
    ))


def _run_scheduled_flows(ctx: "RunContext") -> int:
    """Run every scheduled flow that is due and whose claim this tick can take.

    Due-ness is a read of the record; the claim is an append to it. Neither is
    kept anywhere else (PRODUCT.md, "A scheduled flow derives its own due-ness
    from the record").
    """
    if ctx.scoped_to_item:
        return 0
    flows = _scheduled_flows(ctx.agents)
    if not flows:
        return 0
    now = _now_utc()
    records = read_metrics_records(ctx.repo)
    # Read stop level once per call, mirroring process_work_item's one-read-per-tick
    # pattern (issue #721). Interactive runs skip the check entirely.
    active_stop_level = 0
    if _HEADLESS:
        active_stop_level, _ = is_pipeline_stopped()
    ran = 0
    for flow, (cron, tz, steps) in flows.items():
        if active_stop_level > 0 and all(s.stop_on_level <= active_stop_level for s in steps):
            log.info(
                "  stop schedule %-30s [stop level %d covers stop_on_level %d]",
                flow, active_stop_level, steps[0].stop_on_level,
            )
            continue
        try:
            due = schedule_is_due(cron, flow_last_run(records, flow), now, tz=tz)
        except (ValueError, KeyError) as exc:
            log.error("schedule %s: %s -- skipping", flow, exc)
            continue
        if not due:
            log.debug("schedule %s: not due (%s)", flow, cron)
            continue
        if ctx.dry_run:
            log.info("  [DRY RUN] schedule %s is due (%s)", flow, cron)
            continue
        if not claim_schedule(ctx.gh, ctx.repo, flow, now=now):
            continue
        work_item = _schedule_work_item(flow)
        try:
            for agent_def in steps:
                _run_scheduled_step(ctx, agent_def, work_item)
                ran += 1
        finally:
            release_schedule(ctx.gh, ctx.repo, flow)
    return ran


def _pr_merge_flows(agents: list) -> dict:
    """Event-triggered (pull_request.closed) flows, as {flow name: [steps]}."""
    flows: dict = {}
    for agent_def in agents:
        if not agent_def.flow_event:
            continue
        steps = flows.setdefault(agent_def.flow, [])
        steps.append(agent_def)
    return flows


def _pr_merge_work_item(flow: str) -> WorkItem:
    """Stand-in work item for a PR-merge-triggered flow step.

    Has no actionable number and its kind is neither issue nor pr, so no
    ISSUE_NUMBER/PR_NUMBER is exported and no branch is resolved.
    """
    return WorkItem(
        number=0, kind=PR_MERGE_WORK_ITEM_KIND,
        title=f"pr_merge flow: {flow}", labels=set(), url="",
    )


def _run_pr_merge_flows(ctx: "RunContext") -> int:
    """Run every pull_request.closed event-triggered flow.

    No due-ness check and no schedule claim are needed: each PR merge is a
    discrete event. Script-level idempotency guards (e.g. push-patch-tag.sh)
    prevent double-work if the event fires more than once.
    """
    flows = _pr_merge_flows(ctx.agents)
    if not flows:
        return 0
    # Read stop level once per call (issue #721). Interactive runs skip the check.
    active_stop_level = 0
    if _HEADLESS:
        active_stop_level, _ = is_pipeline_stopped()
    ran = 0
    for flow, steps in flows.items():
        if active_stop_level > 0 and all(s.stop_on_level <= active_stop_level for s in steps):
            log.info(
                "  stop pr_merge_flow %-26s [stop level %d covers stop_on_level %d]",
                flow, active_stop_level, steps[0].stop_on_level,
            )
            continue
        work_item = _pr_merge_work_item(flow)
        for agent_def in steps:
            _run_scheduled_step(ctx, agent_def, work_item)
            ran += 1
    return ran


def _do_work(ctx: "RunContext") -> int:
    """Do the work: evaluate each work item, honouring the pipeline-wide
    per-tick launch budget. Returns the number of agents triggered."""
    total_triggered = 0
    for item in ctx.work_items:
        if not ctx.dry_run and ctx.concurrency.tick_launch_count >= MAX_LAUNCHES_PER_TICK:
            log.info(
                "Per-tick launch budget (%d) reached — deferring remaining work items to next tick.",
                MAX_LAUNCHES_PER_TICK,
            )
            break
        n = process_work_item(
            item, ctx.agents, ctx.pipeline_map, ctx.gh, ctx.dry_run, ctx.repo,
            session_id=ctx.session_id,
            default_extra_tools=ctx.default_extra_tools,
            concurrency=ctx.concurrency,
            interactive_result=ctx.interactive_result,
            manual_override=ctx.manual_override,
            skip_dependency_check=ctx.skip_dependency_check,
        )
        total_triggered += n
        if n > 0:
            # Brief pause between agent invocations to avoid rate limits
            time.sleep(2)
    total_triggered += _run_scheduled_flows(ctx)
    return total_triggered


def _close_down(ctx: "RunContext", total_triggered: int) -> None:
    """Close down: emit the run summary."""
    log.info("─" * 60)
    log.info("Complete. Agents triggered this run: %d", total_triggered)
    if not ctx.dry_run:
        _emit_audit_event(_make_audit_event(
            ctx.session_id, "system.tick", ctx.repo,
            outcome_status="complete",
            outcome_detail=f"{total_triggered} agent(s) triggered",
        ))


# issue #495 (STD-ARCH-035) removed the _CURRENT_WIP/_CURRENT_WORKTREE
# module globals and the SIGTERM/SIGINT handler that used to read them
# ("in-flight-state globals for signal-handler cleanup" is the standard's own
# named anti-pattern). Both existed only to make a killed tick's cleanup
# immediate; the item was never actually stuck without them:
#   - a stranded :wip is reclaimed by _reclaim_stale_wip once its lease
#     expires, on whatever later tick next considers that work item --
#     unconditionally, whether or not a signal handler ever ran.
#   - a leftover worktree is cleared by _create_run_worktree itself, the next
#     time that branch is retried, regardless of how the prior run ended.
# Removing the handler trades "cleared instantly on a graceful kill" for
# "cleared on next use/lease-expiry" -- a bounded delay, not a functional
# gap, and it already only ever covered SIGTERM/SIGINT: kill -9, an OOM
# kill, and a lost host always bypassed it.


def main() -> None:
    # Wake up -> do the work -> close down.
    args = parse_args()

    global _VERBOSE, _HEADLESS
    _VERBOSE = args.verbose
    _HEADLESS = args.headless

    if args.verbose:
        logging.getLogger().setLevel(logging.DEBUG)

    if args.print_prompt:
        _run_print_prompt(args)
        return

    if args.confirm_gate:
        _run_confirm_gate(args)
        return

    ctx = _wake(args)
    if ctx is None:
        return

    total_triggered = _do_work(ctx)
    _close_down(ctx, total_triggered)


if __name__ == "__main__":
    main()
