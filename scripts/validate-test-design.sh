#!/usr/bin/env bash
# validate-test-design.sh -- pipeline step 03_execute/validate-test-design (issue #896).
#
# Validates test design against the step catalogue and runs delivered cases on
# the baseline (06 s5.4). On success, removes @pending from exactly the
# delivered cases and commits the change. Returns to test-writer when the
# baseline produces a result that requires it.
#
# Environment (set by orchestrator): REPO, ISSUE_NUMBER, AI_AGILE_ROOT
# Optional: BRANCH (the build branch name)
#
# Emits AI_AGILE_STATUS: complete | review | blocked on stdout as the final line.

set -euo pipefail

# shellcheck source=lib/github-identity.sh
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)/lib/github-identity.sh"

: "${REPO:?REPO must be set}"
: "${ISSUE_NUMBER:?ISSUE_NUMBER must be set}"

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="${AI_AGILE_ROOT:-$(cd -- "$SCRIPT_DIR/.." && pwd)}"
PIPELINE_DIR="${REPO_ROOT}/pipeline"

log() { echo "validate-test-design: $*" >&2; }

# Collect the delivered case IDs from the feature-to-tests artefact on the
# issue, if present.  When absent, the Python module defaults to all @pending
# cases in docs/features/.
CASE_ID_ARGS=()
FTT_ARTEFACT=$(gh api "repos/${REPO}/issues/${ISSUE_NUMBER}/comments" --paginate \
    --jq '[.[] | select(.body | contains("ai-agile/artefact/v1 by 03_execute/feature-to-tests")) | .body] | last // empty' \
    2>/dev/null || true)

if [[ -n "$FTT_ARTEFACT" ]]; then
    # Extract case IDs from the JSON block in the artefact.
    PENDING_IDS=$(echo "$FTT_ARTEFACT" | python3 -c "
import sys, re, json
body = sys.stdin.read()
m = re.search(r'\`\`\`json\s*(\{.*?\})\s*\`\`\`', body, re.DOTALL)
if m:
    d = json.loads(m.group(1))
    for cid in d.get('pending', []):
        print(cid)
" 2>/dev/null || true)
    while IFS= read -r cid; do
        [[ -n "$cid" ]] && CASE_ID_ARGS+=(--case-id "$cid")
    done <<< "$PENDING_IDS"
fi

# Run the Python validation module.
RESULT_JSON=""
EXIT_CODE=0
ERR_FILE="$(mktemp "${AI_AGILE_SCRATCH:-${TMPDIR:-/tmp}}/vtd-err.XXXXXX")"
trap 'rm -f "${ERR_FILE}"' EXIT
if ! RESULT_JSON=$(python3 -I "${PIPELINE_DIR}/validate_test_design.py" \
    --repo-root "${REPO_ROOT}" \
    "${CASE_ID_ARGS[@]}" \
    2>"${ERR_FILE}"); then
    EXIT_CODE=$?
fi

ERR="$(cat "${ERR_FILE}" 2>/dev/null || true)"

case "$EXIT_CODE" in
    0)
        # Success: commit the @pending removals if any files were updated.
        UPDATED_FILES=$(echo "$RESULT_JSON" | python3 -c "
import sys, json
d = json.loads(sys.stdin.read())
for f in d.get('files_updated', []):
    print(f)
" 2>/dev/null || true)

        if [[ -n "$UPDATED_FILES" ]]; then
            log "committing @pending removals"
            while IFS= read -r fpath; do
                [[ -n "$fpath" ]] && git -C "$REPO_ROOT" add "$fpath"
            done <<< "$UPDATED_FILES"

            STAGED=$(git -C "$REPO_ROOT" diff --cached --name-only 2>/dev/null || true)
            if [[ -n "$STAGED" ]]; then
                git -C "$REPO_ROOT" commit \
                    -m "validate-test-design: remove @pending from delivered cases (#${ISSUE_NUMBER})"
            fi
        fi

        SUMMARY=$(echo "$RESULT_JSON" | python3 -c "
import sys, json
d = json.loads(sys.stdin.read())
print(d.get('summary', 'complete'))
" 2>/dev/null || true)
        log "${SUMMARY}"
        echo "AI_AGILE_STATUS: complete"
        ;;
    2)
        # Review: return to test-writer.
        REASON=$(echo "$ERR" | python3 -c "
import sys, json
try:
    d = json.loads(sys.stdin.read())
    print(d.get('summary', 'baseline validation failed'))
except Exception:
    import sys as s; s.stdout.write('baseline validation failed')
" 2>/dev/null || echo "baseline validation failed")
        log "review: ${REASON}"
        echo "validate-test-design: ${REASON}"
        echo "AI_AGILE_STATUS: review"
        ;;
    3)
        # Diff-safety violation.
        REASON=$(echo "$ERR" | python3 -c "
import sys, json
try:
    d = json.loads(sys.stdin.read())
    print(d.get('summary', 'diff safety violation'))
except Exception:
    sys.stdout.write('diff safety violation')
" 2>/dev/null || echo "diff safety violation")
        log "blocked: ${REASON}"
        echo "validate-test-design: ${REASON}"
        echo "AI_AGILE_STATUS: blocked"
        ;;
    *)
        # Blocked.
        REASON=$(echo "$ERR" | python3 -c "
import sys, json
try:
    d = json.loads(sys.stdin.read())
    print(d.get('summary', 'validation failed'))
except Exception:
    sys.stdout.write('validation failed')
" 2>/dev/null || echo "validation failed")
        log "blocked: ${REASON}"
        echo "validate-test-design: ${REASON}"
        echo "AI_AGILE_STATUS: blocked"
        ;;
esac
