#!/usr/bin/env python3
"""Aggregator for ai-agile/metrics records.jsonl (issue #533; day period issue #547).

Reads raw per-invocation records from the ai-agile/metrics branch, computes
aggregate records for the previous complete bucket of a given period (the
previous full Mon-Sun week, or the previous complete calendar day), and
writes them to stdout as JSONL (one compact JSON object per line, no output
when nothing has changed).

RECORD FORMAT
-------------
Aggregate rows share the same JSONL format as raw per-invocation rows.  Two
fields distinguish them from raw rows:

  period    "week" or "day" (same shape, same file, just a different period
            value -- a future period is a new bucket function plus one
            _BUCKET_FUNCS entry, not a schema change)
  agent_id  "metrics-aggregator" for the blended total row, or the real agent
            name (e.g. "03_execute/coder") for a per-agent breakdown row.

A reader filters aggregate rows with:
  agent_id == "metrics-aggregator" AND period == "week" (or "day")
  -- or --
  period == "week" (or "day")  (to include per-agent breakdown rows)

FIELD-NAMING CONVENTION
-----------------------
Aggregate metric fields follow the pattern:

  {aggregation_fn}_{base_metric}[-{dimension}]

where:
  aggregation_fn  sum, ave, count, ratio, min, max, median
  base_metric     short form of the underlying granular field, e.g. cost_usd,
                  tot_tokens, duration_ms, retry_count
  -dimension      only when the metric requires grouping by something beyond
                  the row's own key fields before rolling up -- e.g. -issue for
                  a metric computed per issue then averaged across issues

UNIT DISCIPLINE
---------------
  cost_usd fields  USD, the ground truth.  Never a token-count proxy.
  _tokens fields   Raw token counts (input/output/cache).  Never implied as
                   cost even when model costs differ per token type.

Usage:
  python3 -I metrics_aggregator.py [--period week|day] [--now ISO-8601]

--now overrides the current UTC time (for testing and manual backfills).
"""

import argparse
import json
import os
import subprocess
import sys
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional

METRICS_BRANCH = "ai-agile/metrics"
METRICS_RECORDS_FILE = "records.jsonl"

# Outbound network settings every GitHub-talking subprocess needs: without
# them a proxied environment sends its credential straight to github.com
# instead of through the proxy that resolves it, and the call fails 401
# (gap fixed in issue #779; same pattern as calculate_pdd_measurements.py).
_NETWORK_ENV_KEYS = (
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "no_proxy",
    "NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE", "SSL_CERT_DIR",
    "CURL_CA_BUNDLE", "REQUESTS_CA_BUNDLE",
)

# Reserved agent_id written into all blended aggregate rows.
METRICS_AGGREGATOR_ID = "metrics-aggregator"

# Path to pipeline.json relative to this module (issue #762: supersedes issue
# #130's value_classification approach; value_add is now declared per-agent in
# pipeline.json instead of hardcoded here).
_PIPELINE_JSON_PATH = os.path.join(os.path.dirname(__file__), "pipeline.json")

# Issue classifications that count toward each side of ratio_classification_mix.
_FEATURE_RESEARCH_CLASSIFICATIONS = frozenset({"enhancement", "spike"})
_CORRECTIVE_CLASSIFICATIONS = frozenset({"bug", "tech-debt", "security"})


# ---------------------------------------------------------------------------
# GitHub helpers
# ---------------------------------------------------------------------------

def _gh_env() -> dict:
    """Minimal subprocess environment for GitHub API calls via gh CLI."""
    env: dict = {}
    for key in ("PATH", "HOME", "GH_TOKEN", "GITHUB_TOKEN", *_NETWORK_ENV_KEYS):
        val = os.environ.get(key)
        if val is not None:
            env[key] = val
    return env


def fetch_github_issues(repo: str) -> list:
    """Fetch all GitHub issues (not pull requests) for repo, paginated.

    Returns a list of dicts with at least: created_at, closed_at, state_reason.
    Pull requests (items with a pull_request key in the API response) are
    excluded before returning. Called once per aggregator run; the result is
    reused across all bucket computations (issue #816).

    Raises RuntimeError on failure so callers can fail closed.
    """
    result = subprocess.run(
        [
            "gh", "api", "--method", "GET",
            f"repos/{repo}/issues?state=all&per_page=100",
            "--paginate",
            "--jq", ".[]",
        ],
        capture_output=True,
        text=True,
        env=_gh_env(),
    )
    if result.returncode != 0:
        raise RuntimeError(
            "GitHub issues query failed: " + result.stderr.strip()
        )
    issues = []
    for line in result.stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            issue = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(issue, dict):
            continue
        if "pull_request" in issue:
            continue
        issues.append(issue)
    return issues


