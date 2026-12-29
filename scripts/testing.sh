#!/usr/bin/env bash
# testing.sh -- pipeline step 03_execute/testing (issue #898, step 3.5).
#
# Runs scripts/test.sh in a throwaway worktree of the PR head with the
# configured test_scope and test_level. For each change type, records baseline
# and candidate evidence per 06 s7. Assertion failures return to the coder;
# infrastructure errors block.
#
# Parameters (from the pipeline.json parameters block, passed as AI_AGILE_PARAM_* env vars):
#   AI_AGILE_PARAM_TEST_SCOPE  -- test scope (default: all; use issue component: labels)
#   AI_AGILE_PARAM_TEST_LEVEL  -- test level (default: lite)
#
# Environment (set by orchestrator): REPO, ISSUE_NUMBER, AI_AGILE_ROOT, BRANCH
# Emits AI_AGILE_STATUS: complete | review | blocked on stdout as final line.

set -euo pipefail

# shellcheck source=lib/github-identity.sh
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)/lib/github-identity.sh"

: "${REPO:?REPO must be set}"
: "${ISSUE_NUMBER:?ISSUE_NUMBER must be set}"
: "${BRANCH:?BRANCH is required}"

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="${AI_AGILE_ROOT:-$(cd -- "$SCRIPT_DIR/.." && pwd)}"
SCRATCH="${AI_AGILE_SCRATCH:-${TMPDIR:-/tmp}}"

TEST_SCOPE="${AI_AGILE_PARAM_TEST_SCOPE:-all}"
TEST_LEVEL="${AI_AGILE_PARAM_TEST_LEVEL:-lite}"
OWNER="$(cut -d/ -f1 <<< "$REPO")"

log() { echo "testing: $*" >&2; }

# Repositories that have not adopted the testing process complete cleanly.
# The orchestrator does not yet honour skip_if (issue #888), so check here.
if bash "$SCRIPT_DIR/not-adopted.sh"; then
    log "testing process not adopted; nothing to do"
    echo "AI_AGILE_STATUS: complete"
    exit 0
fi

# --- worktree lifecycle ---

WORKTREES_TO_REMOVE=()

cleanup_worktrees() {
    for wt in "${WORKTREES_TO_REMOVE[@]+"${WORKTREES_TO_REMOVE[@]}"}"; do
        git -C "$REPO_ROOT" worktree remove --force "$wt" 2>/dev/null || true
    done
}
trap cleanup_worktrees EXIT

make_worktree() {
    local dir="$1" sha="$2"
    rm -rf "$dir"
    git -C "$REPO_ROOT" worktree add --detach "$dir" "$sha" >/dev/null 2>&1
    WORKTREES_TO_REMOVE+=("$dir")
}

# --- result classification ---

# Sets FAILURE_TYPE: pass | assertion_failure | setup_failure | unreadable_response | execution_error
classify_exit() {
    local exit_code="$1" output="$2"
    if [[ "$exit_code" -eq 0 ]]; then
        FAILURE_TYPE="pass"
    elif [[ "$exit_code" -eq 1 ]]; then
        if echo "$output" | grep -qE "^FAILED "; then
            FAILURE_TYPE="assertion_failure"
        elif echo "$output" | grep -qE "^(ERROR |tests/.*ERROR)"; then
            FAILURE_TYPE="setup_failure"
        elif echo "$output" | grep -qE "passed|failed|error|PASSED|FAILED|ERROR"; then
            # pytest produced recognisable summary output but no leading FAILED/ERROR lines
            FAILURE_TYPE="assertion_failure"
        else
            # exit 1 with no recognisable test output -- cannot interpret results
            FAILURE_TYPE="unreadable_response"
        fi
    else
        FAILURE_TYPE="execution_error"
    fi
}

# Runs scripts/test.sh in WORKTREE_DIR with trailing ARGS.
# Sets RUN_EXIT and RUN_OUTPUT.
run_in_worktree() {
    local worktree_dir="$1"
    shift
    local exit_code=0
    RUN_OUTPUT=$(cd "$worktree_dir" && bash scripts/test.sh "$@" 2>&1) || exit_code=$?
    RUN_EXIT=$exit_code
}

# --- fetch PR info ---

