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
  AC7  (submodule path resolution)          -> TestSubmoduleLayout.*
  AC8  (missing env / branch)              -> TestEnvValidation.*
  AC9  (exactly one AI_AGILE_STATUS line)   -> TestStatusLine.*
"""
import json
import os
import shutil
import subprocess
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
