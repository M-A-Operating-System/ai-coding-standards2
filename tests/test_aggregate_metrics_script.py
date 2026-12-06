"""Tests for scripts/aggregate-metrics.sh replace-path behaviour (issue #817).

Covers the acceptance scenarios from the issue and
docs/features/lifecycle-count-metrics-replace-path-with-date-range-parameters.md:

  R1 (range run single commit)      -> TestRangeRun.test_range_two_buckets_one_commit
  R1 (empty bucket removes rows)    -> TestRangeRun.test_range_empty_bucket_removes_old_rows
  R2 (outside-range rows unchanged) -> TestRangeRun.test_range_leaves_outside_rows_unchanged
  R3a (single commit)               -> TestRangeRun.test_range_two_buckets_one_commit
  R3b (concurrent writer preserved) -> TestRangeRun.test_concurrent_writer_preserved
  R3c (idempotent range)            -> TestRangeRun.test_range_idempotent_no_second_commit
  R4a (dry-run no commit)           -> TestDryRun.test_dry_run_produces_no_commit
  R4b (invalid date exits non-zero) -> TestDateValidation.*
  R5 (PDD behaviour unchanged)      -> tests/test_metrics_replace_script.py
  R6a (scheduled replaces latest)   -> TestScheduledRun.test_scheduled_replaces_latest_bucket
  R6b (scheduled idempotent)        -> TestScheduledRun.test_scheduled_idempotent_no_commit

Previously covered by this file (old append-based design):
  old R1 (two missing -> two commits) -- removed: scheduled run now targets only
    the latest bucket; backfill uses range run (single commit).
  old crash-recovery per-bucket      -- removed: replace path is a single atomic
    commit; partial per-bucket state does not exist.
  split_buckets.py failure           -- removed: split_buckets.py no longer exists.
"""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).parent.parent
AGG_SCRIPT = REPO_ROOT / "scripts" / "aggregate-metrics.sh"
DAILY_SCRIPT = REPO_ROOT / "scripts" / "aggregate-metrics-daily.sh"
APPEND_SCRIPT = REPO_ROOT / "scripts" / "append-metrics-record.sh"
REPLACE_SCRIPT = REPO_ROOT / "scripts" / "replace-metrics-record.sh"
LIB_DIR = REPO_ROOT / "scripts" / "lib"

BRANCH = "ai-agile/metrics"
RECORDS = "records.jsonl"

# Two consecutive weekly buckets: Mon Sep 14 - Sun Sep 20 and Mon Sep 21 - Sun Sep 27, 2026.
BUCKET1_START = "2026-09-14T00:00:00Z"
BUCKET1_END   = "2026-09-20T23:59:59Z"
BUCKET2_START = "2026-09-21T00:00:00Z"
BUCKET2_END   = "2026-09-27T23:59:59Z"
BUCKET3_START = "2026-09-28T00:00:00Z"
BUCKET3_END   = "2026-10-04T23:59:59Z"

# Dates for range-run arguments covering the two buckets above.
# Sep 14 is a Monday, so --from 2026-09-14 --to 2026-09-27 covers BUCKET1 and BUCKET2.
RANGE_FROM = "2026-09-14"
RANGE_TO   = "2026-09-27"
# Single-bucket range.
RANGE1_FROM = "2026-09-14"
RANGE1_TO   = "2026-09-20"

