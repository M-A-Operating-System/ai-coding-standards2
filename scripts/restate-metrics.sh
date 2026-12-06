#!/usr/bin/env bash
# restate-metrics.sh -- restate all derived metrics for a date range.
#
# Consolidates restatement of PDD measurements, weekly aggregates, and daily
# aggregates into a single idempotent command. Run after a framework upgrade
# that changes metric definitions, or whenever derived rows need to be rebuilt.
#
# Usage:
#   restate-metrics.sh [--from YYYY-MM-DD] [--to YYYY-MM-DD] \
#                      [--periods week,day] [--skip-pdd] [--dry-run]
#
# With no arguments: restates from the earliest step record in the ledger to
# yesterday (UTC), for both week and day periods, including PDD measurements.
#
# --from YYYY-MM-DD  First date to restate (default: date of earliest step record)
# --to   YYYY-MM-DD  Last date to restate, UTC inclusive (default: yesterday UTC)
# --periods P[,P]    Comma-separated subset of periods to restate: week, day
# --skip-pdd         Do not restate PDD measurements
# --dry-run          Pass --dry-run to every underlying step; nothing is written
#
# Order of operations:
#   1. PDD measurements (pipeline/calculate_pdd_measurements.py --backfill)
#   2. Weekly aggregates  (scripts/aggregate-metrics.sh --period week)
#   3. Daily aggregates   (scripts/aggregate-metrics.sh --period day)
#
# Ranges wider than one walk-limit window (52 weekly buckets / 366 days) are split
# into consecutive windows run oldest first. Weekly windows end on a Sunday so
# each touches at most 52 weekly buckets even when the range starts mid-week. A failure in any window stops the run
# and reports which window failed; earlier commits remain intact, and re-running
# is idempotent.
#
# All sibling scripts and Python files are resolved relative to this script,
# not via AI_AGILE_ROOT, so the script works both in the framework repo and when
# the framework is a submodule in a consuming repo.
#
# Required env: REPO (owner/name), GH_TOKEN or GITHUB_TOKEN (or AI_AGILE_BOT_TOKEN,
#   resolved via lib/github-identity.sh), git access to the ai-agile/metrics branch.
#
# Exit code: 0 for complete, non-zero for blocked or partial.
# Emits exactly one final AI_AGILE_STATUS: line: complete or blocked.

set -euo pipefail

# ---------------------------------------------------------------------------
# Script path resolution (script-relative, never AI_AGILE_ROOT)
# ---------------------------------------------------------------------------
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
SUBMODULE_ROOT="$(dirname -- "$SCRIPT_DIR")"
AGGREGATE_SCRIPT="${SCRIPT_DIR}/aggregate-metrics.sh"
PDD_SCRIPT="${SUBMODULE_ROOT}/pipeline/calculate_pdd_measurements.py"
METRICS_BRANCH="ai-agile/metrics"
METRICS_FILE="records.jsonl"

# Resolve the system identity once (MI-7: one place, never per-script).
# shellcheck source=lib/github-identity.sh
. "${SCRIPT_DIR}/lib/github-identity.sh"

# ---------------------------------------------------------------------------
# Argument parsing
# ---------------------------------------------------------------------------
DRY_RUN=0
SKIP_PDD=0
FROM_DATE=""
TO_DATE=""
PERIODS="week,day"

while [[ $# -gt 0 ]]; do
    case "${1}" in
        --dry-run) DRY_RUN=1 ;;
        --skip-pdd) SKIP_PDD=1 ;;
        --from)
            if [[ -z "${2:-}" ]]; then
                echo "restate-metrics: ERROR: --from requires an argument" >&2
                exit 1
            fi
            FROM_DATE="${2}"; shift ;;
        --from=*)
            FROM_DATE="${1#--from=}"
            if [[ -z "$FROM_DATE" ]]; then
                echo "restate-metrics: ERROR: --from requires an argument" >&2
                exit 1
            fi ;;
        --to)
            if [[ -z "${2:-}" ]]; then
                echo "restate-metrics: ERROR: --to requires an argument" >&2
                exit 1
            fi
            TO_DATE="${2}"; shift ;;
        --to=*)
            TO_DATE="${1#--to=}"
            if [[ -z "$TO_DATE" ]]; then
                echo "restate-metrics: ERROR: --to requires an argument" >&2
                exit 1
            fi ;;
        --periods)
            if [[ -z "${2:-}" ]]; then
                echo "restate-metrics: ERROR: --periods requires an argument" >&2
                exit 1
            fi
            PERIODS="${2}"; shift ;;
        --periods=*)
            PERIODS="${1#--periods=}"
            if [[ -z "$PERIODS" ]]; then
                echo "restate-metrics: ERROR: --periods requires an argument" >&2
                exit 1
            fi ;;
        *)
            echo "restate-metrics: ERROR: unknown argument: ${1}" >&2
            exit 1
            ;;
    esac
    shift
