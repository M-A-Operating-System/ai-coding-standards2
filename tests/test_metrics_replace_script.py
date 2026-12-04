"""Tests for scripts/replace-metrics-record.sh (issue #785, scenario R4).

Like tests/test_metrics_append_script.py, these run the script against a REAL
git repository (a bare remote plus a working clone). They assert:

- the row matching record_type + github_issue_number is replaced, and every
  other row is preserved byte for byte
- a rejected push is retried against the new tip (compare-and-swap), and a row
  that a concurrent writer landed between our fetch and our push is preserved
- the script fails closed when the retries run out
"""
import json
import os
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).parent.parent
SCRIPT = REPO_ROOT / "scripts" / "replace-metrics-record.sh"

BRANCH = "ai-agile/metrics"
RECORDS = "records.jsonl"
RTYPE = "pdd_measurements"


def _git(*args, cwd, check=True):
    return subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
        cwd=str(cwd), capture_output=True, text=True, check=check,
    )


def _line(obj):
    return json.dumps(obj, separators=(",", ":")) + "\n"


@pytest.fixture
def remote_and_clone(tmp_path):
    """A bare remote whose metrics branch holds an existing ledger, and a clone."""
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-q", "-b", "main", str(remote)], check=True)

    seed = tmp_path / "seed"
    seed.mkdir()
    _git("init", "-q", "-b", "main", cwd=seed)
    (seed / RECORDS).write_text(
        _line({"record_type": RTYPE, "github_issue_number": 1, "total_steps": 3})
        + _line({"record_type": RTYPE, "github_issue_number": 2, "total_steps": 5})
        + _line({"record_type": "step", "github_issue_number": 1, "agent_id": "coder"})
    )
    _git("add", RECORDS, cwd=seed)
    _git("commit", "-qm", "seed", cwd=seed)
    _git("push", "-q", str(remote), f"main:refs/heads/{BRANCH}", cwd=seed)
    _git("push", "-q", str(remote), "main:refs/heads/main", cwd=seed)

    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(remote), str(clone)], check=True)
    _git("config", "user.email", "t@t", cwd=clone)
    _git("config", "user.name", "t", cwd=clone)
    return remote, clone


def _run(clone, record_line, *, issue=1, retries=0):
    record_file = clone.parent / "record.jsonl"
    record_file.write_text(record_line)
    env = {
        "PATH": os.environ["PATH"],
        "HOME": os.environ.get("HOME", str(clone)),
        "AI_AGILE_METRICS_BRANCH": BRANCH,
        "AI_AGILE_METRICS_FILE": RECORDS,
        "AI_AGILE_METRICS_COMMIT_MESSAGE": f"metrics: replace on #{issue}",
        "AI_AGILE_METRICS_RECORD_TYPE": RTYPE,
        "AI_AGILE_METRICS_ISSUE_NUMBER": str(issue),
        "AI_AGILE_METRICS_RETRIES": str(retries),
    }
    return subprocess.run(
        ["bash", str(SCRIPT), str(record_file)],
        env=env, cwd=str(clone), capture_output=True, text=True,
    )


def _ledger_rows(remote):
    show = subprocess.run(
        ["git", "show", f"{BRANCH}:{RECORDS}"],
        cwd=str(remote), capture_output=True, text=True, check=True,
    )
    return [json.loads(row) for row in show.stdout.splitlines()]


class TestReplace:
    def test_replaces_only_the_matching_row(self, remote_and_clone):
        remote, clone = remote_and_clone
        new = {"record_type": RTYPE, "github_issue_number": 1, "total_steps": 9}

        res = _run(clone, _line(new), issue=1)

        assert res.returncode == 0, res.stderr
        rows = _ledger_rows(remote)
        assert [r for r in rows if r["record_type"] == RTYPE and r["github_issue_number"] == 1] == [new]
        assert {"record_type": RTYPE, "github_issue_number": 2, "total_steps": 5} in rows
        assert {"record_type": "step", "github_issue_number": 1, "agent_id": "coder"} in rows
        assert len(rows) == 3

    def test_appends_when_no_row_matches(self, remote_and_clone):
        remote, clone = remote_and_clone
        new = {"record_type": RTYPE, "github_issue_number": 7, "total_steps": 4}

        res = _run(clone, _line(new), issue=7)

        assert res.returncode == 0, res.stderr
        assert len(_ledger_rows(remote)) == 4
        assert new in _ledger_rows(remote)


class TestAConcurrentWriter:
    def _install_hook(self, remote, *, times, inject_row=None):
        """A pre-receive hook that rejects the first `times` pushes.

        When inject_row is given, the first rejected push first lands that row
        on the remote metrics branch -- another runner winning the race between
        our fetch and our push. The retry must re-fetch and keep that row.
        """
        inject = ""
        if inject_row is not None:
            inject = (
                "if (( n == 0 )); then\n"
                "  unset GIT_QUARANTINE_PATH GIT_OBJECT_DIRECTORY GIT_ALTERNATE_OBJECT_DIRECTORIES\n"
                f'  cd "{remote}"\n'
                f"  old=$(git rev-parse refs/heads/{BRANCH})\n"
                f"  content=$(git show {BRANCH}:{RECORDS}; printf '%s\\n' '{json.dumps(inject_row, separators=(',', ':'))}')\n"
                "  blob=$(printf '%s\\n' \"$content\" | git hash-object -w --stdin)\n"
                f'  tree=$(printf \'100644 blob %s\\t{RECORDS}\\n\' "$blob" | git mktree)\n'
                '  new=$(GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@t GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@t '
                'git commit-tree "$tree" -p "$old" -m concurrent)\n'
                f'  git update-ref refs/heads/{BRANCH} "$new"\n'
                "fi\n"
            )
        hook = remote / "hooks" / "pre-receive"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text(
            "#!/usr/bin/env bash\n"
            f'COUNT_FILE="{remote}/push-count"\n'
            'n=$(cat "$COUNT_FILE" 2>/dev/null || echo 0)\n'
            'echo $(( n + 1 )) > "$COUNT_FILE"\n'
            + inject
            + f'if (( n < {times} )); then echo "rejected by test hook" >&2; exit 1; fi\n'
            "exit 0\n"
        )
        hook.chmod(0o755)

    def test_forced_push_rejection_refetches_and_preserves_concurrent_row(self, remote_and_clone):
        remote, clone = remote_and_clone
        concurrent = {"record_type": RTYPE, "github_issue_number": 3, "total_steps": 2}
        self._install_hook(remote, times=1, inject_row=concurrent)
        new = {"record_type": RTYPE, "github_issue_number": 1, "total_steps": 9}

        res = _run(clone, _line(new), issue=1, retries=1)

        assert res.returncode == 0, res.stderr
        assert "retrying (attempt 1)" in res.stderr
        rows = _ledger_rows(remote)
        assert concurrent in rows, "row landed by the concurrent writer was lost"
        assert [r for r in rows if r["record_type"] == RTYPE and r["github_issue_number"] == 1] == [new]
        assert len(rows) == 4

    def test_fails_closed_when_the_retries_run_out(self, remote_and_clone):
        remote, clone = remote_and_clone
        self._install_hook(remote, times=5)
        before = _ledger_rows(remote)
        new = {"record_type": RTYPE, "github_issue_number": 1, "total_steps": 9}

        res = _run(clone, _line(new), issue=1, retries=1)

        assert res.returncode != 0, "a record that did not land must not report success"
        assert "git push" in res.stderr
        assert _ledger_rows(remote) == before