# Fake metrics_aggregator.py.
# --list-buckets: for range mode (--from/--to) returns all unique bucket
#   boundaries from FAKE_AGGREGATOR_RECORDS; for scheduled mode returns only
#   the last (most recent) bucket found in the file.
# Normal call: returns all rows from FAKE_AGGREGATOR_RECORDS unchanged.
_FAKE_AGGREGATOR = """\
#!/usr/bin/env python3
import os, sys, argparse, json
from datetime import date, timedelta

parser = argparse.ArgumentParser()
parser.add_argument("--period", default="week")
parser.add_argument("--now", default=None)
parser.add_argument("--from", dest="from_date", default=None)
parser.add_argument("--to", dest="to_date", default=None)
parser.add_argument("--list-buckets", action="store_true")
args = parser.parse_args()

# Record every invocation's argv so tests can assert how the script calls us.
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "argv.log"), "a") as _log:
    _log.write(json.dumps(sys.argv[1:]) + "\\n")

records_file = os.environ.get("FAKE_AGGREGATOR_RECORDS", "")
rows = []
if records_file and os.path.isfile(records_file):
    with open(records_file) as fh:
        for line in fh:
            line = line.rstrip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except Exception:
                pass

exit_code = int(os.environ.get("FAKE_AGGREGATOR_EXIT_CODE", "0"))

if args.list_buckets:
    if args.from_date and args.to_date:
        # Derive bucket boundaries by date arithmetic (matches _buckets_in_range).
        from_d = date.fromisoformat(args.from_date)
        to_d = date.fromisoformat(args.to_date)
        if args.period == "week":
            # Snap to the Monday on or before from_d.
            cur = from_d - timedelta(days=from_d.weekday())
            while cur <= to_d:
                end = cur + timedelta(days=6)
                print(cur.strftime("%Y-%m-%dT00:00:00Z") + "\\t" + end.strftime("%Y-%m-%dT23:59:59Z"))
                cur += timedelta(weeks=1)
        else:
            cur = from_d
            while cur <= to_d:
                print(cur.strftime("%Y-%m-%dT00:00:00Z") + "\\t" + cur.strftime("%Y-%m-%dT23:59:59Z"))
                cur += timedelta(days=1)
    else:
        # Scheduled: return only the most-recent bucket found in records.
        seen_ordered = []
        seen_set = set()
        for r in rows:
            ts_start = r.get("timestamp_start", "")
            ts_end = r.get("timestamp_end", "")
            if ts_start and ts_start not in seen_set:
                seen_set.add(ts_start)
                seen_ordered.append((ts_start, ts_end))
        if seen_ordered:
            ts_start, ts_end = seen_ordered[-1]
            print(ts_start + "\\t" + ts_end)
    # list-buckets always exits 0; FAKE_AGGREGATOR_EXIT_CODE applies only to
    # the main computation call.
    sys.exit(0)
else:
    for r in rows:
        print(json.dumps(r, separators=(",", ":")))
    sys.exit(exit_code)
"""


def _git(*args, cwd, check=True):
    return subprocess.run(
        ["git", "-c", "user.email=t@t", "-c", "user.name=t", *args],
        cwd=str(cwd), capture_output=True, text=True, check=check,
    )


@pytest.fixture
def agg_env(tmp_path):
    """Set up fake repo layout + metrics branch for testing aggregate-metrics.sh.

    Layout mirrors what the script expects:
      {root}/scripts/aggregate-metrics.sh
      {root}/scripts/aggregate-metrics-daily.sh
      {root}/scripts/append-metrics-record.sh
      {root}/scripts/replace-metrics-record.sh
      {root}/scripts/lib/github-identity.sh
      {root}/pipeline/metrics_aggregator.py  (fake, reads FAKE_AGGREGATOR_RECORDS)
    Plus a bare remote and a clone pointing at it.
    """
    scripts_dir = tmp_path / "scripts"
    pipeline_dir = tmp_path / "pipeline"
    scripts_dir.mkdir()
    pipeline_dir.mkdir()

    shutil.copy(AGG_SCRIPT, scripts_dir / "aggregate-metrics.sh")
    shutil.copy(DAILY_SCRIPT, scripts_dir / "aggregate-metrics-daily.sh")
    shutil.copy(APPEND_SCRIPT, scripts_dir / "append-metrics-record.sh")
    shutil.copy(REPLACE_SCRIPT, scripts_dir / "replace-metrics-record.sh")
    shutil.copytree(LIB_DIR, scripts_dir / "lib")

    (pipeline_dir / "metrics_aggregator.py").write_text(_FAKE_AGGREGATOR)

    remote = tmp_path / "remote.git"
    subprocess.run(
        ["git", "init", "--bare", "-q", "-b", "main", str(remote)], check=True,
    )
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
    }


def _blended_row(ts_start, ts_end, period="week", **extra):
    r = {
        "agent_id": "metrics-aggregator",
        "period": period,
        "timestamp_start": ts_start,
        "timestamp_end": ts_end,
    }
    r.update(extra)
    return json.dumps(r, separators=(",", ":"))


def _make_records(*buckets, period="week"):
    """JSONL string with one blended row per bucket."""
    return "\n".join(_blended_row(s, e, period=period) for s, e in buckets) + "\n"