log "fetching origin/${BRANCH}"
git -C "$REPO_ROOT" fetch --quiet origin "$BRANCH"
CANDIDATE_SHA=$(git -C "$REPO_ROOT" rev-parse "origin/${BRANCH}")

PR_JSON=$(gh api "repos/${REPO}/pulls" \
    --method GET \
    -f "head=${OWNER}:${BRANCH}" \
    -f "state=open" \
    -f "per_page=1" \
    --jq '.[0] // empty' 2>/dev/null || true)

if [[ -z "$PR_JSON" ]]; then
    log "ERROR: no open PR for branch ${BRANCH}"
    echo "testing: no open PR found -- cannot run"
    echo "AI_AGILE_STATUS: blocked"
    exit 0
fi

PR_NUMBER=$(echo "$PR_JSON" | python3 -c "import sys,json; print(json.loads(sys.stdin.read())['number'])")
BASE_REF=$(echo "$PR_JSON" | python3 -c "import sys,json; print(json.loads(sys.stdin.read())['base']['ref'])")

log "PR #${PR_NUMBER}  base=${BASE_REF}  candidate=${CANDIDATE_SHA:0:8}"

# --- candidate run ---

CANDIDATE_DIR="${SCRATCH}/testing-candidate-${ISSUE_NUMBER}-$$"
make_worktree "$CANDIDATE_DIR" "$CANDIDATE_SHA"

log "candidate: scope=${TEST_SCOPE} level=${TEST_LEVEL}"
run_in_worktree "$CANDIDATE_DIR" --test-scope "$TEST_SCOPE" --test-level "$TEST_LEVEL"
CANDIDATE_EXIT=$RUN_EXIT
CANDIDATE_OUTPUT=$RUN_OUTPUT
classify_exit "$CANDIDATE_EXIT" "$CANDIDATE_OUTPUT"
CANDIDATE_FAILURE_TYPE=$FAILURE_TYPE
log "candidate result: exit=${CANDIDATE_EXIT} type=${CANDIDATE_FAILURE_TYPE}"

# --- issue classification and delivered cases ---

CLASSIFICATION=$(gh api "repos/${REPO}/issues/${ISSUE_NUMBER}" \
    --jq '[.labels[].name | select(startswith("classification:"))] | .[0] // "" | ltrimstr("classification:")' \
    2>/dev/null || true)
log "classification: ${CLASSIFICATION:-none}"

DELIVERED_CASE_IDS=()
FTT_ARTEFACT=$(gh api "repos/${REPO}/issues/${ISSUE_NUMBER}/comments" --paginate \
    --jq '[.[] | select(.body | contains("ai-agile/artefact/v1 by 03_execute/feature-to-tests")) | .body] | last // empty' \
    2>/dev/null || true)