# ---------------------------------------------------------------------------
# Record reading
# ---------------------------------------------------------------------------

def read_records() -> list:
    """Read every record from records.jsonl on the metrics branch, oldest first.

    Returns [] only when the branch exists but the file does not (a
    legitimately empty ledger -- e.g. before the first record was ever
    appended). A `git fetch` failure (network, auth, the branch missing
    entirely) is NOT swallowed here (issue #533 PR review, RV-001): it
    propagates as an uncaught RuntimeError, which main() lets reach
    a nonzero exit so aggregate-metrics.sh reports `blocked`, not
    `complete` -- STD-ARCH-014 fail closed. Silently returning [] on a
    fetch failure would have been indistinguishable from "nothing to
    aggregate this week" and skipped the bucket without anyone knowing.

    Deliberately duplicates (does not import) read_metrics_records() in
    pipeline_orchestrator.py (issue #533 PR review, RV-002): this module runs
    standalone, invoked as `python3 -I metrics_aggregator.py` from
    aggregate-metrics.sh with no orchestrator process on the call stack, the
    same "no orchestrator-internal coupling" boundary ADR-002 and
    todos_patch.py already draw for an extracted script/module. Importing
    pipeline_orchestrator.py here would pull in its whole dependency surface
    (GitHubClient, AgentDef, etc.) for a four-line git-plumbing read, and
    couple a scheduled script's behavior to an 8000+ line module it has no
    other reason to depend on.
    """
    _fetch = subprocess.run(
        ["git", "fetch", "origin", METRICS_BRANCH],
        capture_output=True,
    )
    if _fetch.returncode != 0:
        raise RuntimeError(
            "git fetch failed: " + _fetch.stderr.decode(errors="replace").strip()
        )
    show = subprocess.run(
        ["git", "show", f"origin/{METRICS_BRANCH}:{METRICS_RECORDS_FILE}"],
        capture_output=True, text=True,
    )
    if show.returncode != 0:
        return []
    records = []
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


# ---------------------------------------------------------------------------
# Bucket helpers
# ---------------------------------------------------------------------------

def week_bucket(now: datetime):
    """Return (start, end) of the previous Mon-Sun week relative to now.

    start is Monday 00:00:00.000000 UTC; end is the following Sunday
    23:59:59.999999 UTC -- microseconds, not seconds, below the next Monday
    (issue #533 PR review, RV-002): a record's timestamp_end comes from
    datetime.now(timezone.utc) in production and routinely carries
    microseconds, so a seconds-granularity upper bound silently excluded any
    record timestamped in the last second of Sunday. Both are timezone-aware
    (UTC).
    """
    days_since_monday = now.weekday()  # Monday=0
    this_monday = now.replace(
        hour=0, minute=0, second=0, microsecond=0
    ) - timedelta(days=days_since_monday)
    last_monday = this_monday - timedelta(weeks=1)
    last_sunday = this_monday - timedelta(microseconds=1)
    return last_monday, last_sunday


def day_bucket(now: datetime):
    """Return (start, end) of the previous complete calendar day relative to now.

    start is yesterday 00:00:00.000000 UTC; end is yesterday 23:59:59.999999 UTC
    -- microseconds, not seconds, below today midnight, matching the same
    microsecond-precision upper-bound care as week_bucket() (issue #547).
    Both are timezone-aware (UTC).
    """
    today_midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    yesterday_midnight = today_midnight - timedelta(days=1)
    yesterday_end = today_midnight - timedelta(microseconds=1)
    return yesterday_midnight, yesterday_end


def _parse_ts(value: object) -> Optional[datetime]:
    """Parse an ISO-8601 UTC timestamp, with or without a trailing "Z".

    A value already carrying an explicit offset (e.g. "+00:00") must not
    have another one appended (issue #533 PR review, RV-002) -- only a bare
    "Z" suffix is rewritten to "+00:00"; every other case is parsed as-is.
    """
    if not isinstance(value, str) or not value:
        return None
    try:
        if value.endswith("Z"):
            return datetime.fromisoformat(value[:-1] + "+00:00")
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _in_bucket(record: dict, bucket_start: datetime, bucket_end: datetime) -> bool:
    ts = _parse_ts(record.get("timestamp_end") or record.get("timestamp_start"))
    if ts is None:
        return False
    return bucket_start <= ts <= bucket_end