def _run_agg(env, records_content, period="week", extra_args=None):
    records_file = env["tmp"] / "fake_records.jsonl"
    records_file.write_text(records_content)
    script_env = {
        "PATH": os.environ["PATH"],
        "HOME": os.environ.get("HOME", str(env["clone"])),
        "FAKE_AGGREGATOR_RECORDS": str(records_file),
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t",
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@t",
    }
    cmd = ["bash", str(env["scripts_dir"] / "aggregate-metrics.sh"), "--period", period]
    if extra_args:
        cmd.extend(extra_args)
    return subprocess.run(
        cmd, env=script_env, cwd=str(env["clone"]), capture_output=True, text=True,
    )


def _run_daily(env, records_content):
    records_file = env["tmp"] / "fake_records_daily.jsonl"
    records_file.write_text(records_content)
    script_env = {
        "PATH": os.environ["PATH"],
        "HOME": os.environ.get("HOME", str(env["clone"])),
        "FAKE_AGGREGATOR_RECORDS": str(records_file),
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@t",
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@t",
    }
    return subprocess.run(
        ["bash", str(env["scripts_dir"] / "aggregate-metrics-daily.sh")],
        env=script_env, cwd=str(env["clone"]), capture_output=True, text=True,
    )


def _ledger(remote):
    show = subprocess.run(
        ["git", "show", f"{BRANCH}:{RECORDS}"],
        cwd=str(remote), capture_output=True, text=True,
    )
    return show.stdout if show.returncode == 0 else None


def _commit_subjects(remote):
    result = subprocess.run(
        ["git", "log", "--format=%s", BRANCH],
        cwd=str(remote), capture_output=True, text=True, check=True,
    )
    return [l for l in result.stdout.splitlines() if l.strip()]


def _commit_count(remote):
    return len(_commit_subjects(remote))


def _seed_ledger(remote, clone, content):
    """Write content to records.jsonl on the metrics branch of remote via git plumbing."""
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


class TestScheduledRun:
    """R6: scheduled run (no --from/--to) replaces the latest complete bucket."""

    def test_scheduled_replaces_latest_bucket(self, agg_env):
        """R6a: scheduled run replaces the latest bucket's aggregate rows."""
        records = _make_records((BUCKET1_START, BUCKET1_END))
        res = _run_agg(agg_env, records)

        assert res.returncode == 0, res.stderr
        assert "AI_AGILE_STATUS: complete" in res.stdout
        ledger = _ledger(agg_env["remote"])
        assert ledger is not None
        assert BUCKET1_START in ledger
        # Seed commit + one replace commit.
        assert _commit_count(agg_env["remote"]) == 2

    def test_scheduled_run_passes_the_same_now_to_every_aggregator_call(self, agg_env):
        """A run captures one timestamp, so listing buckets and computing rows
        cannot straddle a bucket boundary (review finding on #817)."""
        records = _make_records((BUCKET1_START, BUCKET1_END))
        res = _run_agg(agg_env, records)
        assert res.returncode == 0, res.stderr

        log = (agg_env["tmp"] / "pipeline" / "argv.log").read_text().splitlines()
        calls = [json.loads(line) for line in log]
        assert len(calls) >= 2, calls
        nows = []
        for argv in calls:
            assert "--now" in argv, argv
            nows.append(argv[argv.index("--now") + 1])
        assert len(set(nows)) == 1, nows

    def test_scheduled_idempotent_no_commit(self, agg_env):
        """R6b: second scheduled run with identical data produces no new commit."""
        records = _make_records((BUCKET1_START, BUCKET1_END))

        # First run: writes the rows.
        res1 = _run_agg(agg_env, records)
        assert res1.returncode == 0, res1.stderr
        assert "AI_AGILE_STATUS: complete" in res1.stdout
        count_after_first = _commit_count(agg_env["remote"])

        # Second run: same fake output => rows match => no commit.
        res2 = _run_agg(agg_env, records)
        assert res2.returncode == 0, res2.stderr
        assert "AI_AGILE_STATUS: complete" in res2.stdout
        assert _commit_count(agg_env["remote"]) == count_after_first

    def test_scheduled_produces_one_commit(self, agg_env):
        """Scheduled run produces at most one commit for one bucket."""
        records = _make_records((BUCKET1_START, BUCKET1_END))
        res = _run_agg(agg_env, records)

        assert res.returncode == 0, res.stderr
        assert "AI_AGILE_STATUS: complete" in res.stdout
        # Seed + 1 replace commit = 2 total.
        assert _commit_count(agg_env["remote"]) == 2

    def test_no_records_produces_no_commit(self, agg_env):
        """Empty aggregator output -> no commit, complete status."""
        res = _run_agg(agg_env, "")

        assert res.returncode == 0, res.stderr
        assert "AI_AGILE_STATUS: complete" in res.stdout
        # Only the seed commit remains.
        assert _commit_count(agg_env["remote"]) == 1

    def test_exactly_one_ai_agile_status_line(self, agg_env):
        """Exactly one AI_AGILE_STATUS line regardless of content."""
        records = _make_records((BUCKET1_START, BUCKET1_END))
        res = _run_agg(agg_env, records)

        status_lines = [l for l in res.stdout.splitlines() if l.startswith("AI_AGILE_STATUS:")]
        assert len(status_lines) == 1

    def test_daily_script_delegates_to_aggregate(self, agg_env):
        """aggregate-metrics-daily.sh passes --period day and completes."""
        records = _make_records((BUCKET1_START, BUCKET1_END), period="day")
        res = _run_daily(agg_env, records)

        assert res.returncode == 0, res.stderr
        assert "AI_AGILE_STATUS: complete" in res.stdout


