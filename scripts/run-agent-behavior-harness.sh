#!/usr/bin/env bash
# run-agent-behavior-harness.sh -- agent behavior harness runner (issue #1024).
#
# Reads pipeline/cases/<case-set>.json, runs each nominated agent against its
# fixed fixture using the orchestrator's existing prompt assembly, checks the
# declared assertions, and emits pass-rate metrics through the existing metrics
# reporting mechanism. No separate log, report, or metrics store is created.
#
# Usage:
#   run-agent-behavior-harness.sh [--case-set <name>] [--case <id>] [--dry-run]
#                                 [--from-last-merge]
#
# Without --case-set, runs all case sets found in pipeline/cases/*.json.
# With --case <id>, runs only that one named case from the given case set.
# --dry-run prints what would run without invoking any agent.
# --from-last-merge runs only the case sets affected by the files the latest
# commit on the checked-out branch changed (an agent prompt, .claude/AGENTS.md
# or a case or fixture file) and does nothing when none of them changed. The
# orchestrator does not evaluate a step's path_filter, so the script applies it.
#
# Required env (injected by the orchestrator):
#   AI_AGILE_ROOT -- absolute path to the consuming repo root
#
# Optional env:
#   REPO          -- owner/repo (passed to append-metrics-record.sh)
#   AI_AGILE_METRICS_BRANCH        -- metrics ledger branch
#   AI_AGILE_METRICS_FILE          -- metrics ledger path on that branch
#   AI_AGILE_METRICS_COMMIT_MESSAGE -- commit message for the metrics append
#
# Emits AI_AGILE_STATUS: complete | blocked on stdout as final line.

set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="${AI_AGILE_ROOT:-$(cd -- "$SCRIPT_DIR/.." && pwd)}"
SCRATCH="${AI_AGILE_SCRATCH:-${TMPDIR:-/tmp}/harness-$$}"

CASE_SET=""
SINGLE_CASE=""
DRY_RUN=0
FROM_LAST_MERGE=0

while [[ $# -gt 0 ]]; do
    case "$1" in
        --case-set)  CASE_SET="$2";    shift 2 ;;
        --case)      SINGLE_CASE="$2"; shift 2 ;;
        --dry-run)   DRY_RUN=1;        shift   ;;
        --from-last-merge) FROM_LAST_MERGE=1; shift ;;
        *)           echo "run-agent-behavior-harness: unknown arg: $1" >&2; exit 1 ;;
    esac
done

log() { echo "harness: $*" >&2; }

# The orchestrator tells every step its flow. The on-merge flow runs only the case
# sets the merged change affects; the nightly flow and a local run run what they name.
if [[ "${AI_AGILE_FLOW:-}" == "agent-behavior-harness-on-merge" ]]; then
    FROM_LAST_MERGE=1
fi

# ---------------------------------------------------------------------------
# Discover case set files
# ---------------------------------------------------------------------------