done

# ---------------------------------------------------------------------------
# Validate explicitly supplied dates before anything else, so invalid input can
# never cause a remote git operation. Defaults are validated after they resolve.
# ---------------------------------------------------------------------------
_early_err=$(python3 -I -c "
import sys
from datetime import date, datetime, timezone

def parse(s):
    try:
        return date.fromisoformat(s)
    except (ValueError, AttributeError):
        return None

raw_from, raw_to = sys.argv[1], sys.argv[2]
today = datetime.now(timezone.utc).date()
f = parse(raw_from) if raw_from else None
t = parse(raw_to) if raw_to else None
if raw_from and f is None:
    print('unparseable --from date: ' + raw_from)
elif raw_to and t is None:
    print('unparseable --to date: ' + raw_to)
elif f is not None and t is not None and f > t:
    print('--from (' + raw_from + ') is after --to (' + raw_to + ')')
elif f is not None and f >= today:
    print('--from date (' + raw_from + ') must be in the past')
elif t is not None and t >= today:
    print('--to date (' + raw_to + ') must be in the past')
" "$FROM_DATE" "$TO_DATE" 2>&1 || true)
if [[ -n "$_early_err" ]]; then
    echo "restate-metrics: ERROR: ${_early_err}" >&2
    exit 1
fi

# ---------------------------------------------------------------------------
# Validate --periods before touching anything
# ---------------------------------------------------------------------------
PERIOD_LIST=()
IFS=',' read -ra _PERIOD_TOKENS <<< "$PERIODS"
for _p in "${_PERIOD_TOKENS[@]}"; do
    _p="${_p// /}"
    case "$_p" in
        week|day) PERIOD_LIST+=("$_p") ;;
        "")  ;;
        *)
            echo "restate-metrics: ERROR: unknown period '${_p}' (expected week or day)" >&2
            exit 1
            ;;
    esac