class TestRangeRun:
    """R1-R4: range run with --from/--to."""

    def test_range_two_buckets_one_commit(self, agg_env):
        """R1/R3a: range run covering two buckets produces exactly one commit."""
        records = _make_records(
            (BUCKET1_START, BUCKET1_END),
            (BUCKET2_START, BUCKET2_END),
        )
        res = _run_agg(agg_env, records, extra_args=["--from", RANGE_FROM, "--to", RANGE_TO])

        assert res.returncode == 0, res.stderr
        assert "AI_AGILE_STATUS: complete" in res.stdout
        ledger = _ledger(agg_env["remote"])
        assert BUCKET1_START in ledger
        assert BUCKET2_START in ledger
        # Seed + 1 commit for both buckets together.
        assert _commit_count(agg_env["remote"]) == 2

    def test_range_leaves_outside_rows_unchanged(self, agg_env):
        """R2: aggregate rows outside the requested range are not modified."""
        # Seed the ledger with BUCKET3 rows and a step record.
        outside_agg = _blended_row(BUCKET3_START, BUCKET3_END)
        step_record = json.dumps(
            {"agent_id": "03_execute/coder", "github_issue_number": 1,
             "timestamp_start": BUCKET3_START, "timestamp_end": BUCKET3_END},
            separators=(",", ":"),
        )
        _seed_ledger(agg_env["remote"], agg_env["clone"], outside_agg + "\n" + step_record + "\n")

        records = _make_records((BUCKET1_START, BUCKET1_END))
        res = _run_agg(agg_env, records, extra_args=["--from", RANGE1_FROM, "--to", RANGE1_TO])

        assert res.returncode == 0, res.stderr
        assert "AI_AGILE_STATUS: complete" in res.stdout
        ledger = _ledger(agg_env["remote"])
        # BUCKET3 aggregate row and step record must still be present.
        assert BUCKET3_START in ledger
        assert "03_execute/coder" in ledger
        # BUCKET1 new row must be present.
        assert BUCKET1_START in ledger

    def test_range_idempotent_no_second_commit(self, agg_env):
        """R3c: rerunning with unchanged data produces no new commit."""
        records = _make_records(
            (BUCKET1_START, BUCKET1_END),
            (BUCKET2_START, BUCKET2_END),
        )
        res1 = _run_agg(agg_env, records, extra_args=["--from", RANGE_FROM, "--to", RANGE_TO])
        assert res1.returncode == 0, res1.stderr
        count_after_first = _commit_count(agg_env["remote"])

        res2 = _run_agg(agg_env, records, extra_args=["--from", RANGE_FROM, "--to", RANGE_TO])
        assert res2.returncode == 0, res2.stderr
        assert "AI_AGILE_STATUS: complete" in res2.stdout
        assert _commit_count(agg_env["remote"]) == count_after_first

    def test_range_empty_bucket_removes_old_rows(self, agg_env):
        """R1: a bucket in the range that now yields no rows has its old rows removed."""
        # Seed BUCKET1 aggregate rows into the ledger.
        old_bucket1_row = _blended_row(BUCKET1_START, BUCKET1_END, cycle_id="old1")
        _seed_ledger(agg_env["remote"], agg_env["clone"], old_bucket1_row + "\n")

        # Fake records contain only BUCKET2 rows -- BUCKET1 produces nothing.
        records = _make_records((BUCKET2_START, BUCKET2_END))
        res = _run_agg(agg_env, records, extra_args=["--from", RANGE_FROM, "--to", RANGE_TO])

        assert res.returncode == 0, res.stderr
        assert "AI_AGILE_STATUS: complete" in res.stdout
        ledger = _ledger(agg_env["remote"])
        # BUCKET1 old row must be gone.
        assert BUCKET1_START not in ledger, "old BUCKET1 rows should have been removed"
        # BUCKET2 new row must be present.
        assert BUCKET2_START in ledger

    def test_concurrent_writer_preserved(self, agg_env):
        """R3b: a step record appended by a concurrent writer is preserved after push rejection."""
        concurrent_row = json.dumps(
            {"agent_id": "03_execute/coder", "github_issue_number": 42,
             "timestamp_start": "2026-09-15T10:00:00Z"},
            separators=(",", ":"),
        )
        # Install pre-receive hook that rejects the first push but lands a concurrent row.
        hook = agg_env["remote"] / "hooks" / "pre-receive"
        hook.parent.mkdir(exist_ok=True)
        inject = (
            "if (( n == 0 )); then\n"
            "  unset GIT_QUARANTINE_PATH GIT_OBJECT_DIRECTORY GIT_ALTERNATE_OBJECT_DIRECTORIES\n"
            f'  cd "{agg_env["remote"]}"\n'
            f"  old=$(git rev-parse refs/heads/{BRANCH})\n"
            f"  line='{concurrent_row}'\n"
            "  blob=$(printf '%s\\n' \"$line\" | git hash-object -w --stdin)\n"
            f'  tree=$(printf \'100644 blob %s\\t{RECORDS}\\n\' "$blob" | git mktree)\n'
            "  new=$(GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@t GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@t "
            'git commit-tree "$tree" -p "$old" -m concurrent)\n'
            f'  git update-ref refs/heads/{BRANCH} "$new"\n'
            "fi\n"
        )
        hook.write_text(
            "#!/usr/bin/env bash\n"
            f'COUNT_FILE="{agg_env["remote"]}/push-count"\n'
            'n=$(cat "$COUNT_FILE" 2>/dev/null || echo 0)\n'
            'echo $(( n + 1 )) > "$COUNT_FILE"\n'
            + inject
            + 'if (( n < 1 )); then echo "rejected by test hook" >&2; exit 1; fi\n'
            "exit 0\n"
        )
        hook.chmod(0o755)

        records = _make_records((BUCKET1_START, BUCKET1_END))
        # Need retries > 0 so the script retries after the first rejection.
        records_file = agg_env["tmp"] / "fake_records.jsonl"
        records_file.write_text(records)
        script_env = {
            "PATH": os.environ["PATH"],
            "HOME": os.environ.get("HOME", str(agg_env["clone"])),
            "FAKE_AGGREGATOR_RECORDS": str(records_file),
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@t",
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@t",
        }
        res = subprocess.run(
            ["bash", str(agg_env["scripts_dir"] / "aggregate-metrics.sh"),
             "--period", "week", "--from", RANGE1_FROM, "--to", RANGE1_TO],
            env=script_env, cwd=str(agg_env["clone"]), capture_output=True, text=True,
        )

        assert res.returncode == 0, res.stderr
        assert "AI_AGILE_STATUS: complete" in res.stdout
        ledger = _ledger(agg_env["remote"])
        # Concurrent row must be present even after the range run replaced BUCKET1.
        assert "03_execute/coder" in ledger
        # New BUCKET1 row must also be present.
        assert BUCKET1_START in ledger