def _is_aggregate(record: dict) -> bool:
    return bool(record.get("period"))


def already_aggregated(records: list, bucket_start: datetime, period: str) -> bool:
    """True when a blended aggregate record for this bucket already exists."""
    bucket_start_str = bucket_start.strftime("%Y-%m-%dT%H:%M:%SZ")
    for rec in records:
        if (rec.get("agent_id") == METRICS_AGGREGATOR_ID
                and rec.get("period") == period
                and rec.get("timestamp_start") == bucket_start_str):
            return True
    return False


# ---------------------------------------------------------------------------
# Safe numeric helpers
# ---------------------------------------------------------------------------

def _float(value: object, default: float = 0.0) -> float:
    try:
        if value is None:
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _int(value: object, default: int = 0) -> int:
    try:
        if value is None:
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------------------
# Base record template
# ---------------------------------------------------------------------------

def _base_record(
    agent_id: str,
    bucket_start: datetime,
    bucket_end: datetime,
    period: str,
) -> dict:
    """Skeleton record satisfying the required METRICS_SCHEMA fields.

    Aggregate records set duration_ms / input_tokens / output_tokens / etc.
    to their zero values because those fields carry per-invocation semantics.
    The actual aggregate figures live in the sum_* / ave_* / ratio_* fields.
    """
    return {
        "timestamp_start": bucket_start.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "timestamp_end":   bucket_end.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "github_issue_number": None,
        "agent_id":    agent_id,
        "period":      period,
        "cycle_id":    str(uuid.uuid4()),
        "duration_ms": 0,
        "input_tokens":  0,
        "output_tokens": 0,
        "retry_count":  0,
        "retry_errors": [],
        "classification": None,
    }


# ---------------------------------------------------------------------------
# Per-agent breakdown rows
# ---------------------------------------------------------------------------

def compute_per_agent_records(
    bucket_records: list,
    bucket_start: datetime,
    bucket_end: datetime,
    period: str,
) -> list:
    """One aggregate row per distinct real agent_id found in the bucket.

    Carries sum_cost_usd, sum_duration_ms, token sums, and basic error/retry
    counts for that agent over the period.  The per-agent breakdown is
    mandatory alongside any blended metric so a model-mix or agent-mix shift
    cannot be misread as a performance trend.
    """
    by_agent: dict = {}
    for rec in bucket_records:
        aid = rec.get("agent_id", "")
        if not aid or aid == METRICS_AGGREGATOR_ID:
            continue
        by_agent.setdefault(aid, []).append(rec)

    result = []
    for agent_id, recs in sorted(by_agent.items()):
        base = _base_record(agent_id, bucket_start, bucket_end, period)
        base.update({
            "count_invocations": len(recs),
            "count_is_error":    sum(1 for r in recs if r.get("is_error")),
            "sum_cost_usd":      sum(_float(r.get("total_cost_usd")) for r in recs),
            "sum_duration_ms":   sum(_int(r.get("duration_ms")) for r in recs),
            "sum_input_tokens":  sum(_int(r.get("input_tokens")) for r in recs),
            "sum_output_tokens": sum(_int(r.get("output_tokens")) for r in recs),
            "sum_cache_creation_input_tokens": sum(
                _int(r.get("cache_creation_input_tokens")) for r in recs
            ),
            "sum_cache_read_input_tokens": sum(
                _int(r.get("cache_read_input_tokens")) for r in recs
            ),
            "sum_retry_count": sum(_int(r.get("retry_count")) for r in recs),
            "sum_num_turns":   sum(_int(r.get("num_turns")) for r in recs),
        })
        result.append(base)
    return result


# ---------------------------------------------------------------------------
# Blended metric helpers
# ---------------------------------------------------------------------------

def _load_value_add_map(pipeline_path: str = _PIPELINE_JSON_PATH) -> dict:
    """Return {agent_id: value_add_enum} from pipeline.json.

    Loads the per-agent value_add classifications declared in pipeline.json
    (issue #762). An agent absent from pipeline.json is not in the returned
    dict; callers treat a missing key as NEVER.
    """
    try:
        with open(pipeline_path) as f:
            pipeline = json.load(f)
    except (OSError, json.JSONDecodeError) as exc:
        # Fail open (every agent counts as NEVER) but make the failure visible:
        # a silently empty map would turn ratio_value_add-issue into 0.0.
        print(f"WARNING: could not load value_add map from {pipeline_path}: {exc}",
              file=sys.stderr)
        return {}
    result = {}
    for flow in (pipeline.get("flows") or {}).values():
        for step in (flow.get("steps") or []):
            agent_id = step.get("agent")
            value_add = step.get("value_add")
            if agent_id and value_add:
                result[agent_id] = value_add
    return result


