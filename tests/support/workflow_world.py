"""Throwaway test world for orchestrator workflow regression tests.

The world provides:
  - a fresh git repository for each test run (no state from prior runs);
  - in-memory state for the 8 workflow-behaviour assertion kinds;
  - file-based state at $WORKFLOW_WORLD_DIR for subprocess communication
    (the fake gh and stub claude read and write there).

Usage as a context manager::

    with WorkflowWorld() as world:
        world.set_labels(1, ["bug", "coder:complete"])
        result = check_labels(world, "1", "contains", "coder:complete")
        assert result.passed

"""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Optional


class WorkflowWorld:
    """Encapsulates a throwaway git repository and in-memory GitHub-like state."""

    def __init__(self) -> None:
        self._tmpdir: Optional[str] = None
        self.repo_path: Optional[Path] = None
        self.state_dir: Optional[Path] = None

        self.records: list[dict] = []
        self.exit_code: Optional[int] = None
        self.labels: dict[str, list[str]] = {}
        self.comments: dict[str, list[dict]] = {}
        self.agent_calls: list[dict] = []
        self.step_outcomes: dict[str, str] = {}

    def setup(self) -> "WorkflowWorld":
        """Create a fresh throwaway git repository and state directory."""
        self._tmpdir = tempfile.mkdtemp(prefix="workflow-world-")
        self.repo_path = Path(self._tmpdir) / "repo"
        self.state_dir = Path(self._tmpdir) / "state"
        self.repo_path.mkdir()
        self.state_dir.mkdir()

        subprocess.run(
            ["git", "init", "-q", "-b", "main"],
            cwd=self.repo_path,
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "config", "user.email", "test@example.invalid"],
            cwd=self.repo_path,
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "config", "user.name", "Test"],
            cwd=self.repo_path,
            check=True,
            capture_output=True,
        )
        self._flush_state()
        return self

    def teardown(self) -> None:
        """Remove the throwaway repository and state directory."""
        if self._tmpdir:
            shutil.rmtree(self._tmpdir, ignore_errors=True)
            self._tmpdir = None
            self.repo_path = None
            self.state_dir = None

    def __enter__(self) -> "WorkflowWorld":
        return self.setup()

    def __exit__(self, *_: Any) -> None:
        self.teardown()

    # ------------------------------------------------------------------
    # State helpers used by test setup (Given/When steps)
    # ------------------------------------------------------------------

    def set_labels(self, issue_n: int, labels: list[str]) -> None:
        """Set the labels for an issue in the world state."""
        self.labels[str(issue_n)] = list(labels)
        self._flush_state()

    def add_comment(self, issue_n: int, body: str) -> None:
        """Append a comment body to an issue in the world state."""
        key = str(issue_n)
        cid = len(self.comments.get(key, [])) + 1
        self.comments.setdefault(key, []).append({"id": cid, "body": body})
        self._flush_state()

    def record(self, entry: dict) -> None:
        """Append a pipeline record to the world state."""
        self.records.append(entry)

    def record_agent_call(self, agent: str, outcome: str, summary: str = "") -> None:
        """Record that an agent was invoked with a given outcome."""
        self.agent_calls.append({"agent": agent, "outcome": outcome, "summary": summary})

    def record_step_outcome(self, step: str, outcome: str) -> None:
        """Record the outcome of a workflow step."""
        self.step_outcomes[step] = outcome

    def set_exit_code(self, code: int) -> None:
        """Record the exit code of the last process run in the world."""
        self.exit_code = code

    # ------------------------------------------------------------------
    # Environment for subprocess communication
    # ------------------------------------------------------------------

    def env(self) -> dict[str, str]:
        """Environment variables to pass to subprocesses (fake gh, stub claude)."""
        if self.state_dir is None:
            return {}
        return {"WORKFLOW_WORLD_DIR": str(self.state_dir)}

    # ------------------------------------------------------------------
    # State synchronisation with files
    # ------------------------------------------------------------------

    def _flush_state(self) -> None:
        """Write in-memory state to the state directory for subprocess use."""
        if self.state_dir is None:
            return
        payload = {
            "labels": {
                str(n): [{"name": lbl} for lbl in lbls]
                for n, lbls in self.labels.items()
            },
            "comments": self.comments,
            "issues": {
                str(n): {
                    "number": int(n),
                    "title": "",
                    "body": "",
                    "labels": [{"name": lbl} for lbl in lbls],
                    "state": "open",
                }
                for n, lbls in {
                    **{k: [] for k in self.comments},
                    **self.labels,
                }.items()
            },
            "pulls": {},
            "pr_reviews": {},
            "sub_issues": {},
        }
        (self.state_dir / "state.json").write_text(json.dumps(payload, indent=2))

    def sync_from_files(self) -> None:
        """Reload in-memory state from the file-based state after a subprocess run."""
        if self.state_dir is None:
            return
        path = self.state_dir / "state.json"
        if not path.is_file():
            return
        try:
            payload = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError):
            return
        self.labels = {}
        for n, issue in payload.get("issues", {}).items():
            raw = issue.get("labels", [])
            self.labels[str(n)] = [
                lb["name"] if isinstance(lb, dict) else lb for lb in raw
            ]
        self.comments = payload.get("comments", {})