done
if [[ ${#PERIOD_LIST[@]} -eq 0 ]]; then
    echo "restate-metrics: ERROR: --periods must include at least one of: week, day" >&2
    exit 1
fi

# ---------------------------------------------------------------------------
# Environment validation -- before any ledger or GitHub access
# ---------------------------------------------------------------------------
if [[ -z "${REPO:-}" ]]; then
    echo "restate-metrics: ERROR: REPO is not set" >&2
    exit 1
fi
if [[ -z "${GH_TOKEN:-}" && -z "${GITHUB_TOKEN:-}" ]]; then
    echo "restate-metrics: ERROR: no GitHub token set (GH_TOKEN or GITHUB_TOKEN)" >&2
    exit 1
fi

if ! git ls-remote --exit-code origin "refs/heads/${METRICS_BRANCH}" >/dev/null 2>&1; then
    echo "restate-metrics: ERROR: metrics branch '${METRICS_BRANCH}' does not exist" >&2
    exit 1
fi

# ---------------------------------------------------------------------------
# Script existence checks -- after env validation, before date resolution
# ---------------------------------------------------------------------------
if [[ ! -f "$AGGREGATE_SCRIPT" ]]; then
    echo "restate-metrics: ERROR: aggregate-metrics.sh not found at ${AGGREGATE_SCRIPT}" >&2
    exit 1
fi
if [[ ! -f "$PDD_SCRIPT" ]]; then
    echo "restate-metrics: ERROR: calculate_pdd_measurements.py not found at ${PDD_SCRIPT}" >&2
    exit 1
fi

# ---------------------------------------------------------------------------
# Fetch the metrics branch so origin/ ref is current
# ---------------------------------------------------------------------------
git fetch -q origin "refs/heads/${METRICS_BRANCH}:refs/remotes/origin/${METRICS_BRANCH}" 2>/dev/null || true

# ---------------------------------------------------------------------------
# Resolve FROM_DATE default: date of the earliest step record in the ledger
# ---------------------------------------------------------------------------
if [[ -z "$FROM_DATE" ]]; then
    FROM_DATE=$(git show "origin/${METRICS_BRANCH}:${METRICS_FILE}" 2>/dev/null | python3 -I -c "
import json, sys
dates = []
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    try:
        r = json.loads(line)
        if r.get('period') is None and r.get('record_type') != 'pdd_measurements' and not r.get('event'):
            ts = r.get('timestamp_start', '')
            if ts and len(ts) >= 10:
                dates.append(ts[:10])
    except Exception:
        pass
dates.sort()
if dates:
    print(dates[0])
" 2>/dev/null || true)
    if [[ -z "$FROM_DATE" ]]; then
        echo "restate-metrics: ERROR: no step records found in the ledger; provide --from explicitly" >&2
        exit 1
    fi
fi

# ---------------------------------------------------------------------------
# Resolve TO_DATE default: yesterday UTC
# ---------------------------------------------------------------------------
if [[ -z "$TO_DATE" ]]; then
    TO_DATE=$(python3 -I -c "
from datetime import datetime, timedelta, timezone
yesterday = datetime.now(timezone.utc).date() - timedelta(days=1)
print(yesterday.isoformat())
")
fi

# ---------------------------------------------------------------------------
# Date range validation -- before touching the ledger
# ---------------------------------------------------------------------------
_validation_err=$(python3 -I -c "
import sys
from datetime import date, datetime, timezone

def parse(s):
    try:
        return date.fromisoformat(s)
    except (ValueError, AttributeError):
        return None

f = parse(sys.argv[1])
t = parse(sys.argv[2])
today = datetime.now(timezone.utc).date()
if f is None:
    print('unparseable --from date: ' + sys.argv[1])
elif t is None:
    print('unparseable --to date: ' + sys.argv[2])
elif f > t:
    print('--from (' + sys.argv[1] + ') is after --to (' + sys.argv[2] + ')')
elif f >= today:
    print('--from date (' + sys.argv[1] + ') must be in the past')
elif t >= today:
    print('--to date (' + sys.argv[2] + ') must be in the past')
" "$FROM_DATE" "$TO_DATE" 2>&1 || true)

if [[ -n "$_validation_err" ]]; then
    echo "restate-metrics: ERROR: ${_validation_err}" >&2
    exit 1
fi

# ---------------------------------------------------------------------------
# Window splitting: split a date range into windows that fit the walk limit
#   week: windows end on a Sunday, 52 weekly buckets from the first week's Monday
#   day:  365 days per window (fits within the 366-day walk limit)
# Output: one "FROM\tTO" line per window, oldest first
# ---------------------------------------------------------------------------
_split_windows() {
    local _period="$1" _from="$2" _to="$3"
    python3 -I -c "
from datetime import date, timedelta
import sys

from_d = date.fromisoformat(sys.argv[1])
to_d = date.fromisoformat(sys.argv[2])
period = sys.argv[3]

if period == 'week':
    # Weekly buckets run Monday..Sunday. A window must cover at most 52 of them,
    # and a window that starts mid-week still touches its first (partial) bucket,
    # so end each window on the Sunday that closes the 52nd bucket from the
    # Monday of the window's first week.
    cur = from_d
    while cur <= to_d:
        first_monday = cur - timedelta(days=cur.weekday())
        win_end = min(first_monday + timedelta(days=52 * 7 - 1), to_d)
        print(cur.isoformat() + '\t' + win_end.isoformat())
        cur = win_end + timedelta(days=1)
elif period == 'day':
    # One bucket per day; 365 days fits within the 366-day walk limit.
    cur = from_d
    while cur <= to_d:
        win_end = min(cur + timedelta(days=364), to_d)
        print(cur.isoformat() + '\t' + win_end.isoformat())
        cur = win_end + timedelta(days=1)
else:
    print('unsupported period: ' + period, file=sys.stderr)
    sys.exit(1)
" "$_from" "$_to" "$_period"
}

# ---------------------------------------------------------------------------
# Run a sub-script step, relay its output (minus its own AI_AGILE_STATUS line),
# and return 0 only when that step emitted AI_AGILE_STATUS: complete.
#
# Usage: _run_step LABEL CMD [ARGS...]
# Sets _STEP_STATUS to the step's AI_AGILE_STATUS value.
# ---------------------------------------------------------------------------
_STEP_STATUS=""
_run_step() {
    local _label="$1"; shift
    echo "--- ${_label}"
    local _rc=0
    local _out
    _out=$("$@" 2>&1) || _rc=$?
    _STEP_STATUS=$(printf '%s\n' "$_out" | grep '^AI_AGILE_STATUS:' | tail -1 | sed 's/^AI_AGILE_STATUS: *//')
    # Relay the step's output, suppressing its AI_AGILE_STATUS line (we emit one at the end)
    if [[ -n "$_out" ]]; then
        printf '%s\n' "$_out" | grep -v '^AI_AGILE_STATUS:' || true
    fi
    # A non-zero exit is always a failure, even if the step printed "complete"
    # first; a missing status line is a failure too.
    if (( _rc != 0 )) || [[ "$_STEP_STATUS" != "complete" ]]; then
        return 1
    fi
    return 0
}

# ---------------------------------------------------------------------------
# Execution: PDD measurements, then per-period aggregate windows
# ---------------------------------------------------------------------------
STEPS_RUN=0
WINDOWS_RUN=0

# Step 1: PDD measurements (single call for the full range)
if (( SKIP_PDD == 0 )); then
    pdd_args=(python3 -I "$PDD_SCRIPT" --backfill --from "$FROM_DATE" --to "$TO_DATE")
    (( DRY_RUN )) && pdd_args+=(--dry-run)

    if ! _run_step "restate PDD measurements: ${FROM_DATE}..${TO_DATE}" "${pdd_args[@]}"; then
        echo "restate-metrics: ERROR: PDD measurements step failed (status: ${_STEP_STATUS:-no status})" >&2
        echo "AI_AGILE_STATUS: blocked"
        exit 1
    fi
    STEPS_RUN=$((STEPS_RUN + 1))
fi

# Steps 2+: aggregate metrics per period, split into walk-limit windows
for _period in "${PERIOD_LIST[@]}"; do
    # Compute the windows first so a failure is seen (process substitution would
    # swallow the exit status and leave a zero-window "complete" run).
    if ! _windows=$(_split_windows "$_period" "$FROM_DATE" "$TO_DATE") || [[ -z "$_windows" ]]; then
        echo "restate-metrics: ERROR: could not compute ${_period} windows for ${FROM_DATE}..${TO_DATE}" >&2
        echo "AI_AGILE_STATUS: blocked"
        exit 1
    fi
    while IFS=$'\t' read -r _win_from _win_to; do
        WINDOWS_RUN=$((WINDOWS_RUN + 1))

        agg_args=(bash "$AGGREGATE_SCRIPT" --period "$_period" --from "$_win_from" --to "$_win_to")
        (( DRY_RUN )) && agg_args+=(--dry-run)

        if ! _run_step "restate ${_period} aggregates: ${_win_from}..${_win_to}" "${agg_args[@]}"; then
            echo "restate-metrics: ERROR: ${_period} aggregates failed for window ${_win_from}..${_win_to} (status: ${_STEP_STATUS:-no status})" >&2
            echo "AI_AGILE_STATUS: blocked"
            exit 1
        fi
        STEPS_RUN=$((STEPS_RUN + 1))
    done <<< "$_windows"
done

# ---------------------------------------------------------------------------
# Summary and final status
# ---------------------------------------------------------------------------
_dry_note=""
(( DRY_RUN )) && _dry_note=" (dry run)"
echo "restate-metrics: complete${_dry_note} -- ${STEPS_RUN} step(s), ${WINDOWS_RUN} aggregate window(s), range ${FROM_DATE}..${TO_DATE}" >&2
echo "AI_AGILE_STATUS: complete"
exit 0