def compute_value_add_ratio(
    bucket_records: list,
    value_add_map: Optional[dict] = None,
) -> Optional[float]:
    """ratio_value_add-issue: average (value_add / total) cost ratio across issues.

    value_add_cost per issue is computed from per-agent value_add declared in
    pipeline.json (issue #762): ALL agents contribute every invocation's cost;
    FIRST agents contribute only the earliest-timestamped invocation per issue;
    NEVER agents (and any agent_id absent from pipeline.json) contribute 0.
    Spike and non-spike issues use the same computation -- no classification
    branches.

    value_add_map overrides the pipeline.json load (used in tests).

    Unit: total_cost_usd (USD).  A separate token-count view would be stored as
    a distinct, explicitly named field, never as a replacement for this ratio.
    """
    if value_add_map is None:
        value_add_map = _load_value_add_map()

    by_issue: dict = {}
    for rec in bucket_records:
        num = rec.get("github_issue_number")
        if not isinstance(num, int):
            continue
        by_issue.setdefault(num, []).append(rec)

    ratios = []
    for _, recs in by_issue.items():
        total_cost = sum(_float(r.get("total_cost_usd")) for r in recs)
        if total_cost == 0:
            continue

        value_add_cost = 0.0
        # Group records by agent_id to apply FIRST/ALL logic per agent.
        by_agent: dict = {}
        for r in recs:
            aid = r.get("agent_id")
            if aid:
                by_agent.setdefault(aid, []).append(r)

        for aid, agent_recs in by_agent.items():
            classification = value_add_map.get(aid)
            if classification == "ALL":
                value_add_cost += sum(_float(r.get("total_cost_usd")) for r in agent_recs)
            elif classification == "FIRST":
                # A record without a timestamp sorts last, so it is never
                # mistaken for the earliest run.
                earliest = min(
                    agent_recs,
                    key=lambda r: (not r.get("timestamp_start"),
                                   r.get("timestamp_start") or ""),
                )
                value_add_cost += _float(earliest.get("total_cost_usd"))
            # NEVER or absent: contributes 0

        ratios.append(value_add_cost / total_cost)

    if not ratios:
        return None
    return sum(ratios) / len(ratios)


def compute_classification_mix(bucket_records: list) -> Optional[float]:
    """ratio_classification_mix: feature&research / (feature&research + corrective).

    Feature & research: enhancement + spike.
    Corrective: bug + tech-debt + security.

    Computed per unique issue; null-classified issues are excluded from the
    denominator (not counted as either side).
    """
    by_issue: dict = {}
    for rec in bucket_records:
        num = rec.get("github_issue_number")
        if not isinstance(num, int):
            continue
        c = rec.get("classification")
        if c and num not in by_issue:
            by_issue[num] = c

    feature_research = sum(
        1 for c in by_issue.values() if c in _FEATURE_RESEARCH_CLASSIFICATIONS
    )
    corrective = sum(
        1 for c in by_issue.values() if c in _CORRECTIVE_CLASSIFICATIONS
    )
    total = feature_research + corrective
    if total == 0:
        return None
    return feature_research / total


# Any agent_id ending in "/coder" is a coder invocation -- 03_execute/coder
# (standard-delivery's pr-reviewer review_loop) and 04_evaluate/coder
# (epic-completion's epic-pr-reviewer review_loop) are both re-invoked by
# their respective reviewer's REQUEST_CHANGES outcome, so both count toward
# this ratio rather than just the standard-delivery one.
def compute_coder_reinvocation_ratio(bucket_records: list) -> Optional[float]:
    """ratio_coder_invocations-issue: coder invocations per issue coder touched.

    pr-reviewer's (and epic-pr-reviewer's) review_loop re-invokes coder on a
    REQUEST CHANGES outcome, up to max_cycles, without any extra bookkeeping
    field recording how many times -- review-cycle:N lives only as a GitHub
    label, never in a metrics record. This ratio reconstructs the same signal
    from invocation counts: coder invocations in the bucket divided by the
    number of distinct issues that had at least one. A value of 1.0 means
    coder's first pass was accepted every time; consistently above 1 means
    coder is not fixing pr-reviewer's findings on the first attempt.

    Computed over invocations with a real github_issue_number only (an issue
    number of None, as a scheduled/maintenance step would carry, cannot be
    attributed to any issue and is excluded from both the count and the
    distinct-issue denominator).
    """
    by_issue: dict = {}
    for rec in bucket_records:
        agent_id = rec.get("agent_id", "")
        if not agent_id.endswith("/coder"):
            continue
        num = rec.get("github_issue_number")
        if not isinstance(num, int):
            continue
        by_issue[num] = by_issue.get(num, 0) + 1

    if not by_issue:
        return None
    return sum(by_issue.values()) / len(by_issue)


