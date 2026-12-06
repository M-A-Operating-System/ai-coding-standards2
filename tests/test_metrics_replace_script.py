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


# ---------------------------------------------------------------------------
# Aggregate mode (issue #817)
# ---------------------------------------------------------------------------

PERIOD = "week"
AGG_START1 = "2026-09-14T00:00:00Z"
AGG_END1   = "2026-09-20T23:59:59Z"
AGG_START2 = "2026-09-21T00:00:00Z"
AGG_END2   = "2026-09-27T23:59:59Z"


def _agg_key(period, ts_start):
    return json.dumps([{"period": period, "timestamp_start": ts_start}])


def _run_agg_replace(clone, record_lines, agg_keys_json, *, retries=0):
    record_file = clone.parent / "agg_record.jsonl"
    record_file.write_text(record_lines)
    env = {
        "PATH": os.environ["PATH"],
        "HOME": os.environ.get("HOME", str(clone)),
        "AI_AGILE_METRICS_BRANCH": BRANCH,
        "AI_AGILE_METRICS_FILE": RECORDS,
        "AI_AGILE_METRICS_COMMIT_MESSAGE": "metrics: aggregate replace",
        "AI_AGILE_METRICS_AGGREGATE_KEYS": agg_keys_json,
        "AI_AGILE_METRICS_RETRIES": str(retries),
    }
    return subprocess.run(
        ["bash", str(SCRIPT), str(record_file)],
        env=env, cwd=str(clone), capture_output=True, text=True,
    )


@pytest.fixture
def agg_remote_and_clone(tmp_path):
    """Bare remote with an existing ledger containing step and aggregate rows."""
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-q", "-b", "main", str(remote)], check=True)

    seed = tmp_path / "seed"
    seed.mkdir()
    _git("init", "-q", "-b", "main", cwd=seed)
    (seed / RECORDS).write_text(
        _line({"period": PERIOD, "timestamp_start": AGG_START1,
               "timestamp_end": AGG_END1, "agent_id": "metrics-aggregator", "cycle_id": "old1"})
        + _line({"period": PERIOD, "timestamp_start": AGG_START2,
                 "timestamp_end": AGG_END2, "agent_id": "metrics-aggregator", "cycle_id": "old2"})
        + _line({"agent_id": "03_execute/coder", "github_issue_number": 1,
                 "timestamp_start": AGG_START1})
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


class TestAggregateMode:
    """replace-metrics-record.sh aggregate mode (AI_AGILE_METRICS_AGGREGATE_KEYS)."""

    def test_removes_matching_aggregate_rows_and_appends_new(self, agg_remote_and_clone):
        """Removes rows for the given (period, timestamp_start) and appends new rows."""
        remote, clone = agg_remote_and_clone
        new_row = {"period": PERIOD, "timestamp_start": AGG_START1,
                   "timestamp_end": AGG_END1, "agent_id": "metrics-aggregator", "cycle_id": "new1"}

        res = _run_agg_replace(clone, _line(new_row), _agg_key(PERIOD, AGG_START1))

        assert res.returncode == 0, res.stderr
        rows = _ledger_rows(remote)
        agg1_rows = [r for r in rows if r.get("period") == PERIOD and r.get("timestamp_start") == AGG_START1]
        assert agg1_rows == [new_row], "old aggregate row not replaced"
        # AGG_START2 row must be untouched.
        agg2_rows = [r for r in rows if r.get("period") == PERIOD and r.get("timestamp_start") == AGG_START2]
        assert len(agg2_rows) == 1 and agg2_rows[0]["cycle_id"] == "old2"
        # Step record must be preserved.
        assert any(r.get("agent_id") == "03_execute/coder" for r in rows)

    def test_removes_multiple_aggregate_keys_one_call(self, agg_remote_and_clone):
        """Multiple aggregate keys: both old rows replaced in one commit."""
        remote, clone = agg_remote_and_clone
        new1 = {"period": PERIOD, "timestamp_start": AGG_START1,
                 "timestamp_end": AGG_END1, "agent_id": "metrics-aggregator", "cycle_id": "n1"}
        new2 = {"period": PERIOD, "timestamp_start": AGG_START2,
                 "timestamp_end": AGG_END2, "agent_id": "metrics-aggregator", "cycle_id": "n2"}
        agg_keys = json.dumps([
            {"period": PERIOD, "timestamp_start": AGG_START1},
            {"period": PERIOD, "timestamp_start": AGG_START2},
        ])

        res = _run_agg_replace(clone, _line(new1) + _line(new2), agg_keys)

        assert res.returncode == 0, res.stderr
        rows = _ledger_rows(remote)
        starts = {r.get("timestamp_start") for r in rows if r.get("period") == PERIOD}
        assert starts == {AGG_START1, AGG_START2}
        assert all(r["cycle_id"] in ("n1", "n2") for r in rows if r.get("period") == PERIOD)

    def test_empty_record_file_removes_rows(self, agg_remote_and_clone):
        """Empty replacement file: old aggregate rows for the key are removed, nothing added."""
        remote, clone = agg_remote_and_clone

        res = _run_agg_replace(clone, "", _agg_key(PERIOD, AGG_START1))

        assert res.returncode == 0, res.stderr
        rows = _ledger_rows(remote)
        agg1_rows = [r for r in rows if r.get("period") == PERIOD and r.get("timestamp_start") == AGG_START1]
        assert agg1_rows == []
        # AGG_START2 must still be there.
        assert any(r.get("timestamp_start") == AGG_START2 for r in rows)

    def test_pdd_mode_still_works_after_generalisation(self, remote_and_clone):
        """R5: PDD replacement behaviour unchanged after generalisation (issue #817)."""
        remote, clone = remote_and_clone
        new = {"record_type": RTYPE, "github_issue_number": 1, "total_steps": 9}

        res = _run(clone, _line(new), issue=1)

        assert res.returncode == 0, res.stderr
        rows = _ledger_rows(remote)
        assert [r for r in rows if r["record_type"] == RTYPE and r["github_issue_number"] == 1] == [new]
        assert {"record_type": RTYPE, "github_issue_number": 2, "total_steps": 5} in rows