class TestDryRun:
    """R4a: --dry-run reports changes without committing."""

    def test_dry_run_produces_no_commit(self, agg_env):
        """--dry-run with range: no commit, complete status, DRY RUN in stderr."""
        records = _make_records(
            (BUCKET1_START, BUCKET1_END),
            (BUCKET2_START, BUCKET2_END),
        )
        res = _run_agg(agg_env, records, extra_args=["--from", RANGE_FROM, "--to", RANGE_TO, "--dry-run"])

        assert res.returncode == 0, res.stderr
        assert "AI_AGILE_STATUS: complete" in res.stdout
        assert "DRY RUN" in res.stderr
        # No new commits.
        assert _commit_count(agg_env["remote"]) == 1

    def test_dry_run_names_the_rows_it_would_remove_and_add(self, agg_env):
        """STD-ARCH-036: the dry run names exactly which rows would change."""
        # The ledger already holds a BUCKET1 row that the run would replace.
        _seed_ledger(agg_env["remote"], agg_env["clone"],
                     _make_records((BUCKET1_START, BUCKET1_END)))
        commits_before = _commit_count(agg_env["remote"])
        records = _make_records(
            (BUCKET1_START, BUCKET1_END),
            (BUCKET2_START, BUCKET2_END),
        )
        res = _run_agg(agg_env, records, extra_args=["--from", RANGE_FROM, "--to", RANGE_TO, "--dry-run"])

        assert res.returncode == 0, res.stderr
        err = res.stderr
        # BUCKET1: one stored row replaced by one new row.
        assert f"bucket {BUCKET1_START}: replace 1 existing row(s), add 1 new row(s)" in err
        assert f"remove: agent_id=metrics-aggregator period=week timestamp_start={BUCKET1_START}" in err
        assert f"add:    agent_id=metrics-aggregator period=week timestamp_start={BUCKET1_START}" in err
        # BUCKET2: nothing stored yet, one row added.
        assert f"bucket {BUCKET2_START}: replace 0 existing row(s), add 1 new row(s)" in err
        assert f"add:    agent_id=metrics-aggregator period=week timestamp_start={BUCKET2_START}" in err
        assert f"remove: agent_id=metrics-aggregator period=week timestamp_start={BUCKET2_START}" not in err
        # Nothing was committed.
        assert _commit_count(agg_env["remote"]) == commits_before

    def test_dry_run_scheduled_no_commit(self, agg_env):
        """--dry-run for scheduled run: no commit."""
        records = _make_records((BUCKET1_START, BUCKET1_END))
        res = _run_agg(agg_env, records, extra_args=["--dry-run"])

        assert res.returncode == 0, res.stderr
        assert "AI_AGILE_STATUS: complete" in res.stdout
        assert "DRY RUN" in res.stderr
        assert _commit_count(agg_env["remote"]) == 1