# ---------------------------------------------------------------------------
# Lifecycle count metric helpers (issue #816)
# ---------------------------------------------------------------------------

def compute_lifecycle_counts(
    issues: list, bucket_start: datetime, bucket_end: datetime
) -> dict:
    """Compute count_issues_created/complete/cancelled/open for one bucket.

    All four counts are derived from the full issues list (each issue is
    checked against the bucket boundaries). Returns a dict with the four
    integer fields. Called once per bucket when github_issues is available.

    Counting rules:
      count_issues_created: created_at in [bucket_start, bucket_end]
      count_issues_complete: closed_at in [bucket_start, bucket_end]
                             AND state_reason == 'completed'
      count_issues_cancelled: closed_at in [bucket_start, bucket_end]
                              AND state_reason in ('not_planned', 'duplicate')
      count_issues_open: created_at <= bucket_end AND
                         (closed_at is None OR closed_at > bucket_end)
    """
    created = 0
    complete = 0
    cancelled = 0
    open_count = 0

    for issue in issues:
        created_at = _parse_ts(issue.get("created_at"))
        closed_at = _parse_ts(issue.get("closed_at"))
        state_reason = issue.get("state_reason")

        if created_at is None:
            continue

        if bucket_start <= created_at <= bucket_end:
            created += 1

        if closed_at is not None and bucket_start <= closed_at <= bucket_end:
            if state_reason == "completed":
                complete += 1
            elif state_reason in ("not_planned", "duplicate"):
                cancelled += 1

        if created_at <= bucket_end:
            if closed_at is None or closed_at > bucket_end:
                open_count += 1

    return {
        "count_issues_created": created,
        "count_issues_complete": complete,
        "count_issues_cancelled": cancelled,
        "count_issues_open": open_count,
    }


def compute_issues_worked(step_records: list) -> int:
    """Count distinct github_issue_number integer values in step_records.

    Records without an integer github_issue_number are excluded. This is the
    count_issues_worked metric: the number of distinct issues that had at least
    one pipeline step run in the bucket. After pdd_measurements records are
    excluded from bucket_records, this equals the existing count_issues.
    """
    return len({
        r.get("github_issue_number")
        for r in step_records
        if isinstance(r.get("github_issue_number"), int)
    })


# ---------------------------------------------------------------------------
# Blended weekly total row
# ---------------------------------------------------------------------------

