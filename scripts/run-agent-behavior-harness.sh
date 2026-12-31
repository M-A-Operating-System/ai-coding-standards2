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
#
# Without --case-set, runs all case sets found in pipeline/cases/*.json.
# With --case <id>, runs only that one named case from the given case set.
# --dry-run prints what would run without invoking any agent.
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

while [[ $# -gt 0 ]]; do
    case "$1" in
        --case-set)  CASE_SET="$2";    shift 2 ;;
        --case)      SINGLE_CASE="$2"; shift 2 ;;
        --dry-run)   DRY_RUN=1;        shift   ;;
        *)           echo "run-agent-behavior-harness: unknown arg: $1" >&2; exit 1 ;;
    esac
done

log() { echo "harness: $*" >&2; }

# ---------------------------------------------------------------------------
# Discover case set files
# ---------------------------------------------------------------------------

if [[ -n "$CASE_SET" ]]; then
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
    local case_scratch="${SCRATCH}/case-${case_id}-run-${run_index}"

    mkdir -p "$case_scratch"

    local agent_prompt_file="${REPO_ROOT}/.claude/agents/${agent}.md"
    if [[ ! -f "$agent_prompt_file" ]]; then
        log "ERROR: agent prompt file not found: ${agent_prompt_file}"
        echo "blocked"
        return
    fi

    if (( DRY_RUN )); then
        log "dry-run: would invoke ${agent} with fixture ${fixture_path} (run ${run_index})"
        # Produce a stub result for dry-run mode.
        echo '{"outcome":"complete","summary":"dry-run stub"}' > "${case_scratch}/result.json"
    else
        # Build the user message from the fixture JSON.
        local fixture_content
        fixture_content="$(python3 -I -c "
import json, sys
with open('${fixture_path}') as f:
    d = json.load(f)
print('Agent behavior harness fixture:')
print(json.dumps(d, indent=2))
")"

        # Assemble environment for the agent invocation.
        local agent_env
        agent_env="$(python3 -I -c "
import json, os, sys
fixture = json.loads(open('${fixture_path}').read())
env = dict(os.environ)
env['AI_AGILE_SCRATCH'] = '${case_scratch}'
env['ISSUE_NUMBER'] = str(fixture.get('issue_number', '0'))
env['BRANCH'] = fixture.get('branch', 'issue-' + str(fixture.get('issue_number', '0')))
env['AI_AGILE_INVOCATION_MODE'] = fixture.get('invocation_mode', 'initial')
env['AI_AGILE_EXECUTION_MODE'] = 'headless'
# Write env to a temp file for export
import tempfile
tmpf = '${case_scratch}/agent.env'
with open(tmpf, 'w') as ef:
    for k, v in env.items():
        # Skip values with newlines -- they would break the env file.
        if '\n' not in str(v) and '\n' not in str(k):
            ef.write(f'{k}={v}\n')
print(tmpf)
")"

        # Invoke the agent via the claude CLI using the agent prompt file as system prompt.
        # This mirrors the orchestrator's invoke_agent but without the full streaming plumbing.
        set +e
        AI_AGILE_SCRATCH="${case_scratch}" \
        ISSUE_NUMBER="$(python3 -I -c "import json; d=json.load(open('${fixture_path}')); print(d.get('issue_number',0))")" \
        AI_AGILE_INVOCATION_MODE="$(python3 -I -c "import json; d=json.load(open('${fixture_path}')); print(d.get('invocation_mode','initial'))")" \
        AI_AGILE_EXECUTION_MODE="headless" \
        claude \
            --allowedTools "Bash,Read,Write,Edit,Glob,Grep" \
            --disallowedTools "Task,Agent,Skill" \
            --output-format text \
            --max-turns 25 \
            --system-prompt "${agent_prompt_file}" \
            -p "${fixture_content}" \
            > "${case_scratch}/claude_output.txt" 2>&1
        local _exit=$?
        set -e

        if [[ $_exit -ne 0 ]]; then
            log "WARN: claude exited ${_exit} for ${case_id} run ${run_index}"
        fi
    fi

    # Check assertions against result.json (or other observable outputs).
    local result_file="${case_scratch}/result.json"
    python3 -I - "${result_file}" "${assertions_json}" "${case_scratch}" <<'PYEOF'
import json, sys

result_file = sys.argv[1]
assertions_json = sys.argv[2]
scratch_dir = sys.argv[3]

assertions = json.loads(assertions_json)

passed = True
messages = []

# Load result.json if it exists.
result = None
if result_file:
    try:
        with open(result_file) as f:
            result = json.load(f)
    except (OSError, json.JSONDecodeError) as exc:
        pass

for a in assertions:
    kind = a.get("kind")

    if kind == "result_schema":
        if result is None:
            passed = False
            messages.append("FAIL result_schema: result.json missing or invalid JSON")
        else:
            messages.append("PASS result_schema")

    elif kind == "field_present":
        field = a.get("field", "")
        if result is None or field not in result:
            passed = False
            messages.append(f"FAIL field_present: '{field}' absent in result.json")
        else:
            messages.append(f"PASS field_present: '{field}'")

    elif kind == "field_eq":
        field = a.get("field", "")
        expected = a.get("expected")
        actual = (result or {}).get(field)
        if actual != expected:
            passed = False
            messages.append(f"FAIL field_eq: '{field}' expected={expected!r} got={actual!r}")
        else:
            messages.append(f"PASS field_eq: '{field}'={expected!r}")

    elif kind == "tool_action_in_trace":
        action = a.get("action", "")
        trace_file = f"{scratch_dir}/claude_output.txt"
        try:
            with open(trace_file) as f:
                trace = f.read()
            if action not in trace:
                passed = False
                messages.append(f"FAIL tool_action_in_trace: '{action}' not found in output")
            else:
                messages.append(f"PASS tool_action_in_trace: '{action}'")
        except OSError:
            passed = False
            messages.append(f"FAIL tool_action_in_trace: no output trace found")

    else:
        messages.append(f"SKIP unknown assertion kind: {kind!r}")

for m in messages:
    print(m)

sys.exit(0 if passed else 1)
PYEOF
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
    'cycle_id': '${cid}-run-\$\$',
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