class TestDateValidation:
    """R4b: invalid date range -> non-zero exit before touching ledger."""

    def _run_validation(self, env, from_date, to_date):
        script_env = {
            "PATH": os.environ["PATH"],
            "HOME": os.environ.get("HOME", str(env["clone"])),
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@t",
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@t",
        }
        return subprocess.run(
            ["bash", str(env["scripts_dir"] / "aggregate-metrics.sh"),
             "--from", from_date, "--to", to_date],
            env=script_env, cwd=str(env["clone"]), capture_output=True, text=True,
        )

    def test_from_after_to_exits_nonzero(self, agg_env):
        """--from after --to: non-zero exit, no ledger access."""
        res = self._run_validation(agg_env, "2026-09-27", "2026-09-14")
        assert res.returncode != 0
        assert "AI_AGILE_STATUS:" not in res.stdout
        # No new commit in ledger.
        assert _commit_count(agg_env["remote"]) == 1

    def test_future_to_date_exits_nonzero(self, agg_env):
        """--to date in the future: non-zero exit."""
        res = self._run_validation(agg_env, "2026-09-14", "2099-01-01")
        assert res.returncode != 0
        assert "AI_AGILE_STATUS:" not in res.stdout
        assert _commit_count(agg_env["remote"]) == 1

    def test_future_from_date_exits_nonzero(self, agg_env):
        """--from date in the future: non-zero exit."""
        res = self._run_validation(agg_env, "2099-01-01", "2099-01-15")
        assert res.returncode != 0
        assert "AI_AGILE_STATUS:" not in res.stdout

    def test_unparseable_from_date_exits_nonzero(self, agg_env):
        """Unparseable --from date: non-zero exit."""
        res = self._run_validation(agg_env, "not-a-date", "2026-09-20")
        assert res.returncode != 0
        assert "AI_AGILE_STATUS:" not in res.stdout
        assert _commit_count(agg_env["remote"]) == 1

    def test_unparseable_to_date_exits_nonzero(self, agg_env):
        """Unparseable --to date: non-zero exit."""
        res = self._run_validation(agg_env, "2026-09-14", "nope")
        assert res.returncode != 0
        assert "AI_AGILE_STATUS:" not in res.stdout

    def test_missing_from_exits_nonzero(self, agg_env):
        """--to without --from: non-zero exit and no status line."""
        script_env = {
            "PATH": os.environ["PATH"],
            "HOME": os.environ.get("HOME", str(agg_env["clone"])),
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@t",
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@t",
        }
        res = subprocess.run(
            ["bash", str(agg_env["scripts_dir"] / "aggregate-metrics.sh"),
             "--to", "2026-09-20"],
            env=script_env, cwd=str(agg_env["clone"]), capture_output=True, text=True,
        )
        assert res.returncode != 0
        assert "AI_AGILE_STATUS:" not in res.stdout

    def test_missing_to_exits_nonzero(self, agg_env):
        """--from without --to: non-zero exit."""
        script_env = {
            "PATH": os.environ["PATH"],
            "HOME": os.environ.get("HOME", str(agg_env["clone"])),
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@t",
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@t",
        }
        res = subprocess.run(
            ["bash", str(agg_env["scripts_dir"] / "aggregate-metrics.sh"),
             "--from", "2026-09-14"],
            env=script_env, cwd=str(agg_env["clone"]), capture_output=True, text=True,
        )
        assert res.returncode != 0