def compute_blended_record(
    bucket_records: list,
    bucket_start: datetime,
    bucket_end: datetime,
    period: str,
    lifecycle_counts: Optional[dict] = None,
) -> dict:
    """Blended weekly total row (agent_id: metrics-aggregator).

    All cost metrics in total_cost_usd (USD).  All token metrics in raw token
    counts, named with a _tokens suffix so the two unit families are never
    confused.  See field-naming convention in module docstring.
    """
    base = _base_record(METRICS_AGGREGATOR_ID, bucket_start, bucket_end, period)

    total_cost = sum(_float(r.get("total_cost_usd")) for r in bucket_records)
    total_input_tokens  = sum(_int(r.get("input_tokens")) for r in bucket_records)
    total_output_tokens = sum(_int(r.get("output_tokens")) for r in bucket_records)
    total_cache_creation = sum(
        _int(r.get("cache_creation_input_tokens")) for r in bucket_records
    )
    total_cache_read = sum(
        _int(r.get("cache_read_input_tokens")) for r in bucket_records
    )
    total_duration_ms  = sum(_int(r.get("duration_ms")) for r in bucket_records)
    total_retry_count  = sum(_int(r.get("retry_count")) for r in bucket_records)
    total_num_turns    = sum(_int(r.get("num_turns")) for r in bucket_records)
    count_invocations  = len(bucket_records)
    count_is_error     = sum(1 for r in bucket_records if r.get("is_error"))

    unique_issues = {
        r.get("github_issue_number")
        for r in bucket_records
        if isinstance(r.get("github_issue_number"), int)
    }
    count_issues = len(unique_issues)

    model_costs: dict = {}
    for r in bucket_records:
        m = r.get("model")
        if m:
            model_costs[m] = model_costs.get(m, 0.0) + _float(r.get("total_cost_usd"))

    base.update({
        "count_invocations": count_invocations,
        "count_is_error":    count_is_error,
        "count_issues":      count_issues,
        "sum_cost_usd":      total_cost,
        "sum_duration_ms":   total_duration_ms,
        "sum_input_tokens":  total_input_tokens,
        "sum_output_tokens": total_output_tokens,
        "sum_cache_creation_input_tokens": total_cache_creation,
        "sum_cache_read_input_tokens":     total_cache_read,
        "sum_retry_count": total_retry_count,
        "sum_num_turns":   total_num_turns,
    })

    # Optional blended metrics -- only stored when computable.
    value_add_ratio = compute_value_add_ratio(bucket_records)
    if value_add_ratio is not None:
        base["ratio_value_add-issue"] = round(value_add_ratio, 6)

    classification_mix = compute_classification_mix(bucket_records)
    if classification_mix is not None:
        base["ratio_classification_mix"] = round(classification_mix, 6)

    coder_reinvocation_ratio = compute_coder_reinvocation_ratio(bucket_records)
    if coder_reinvocation_ratio is not None:
        base["ratio_coder_invocations-issue"] = round(coder_reinvocation_ratio, 6)

    if count_issues > 0:
        base["ave_cost_usd-issue"] = round(total_cost / count_issues, 6)

    total_cache = total_cache_creation + total_cache_read
    if total_cache > 0:
        base["ratio_cache_efficiency"] = round(total_cache_read / total_cache, 6)

    if count_invocations > 0:
        blocked_failed_rate = count_is_error / count_invocations
        base["ratio_error_rate"] = round(blocked_failed_rate, 6)

    if model_costs:
        base["model_mix_cost_usd"] = model_costs

    base["count_issues_worked"] = compute_issues_worked(bucket_records)
    if lifecycle_counts is not None:
        base.update(lifecycle_counts)

    return base


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

# Bucket-boundary function for each supported period. Adding a later
# "month" period is adding a `month_bucket()` function and one entry here --
# compute_period_aggregates, compute_per_agent_records, and
# compute_blended_record already take `period` as a plain parameter and
# need no change (issue #533 PR review, RV-003). "day" was added by issue #547.
_BUCKET_FUNCS = {"week": week_bucket, "day": day_bucket}

# Maximum number of buckets the backward walk will examine before stopping.
# Prevents an unbounded loop when records.jsonl is empty or corrupt (issue #669).
_WALK_LIMITS = {"week": 52, "day": 366}

# Time distance between consecutive same-period buckets (used to step backward).
_WALK_STEPS = {"week": timedelta(weeks=1), "day": timedelta(days=1)}


def compute_period_aggregates(
    records: list,
    now: datetime,
    period: str = "week",
    github_issues: Optional[list] = None,
) -> list:
    """Walk backward from now's most recent complete bucket, appending one
    result set per still-missing bucket, returned oldest first.

    The walk stops when it reaches a bucket that already_aggregated() returns
    True for, or after at most _WALK_LIMITS[period] steps (52 weekly / 366
    daily) to prevent an unbounded loop on an empty or corrupt records file
    (issue #669).

    Returns [] when no unaggregated buckets with raw records or GitHub activity
    are found.

    Aggregate rows produced per bucket (all sharing the given period):
      1. One per distinct real agent_id in the bucket (per-agent breakdown),
         only when the bucket has step records.
      2. One blended total row (agent_id=="metrics-aggregator").

    pdd_measurements records (record_type=="pdd_measurements") are excluded
    from the invocation bucket: they are measurements, not agent invocations
    (issue #816).

    github_issues, when provided, is the full list of GitHub issues fetched
    once at the start of the run. The lifecycle counts are computed per bucket
    and written onto the blended row. A bucket with GitHub activity but no step
    records still gets a blended row with the counts (issue #816).
    """
    bucket_fn = _BUCKET_FUNCS[period]
    step = _WALK_STEPS[period]
    limit = _WALK_LIMITS[period]

    # Collect per-bucket result sets newest-first; reverse at the end for oldest-first output.
    per_bucket_results = []

    for i in range(limit):
        bucket_start, bucket_end = bucket_fn(now - step * i)

        if already_aggregated(records, bucket_start, period):
            break

        bucket_records = [
            r for r in records
            if not _is_aggregate(r)
            and not r.get("event")
            and r.get("record_type") != "pdd_measurements"
            and _in_bucket(r, bucket_start, bucket_end)
        ]

        lifecycle_counts = None
        if github_issues is not None:
            lifecycle_counts = compute_lifecycle_counts(
                github_issues, bucket_start, bucket_end
            )

        has_github_activity = (
            lifecycle_counts is not None
            and any(v > 0 for v in lifecycle_counts.values())
        )

        if bucket_records or has_github_activity:
            bucket_result = []
            if bucket_records:
                bucket_result.extend(
                    compute_per_agent_records(bucket_records, bucket_start, bucket_end, period)
                )
            bucket_result.append(
                compute_blended_record(
                    bucket_records, bucket_start, bucket_end, period,
                    lifecycle_counts=lifecycle_counts,
                )
            )
            per_bucket_results.append(bucket_result)

    per_bucket_results.reverse()
    result = []
    for bucket_result in per_bucket_results:
        result.extend(bucket_result)
    return result


