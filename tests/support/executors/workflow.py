"""Workflow-behaviour executors for the 8 assertion kinds.

Each function takes a WorkflowWorld, an observable specifier, an oracle name,
and an expected value, and returns an ExecutorResult. The failure_kind field
distinguishes the four named outcomes:

  assertion_failure  -- state was readable but oracle did not hold
  unreadable         -- the named observable could not be read
  setup_failure      -- the world is not in a state where the observable exists
  error              -- unexpected runtime error during the observation

Kinds and their observable specifiers:
  records    -- the observable is ignored: the oracle is always applied to the
                full world.records list ("all" is conventional)
  exit       -- any value (observes world.exit_code); "code" is conventional
  repository -- "branch:<name>" (branch existence), "file:<path>" (file content),
                "commits" (commit count on HEAD)
  content    -- a file path relative to world.repo_path
  labels     -- "<issue_number>" (list of label names on that issue)
  comments   -- "<issue_number>" (list of comment bodies on that issue)
  agent      -- "calls" (list of agent-call records), "outcomes" (list of outcomes)
  workflow   -- "<step_name>" (outcome string for that step), "steps" (all outcomes)
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import ExecutorResult, apply_oracle

# Upper bound for each git call, so a locked index or a stuck filesystem fails
# the observation instead of hanging the test run.
_GIT_TIMEOUT_SECONDS = 30

if TYPE_CHECKING:
    from tests.support.workflow_world import WorkflowWorld


def _pass(observed: Any, expected: Any) -> ExecutorResult:
    return ExecutorResult(True, observed, expected)


def _fail_assertion(observed: Any, expected: Any) -> ExecutorResult:
    return ExecutorResult(False, observed, expected, "assertion_failure")


def _fail_unreadable(expected: Any, reason: str) -> ExecutorResult:
    return ExecutorResult(False, None, expected, "unreadable", reason)


def _fail_setup(expected: Any, reason: str) -> ExecutorResult:
    return ExecutorResult(False, None, expected, "setup_failure", reason)


def _apply(oracle: str, observed: Any, expected: Any) -> ExecutorResult:
    if apply_oracle(oracle, observed, expected):
        return _pass(observed, expected)
    return _fail_assertion(observed, expected)


def _inside_repo(world: "WorkflowWorld", rel: str) -> "Path | None":
    """Return the path of rel inside the world repository, or None if it would escape it.

    An absolute path or a '..' segment resolves outside the repository, so a scenario
    can never read a file the throwaway repository does not contain.
    """
    root = world.repo_path.resolve()
    target = (root / rel).resolve()
    if target != root and root not in target.parents:
        return None
    return target


def check_records(
    world: "WorkflowWorld", observable: str, oracle: str, expected: Any
) -> ExecutorResult:
    """Check the pipeline records list in the world (the observable is ignored)."""
    return _apply(oracle, world.records, expected)


def check_exit(
    world: "WorkflowWorld", observable: str, oracle: str, expected: Any
) -> ExecutorResult:
    """Check the recorded exit code in the world."""
    if world.exit_code is None:
        return _fail_unreadable(expected, "exit_code is not set in world")
    return _apply(oracle, world.exit_code, expected)


def check_repository(
    world: "WorkflowWorld", observable: str, oracle: str, expected: Any
) -> ExecutorResult:
    """Check git repository state.

    observable forms:
      "branch:<name>"  -- checks whether the named branch exists (returns name or None)
      "file:<path>"    -- checks content of a file at that path in the repo
      "commits"        -- checks the number of commits on HEAD
    """
    if world.repo_path is None or not world.repo_path.is_dir():
        return _fail_setup(expected, "world repository is not initialised")

    if observable.startswith("branch:"):
        branch = observable[len("branch:"):]
        try:
            proc = subprocess.run(
                ["git", "rev-parse", "--verify", "--quiet", "refs/heads/" + branch],
                cwd=world.repo_path,
                capture_output=True,
                text=True,
                timeout=_GIT_TIMEOUT_SECONDS,
            )
            observed = branch if proc.returncode == 0 else None
        except Exception as exc:
            return ExecutorResult(False, None, expected, "error", str(exc))
        return _apply(oracle, observed, expected)

    if observable.startswith("file:"):
        rel = observable[len("file:"):]
        target = _inside_repo(world, rel)
        if target is None:
            return _fail_unreadable(expected, f"path escapes the repository: {rel!r}")
        if not target.is_file():
            return _fail_unreadable(expected, f"file not found in repository: {rel!r}")
        try:
            observed = target.read_text()
        except OSError as exc:
            return _fail_unreadable(expected, str(exc))
        return _apply(oracle, observed, expected)

    if observable == "commits":
        try:
            proc = subprocess.run(
                ["git", "rev-list", "--count", "HEAD"],
                cwd=world.repo_path,
                capture_output=True,
                text=True,
                timeout=_GIT_TIMEOUT_SECONDS,
            )
            if proc.returncode != 0:
                return _fail_unreadable(expected, "no commits in repository")
            observed = int(proc.stdout.strip())
        except Exception as exc:
            return ExecutorResult(False, None, expected, "error", str(exc))
        return _apply(oracle, observed, expected)

    return ExecutorResult(
        False, None, expected, "unreadable",
        f"unknown repository observable: {observable!r}"
    )


def check_content(
    world: "WorkflowWorld", observable: str, oracle: str, expected: Any
) -> ExecutorResult:
    """Check the content of a file at the given path in the world repository."""
    if world.repo_path is None or not world.repo_path.is_dir():
        return _fail_setup(expected, "world repository is not initialised")
    target = _inside_repo(world, observable)
    if target is None:
        return _fail_unreadable(expected, f"path escapes the repository: {observable!r}")
    if not target.is_file():
        return _fail_unreadable(expected, f"file not found: {observable!r}")
    try:
        observed = target.read_text()
    except OSError as exc:
        return _fail_unreadable(expected, str(exc))
    return _apply(oracle, observed, expected)


def check_labels(
    world: "WorkflowWorld", observable: str, oracle: str, expected: Any
) -> ExecutorResult:
    """Check the labels on an issue in the world state.

    observable is the issue number as a string (e.g. "42").
    observed is the list of label names.
    """
    issue_key = str(observable)
    if issue_key not in world.labels:
        return _fail_unreadable(
            expected, f"no label state for issue {issue_key!r} in world"
        )
    observed = world.labels[issue_key]
    return _apply(oracle, observed, expected)


def check_comments(
    world: "WorkflowWorld", observable: str, oracle: str, expected: Any
) -> ExecutorResult:
    """Check the comments on an issue in the world state.

    observable is the issue number as a string (e.g. "42").
    observed is the list of comment body strings.
    """
    issue_key = str(observable)
    if issue_key not in world.comments:
        return _fail_unreadable(
            expected, f"no comment state for issue {issue_key!r} in world"
        )
    raw = world.comments[issue_key]
    observed = [c["body"] if isinstance(c, dict) else c for c in raw]
    return _apply(oracle, observed, expected)


def check_agent(
    world: "WorkflowWorld", observable: str, oracle: str, expected: Any
) -> ExecutorResult:
    """Check agent invocation records in the world state.

    observable forms:
      "calls"    -- the full list of agent-call dicts
      "outcomes" -- the list of outcome strings from agent calls
    """
    if observable == "calls":
        return _apply(oracle, world.agent_calls, expected)

    if observable == "outcomes":
        observed = [c.get("outcome") for c in world.agent_calls]
        return _apply(oracle, observed, expected)

    return ExecutorResult(
        False, None, expected, "unreadable",
        f"unknown agent observable: {observable!r}"
    )


def run(
    world: "WorkflowWorld", observable: str, oracle: str, expected: Any
) -> ExecutorResult:
    """Check workflow step outcomes via the WorkflowWorld.

    Standard executor interface for generated step definitions using the workflow kind.
    """
    return check_workflow(world, observable, oracle, expected)


def check_workflow(
    world: "WorkflowWorld", observable: str, oracle: str, expected: Any
) -> ExecutorResult:
    """Check workflow-kind observables in the world state.

    world.step_outcomes (dict[str, Any]) is the backing store for ALL
    workflow-kind observables.  Generated step definitions place their state
    here by observable name.  Values may be strings, ints, or lists depending
    on the observable; the oracle is applied to whatever is stored.

    Observable forms:
      "steps"            -- the full step_outcomes dict
      "<observable_name>" -- the value stored under that key, e.g.:
                            "coder"            -> outcome string ("complete")
                            "case_inventory"   -> list of case-identity strings
                            "block.reason"     -> string
                            "ci.result"        -> string
                            "git.push.count"   -> int
    """
    if observable == "steps":
        return _apply(oracle, world.step_outcomes, expected)

    if observable not in world.step_outcomes:
        return _fail_unreadable(
            expected, f"no outcome recorded for step {observable!r} in world"
        )
    return _apply(oracle, world.step_outcomes[observable], expected)
