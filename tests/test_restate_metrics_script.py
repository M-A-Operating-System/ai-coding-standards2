"""Tests for scripts/restate-metrics.sh (issue #830).

Covers acceptance criteria from the issue and
docs/features/metrics.md scenarios for restate-metrics.sh:

  AC1  (order: PDD then week then day)      -> TestHappyPath.test_step_order
  AC2  (no-args defaults)                   -> TestHappyPath.test_no_args_uses_earliest_step_record
  AC3a (--skip-pdd)                         -> TestFlags.test_skip_pdd
  AC3b (--dry-run)                          -> TestFlags.test_dry_run_forwarded
  AC3c (--periods)                          -> TestFlags.test_periods_week_only
  AC4  (invalid args exit before ledger)    -> TestArgValidation.*
  AC5  (window splitting + failure stops)   -> TestWindowSplitting.*
  AC6  (rows outside range untouched)       -> TestRangeIsolation.*
  AC7  (submodule path resolution)          -> TestSubmoduleLayout.*
  AC8  (missing env / branch)              -> TestEnvValidation.*
  AC9  (exactly one AI_AGILE_STATUS line)   -> TestStatusLine.*
"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).parent.parent
RESTATE_SCRIPT = REPO_ROOT / "scripts" / "restate-metrics.sh"
AGG_SCRIPT = REPO_ROOT / "scripts" / "aggregate-metrics.sh"
REPLACE_SCRIPT = REPO_ROOT / "scripts" / "replace-metrics-record.sh"
LIB_DIR = REPO_ROOT / "scripts" / "lib"

BRANCH = "ai-agile/metrics"
RECORDS = "records.jsonl"


# ---------------------------------------------------------------------------
# Git helpers
# ---------------------------------------------------------------------------

def _git(*args, cwd, check=True):
    return subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
        cwd=str(cwd), capture_output=True, text=True, check=check,
    )


def _seed_ledger(remote, clone, content):
    """Write content to records.jsonl on the metrics branch via git plumbing."""
    _git("fetch", "origin", BRANCH, cwd=clone)
    parent_sha = subprocess.run(
        ["git", "rev-parse", f"origin/{BRANCH}"],
        cwd=str(clone), capture_output=True, text=True, check=True,
    ).stdout.strip()

    blob_sha = subprocess.run(
        ["git", "hash-object", "-w", "--stdin"],
        input=content, cwd=str(clone), capture_output=True, text=True, check=True,
    ).stdout.strip()

    index_file = str(remote.parent / "seed_index")
    env_extra = {
        "GIT_INDEX_FILE": index_file,
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
    }
    base_env = dict(os.environ)
    base_env.update(env_extra)

    subprocess.run(["git", "read-tree", parent_sha], cwd=str(clone), env=base_env, check=True, capture_output=True)
    subprocess.run(
        ["git", "update-index", "--add", "--cacheinfo", f"100644,{blob_sha},{RECORDS}"],
        cwd=str(clone), env=base_env, check=True, capture_output=True,
    )
    tree_sha = subprocess.run(
        ["git", "write-tree"], cwd=str(clone), env=base_env,
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    commit_sha = subprocess.run(
        ["git", "commit-tree", tree_sha, "-p", parent_sha, "-m", "seed-ledger"],
        cwd=str(clone), env=base_env, check=True, capture_output=True, text=True,
    ).stdout.strip()
    subprocess.run(
        ["git", "push", "origin", f"{commit_sha}:refs/heads/{BRANCH}"],
        cwd=str(clone), check=True, capture_output=True,
    )
    Path(index_file).unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# Fake sub-script content
# ---------------------------------------------------------------------------

# Fake aggregate-metrics.sh: logs argv to calls.log, exits 0, emits complete.
# Set FAKE_AGG_EXIT_CODE=1 and FAKE_AGG_FAIL_WINDOW=FROM..TO to fail a specific window.
_FAKE_AGG = """\
#!/usr/bin/env bash
set -euo pipefail
LOG="${FAKE_AGG_LOG:-/dev/null}"
printf '%s\\n' "$*" >> "$LOG"
if [[ -n "${FAKE_AGG_NO_OUTPUT:-}" ]]; then
    exit 0
fi
# Check whether this window should fail
FAIL_WINDOW="${FAKE_AGG_FAIL_WINDOW:-}"
FROM_ARG=""
TO_ARG=""
while [[ $# -gt 0 ]]; do
    case "$1" in
        --from) FROM_ARG="$2"; shift ;;
        --from=*) FROM_ARG="${1#--from=}" ;;
        --to) TO_ARG="$2"; shift ;;
        --to=*) TO_ARG="${1#--to=}" ;;
    esac
    shift