if [[ -n "$FTT_ARTEFACT" ]]; then
    while IFS= read -r cid; do
        [[ -n "$cid" ]] && DELIVERED_CASE_IDS+=("$cid")
    done < <(echo "$FTT_ARTEFACT" | python3 -c "
import sys, re, json
body = sys.stdin.read()
m = re.search(r'\`\`\`json\s*(\{.*?\})\s*\`\`\`', body, re.DOTALL)
if m:
    d = json.loads(m.group(1))
    for cid in d.get('pending', d.get('cases', [])):
        print(cid)
" 2>/dev/null || true)
fi

# --- baseline evidence ---

BASELINE_STATUS="skipped"
BASELINE_EXIT=0
BASELINE_OUTPUT=""
BASELINE_FAILURE_TYPE="pass"
BASELINE2_STATUS="skipped"
BASELINE2_FAILURE_TYPE="pass"
BASELINE2_OUTPUT=""

git -C "$REPO_ROOT" fetch --quiet origin "$BASE_REF"
BASELINE_SHA=$(git -C "$REPO_ROOT" rev-parse "origin/${BASE_REF}")

needs_baseline=false
if [[ ("$CLASSIFICATION" == "enhancement" || "$CLASSIFICATION" == "bug") &&
      "${#DELIVERED_CASE_IDS[@]}" -gt 0 ]]; then
    needs_baseline=true
elif [[ "$CLASSIFICATION" == "security" ]]; then
    needs_baseline=true
fi

if [[ "$needs_baseline" == "true" ]]; then
    log "setting up baseline worktree (${BASELINE_SHA:0:8})"
    BASELINE_DIR="${SCRATCH}/testing-baseline-${ISSUE_NUMBER}-$$"
    make_worktree "$BASELINE_DIR" "$BASELINE_SHA"

    # Overlay test support from candidate: same test definitions, old implementation.
    if [[ -d "$CANDIDATE_DIR/tests" ]]; then
        mkdir -p "$BASELINE_DIR/tests"
        cp -a "$CANDIDATE_DIR/tests/." "$BASELINE_DIR/tests/"
    fi
    if [[ -d "$CANDIDATE_DIR/docs/features" ]]; then
        cp -a "$CANDIDATE_DIR/docs/features/." "$BASELINE_DIR/docs/features/" 2>/dev/null || true
    fi
    if [[ -f "$CANDIDATE_DIR/scripts/test.sh" ]]; then
        cp "$CANDIDATE_DIR/scripts/test.sh" "$BASELINE_DIR/scripts/test.sh"
    fi

    if [[ "$CLASSIFICATION" == "security" ]]; then
        log "baseline security functional pack: scope=${TEST_SCOPE} level=${TEST_LEVEL}"
        run_in_worktree "$BASELINE_DIR" --test-scope "$TEST_SCOPE" --test-level "$TEST_LEVEL"
    else
        CASE_ARGS=()
        for cid in "${DELIVERED_CASE_IDS[@]}"; do
            CASE_ARGS+=(--case-id "$cid")
        done
        log "baseline (first run): ${#DELIVERED_CASE_IDS[@]} case(s)"
        run_in_worktree "$BASELINE_DIR" "${CASE_ARGS[@]}"
    fi

    BASELINE_EXIT=$RUN_EXIT
    BASELINE_OUTPUT=$RUN_OUTPUT
    classify_exit "$BASELINE_EXIT" "$BASELINE_OUTPUT"
    BASELINE_FAILURE_TYPE=$FAILURE_TYPE
    BASELINE_STATUS="ran"
    log "baseline result: exit=${BASELINE_EXIT} type=${BASELINE_FAILURE_TYPE}"

    if [[ "$CLASSIFICATION" == "bug" ]]; then
        log "baseline (second run -- bug confirmation)"
        run_in_worktree "$BASELINE_DIR" "${CASE_ARGS[@]}"
        BASELINE2_EXIT=$RUN_EXIT
        BASELINE2_OUTPUT=$RUN_OUTPUT
        classify_exit "$BASELINE2_EXIT" "$BASELINE2_OUTPUT"
        BASELINE2_FAILURE_TYPE=$FAILURE_TYPE
        BASELINE2_STATUS="ran"
        log "baseline-2 result: type=${BASELINE2_FAILURE_TYPE}"
    fi
fi

# --- post report comment ---

REPORT="## Testing report (issue #${ISSUE_NUMBER})

**Candidate:** \`${CANDIDATE_SHA:0:12}\` (branch \`${BRANCH}\`)
**Base:** \`${BASELINE_SHA:0:12}\` (branch \`${BASE_REF}\`)
**Classification:** ${CLASSIFICATION:-unknown}
**Test scope:** \`${TEST_SCOPE}\` | **Test level:** \`${TEST_LEVEL}\`"

if [[ "${#DELIVERED_CASE_IDS[@]}" -gt 0 ]]; then
    REPORT+="
**Delivered cases:** ${DELIVERED_CASE_IDS[*]}"
fi

REPORT+="

### Candidate result: \`${CANDIDATE_FAILURE_TYPE}\`

\`\`\`
$(echo "$CANDIDATE_OUTPUT" | tail -40)
\`\`\`"

if [[ "$BASELINE_STATUS" == "ran" ]]; then
    REPORT+="

### Baseline result (run 1): \`${BASELINE_FAILURE_TYPE}\`

\`\`\`
$(echo "$BASELINE_OUTPUT" | tail -20)
\`\`\`"
fi

if [[ "$BASELINE2_STATUS" == "ran" ]]; then
    REPORT+="

### Baseline result (run 2): \`${BASELINE2_FAILURE_TYPE}\`

\`\`\`
$(echo "$BASELINE2_OUTPUT" | tail -20)
\`\`\`"
fi

gh api --method POST "repos/${REPO}/issues/${PR_NUMBER}/comments" \
    -f body="$REPORT" >/dev/null

# --- determine and emit status ---

FINAL_STATUS="complete"
STATUS_REASON=""

if [[ "$CANDIDATE_FAILURE_TYPE" == "execution_error" ||
      "$CANDIDATE_FAILURE_TYPE" == "unreadable_response" ]]; then
    FINAL_STATUS="blocked"
    STATUS_REASON="candidate infrastructure error: ${CANDIDATE_FAILURE_TYPE} (exit ${CANDIDATE_EXIT})"
elif [[ "$BASELINE_STATUS" == "ran" &&
        ("$BASELINE_FAILURE_TYPE" == "execution_error" ||
         "$BASELINE_FAILURE_TYPE" == "setup_failure" ||
         "$BASELINE_FAILURE_TYPE" == "unreadable_response") ]]; then
    FINAL_STATUS="blocked"
    STATUS_REASON="baseline infrastructure error: ${BASELINE_FAILURE_TYPE}"
elif [[ "$BASELINE2_STATUS" == "ran" &&
        ("$BASELINE2_FAILURE_TYPE" == "execution_error" ||
         "$BASELINE2_FAILURE_TYPE" == "setup_failure" ||
         "$BASELINE2_FAILURE_TYPE" == "unreadable_response") ]]; then
    FINAL_STATUS="blocked"
    STATUS_REASON="baseline-2 infrastructure error: ${BASELINE2_FAILURE_TYPE}"
elif [[ "$CANDIDATE_FAILURE_TYPE" == "assertion_failure" ||
        "$CANDIDATE_FAILURE_TYPE" == "setup_failure" ]]; then
    FINAL_STATUS="review"
    STATUS_REASON="candidate test failures (scope=${TEST_SCOPE} level=${TEST_LEVEL})"
elif [[ "$CLASSIFICATION" == "enhancement" && "$BASELINE_STATUS" == "ran" ]]; then
    if [[ "$BASELINE_FAILURE_TYPE" == "pass" ]]; then
        FINAL_STATUS="blocked"
        STATUS_REASON="test disputed: enhancement case passes on baseline -- send to test-writer"
    elif [[ "$BASELINE_FAILURE_TYPE" != "assertion_failure" ]]; then
        FINAL_STATUS="blocked"
        STATUS_REASON="baseline non-assertion failure: ${BASELINE_FAILURE_TYPE}"
    fi
elif [[ "$CLASSIFICATION" == "bug" && "$BASELINE_STATUS" == "ran" ]]; then
    if [[ "$BASELINE_FAILURE_TYPE" == "pass" || "$BASELINE2_FAILURE_TYPE" == "pass" ]]; then
        FINAL_STATUS="blocked"
        STATUS_REASON="test disputed: bug does not reproduce on baseline -- send to test-writer for review"
    elif [[ "$BASELINE_FAILURE_TYPE" != "assertion_failure" ]]; then
        FINAL_STATUS="blocked"
        STATUS_REASON="baseline non-assertion failure: ${BASELINE_FAILURE_TYPE}"
    elif [[ "$BASELINE2_STATUS" == "ran" && "$BASELINE2_FAILURE_TYPE" != "assertion_failure" ]]; then
        FINAL_STATUS="blocked"
        STATUS_REASON="baseline-2 non-assertion failure: ${BASELINE2_FAILURE_TYPE}"
    fi
elif [[ "$CLASSIFICATION" == "security" && "$BASELINE_STATUS" == "ran" ]]; then
    if [[ "$BASELINE_FAILURE_TYPE" != "pass" ]]; then
        FINAL_STATUS="blocked"
        STATUS_REASON="security baseline functional pack failed: ${BASELINE_FAILURE_TYPE}"
    fi
fi

if [[ -n "$STATUS_REASON" ]]; then
    log "${FINAL_STATUS}: ${STATUS_REASON}"
    echo "testing: ${STATUS_REASON}"
fi

echo "AI_AGILE_STATUS: ${FINAL_STATUS}"