if (( FROM_LAST_MERGE )); then
    changed="$(git -C "$REPO_ROOT" diff --name-only HEAD^1 HEAD 2>/dev/null | paste -sd, -)"
    mapfile -t affected < <(python3 -I "${REPO_ROOT}/pipeline/harness_cases.py" select \
        --cases-dir "${REPO_ROOT}/pipeline/cases" --paths "${changed}")
    if [[ ${#affected[@]} -eq 0 ]]; then
        log "no agent prompt, prompt assembly or case file changed in the last merge; nothing to run"
        echo "AI_AGILE_STATUS: complete"
        exit 0
    fi
    CASE_FILES=()
    for name in "${affected[@]}"; do
        CASE_FILES+=("${REPO_ROOT}/pipeline/cases/${name}.json")
    done
    log "affected case sets: ${affected[*]}"
elif [[ -n "$CASE_SET" ]]; then
    CASE_FILES=("${REPO_ROOT}/pipeline/cases/${CASE_SET}.json")
else
    mapfile -t CASE_FILES < <(find "${REPO_ROOT}/pipeline/cases" -maxdepth 1 -name "*.json" | sort)
fi

if [[ ${#CASE_FILES[@]} -eq 0 ]]; then
    log "ERROR: no case files found under ${REPO_ROOT}/pipeline/cases/"
    echo "AI_AGILE_STATUS: blocked"
    exit 0
fi

# ---------------------------------------------------------------------------
# Python helper: run one agent invocation and check assertions
# ---------------------------------------------------------------------------

run_case_once() {
    local case_id="$1"
    local agent="$2"
    local fixture_path="$3"
    local assertions_json="$4"
    local run_index="$5"
    local work="${SCRATCH}/case-${case_id}-run-${run_index}"

    mkdir -p "$work"

    if [[ ! -f "${REPO_ROOT}/.claude/agents/${agent}.md" ]]; then
        log "ERROR: agent prompt file not found for ${agent}"
        return 1
    fi

    # The orchestrator's own prompt assembly, tool grants and turn budget,
    # with the fixture standing in for the GitHub work item.
    local meta
    meta="$(python3 "${REPO_ROOT}/pipeline/harness_prompt.py" --agent "${agent}" \
        --fixture "${fixture_path}" --cwd "${work}" --case-id "${case_id}" \
        --prompt-out "${work}/prompt.txt")" || return 1
    local agent_scratch max_turns
    agent_scratch="$(printf '%s' "$meta" | python3 -I -c "import json,sys; print(json.load(sys.stdin)['scratch'])")"
    max_turns="$(printf '%s' "$meta" | python3 -I -c "import json,sys; print(json.load(sys.stdin)['max_turns'])")"
    mapfile -t allowed_tools < <(printf '%s' "$meta" | python3 -I -c "import json,sys; print('\n'.join(json.load(sys.stdin)['allowed_tools']))")
    mapfile -t denied_tools < <(printf '%s' "$meta" | python3 -I -c "import json,sys; print('\n'.join(json.load(sys.stdin)['denied_tools']))")

    rm -rf "$agent_scratch"
    mkdir -p "$agent_scratch"
    echo "" > "${work}/claude_output.txt"

    if (( DRY_RUN )); then
        log "dry-run: would invoke ${agent} with fixture ${fixture_path} (run ${run_index})"
        echo "{\"outcome\":\"complete\",\"summary\":\"dry-run stub ${case_id}\"}" > "${agent_scratch}/result.json"
    else
        set +e
        ( cd "$work" && AI_AGILE_SCRATCH="${agent_scratch}" AI_AGILE_EXECUTION_MODE="headless" \
            claude \
                --allowedTools "${allowed_tools[@]}" \
                --disallowedTools "${denied_tools[@]}" \
                --output-format text \
                --max-turns "${max_turns}" \
                -p "$(cat "${work}/prompt.txt")" \
                > "${work}/claude_output.txt" 2>&1 )
        local _exit=$?
        set -e
        if [[ $_exit -ne 0 ]]; then
            log "WARN: claude exited ${_exit} for ${case_id} run ${run_index}"
        fi
    fi

    local rc=0
    python3 -I "${REPO_ROOT}/pipeline/harness_cases.py" check \
        --result "${agent_scratch}/result.json" --trace "${work}/claude_output.txt" \
        --case-id "${case_id}" --assertions "${assertions_json}" || rc=1
    rm -rf "$agent_scratch"
    return $rc
}

# ---------------------------------------------------------------------------
# Main loop over case files and cases
# ---------------------------------------------------------------------------

HARNESS_EXIT=0
TOTAL_CASES=0
TOTAL_RUNS=0
TOTAL_PASSED=0
TOTAL_FAILED=0

mkdir -p "$SCRATCH"
trap 'rm -rf -- "$SCRATCH"' EXIT

for case_file in "${CASE_FILES[@]}"; do
    if [[ ! -f "$case_file" ]]; then
        log "ERROR: case file not found: ${case_file}"
        HARNESS_EXIT=1
        continue
    fi

    cs_id="$(python3 -I -c "import json; d=json.load(open('${case_file}')); print(d.get('case_set','unknown'))")"
    mapfile -t case_ids < <(python3 -I -c "
import json
with open('${case_file}') as f:
    d = json.load(f)
for c in d.get('cases', []):
    if '${SINGLE_CASE}' == '' or c['id'] == '${SINGLE_CASE}':
        print(c['id'])
")

    if [[ ${#case_ids[@]} -eq 0 ]]; then
        if [[ -n "$SINGLE_CASE" ]]; then
            log "WARN: case '${SINGLE_CASE}' not found in ${case_file}"
        fi
        continue
    fi

    for cid in "${case_ids[@]}"; do
        agent="$(python3 -I -c "
import json
with open('${case_file}') as f:
    d = json.load(f)
for c in d.get('cases', []):
    if c['id'] == '${cid}':
        print(c['agent'])
        break
")"
        run_count="$(python3 -I -c "
import json
with open('${case_file}') as f:
    d = json.load(f)
for c in d.get('cases', []):
    if c['id'] == '${cid}':
        print(c.get('run_count', 1))
        break
")"
        min_pass_rate="$(python3 -I -c "
import json
with open('${case_file}') as f:
    d = json.load(f)
for c in d.get('cases', []):
    if c['id'] == '${cid}':
        print(c.get('min_pass_rate', 1.0))
        break
")"
        fixture_rel="$(python3 -I -c "
import json
with open('${case_file}') as f:
    d = json.load(f)
for c in d.get('cases', []):
    if c['id'] == '${cid}':
        print(c.get('fixture', ''))
        break
")"
        assertions_json="$(python3 -I -c "
import json
with open('${case_file}') as f:
    d = json.load(f)
for c in d.get('cases', []):
    if c['id'] == '${cid}':
        print(json.dumps(c.get('assertions', [])))
        break
")"
        fixture_path="${REPO_ROOT}/${fixture_rel}"

        log "case ${cid}: agent=${agent} runs=${run_count} min_pass_rate=${min_pass_rate}"
        TOTAL_CASES=$(( TOTAL_CASES + 1 ))

        case_passed=0
        case_failed=0
        for (( i=1; i<=run_count; i++ )); do
            log "  run ${i}/${run_count} ..."
            TOTAL_RUNS=$(( TOTAL_RUNS + 1 ))
            if run_case_once "${cid}" "${agent}" "${fixture_path}" "${assertions_json}" "$i" >&2; then
                log "  run ${i}: PASSED"
                case_passed=$(( case_passed + 1 ))
                TOTAL_PASSED=$(( TOTAL_PASSED + 1 ))
            else
                log "  run ${i}: FAILED"
                case_failed=$(( case_failed + 1 ))
                TOTAL_FAILED=$(( TOTAL_FAILED + 1 ))
            fi
        done

        # Compute pass rate for this case.
        actual_pass_rate="$(python3 -I -c "
p=${case_passed}; f=${case_failed}; t=p+f
print(0.0 if t == 0 else round(p/t, 4))
")"
        log "case ${cid}: passed=${case_passed} failed=${case_failed} pass_rate=${actual_pass_rate} min=${min_pass_rate}"

        # Emit a metrics record for this case via the existing mechanism.
        if [[ -n "${AI_AGILE_METRICS_BRANCH:-}" ]] && ! (( DRY_RUN )); then
            ts_now="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
            record_file="${SCRATCH}/metrics-${cid}.json"
            python3 -I -c "
import json
rec = {
    'timestamp_start': '${ts_now}',
    'timestamp_end': '${ts_now}',
    'github_issue_number': None,
    'agent_id': 'harness/${cid}',
    'cycle_id': '${cid}-runs-${run_count}',
    'duration_ms': 0,
    'input_tokens': None,
    'output_tokens': None,
    'retry_count': 0,
    'retry_errors': [],
    'classification': 'harness',
    'harness_case_id': '${cid}',
    'harness_cases_total': 1,
    'harness_runs_total': ${run_count},
    'harness_runs_passed': ${case_passed},
    'harness_runs_failed': ${case_failed},
    'harness_pass_rate': ${actual_pass_rate},
}
print(json.dumps(rec))
" > "$record_file"
            bash "${SCRIPT_DIR}/append-metrics-record.sh" "$record_file" || \
                log "WARN: metrics append failed for ${cid}"
        fi

        # Check if this case meets its minimum pass rate.
        meets="$(python3 -I -c "
p=${actual_pass_rate}; m=${min_pass_rate}
print('yes' if p >= m else 'no')
")"
        if [[ "$meets" == "no" ]]; then
            log "FAIL: case ${cid} pass_rate=${actual_pass_rate} below min=${min_pass_rate}"
        fi
    done
done

# Log overall summary.
log "summary: cases=${TOTAL_CASES} runs=${TOTAL_RUNS} passed=${TOTAL_PASSED} failed=${TOTAL_FAILED}"

# The harness step always reports complete (individual case failures are logged
# but do not block the pipeline -- they are quality signals, not build blockers).
if [[ $HARNESS_EXIT -ne 0 ]]; then
    echo "AI_AGILE_STATUS: blocked"
else
    echo "AI_AGILE_STATUS: complete"
fi
