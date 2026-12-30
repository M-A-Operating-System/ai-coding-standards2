#!/usr/bin/env bash
# measure-testing-process.sh -- scripted pipeline step for testing process metrics.
#
# Runs pipeline/testing_process_metrics.py to compute all process and vocabulary
# measures defined in 06_testing-strategy.md section 11 and
# 07_step-catalogue.md section 10:
#
#   Process:   scenarios realised, drift count, pending count and oldest age,
#              bugs per week by where found and by root-cause class.
#   Vocabulary: steps matched, phrases per kind, code-backed share,
#               executor mutation score.
#
# On the first run, records baselines to pipeline/testing-process-baselines.json
# and commits them. On subsequent runs, reports each measure against its baseline.
#
# Emits AI_AGILE_STATUS: complete | blocked as the last stdout line.
# All diagnostic output goes to stderr.
#
# --dry-run (STD-ARCH-036): prints the report without committing the baselines
# file, even on first run.
#
# Required env (injected by the orchestrator):
#   AI_AGILE_ROOT -- absolute path to the consuming repo root
#   REPO          -- owner/repo of the consuming repository
#   AI_AGILE_SCRATCH -- per-run scratch directory

set -euo pipefail

DRY_RUN=0
if [[ "${1:-}" == "--dry-run" ]]; then
    DRY_RUN=1
fi

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
SUBMODULE_ROOT="$(dirname -- "$SCRIPT_DIR")"
PYTHON_SCRIPT="${SUBMODULE_ROOT}/pipeline/testing_process_metrics.py"
REPO_ROOT="${AI_AGILE_ROOT:-${SUBMODULE_ROOT}}"
BASELINES_FILE="${REPO_ROOT}/pipeline/testing-process-baselines.json"

if [[ ! -f "$PYTHON_SCRIPT" ]]; then
    echo "measure-testing-process: ERROR: not found: ${PYTHON_SCRIPT}" >&2
    echo "AI_AGILE_STATUS: blocked"
    exit 0
fi

SCRATCH="${AI_AGILE_SCRATCH:-/tmp}"
tmpdir=$(mktemp -d)
trap 'rm -rf -- "$tmpdir"' EXIT
json_out="${tmpdir}/metrics.json"
stderr_file="${tmpdir}/stderr"

# Run the script.
_py_exit=0
python3 -I "$PYTHON_SCRIPT" \
    --features "${REPO_ROOT}/docs/features" \
    --baselines "$BASELINES_FILE" \
    --repo "${REPO:-}" \
    --json \
    > "$json_out" 2>"$stderr_file" || _py_exit=$?

if [[ -s "$stderr_file" ]]; then
    cat -- "$stderr_file" >&2
fi

if [[ $_py_exit -ne 0 ]]; then
    echo "measure-testing-process: ERROR: testing_process_metrics.py failed (exit ${_py_exit})" >&2
    echo "AI_AGILE_STATUS: blocked"
    exit 0
fi

# Print the human-readable report (runs the script again in report mode).
python3 -I "$PYTHON_SCRIPT" \
    --features "${REPO_ROOT}/docs/features" \
    --baselines "$BASELINES_FILE" \
    --repo "${REPO:-}" \
    2>/dev/null || true

# If no baselines file exists yet, record it now.
if [[ ! -f "$BASELINES_FILE" ]]; then
    if (( DRY_RUN )); then
        echo "measure-testing-process: DRY RUN -- baselines not yet recorded; would write ${BASELINES_FILE}" >&2
    else
        python3 -I "$PYTHON_SCRIPT" \
            --features "${REPO_ROOT}/docs/features" \
            --baselines "$BASELINES_FILE" \
            --repo "${REPO:-}" \
            --record-baseline \
            > /dev/null 2>&1 || true

        if [[ -f "$BASELINES_FILE" ]]; then
            echo "measure-testing-process: recording baseline to ${BASELINES_FILE}" >&2
            git -C "$REPO_ROOT" add -- "$BASELINES_FILE"
            git -C "$REPO_ROOT" diff --cached --quiet || \
                git -C "$REPO_ROOT" commit \
                    -m "metrics: record testing-process baselines" \
                    -- "$BASELINES_FILE"
        fi
    fi
fi

echo "AI_AGILE_STATUS: complete"
