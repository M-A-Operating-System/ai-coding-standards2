#!/usr/bin/env bash
# aggregate-metrics.sh -- metrics aggregation scheduled pipeline step.
#
# Reads records.jsonl from the ai-agile/metrics branch, computes per-agent and
# blended aggregate records for a bucket (or range of buckets), and replaces
# any existing aggregate rows for those buckets with the freshly recomputed rows
# via replace-metrics-record.sh.
#
# SCHEDULED RUN (no --from/--to):
#   Recomputes the latest complete bucket for --period (the previous Mon-Sun
#   week by default, or the previous complete calendar day with --period day).
#   Commits nothing if the recomputed rows are identical to the stored rows
#   (ignoring each row's cycle_id).
#
# RANGE RUN (--from YYYY-MM-DD --to YYYY-MM-DD):
#   Recomputes and replaces aggregate rows for every complete bucket of --period
#   that overlaps the given date range.  All replaced buckets land in a single
#   commit.  A bucket that now yields no source records has its old rows removed.
#   Commits nothing if the recomputed rows are identical to the stored rows.
#   Invalid date arguments (--from after --to, a future date, an unparseable
#   date) cause a non-zero exit before reading or writing the ledger.
#
# --dry-run (STD-ARCH-036): performs the same read and computation as a real
# run, but skips the replace-metrics-record.sh call. Reports per-bucket which
# rows would be replaced and added, not merely that rows exist.
#
# Aggregate rows are identifiable by:
#   agent_id == "metrics-aggregator"        (blended total row)
#   period   == "week" or "day"             (both per-agent and blended rows)
#
# Emits AI_AGILE_STATUS: complete | blocked as the last stdout line.
# All diagnostic output goes to stderr.
#
# HISTORICAL BACKFILL COMMANDS (operator step, run after the lifecycle-count-metrics
# PR merges; the PR itself does not write to the real ledger):
#
#   YESTERDAY=$(date -u -d "yesterday" +%Y-%m-%d 2>/dev/null || date -u -v-1d +%Y-%m-%d)
#   ./scripts/aggregate-metrics.sh --period week --from 2026-05-05 --to $YESTERDAY --dry-run
#   ./scripts/aggregate-metrics.sh --period week --from 2026-05-05 --to $YESTERDAY
#   ./scripts/aggregate-metrics.sh --period day  --from 2026-05-05 --to $YESTERDAY --dry-run
#   ./scripts/aggregate-metrics.sh --period day  --from 2026-05-05 --to $YESTERDAY
#
# The dry-run commands print every row that would be written (naming each bucket by
# period and date range) without committing to the ledger; verify the output before
# running without --dry-run.
#
# Required env (injected by the orchestrator):
#   (none for path resolution -- metrics_aggregator.py is located via SUBMODULE_ROOT)

set -euo pipefail

DRY_RUN=0
PERIOD="week"
FROM_DATE=""
TO_DATE=""
while [[ $# -gt 0 ]]; do
    case "${1}" in
        --dry-run) DRY_RUN=1 ;;
        --period)
            if [[ -z "${2:-}" ]]; then
                echo "aggregate-metrics: ERROR: --period requires an argument" >&2
                echo "AI_AGILE_STATUS: blocked"
                exit 0
            fi
            PERIOD="${2}"
            shift
            ;;
        --period=*) PERIOD="${1#--period=}" ;;
        --from)
            if [[ -z "${2:-}" ]]; then
                echo "aggregate-metrics: ERROR: --from requires an argument" >&2
                exit 1
            fi
            FROM_DATE="${2}"
            shift
            ;;
        --from=*) FROM_DATE="${1#--from=}" ;;
        --to)
            if [[ -z "${2:-}" ]]; then
                echo "aggregate-metrics: ERROR: --to requires an argument" >&2
                exit 1
            fi
            TO_DATE="${2}"
            shift
            ;;
        --to=*) TO_DATE="${1#--to=}" ;;
        *)
            echo "aggregate-metrics: ERROR: unknown argument: ${1}" >&2
            echo "AI_AGILE_STATUS: blocked"
            exit 0
            ;;
    esac
    shift
done