class TestGitHubFailure:
    """GitHub failure when existing bucket already has lifecycle counts.

    Verifies the fail-closed requirement: a bucket that already holds lifecycle
    counts must not be replaced by count-less rows when the GitHub query fails
    (RV-001 / RV-002 from review-cycle:2).
    """

    def _run_agg_github_fail(self, env, records_content, period="week", extra_args=None):
        """Run aggregate-metrics.sh with FAKE_AGGREGATOR_EXIT_CODE=2 (GitHub failure)."""
        records_file = env["tmp"] / "fake_records_ghfail.jsonl"
        records_file.write_text(records_content)
        script_env = {
            "PATH": os.environ["PATH"],
            "HOME": os.environ.get("HOME", str(env["clone"])),
            "FAKE_AGGREGATOR_RECORDS": str(records_file),
            "FAKE_AGGREGATOR_EXIT_CODE": "2",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@t",
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@t",
        }
        cmd = ["bash", str(env["scripts_dir"] / "aggregate-metrics.sh"), "--period", period]
        if extra_args:
            cmd.extend(extra_args)
        return subprocess.run(
            cmd, env=script_env, cwd=str(env["clone"]), capture_output=True, text=True,
        )

    def test_github_failure_preserves_existing_lifecycle_counts(self, agg_env):
        """When GitHub fails and the existing bucket already has lifecycle counts,
        the replace is skipped, the status is blocked, and the counts are preserved.
        """
        # Seed the ledger with a blended row that carries lifecycle count fields.
        existing_row = _blended_row(
            BUCKET1_START, BUCKET1_END,
            count_issues_created=2, count_issues_open=10,
        )
        _seed_ledger(agg_env["remote"], agg_env["clone"], existing_row + "\n")
        commits_before = _commit_count(agg_env["remote"])

        # Fake aggregator emits count-less rows but exits 2 (GitHub failure).
        records = _make_records((BUCKET1_START, BUCKET1_END))
        res = self._run_agg_github_fail(agg_env, records)

        assert res.returncode == 0, res.stderr
        # Must report blocked (not complete).
        assert "AI_AGILE_STATUS: blocked" in res.stdout
        assert "AI_AGILE_STATUS: complete" not in res.stdout
        # No new commit -- the existing counts must not have been overwritten.
        assert _commit_count(agg_env["remote"]) == commits_before
        # Existing lifecycle counts are still in the ledger.
        ledger = _ledger(agg_env["remote"])
        assert '"count_issues_created":2' in ledger or '"count_issues_created": 2' in ledger

    def test_github_failure_new_bucket_still_writes_step_aggregates(self, agg_env):
        """When GitHub fails and the target bucket has no existing lifecycle counts,
        the replace proceeds (writing count-less step aggregates) and reports blocked.
        """
        # No seed -- the bucket has never been aggregated.
        records = _make_records((BUCKET1_START, BUCKET1_END))
        res = self._run_agg_github_fail(agg_env, records)

        assert res.returncode == 0, res.stderr
        # Reports blocked due to the GitHub failure.
        assert "AI_AGILE_STATUS: blocked" in res.stdout
        # The step aggregate row was still written.
        ledger = _ledger(agg_env["remote"])
        assert ledger is not None
        assert BUCKET1_START in ledger