def compute_weekly_aggregates(records: list, now: datetime) -> list:
    """Back-compat name for compute_period_aggregates(records, now, "week")."""
    return compute_period_aggregates(records, now, period="week")


def _buckets_in_range(
    from_date: datetime,
    to_date: datetime,
    period: str,
    now: Optional[datetime] = None,
) -> list:
    """Return (start, end) pairs for complete buckets overlapping [from_date, to_date].

    A bucket overlaps the range when bucket_start <= to_date AND bucket_end >= from_date.
    Incomplete buckets (bucket_end >= now) are excluded when now is provided.
    Returns oldest first.
    """
    bucket_fn = _BUCKET_FUNCS[period]
    step = _WALK_STEPS[period]
    limit = _WALK_LIMITS[period]

    results = []
    for i in range(limit):
        # bucket_fn(D) returns the previous complete bucket relative to D.
        # Passing from_date + step*(i+1) makes it walk forward from the bucket
        # that contains from_date.
        bucket_start, bucket_end = bucket_fn(from_date + step * (i + 1))
        if bucket_start > to_date:
            break
        # Defensive: with a midnight from_date and bucket ends at 23:59:59 the walk
        # always starts at or after from_date's bucket, so this does not fire for
        # the CLI today; it guards callers that pass a from_date later in the day.
        if bucket_end < from_date:
            continue
        if now is not None and bucket_end >= now:
            continue
        results.append((bucket_start, bucket_end))
    else:
        # The walk used all `limit` steps without leaving the range. If one more
        # complete bucket still falls inside it, the range is wider than the walk
        # limit: fail loudly instead of silently dropping the rest.
        next_start, next_end = bucket_fn(from_date + step * (limit + 1))
        if next_start <= to_date and (now is None or next_end < now):
            raise ValueError(
                f"range spans more than {limit} {period} buckets; "
                f"narrow --from/--to to at most {limit} {period} buckets per run"
            )

    return results


def _bucket_step_records(records: list, bucket_start: datetime, bucket_end: datetime) -> list:
    """Filter records to only step records (non-aggregate, non-event, non-pdd) in the bucket."""
    return [
        r for r in records
        if not _is_aggregate(r)
        and not r.get("event")
        and r.get("record_type") != "pdd_measurements"
        and _in_bucket(r, bucket_start, bucket_end)
    ]


def _compute_one_bucket(
    records: list,
    bucket_start: datetime,
    bucket_end: datetime,
    period: str,
    github_issues: Optional[list],
) -> list:
    """Compute per-agent and blended rows for a single bucket. Returns [] if no data."""
    bucket_records = _bucket_step_records(records, bucket_start, bucket_end)

    lifecycle_counts = None
    if github_issues is not None:
        lifecycle_counts = compute_lifecycle_counts(github_issues, bucket_start, bucket_end)

    has_github_activity = (
        lifecycle_counts is not None
        and any(v > 0 for v in lifecycle_counts.values())
    )

    if not (bucket_records or has_github_activity):
        return []

    result = []
    if bucket_records:
        result.extend(compute_per_agent_records(bucket_records, bucket_start, bucket_end, period))
    result.append(
        compute_blended_record(bucket_records, bucket_start, bucket_end, period,
                               lifecycle_counts=lifecycle_counts)
    )
    return result