done
if [[ -n "$FAIL_WINDOW" && "${FROM_ARG}..${TO_ARG}" == "$FAIL_WINDOW" ]]; then
    echo "fake-agg: simulated failure for window ${FROM_ARG}..${TO_ARG}" >&2
    echo "AI_AGILE_STATUS: blocked"
    exit 1
fi
echo "AI_AGILE_STATUS: complete"
if [[ -n "${FAKE_AGG_COMPLETE_THEN_FAIL:-}" ]]; then
    exit 3
fi
"""

# Fake calculate_pdd_measurements.py: logs argv to calls.log, exits 0.
# Set FAKE_PDD_BLOCKED=1 to simulate a failure.
_FAKE_PDD = """\
#!/usr/bin/env python3
import os, sys
log = os.environ.get("FAKE_PDD_LOG", "/dev/null")
with open(log, "a") as fh:
    fh.write(" ".join(sys.argv[1:]) + "\\n")
if os.environ.get("FAKE_PDD_BLOCKED", "") == "1":
    print("AI_AGILE_STATUS: blocked")
    sys.exit(1)
print("AI_AGILE_STATUS: complete")
if os.environ.get("FAKE_PDD_COMPLETE_THEN_FAIL", ""):
    sys.exit(3)
"""

# Fake github-identity.sh: a no-op sourced script.
_FAKE_IDENTITY = """\
# stub
"""


# ---------------------------------------------------------------------------
# Shared fixture
# ---------------------------------------------------------------------------

@pytest.fixture
def env(tmp_path):
    """Minimal repo layout with a metrics branch and fake sub-scripts.

    Layout:
      {root}/scripts/restate-metrics.sh   (the script under test)
      {root}/scripts/aggregate-metrics.sh (fake)
      {root}/scripts/lib/github-identity.sh (stub)
      {root}/pipeline/calculate_pdd_measurements.py (fake)
    Plus a bare remote and a clone pointing at it.
    """
    scripts_dir = tmp_path / "scripts"
    pipeline_dir = tmp_path / "pipeline"
    lib_dir = scripts_dir / "lib"
    scripts_dir.mkdir()
    pipeline_dir.mkdir()
    lib_dir.mkdir()

    shutil.copy(RESTATE_SCRIPT, scripts_dir / "restate-metrics.sh")
    (scripts_dir / "aggregate-metrics.sh").write_text(_FAKE_AGG)
    (scripts_dir / "aggregate-metrics.sh").chmod(0o755)
    (lib_dir / "github-identity.sh").write_text(_FAKE_IDENTITY)
    (pipeline_dir / "calculate_pdd_measurements.py").write_text(_FAKE_PDD)

    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-q", "-b", "main", str(remote)], check=True)
    seed = tmp_path / "seed"
    seed.mkdir()
    _git("init", "-q", "-b", "main", cwd=seed)
    (seed / "README.md").write_text("seed\n")
    _git("add", "README.md", cwd=seed)
    _git("commit", "-qm", "seed", cwd=seed)
    _git("push", "-q", str(remote), f"main:refs/heads/{BRANCH}", cwd=seed)
    _git("push", "-q", str(remote), "main:refs/heads/main", cwd=seed)

    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(remote), str(clone)], check=True)
    _git("config", "user.email", "t@t", cwd=clone)
    _git("config", "user.name", "t", cwd=clone)

    return {
        "remote": remote,
        "clone": clone,
        "tmp": tmp_path,
        "scripts_dir": scripts_dir,
        "pipeline_dir": pipeline_dir,
    }


def _base_env(env, extra=None):
    """Minimal shell environment for running restate-metrics.sh."""
    e = {
        "PATH": os.environ["PATH"],
        "HOME": os.environ.get("HOME", str(env["clone"])),
        "GH_TOKEN": "fake-token",
        "REPO": "owner/repo",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t",
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@t",
    }
    if extra:
        e.update(extra)
    return e


def _run(env, args=(), extra_env=None):
    """Run restate-metrics.sh with given args from the clone directory."""
    script = env["scripts_dir"] / "restate-metrics.sh"
    return subprocess.run(
        ["bash", str(script), *args],
        env=_base_env(env, extra_env),
        cwd=str(env["clone"]),
        capture_output=True,
        text=True,
    )


def _step_record(ts_start, ts_end="2026-01-01T23:59:59Z"):
    return json.dumps({
        "agent_id": "03_execute/coder",
        "timestamp_start": ts_start,
        "timestamp_end": ts_end,
    }, separators=(",", ":"))


# ---------------------------------------------------------------------------
# Argument validation (AC4): exit non-zero before touching ledger
# ---------------------------------------------------------------------------

class TestArgValidation:
    def test_unknown_flag_exits_nonzero(self, env):
        res = _run(env, ["--unknown"])
        assert res.returncode != 0

    def test_from_after_to_exits_nonzero(self, env):
        res = _run(env, ["--from", "2026-02-01", "--to", "2026-01-01"])
        assert res.returncode != 0
        assert "after" in res.stderr.lower() or "ERROR" in res.stderr

    def test_future_from_date_exits_nonzero(self, env):
        res = _run(env, ["--from", "2099-01-01", "--to", "2099-06-01"])
        assert res.returncode != 0

    def test_future_to_date_exits_nonzero(self, env):
        res = _run(env, ["--from", "2025-01-01", "--to", "2099-06-01"])
        assert res.returncode != 0

    def test_unparseable_from_date_exits_nonzero(self, env):
        res = _run(env, ["--from", "not-a-date", "--to", "2026-01-31"])
        assert res.returncode != 0

    def test_unparseable_to_date_exits_nonzero(self, env):
        res = _run(env, ["--from", "2026-01-01", "--to", "not-a-date"])
        assert res.returncode != 0

    def test_unknown_period_exits_nonzero(self, env):
        res = _run(env, ["--from", "2026-01-01", "--to", "2026-01-31", "--periods", "month"])
        assert res.returncode != 0

    def test_invalid_args_do_not_trigger_pdd_or_aggregate(self, env):
        log = env["tmp"] / "calls.log"
        res = _run(env, ["--from", "2026-02-01", "--to", "2026-01-01"],
                   {"FAKE_AGG_LOG": str(log), "FAKE_PDD_LOG": str(log)})
        assert res.returncode != 0
        # Neither sub-script should have been called
        assert not log.exists() or log.read_text() == ""


# ---------------------------------------------------------------------------
# Environment validation (AC8)
# ---------------------------------------------------------------------------

class TestEnvValidation:
    def test_missing_repo_exits_nonzero(self, env):
        e = _base_env(env)
        del e["REPO"]
        res = subprocess.run(
            ["bash", str(env["scripts_dir"] / "restate-metrics.sh"),
             "--from", "2026-01-01", "--to", "2026-01-31"],
            env=e, cwd=str(env["clone"]), capture_output=True, text=True,
        )
        assert res.returncode != 0
        assert "REPO" in res.stderr

    def test_missing_token_exits_nonzero(self, env):
        e = _base_env(env)
        del e["GH_TOKEN"]
        # Also clear GITHUB_TOKEN in case it leaks from the outer env
        e.pop("GITHUB_TOKEN", None)
        res = subprocess.run(
            ["bash", str(env["scripts_dir"] / "restate-metrics.sh"),
             "--from", "2026-01-01", "--to", "2026-01-31"],
            env=e, cwd=str(env["clone"]), capture_output=True, text=True,
        )
        assert res.returncode != 0
        assert "token" in res.stderr.lower() or "GH_TOKEN" in res.stderr or "GITHUB_TOKEN" in res.stderr

    def test_missing_metrics_branch_exits_nonzero(self, env):
        # Remove the metrics branch from the remote
        subprocess.run(
            ["git", "push", str(env["remote"]), "--delete", BRANCH],
            cwd=str(env["clone"]), capture_output=True,
        )
        res = _run(env, ["--from", "2026-01-01", "--to", "2026-01-31"])
        assert res.returncode != 0
        assert "metrics branch" in res.stderr.lower() or BRANCH in res.stderr


# ---------------------------------------------------------------------------
# Happy path (AC1, AC2, AC3)
# ---------------------------------------------------------------------------

class TestHappyPath:
    def test_step_order(self, env):
        """PDD runs before aggregate steps (AC1)."""
        log = env["tmp"] / "calls.log"
        pdd_log = env["tmp"] / "pdd.log"
        agg_log = env["tmp"] / "agg.log"
        res = _run(env, ["--from", "2026-01-01", "--to", "2026-01-31"],
                   {"FAKE_AGG_LOG": str(agg_log), "FAKE_PDD_LOG": str(pdd_log)})
        assert res.returncode == 0, res.stderr + res.stdout
        assert "AI_AGILE_STATUS: complete" in res.stdout

        pdd_lines = pdd_log.read_text().strip().splitlines() if pdd_log.exists() else []
        agg_lines = agg_log.read_text().strip().splitlines() if agg_log.exists() else []
        # PDD called once; aggregate called twice (week + day)
        assert len(pdd_lines) == 1, pdd_lines
        assert len(agg_lines) == 2, agg_lines
        # Week before day
        assert "--period week" in agg_lines[0]
        assert "--period day" in agg_lines[1]

    def test_complete_status_and_exit_zero(self, env):
        res = _run(env, ["--from", "2026-01-01", "--to", "2026-01-31"])
        assert res.returncode == 0
        assert "AI_AGILE_STATUS: complete" in res.stdout

    def test_no_args_uses_earliest_step_record(self, env):
        """Default --from is the earliest step record date (AC2)."""
        earliest = "2026-02-15T10:00:00Z"
        ledger_content = (
            _step_record(earliest, "2026-02-15T10:05:00Z") + "\n" +
            _step_record("2026-03-01T08:00:00Z", "2026-03-01T08:05:00Z") + "\n"
        )
        _seed_ledger(env["remote"], env["clone"], ledger_content)

        pdd_log = env["tmp"] / "pdd.log"
        agg_log = env["tmp"] / "agg.log"
        res = _run(env, [], {"FAKE_AGG_LOG": str(agg_log), "FAKE_PDD_LOG": str(pdd_log)})
        assert res.returncode == 0, res.stderr + res.stdout

        pdd_args = pdd_log.read_text().strip()
        # --from should be the earliest step record date
        assert "2026-02-15" in pdd_args, pdd_args

        agg_args = agg_log.read_text().strip()
        assert "2026-02-15" in agg_args, agg_args


# ---------------------------------------------------------------------------
# Flags (AC3)
# ---------------------------------------------------------------------------

class TestFlags:
    def test_skip_pdd(self, env):
        """--skip-pdd omits the PDD step (AC3a)."""
        pdd_log = env["tmp"] / "pdd.log"
        agg_log = env["tmp"] / "agg.log"
        res = _run(env, ["--from", "2026-01-01", "--to", "2026-01-31", "--skip-pdd"],
                   {"FAKE_AGG_LOG": str(agg_log), "FAKE_PDD_LOG": str(pdd_log)})
        assert res.returncode == 0, res.stderr + res.stdout
        # PDD not called
        assert not pdd_log.exists() or pdd_log.read_text().strip() == ""
        # Aggregates still run
        agg_lines = agg_log.read_text().strip().splitlines() if agg_log.exists() else []
        assert len(agg_lines) == 2

    def test_dry_run_forwarded(self, env):
        """--dry-run is forwarded to both PDD and aggregate sub-scripts (AC3b)."""
        pdd_log = env["tmp"] / "pdd.log"
        agg_log = env["tmp"] / "agg.log"
        res = _run(env, ["--from", "2026-01-01", "--to", "2026-01-31", "--dry-run"],
                   {"FAKE_AGG_LOG": str(agg_log), "FAKE_PDD_LOG": str(pdd_log)})
        assert res.returncode == 0, res.stderr + res.stdout

        pdd_args = pdd_log.read_text().strip()
        assert "--dry-run" in pdd_args, pdd_args

        agg_lines = agg_log.read_text().strip().splitlines()
        for line in agg_lines:
            assert "--dry-run" in line, line

    def test_periods_week_only(self, env):
        """--periods week only runs the weekly aggregate step (AC3c)."""
        pdd_log = env["tmp"] / "pdd.log"
        agg_log = env["tmp"] / "agg.log"
        res = _run(env, ["--from", "2026-01-01", "--to", "2026-01-31", "--periods", "week"],
                   {"FAKE_AGG_LOG": str(agg_log), "FAKE_PDD_LOG": str(pdd_log)})
        assert res.returncode == 0, res.stderr + res.stdout

        agg_lines = agg_log.read_text().strip().splitlines() if agg_log.exists() else []
        assert len(agg_lines) == 1, agg_lines
        assert "--period week" in agg_lines[0]

    def test_periods_day_only(self, env):
        """--periods day only runs the daily aggregate step."""
        agg_log = env["tmp"] / "agg.log"
        res = _run(env, ["--from", "2026-01-01", "--to", "2026-01-31", "--periods", "day"],
                   {"FAKE_AGG_LOG": str(agg_log)})
        assert res.returncode == 0, res.stderr + res.stdout

        agg_lines = agg_log.read_text().strip().splitlines() if agg_log.exists() else []
        assert len(agg_lines) == 1, agg_lines
        assert "--period day" in agg_lines[0]


# ---------------------------------------------------------------------------
# Window splitting (AC5)
# ---------------------------------------------------------------------------

class TestWindowSplitting:
    def test_range_wider_than_52_weeks_is_split(self, env):
        """A range exceeding 52 weeks produces multiple aggregate windows (AC5)."""
        agg_log = env["tmp"] / "agg.log"
        # 53 weeks = 371 days (more than 52 weeks * 7 = 364 days)
        res = _run(env, [
            "--from", "2024-01-01", "--to", "2024-12-31",
            "--periods", "week", "--skip-pdd",
        ], {"FAKE_AGG_LOG": str(agg_log)})
        assert res.returncode == 0, res.stderr + res.stdout

        agg_lines = agg_log.read_text().strip().splitlines()
        # 2024-01-01 to 2024-12-31 is 366 days > 364-day window, so at least 2 windows
        assert len(agg_lines) >= 2, agg_lines
        # Windows are consecutive and non-overlapping
        # Check that the first window's --from is 2024-01-01
        assert "2024-01-01" in agg_lines[0], agg_lines[0]

    def test_window_failure_stops_run_and_names_window(self, env):
        """A failure in a window stops the run and names the failing window (AC5)."""
        agg_log = env["tmp"] / "agg.log"
        # 2024-01-01 to 2024-12-31: at least 2 windows for weekly
        # Fail the second window (which starts 364 days after 2024-01-01 = 2024-12-30)
        # First window: 2024-01-01 to 2024-12-29 (364 days); second: 2024-12-30 to 2024-12-31
        res = _run(env, [
            "--from", "2024-01-01", "--to", "2024-12-31",
            "--periods", "week", "--skip-pdd",
        ], {
            "FAKE_AGG_LOG": str(agg_log),
            "FAKE_AGG_FAIL_WINDOW": "2024-12-30..2024-12-31",
        })
        assert res.returncode != 0
        assert "AI_AGILE_STATUS: blocked" in res.stdout

    def test_failed_window_stops_before_later_windows(self, env):
        """When a window fails, later windows are not attempted (AC5)."""
        agg_log = env["tmp"] / "agg.log"
        # Fail the first window
        res = _run(env, [
            "--from", "2024-01-01", "--to", "2024-12-31",
            "--periods", "week", "--skip-pdd",
        ], {
            "FAKE_AGG_LOG": str(agg_log),
            "FAKE_AGG_FAIL_WINDOW": "2024-01-01..2024-12-29",
        })
        assert res.returncode != 0

        agg_lines = agg_log.read_text().strip().splitlines() if agg_log.exists() else []
        # Only the first (failed) window was attempted
        assert len(agg_lines) == 1, agg_lines


# ---------------------------------------------------------------------------
# AI_AGILE_STATUS output (AC9)
# ---------------------------------------------------------------------------

class TestStatusLine:
    def test_exactly_one_status_complete(self, env):
        """A fully successful run emits exactly one AI_AGILE_STATUS: complete (AC9)."""
        res = _run(env, ["--from", "2026-01-01", "--to", "2026-01-31"])
        assert res.returncode == 0
        status_lines = [l for l in res.stdout.splitlines() if l.startswith("AI_AGILE_STATUS:")]
        assert len(status_lines) == 1, status_lines
        assert status_lines[0] == "AI_AGILE_STATUS: complete"

    def test_exactly_one_status_blocked_on_pdd_failure(self, env):
        """A PDD step failure emits exactly one AI_AGILE_STATUS: blocked (AC9)."""
        res = _run(env, ["--from", "2026-01-01", "--to", "2026-01-31"],
                   {"FAKE_PDD_BLOCKED": "1"})
        assert res.returncode != 0
        status_lines = [l for l in res.stdout.splitlines() if l.startswith("AI_AGILE_STATUS:")]
        assert len(status_lines) == 1, status_lines
        assert status_lines[0] == "AI_AGILE_STATUS: blocked"

    def test_exactly_one_status_blocked_on_aggregate_failure(self, env):
        """An aggregate step failure emits exactly one AI_AGILE_STATUS: blocked (AC9)."""
        res = _run(env, [
            "--from", "2026-01-01", "--to", "2026-01-31", "--skip-pdd",
        ], {"FAKE_AGG_FAIL_WINDOW": "2026-01-01..2026-01-31"})
        assert res.returncode != 0
        status_lines = [l for l in res.stdout.splitlines() if l.startswith("AI_AGILE_STATUS:")]
        assert len(status_lines) == 1, status_lines
        assert status_lines[0] == "AI_AGILE_STATUS: blocked"


# ---------------------------------------------------------------------------
# Submodule layout / path resolution (AC7)
# ---------------------------------------------------------------------------

class TestSubmoduleLayout:
    def test_script_finds_siblings_via_script_dir_not_ai_agile_root(self, tmp_path):
        """When AI_AGILE_ROOT points to a consuming repo root, the script still
        finds sibling scripts relative to its own location (AC7)."""
        # Submodule layout:
        #   consuming/              <- AI_AGILE_ROOT points here
        #   consuming/ai-coding-standards2/scripts/restate-metrics.sh
        #   consuming/ai-coding-standards2/pipeline/calculate_pdd_measurements.py
        consuming = tmp_path / "consuming"
        submod = consuming / "ai-coding-standards2"
        scripts_dir = submod / "scripts"
        pipeline_dir = submod / "pipeline"
        lib_dir = scripts_dir / "lib"
        for d in [consuming, scripts_dir, pipeline_dir, lib_dir]:
            d.mkdir(parents=True)

        shutil.copy(RESTATE_SCRIPT, scripts_dir / "restate-metrics.sh")
        (scripts_dir / "aggregate-metrics.sh").write_text(_FAKE_AGG)
        (scripts_dir / "aggregate-metrics.sh").chmod(0o755)
        (lib_dir / "github-identity.sh").write_text(_FAKE_IDENTITY)
        (pipeline_dir / "calculate_pdd_measurements.py").write_text(_FAKE_PDD)

        # Set up a bare remote + clone with the metrics branch
        remote = tmp_path / "remote.git"
        subprocess.run(["git", "init", "--bare", "-q", "-b", "main", str(remote)], check=True)
        seed = tmp_path / "seed"
        seed.mkdir()
        _git("init", "-q", "-b", "main", cwd=seed)
        (seed / "README.md").write_text("seed\n")
        _git("add", "README.md", cwd=seed)
        _git("commit", "-qm", "seed", cwd=seed)
        _git("push", "-q", str(remote), f"main:refs/heads/{BRANCH}", cwd=seed)
        _git("push", "-q", str(remote), "main:refs/heads/main", cwd=seed)

        clone = tmp_path / "clone"
        subprocess.run(["git", "clone", "-q", str(remote), str(clone)], check=True)
        _git("config", "user.email", "t@t", cwd=clone)
        _git("config", "user.name", "t", cwd=clone)

        script_env = {
            "PATH": os.environ["PATH"],
            "HOME": os.environ.get("HOME", str(clone)),
            "GH_TOKEN": "fake-token",
            "REPO": "owner/repo",
            # AI_AGILE_ROOT points to the consuming repo root, NOT the submodule
            "AI_AGILE_ROOT": str(consuming),
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
        }
        res = subprocess.run(
            ["bash", str(scripts_dir / "restate-metrics.sh"),
             "--from", "2026-01-01", "--to", "2026-01-31"],
            env=script_env, cwd=str(clone),
            capture_output=True, text=True,
        )
        assert res.returncode == 0, res.stderr + res.stdout
        assert "AI_AGILE_STATUS: complete" in res.stdout

    def test_no_dotdot_path_tokens_in_script(self):
        """Script contains no literal .. path-segment tokens (path resolution check)."""
        content = RESTATE_SCRIPT.read_text()
        lines = content.splitlines()
        for lineno, line in enumerate(lines, 1):
            # Exclude comments
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            # Check for ../  pattern that isn't inside a string comment
            import re
            if re.search(r'(?<!\.)\.\./', line) or re.search(r'/\.\.([ "$]|$)', line):
                pytest.fail(f"Line {lineno}: contains literal .. path token: {line!r}")

    def test_no_ai_agile_root_in_script(self):
        """Script does not use AI_AGILE_ROOT for path resolution."""
        content = RESTATE_SCRIPT.read_text()
        lines = content.splitlines()
        for lineno, line in enumerate(lines, 1):
            stripped = line.strip()
            if stripped.startswith("#"):
                continue
            # Only error if AI_AGILE_ROOT appears in a path-building context
            # (not in a comment or echo message)
            if "AI_AGILE_ROOT" in line and not stripped.startswith("echo") and not stripped.startswith("printf"):
                pytest.fail(f"Line {lineno}: uses AI_AGILE_ROOT: {line!r}")


# ---------------------------------------------------------------------------
# Review findings on #830
# ---------------------------------------------------------------------------
class TestExitCodeIsNeverMasked:
    """A step that prints "complete" but exits non-zero is a failure."""

    def test_aggregate_complete_then_nonzero_exit_is_blocked(self, env):
        res = _run(env, ["--from", "2026-09-14", "--to", "2026-09-20",
                         "--periods", "week", "--skip-pdd"],
                   {"FAKE_AGG_COMPLETE_THEN_FAIL": "1"})
        assert res.returncode != 0
        assert res.stdout.count("AI_AGILE_STATUS:") == 1
        assert "AI_AGILE_STATUS: blocked" in res.stdout
        assert "AI_AGILE_STATUS: complete" not in res.stdout

    def test_pdd_complete_then_nonzero_exit_is_blocked(self, env):
        res = _run(env, ["--from", "2026-09-14", "--to", "2026-09-20",
                         "--periods", "week"],
                   {"FAKE_PDD_COMPLETE_THEN_FAIL": "1"})
        assert res.returncode != 0
        assert "AI_AGILE_STATUS: blocked" in res.stdout
        assert "AI_AGILE_STATUS: complete" not in res.stdout


class TestEqualsFormEmptyValues:
    @pytest.mark.parametrize("flag", ["--from=", "--to=", "--periods="])
    def test_empty_equals_form_exits_nonzero_with_a_clear_message(self, env, flag):
        res = _run(env, [flag])
        assert res.returncode != 0
        assert f"{flag.rstrip('=')} requires an argument" in res.stderr


class TestEveryWindowIsAcceptedByTheRealAggregator:
    """Mid-week starts used to produce 364-day weekly windows that touch 53 weekly
    buckets, which the aggregator rightly rejects."""

    @pytest.mark.parametrize("offset", range(7))
    @pytest.mark.parametrize("period", ["week", "day"])
    def test_windows_fit_the_walk_limit_and_cover_the_range(self, env, offset, period):
        from datetime import date, timedelta
        start = date(2023, 1, 2) + timedelta(days=offset)    # Monday + offset
        end = start + timedelta(days=1100)
        agg_log = env["tmp"] / "agg.log"
        res = _run(env, ["--from", start.isoformat(), "--to", end.isoformat(),
                         "--periods", period, "--skip-pdd"],
                   {"FAKE_AGG_LOG": str(agg_log)})
        assert res.returncode == 0, res.stderr + res.stdout

        windows = []
        for line in agg_log.read_text().strip().splitlines():
            words = line.split()
            windows.append((words[words.index("--from") + 1], words[words.index("--to") + 1]))
        assert windows[0][0] == start.isoformat()
        assert windows[-1][1] == end.isoformat()
        for (_, prev_to), (next_from, _) in zip(windows, windows[1:]):
            assert date.fromisoformat(next_from) == date.fromisoformat(prev_to) + timedelta(days=1)

        aggregator = REPO_ROOT / "pipeline" / "metrics_aggregator.py"
        for win_from, win_to in windows:
            check = subprocess.run(
                [sys.executable, "-I", str(aggregator), "--period", period,
                 "--from", win_from, "--to", win_to,
                 "--now", "2031-01-01T00:00:00Z", "--list-buckets"],
                capture_output=True, text=True,
            )
            assert check.returncode == 0, (win_from, win_to, check.stderr)


# ---------------------------------------------------------------------------
# AC6: rows outside the range, and every step record, are untouched. This runs
# the REAL restate, aggregate, replace and aggregator scripts against a fixture
# ledger (only the `gh` CLI is stubbed, to return no issues).
# ---------------------------------------------------------------------------
WEEK_IN_START, WEEK_IN_END = "2026-09-14T00:00:00Z", "2026-09-20T23:59:59Z"
WEEK_OUT_START, WEEK_OUT_END = "2026-09-21T00:00:00Z", "2026-09-27T23:59:59Z"


def _step(agent, issue, ts):
    return json.dumps({
        "agent_id": agent, "github_issue_number": issue,
        "timestamp_start": ts, "timestamp_end": ts,
        "total_cost_usd": 1.0, "input_tokens": 10, "output_tokens": 5,
        "duration_ms": 1000, "classification": "enhancement",
    }, separators=(",", ":"))


def _derived(start, end, **extra):
    row = {"agent_id": "metrics-aggregator", "period": "week",
           "timestamp_start": start, "timestamp_end": end}
    row.update(extra)
    return json.dumps(row, separators=(",", ":"))


@pytest.fixture
def real_env(tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    for name in ("restate-metrics.sh", "aggregate-metrics.sh", "replace-metrics-record.sh"):
        shutil.copy(REPO_ROOT / "scripts" / name, scripts / name)
    shutil.copytree(LIB_DIR, scripts / "lib")
    shutil.copytree(REPO_ROOT / "pipeline", tmp_path / "pipeline",
                    ignore=shutil.ignore_patterns("__pycache__"))
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text("#!/usr/bin/env bash\nexit 0\n")      # no issues
    gh.chmod(0o755)

    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-q", "-b", "main", str(remote)], check=True)
    seed = tmp_path / "seed"
    seed.mkdir()
    _git("init", "-q", "-b", "main", cwd=seed)
    (seed / "README.md").write_text("seed\n")
    _git("add", "README.md", cwd=seed)
    _git("commit", "-qm", "seed", cwd=seed)
    _git("push", "-q", str(remote), f"main:refs/heads/{BRANCH}", cwd=seed)
    _git("push", "-q", str(remote), "main:refs/heads/main", cwd=seed)
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(remote), str(clone)], check=True)
    _git("config", "user.email", "t@t", cwd=clone)
    _git("config", "user.name", "t", cwd=clone)
    return {"remote": remote, "clone": clone, "tmp": tmp_path, "scripts": scripts, "bin": bin_dir}


def _ledger_lines(remote):
    out = subprocess.run(["git", "show", f"{BRANCH}:{RECORDS}"], cwd=str(remote),
                         capture_output=True, text=True, check=True).stdout
    return out.splitlines()


class TestRangeIsolation:
    def test_rows_outside_the_range_and_all_step_records_are_untouched(self, real_env):
        step_in = _step("03_execute/coder", 7, "2026-09-15T10:00:00Z")
        step_out = _step("03_execute/coder", 8, "2026-09-22T10:00:00Z")
        stale_in = _derived(WEEK_IN_START, WEEK_IN_END, count_issues_worked=999)
        stale_out = _derived(WEEK_OUT_START, WEEK_OUT_END, count_issues_worked=999)
        _seed_ledger(real_env["remote"], real_env["clone"],
                     "\n".join([step_in, step_out, stale_in, stale_out]) + "\n")
        before = _ledger_lines(real_env["remote"])

        run_env = {
            "PATH": f"{real_env['bin']}:{os.environ['PATH']}",
            "HOME": os.environ.get("HOME", str(real_env["clone"])),
            "GH_TOKEN": "fake-token", "REPO": "owner/repo",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
        }
        res = subprocess.run(
            ["bash", str(real_env["scripts"] / "restate-metrics.sh"),
             "--from", "2026-09-14", "--to", "2026-09-20",
             "--periods", "week", "--skip-pdd"],
            env=run_env, cwd=str(real_env["clone"]), capture_output=True, text=True,
        )
        assert res.returncode == 0, res.stderr + res.stdout
        assert "AI_AGILE_STATUS: complete" in res.stdout

        after = _ledger_lines(real_env["remote"])
        # Every step record is byte-identical.
        steps_before = [l for l in before if '"period"' not in l]
        steps_after = [l for l in after if '"period"' not in l]
        assert steps_after == steps_before
        # The out-of-range derived row is byte-identical.
        assert stale_out in after
        # The in-range derived row was replaced: the stale value is gone, and
        # exactly one blended row exists for that bucket.
        assert stale_in not in after
        in_range = [l for l in after
                    if f'"timestamp_start":"{WEEK_IN_START}"' in l and '"period":"week"' in l
                    and '"agent_id":"metrics-aggregator"' in l]
        assert len(in_range) == 1, in_range
        assert json.loads(in_range[0])["count_issues_worked"] == 1


# ---------------------------------------------------------------------------
# Hotfix #833: review findings on restate-metrics.sh
# ---------------------------------------------------------------------------
class TestDatesAreValidatedBeforeAnyRemoteOperation:
    """Invalid explicit dates must fail with the date error even when origin is
    unreachable: proof that no git remote operation ran first."""

    @pytest.mark.parametrize("args,expected", [
        (["--from", "2026-09-20", "--to", "2026-09-14"], "is after --to"),
        (["--from", "not-a-date", "--to", "2026-09-14"], "unparseable --from"),
        (["--from", "2026-09-14", "--to", "garbage"], "unparseable --to"),
        (["--from", "2999-01-01", "--to", "2999-01-02"], "must be in the past"),
        (["--to", "2999-01-02"], "must be in the past"),
    ])
    def test_invalid_dates_fail_before_git_remote_operations(self, env, args, expected):
        _git("remote", "set-url", "origin", str(env["tmp"] / "no-such-remote.git"), cwd=env["clone"])
        res = _run(env, args)
        assert res.returncode != 0
        assert expected in res.stderr, res.stderr
        assert "metrics branch" not in res.stderr
        assert "AI_AGILE_STATUS:" not in res.stdout


class TestWindowSplitFailureFailsClosed:
    def test_a_failed_split_blocks_and_runs_no_aggregate_step(self, env):
        shim_dir = env["tmp"] / "shim"
        shim_dir.mkdir()
        real_python = shutil.which("python3")
        shim = shim_dir / "python3"
        # Fail only the window-splitting snippet; delegate everything else.
        shim.write_text(
            "#!/usr/bin/env bash\n"
            'for a in "$@"; do\n'
            '  if [[ "$a" == *"first_monday"* ]]; then exit 1; fi\n'
            "done\n"
            f'exec "{real_python}" "$@"\n'
        )
        shim.chmod(0o755)
        agg_log = env["tmp"] / "agg.log"
        res = _run(env, ["--from", "2026-09-14", "--to", "2026-09-27",
                         "--periods", "week", "--skip-pdd"],
                   {"FAKE_AGG_LOG": str(agg_log),
                    "PATH": f"{shim_dir}:{os.environ['PATH']}"})
        assert res.returncode != 0
        assert "could not compute week windows" in res.stderr
        assert "AI_AGILE_STATUS: blocked" in res.stdout
        assert "AI_AGILE_STATUS: complete" not in res.stdout
        assert not agg_log.exists() or agg_log.read_text().strip() == ""


class TestSilentStepProducesNoBlankLine:
    def test_no_blank_line_when_a_step_prints_nothing(self, env):
        res = _run(env, ["--from", "2026-09-14", "--to", "2026-09-20",
                         "--periods", "week", "--skip-pdd"],
                   {"FAKE_AGG_NO_OUTPUT": "1"})
        # A silent step has no status line, so the run fails closed ...
        assert res.returncode != 0
        assert "AI_AGILE_STATUS: blocked" in res.stdout
        # ... and must not emit a stray empty line.
        assert "\n\n" not in res.stdout, repr(res.stdout)

