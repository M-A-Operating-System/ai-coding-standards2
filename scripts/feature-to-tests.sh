#!/usr/bin/env bash
# feature-to-tests.sh -- pipeline step 03_execute/feature-to-tests (issue #896).
#
# Compiles the approved feature files for the change and publishes the case
# inventory as a structured artefact. Blocks on invalid Gherkin or a
# case-identity error. Completes with a note when the issue delivers no case.
#
# Environment (set by orchestrator): REPO, ISSUE_NUMBER, AI_AGILE_ROOT
# Optional: BRANCH (the build branch, used to record the approved revision)
#
# Emits AI_AGILE_STATUS: complete | blocked on stdout as the final line.

set -euo pipefail

# shellcheck source=lib/github-identity.sh
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)/lib/github-identity.sh"

: "${REPO:?REPO must be set}"
: "${ISSUE_NUMBER:?ISSUE_NUMBER must be set}"

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="${AI_AGILE_ROOT:-$(cd -- "$SCRIPT_DIR/.." && pwd)}"
PIPELINE_DIR="${REPO_ROOT}/pipeline"
FEATURES_DIR="${REPO_ROOT}/docs/features"

log() { echo "feature-to-tests: $*" >&2; }

# Collect approved revision from git HEAD, falling back to empty.
REVISION=""
if command -v git >/dev/null 2>&1 && git -C "$REPO_ROOT" rev-parse --git-dir >/dev/null 2>&1; then
    REVISION="$(git -C "$REPO_ROOT" rev-parse HEAD 2>/dev/null || true)"
fi

# Find all native Gherkin feature files in docs/features/.
FEATURE_FILES=()
if [[ -d "$FEATURES_DIR" ]]; then
    while IFS= read -r -d '' f; do
        FEATURE_FILES+=("$f")
    done < <(find "$FEATURES_DIR" -name "*.feature" -not -path "*/_steps/*" -print0 2>/dev/null | sort -z)
fi

if [[ ${#FEATURE_FILES[@]} -eq 0 ]]; then
    log "no .feature files found -- issue delivers no case"
    echo "feature-to-tests: no cases to compile; the issue delivers no native Gherkin scenarios"
    echo "AI_AGILE_STATUS: complete"
    exit 0
fi

log "found ${#FEATURE_FILES[@]} feature file(s)"

# Compile the case inventory via the Python module.
INVENTORY_JSON=""
ERR_FILE="$(mktemp "${AI_AGILE_SCRATCH:-${TMPDIR:-/tmp}}/feature-to-tests-err.XXXXXX")"
trap 'rm -f "${ERR_FILE}"' EXIT
if ! INVENTORY_JSON=$(python3 -I "${PIPELINE_DIR}/feature_to_tests.py" \
    --root "${FEATURES_DIR}" \
    --revision "${REVISION}" \
    "${FEATURE_FILES[@]}" 2>"${ERR_FILE}"); then
    ERR="$(cat "${ERR_FILE}" 2>/dev/null || true)"
    log "ERROR: ${ERR}"
    echo "feature-to-tests: blocked -- ${ERR}"
    echo "AI_AGILE_STATUS: blocked"
    exit 0
fi

PENDING_COUNT="$(python3 -c "import sys,json; d=json.loads(sys.stdin.read()); print(len(d.get('pending', [])))" <<< "$INVENTORY_JSON" 2>/dev/null || echo 0)"

if [[ "$PENDING_COUNT" -eq 0 ]]; then
    log "no pending cases found -- issue delivers no case"
    echo "feature-to-tests: no pending cases found; the issue delivers no new or changed scenarios"
    echo "AI_AGILE_STATUS: complete"
    exit 0
fi

log "compiled inventory: ${PENDING_COUNT} pending case(s)"

# Publish the case inventory as an artefact comment on the issue. Artefacts are
# append-only (P-11): a re-run posts a new comment headed (Re-run) and never
# rewrites the earlier one.
EXISTING="$(gh api --paginate "repos/${REPO}/issues/${ISSUE_NUMBER}/comments" \
    --jq '[.[] | select(.body | contains("ai-agile/artefact/v1 by 03_execute/feature-to-tests"))] | length' \
    2>/dev/null | awk '{s += $1} END {print s + 0}' || true)"
HEADING="## Case inventory"
if [[ "${EXISTING:-0}" -gt 0 ]]; then
    HEADING="## Case inventory (Re-run)"
fi

ARTEFACT_BODY="$(cat <<ARTEFACT
<!-- ai-agile/artefact/v1 by 03_execute/feature-to-tests -->

${HEADING}

${PENDING_COUNT} pending case(s) for issue #${ISSUE_NUMBER}.

\`\`\`json
${INVENTORY_JSON}
\`\`\`
ARTEFACT
)"

if ! gh api --method POST "repos/${REPO}/issues/${ISSUE_NUMBER}/comments" \
    -f "body=${ARTEFACT_BODY}" >/dev/null 2>&1; then
    log "ERROR: could not publish the case inventory"
    echo "feature-to-tests: blocked -- could not publish the case inventory"
    echo "AI_AGILE_STATUS: blocked"
    exit 0
fi

echo "AI_AGILE_STATUS: complete"