def compute_latest_bucket_records(
    records: list,
    now: datetime,
    period: str = "week",
    github_issues: Optional[list] = None,
) -> list:
    """Compute aggregate records for the latest complete bucket of the given period.

    Unlike compute_period_aggregates, this always computes the latest bucket
    regardless of whether it has already been aggregated, enabling the shell to
    do an idempotent replace: compare new rows against stored rows and only
    commit when they differ (issue #817).

    Returns [] when the latest bucket has no step records and no GitHub activity.
    """
    bucket_fn = _BUCKET_FUNCS[period]
    bucket_start, bucket_end = bucket_fn(now)
    return _compute_one_bucket(records, bucket_start, bucket_end, period, github_issues)


def compute_range_aggregates(
    records: list,
    from_date: datetime,
    to_date: datetime,
    period: str = "week",
    github_issues: Optional[list] = None,
    now: Optional[datetime] = None,
) -> list:
    """Compute aggregate records for all complete buckets in [from_date, to_date].

    Does not stop at already-aggregated buckets: every bucket in the range is
    recomputed so the caller can replace existing rows (issue #817).

    Buckets with neither step records nor GitHub activity produce no rows; their
    existing ledger rows must be removed by the caller (replace with empty).

    Returns records oldest-first.
    """
    buckets = _buckets_in_range(from_date, to_date, period, now=now)
    result = []
    for bucket_start, bucket_end in buckets:
        result.extend(_compute_one_bucket(records, bucket_start, bucket_end, period, github_issues))
    return result


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main() -> None:
    parser = argparse.ArgumentParser(
        description="Compute aggregate records for the given --period and write them to stdout as JSONL."
    )
    parser.add_argument(
        "--period", default="week", choices=sorted(_BUCKET_FUNCS),
        help="Aggregation period (default: week)",
    )
    parser.add_argument(
        "--now", default=None,
        help="Override current UTC time in ISO 8601 format (for testing/backfills)",
    )
    parser.add_argument(
        "--from", dest="from_date", default=None, metavar="DATE",
        help="Start of date range YYYY-MM-DD (range run; requires --to)",
    )
    parser.add_argument(
        "--to", dest="to_date", default=None, metavar="DATE",
        help="End of date range YYYY-MM-DD (range run; requires --from)",
    )
    parser.add_argument(
        "--list-buckets", action="store_true",
        help="Print bucket boundaries as TSV (timestamp_start TAB timestamp_end) and exit without reading the ledger",
    )
    args = parser.parse_args()

    if args.now:
        now = datetime.fromisoformat(args.now.rstrip("Z") + "+00:00")
    else:
        now = datetime.now(timezone.utc)

    from_date = None
    to_date = None
    if args.from_date:
        from_date = datetime.strptime(args.from_date, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    if args.to_date:
        to_date = datetime.strptime(args.to_date, "%Y-%m-%d").replace(
            hour=23, minute=59, second=59, microsecond=999999, tzinfo=timezone.utc,
        )

    if args.list_buckets:
        if from_date is not None and to_date is not None:
            try:
                buckets = _buckets_in_range(from_date, to_date, args.period, now=now)
            except ValueError as exc:
                print(f"ERROR: {exc}", file=sys.stderr)
                sys.exit(1)
        else:
            bucket_fn = _BUCKET_FUNCS[args.period]
            start, end = bucket_fn(now)
            buckets = [(start, end)]
        for start, end in buckets:
            print(
                start.strftime("%Y-%m-%dT%H:%M:%SZ")
                + "\t"
                + end.strftime("%Y-%m-%dT%H:%M:%SZ")
            )
        return

    records = read_records()

    github_failed = False
    github_issues = None
    repo = os.environ.get("REPO", "")
    if repo:
        try:
            github_issues = fetch_github_issues(repo)
        except Exception as exc:
            print(
                f"aggregate-metrics: GitHub issues query failed: {exc}",
                file=sys.stderr,
            )
            github_failed = True

    if from_date is not None and to_date is not None:
        try:
            aggregates = compute_range_aggregates(
                records, from_date, to_date, period=args.period,
                github_issues=github_issues, now=now,
            )
        except ValueError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            sys.exit(1)
    else:
        aggregates = compute_latest_bucket_records(
            records, now, period=args.period, github_issues=github_issues,
        )

    for rec in aggregates:
        print(json.dumps(rec, separators=(",", ":")))

    if github_failed:
        sys.exit(2)


if __name__ == "__main__":
    main()