# ---------------------------------------------------------------------------
# Date range validation -- must happen before any ledger access.
# ---------------------------------------------------------------------------
if [[ -n "$FROM_DATE" || -n "$TO_DATE" ]]; then
    if [[ -z "$FROM_DATE" || -z "$TO_DATE" ]]; then
        echo "aggregate-metrics: ERROR: --from and --to must both be provided" >&2
        exit 1
    fi

    validation_err=$(python3 -I -c "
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

    if [[ -n "$validation_err" ]]; then
        echo "aggregate-metrics: ERROR: ${validation_err}" >&2
        exit 1
    fi
fi

# ---------------------------------------------------------------------------
# Script path resolution
# ---------------------------------------------------------------------------
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
SUBMODULE_ROOT="$(dirname -- "$SCRIPT_DIR")"
AGGREGATOR="${SUBMODULE_ROOT}/pipeline/metrics_aggregator.py"
REPLACE_SCRIPT="${SCRIPT_DIR}/replace-metrics-record.sh"

if [[ ! -f "$AGGREGATOR" ]]; then
    echo "aggregate-metrics: ERROR: metrics_aggregator.py not found at ${AGGREGATOR}" >&2
    echo "AI_AGILE_STATUS: blocked"
    exit 0
fi

if [[ ! -f "$REPLACE_SCRIPT" ]]; then
    echo "aggregate-metrics: ERROR: replace-metrics-record.sh not found at ${REPLACE_SCRIPT}" >&2
    echo "AI_AGILE_STATUS: blocked"
    exit 0
fi

METRICS_BRANCH="ai-agile/metrics"
METRICS_FILE="records.jsonl"

tmpdir=$(mktemp -d)
trap 'rm -rf -- "$tmpdir"' EXIT
stderr_file="${tmpdir}/stderr"
records_file="${tmpdir}/records.jsonl"
bucket_index="${tmpdir}/bucket_index.txt"

# ---------------------------------------------------------------------------
# Get the list of buckets to operate on (no ledger access here).
# ---------------------------------------------------------------------------
# One timestamp for the whole run, passed to both aggregator calls, so a run that
# straddles a bucket boundary cannot list one bucket and compute another.
RUN_NOW=$(python3 -I -c "from datetime import datetime, timezone; print(datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'))")
agg_args=("--period" "$PERIOD" "--now" "$RUN_NOW")
if [[ -n "$FROM_DATE" ]]; then
    agg_args+=("--from" "$FROM_DATE" "--to" "$TO_DATE")
fi

if ! python3 -I "$AGGREGATOR" "${agg_args[@]}" --list-buckets > "$bucket_index" 2>"$stderr_file"; then
    echo "aggregate-metrics: ERROR: --list-buckets failed:" >&2
    cat -- "$stderr_file" >&2
    echo "AI_AGILE_STATUS: blocked"
    exit 0
fi

if [[ ! -s "$bucket_index" ]]; then
    echo "aggregate-metrics: no complete buckets in the requested range" >&2
    echo "AI_AGILE_STATUS: complete"
    exit 0
fi

# Read bucket list into arrays.
bucket_starts=()
while IFS=$'\t' read -r bstart _bend; do
    bucket_starts+=("$bstart")
done < "$bucket_index"

# ---------------------------------------------------------------------------
# Run the aggregator to compute new rows (this also fetches the ledger).
# ---------------------------------------------------------------------------
GITHUB_FAILED=0
_aggregator_exit=0
python3 -I "$AGGREGATOR" "${agg_args[@]}" > "$records_file" 2>"$stderr_file" \
    || _aggregator_exit=$?
if [[ $_aggregator_exit -ne 0 ]]; then
    if [[ $_aggregator_exit -eq 2 ]]; then
        GITHUB_FAILED=1
        echo "aggregate-metrics: WARNING: GitHub issues query failed -- lifecycle counts omitted from new rows" >&2
    else
        echo "aggregate-metrics: ERROR: metrics_aggregator.py failed (exit ${_aggregator_exit}):" >&2
        cat -- "$stderr_file" >&2
        echo "AI_AGILE_STATUS: blocked"
        exit 0
    fi
fi
if [[ -s "$stderr_file" ]]; then
    echo "aggregate-metrics: metrics_aggregator.py stderr:" >&2
    cat -- "$stderr_file" >&2
fi

record_count=0
if [[ -s "$records_file" ]]; then
    record_count=$(grep -c . -- "$records_file")
fi

# ---------------------------------------------------------------------------
# Build the AGGREGATE_KEYS JSON (the set of period+timestamp_start pairs
# whose existing rows must be removed before writing the new ones).
# ---------------------------------------------------------------------------
aggregate_keys_json=$(python3 -I -c "
import json, sys
period = sys.argv[1]
starts = sys.argv[2:]
print(json.dumps([{'period': period, 'timestamp_start': s} for s in starts]))
" "$PERIOD" "${bucket_starts[@]}")

bucket_count=${#bucket_starts[@]}

# ---------------------------------------------------------------------------
# Idempotency check: compare new rows to existing rows in the ledger,
# excluding cycle_id (a per-run uuid4 that changes even when data is unchanged).
# If identical, skip the commit.
# ---------------------------------------------------------------------------
normalize_py="${tmpdir}/normalize.py"
cat > "$normalize_py" << 'PYEOF'
import json, sys
result = []
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    try:
        r = json.loads(line)
        r.pop('cycle_id', None)
        result.append(json.dumps(r, sort_keys=True))
    except Exception:
        pass
result.sort()
for item in result:
    print(item)
PYEOF

new_normalized=$(python3 -I "$normalize_py" < "$records_file")

existing_normalized=$(
    git show "origin/${METRICS_BRANCH}:${METRICS_FILE}" 2>/dev/null | python3 -I -c "
import json, sys
agg_keys = json.loads(sys.argv[1])
key_set = {(k['period'], k['timestamp_start']) for k in agg_keys}
result = []
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    try:
        r = json.loads(line)
        if (r.get('period'), r.get('timestamp_start')) in key_set:
            r.pop('cycle_id', None)
            result.append(json.dumps(r, sort_keys=True))
    except Exception:
        pass
result.sort()
for item in result:
    print(item)
" "$aggregate_keys_json" 2>/dev/null || true
)

rows_changed=1
if [[ "$new_normalized" == "$existing_normalized" ]]; then
    rows_changed=0
fi

# ---------------------------------------------------------------------------
# Dry-run reporting.
# ---------------------------------------------------------------------------
if (( DRY_RUN )); then
    echo "aggregate-metrics: DRY RUN -- would process ${bucket_count} bucket(s) for period '${PERIOD}':" >&2
    # Name exactly what would change: the stored rows that would be replaced and
    # the recomputed rows that would be added, per bucket (STD-ARCH-036).
    existing_file="${tmpdir}/existing_rows.jsonl"
    printf '%s\n' "$existing_normalized" > "$existing_file"
    for bstart in "${bucket_starts[@]}"; do
        python3 -I -c "
import json, sys
period, bstart, existing_path, new_path = sys.argv[1:5]

def rows(path):
    out = []
    with open(path) as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except Exception:
                continue
            if r.get('period') == period and r.get('timestamp_start') == bstart:
                out.append(r)
    return out

def label(r):
    return 'agent_id=%s period=%s timestamp_start=%s timestamp_end=%s' % (
        r.get('agent_id'), r.get('period'), r.get('timestamp_start'), r.get('timestamp_end'))

old_rows = rows(existing_path)
new_rows = rows(new_path)
print('  bucket %s: replace %d existing row(s), add %d new row(s)' % (bstart, len(old_rows), len(new_rows)), file=sys.stderr)
for r in old_rows:
    print('    remove: ' + label(r), file=sys.stderr)
for r in new_rows:
    print('    add:    ' + label(r), file=sys.stderr)
" "$PERIOD" "$bstart" "$existing_file" "$records_file" || echo "  bucket ${bstart}: (could not summarise rows)" >&2
    done
    if (( rows_changed == 0 )); then
        echo "aggregate-metrics: DRY RUN -- rows are identical to stored rows; no commit would occur" >&2
    else
        echo "aggregate-metrics: DRY RUN -- rows differ from stored rows; a commit would occur" >&2
    fi
    if (( GITHUB_FAILED )); then
        echo "AI_AGILE_STATUS: blocked"
    else
        echo "AI_AGILE_STATUS: complete"
    fi
    exit 0
fi

# ---------------------------------------------------------------------------
# Idempotency: skip commit when rows are unchanged.
# ---------------------------------------------------------------------------
if (( rows_changed == 0 )); then
    echo "aggregate-metrics: recomputed rows identical to stored rows -- nothing to commit" >&2
    if (( GITHUB_FAILED )); then
        echo "AI_AGILE_STATUS: blocked"
    else
        echo "AI_AGILE_STATUS: complete"
    fi
    exit 0
fi

# ---------------------------------------------------------------------------
# Fail-closed: when GitHub query failed, do not replace buckets that already
# carry lifecycle counts in the ledger -- writing count-less rows would destroy
# that data.  Buckets with no existing lifecycle counts (new buckets, or buckets
# aggregated before lifecycle metrics were added) may still be replaced.
# ---------------------------------------------------------------------------
if (( GITHUB_FAILED )); then
    if echo "$existing_normalized" | grep -q '"count_issues_created"'; then
        echo "aggregate-metrics: GitHub query failed and existing rows already carry lifecycle counts -- skipping replace to preserve them" >&2
        echo "AI_AGILE_STATUS: blocked"
        exit 0
    fi
fi

# ---------------------------------------------------------------------------
# Commit all replaced buckets in one atomic replace call.
# ---------------------------------------------------------------------------
range_label="${PERIOD}"
if [[ -n "$FROM_DATE" ]]; then
    range_label="${PERIOD} range ${FROM_DATE}..${TO_DATE}"
fi

if ! AI_AGILE_METRICS_BRANCH="$METRICS_BRANCH" \
     AI_AGILE_METRICS_FILE="$METRICS_FILE" \
     AI_AGILE_METRICS_COMMIT_MESSAGE="metrics: ${range_label} (${bucket_count} bucket(s), ${record_count} record(s))" \
     AI_AGILE_METRICS_RETRIES="3" \
     AI_AGILE_METRICS_AGGREGATE_KEYS="$aggregate_keys_json" \
     bash "$REPLACE_SCRIPT" "$records_file"; then
    echo "aggregate-metrics: ERROR: replace-metrics-record.sh failed" >&2
    echo "AI_AGILE_STATUS: blocked"
    exit 0
fi

if (( GITHUB_FAILED )); then
    echo "aggregate-metrics: replaced ${record_count} record(s) across ${bucket_count} bucket(s) (blocked: GitHub issues query failed)" >&2
    echo "AI_AGILE_STATUS: blocked"
else
    echo "aggregate-metrics: replaced ${record_count} record(s) across ${bucket_count} bucket(s)" >&2
    echo "AI_AGILE_STATUS: complete"
fi
