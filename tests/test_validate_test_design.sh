#!/usr/bin/env bash
# Tests for scripts/validate-test-design.sh outcome routing (issue #896).
#
# The wrapper turns the Python module's exit code into AI_AGILE_STATUS. A
# non-zero module exit must never surface as "complete".

set -euo pipefail

PASS=0
FAIL=0

pass() { echo "PASS: $1"; PASS=$((PASS + 1)); }
fail() { echo "FAIL: $1" >&2; FAIL=$((FAIL + 1)); }

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
SCRIPT="${REPO_ROOT}/scripts/validate-test-design.sh"

# Build an adopted throwaway repository: the real pipeline/ and scripts/lib are
# linked in, scripts/test.sh and docs/features/_steps/ exist, and a stub gh on
# PATH answers the artefact query with the body in $1 (empty for none).
make_root() {
    local artefact="$1"
    TMP="$(mktemp -d)"
    mkdir -p "${TMP}/scripts" "${TMP}/docs/features/_steps" "${TMP}/bin"
    ln -s "${REPO_ROOT}/pipeline" "${TMP}/pipeline"
    printf '#!/usr/bin/env bash\nexit 0\n' > "${TMP}/scripts/test.sh"
    mkdir -p "${TMP}/docs/features/demo"
    cat > "${TMP}/docs/features/demo/demo.feature" <<'FEATURE'
Feature: Demo

  @id:present-case
  Scenario: Present case
    Given a thing
    When it runs
    Then it passes
FEATURE
    printf '%s' "$artefact" > "${TMP}/artefact.txt"
    cat > "${TMP}/bin/gh" <<'GH'
#!/usr/bin/env bash
cat "$(dirname "$0")/../artefact.txt"
GH
    chmod +x "${TMP}/bin/gh"
}

run_step() {
    OUT="$(PATH="${TMP}/bin:${PATH}" REPO=o/r ISSUE_NUMBER=1 AI_AGILE_ROOT="$TMP" \
        bash "$SCRIPT" 2>/dev/null || true)"
    STATUS="$(echo "$OUT" | grep '^AI_AGILE_STATUS:' | tail -1)"
}

# A delivered case that is missing from the feature files blocks; it must not
# be reported as complete.
test_missing_delivered_case_blocks() {
    make_root '```json
{"pending": ["no-such/feature/case"]}
```'
    run_step
    if [[ "$STATUS" == "AI_AGILE_STATUS: blocked" ]]; then
        pass "a delivered case missing from the feature files blocks"
    else
        fail "expected blocked for a missing delivered case, got '${STATUS}'"
    fi
    rm -rf "$TMP"
}

# A repository without the testing process completes without doing anything.
test_unadopted_repository_completes() {
    make_root ''
    rm -rf "${TMP}/docs/features/_steps"
    run_step
    if [[ "$STATUS" == "AI_AGILE_STATUS: complete" ]]; then
        pass "an unadopted repository completes"
    else
        fail "expected complete for an unadopted repository, got '${STATUS}'"
    fi
    rm -rf "$TMP"
}

# Artefacts are append-only (P-11): the first run posts the inventory, a re-run
# posts a new one headed (Re-run), and neither rewrites the other.
test_feature_to_tests_reruns_post_a_headed_copy() {
    make_root ''
    sed -i 's/@id:present-case/@pending @id:present-case/' "${TMP}/docs/features/demo/demo.feature"
    cat > "${TMP}/bin/gh" <<'GH'
#!/usr/bin/env bash
dir="$(dirname "$0")/.."
if [[ "$*" == *"--method POST"* ]]; then
    printf '%s\n' "$*" | tr '\n' ' ' >> "${dir}/posts.txt"
    echo >> "${dir}/posts.txt"
    exit 0
fi
if [[ -s "${dir}/posts.txt" ]]; then echo 1; else echo 0; fi
GH
    for _ in 1 2; do
        PATH="${TMP}/bin:${PATH}" REPO=o/r ISSUE_NUMBER=1 AI_AGILE_ROOT="$TMP" \
            bash "${REPO_ROOT}/scripts/feature-to-tests.sh" >/dev/null 2>&1 || true
    done
    POSTS="$(wc -l < "${TMP}/posts.txt" 2>/dev/null || echo 0)"
    FIRST="$(sed -n 1p "${TMP}/posts.txt")"
    SECOND="$(sed -n 2p "${TMP}/posts.txt")"
    if [[ "$POSTS" -eq 2 && "$FIRST" != *"(Re-run)"* && "$SECOND" == *"(Re-run)"* ]]; then
        pass "feature-to-tests posts the inventory, then a headed (Re-run) copy"
    else
        fail "expected a plain post then a (Re-run) post, got ${POSTS} post(s)"
    fi
    rm -rf "$TMP"
}

# A failure to publish the inventory must block, not complete silently.
test_feature_to_tests_blocks_when_the_post_fails() {
    make_root ''
    sed -i 's/@id:present-case/@pending @id:present-case/' "${TMP}/docs/features/demo/demo.feature"
    cat > "${TMP}/bin/gh" <<'GH'
#!/usr/bin/env bash
if [[ "$*" == *"--method POST"* ]]; then exit 1; fi
echo 0
GH
    OUT="$(PATH="${TMP}/bin:${PATH}" REPO=o/r ISSUE_NUMBER=1 AI_AGILE_ROOT="$TMP" \
        bash "${REPO_ROOT}/scripts/feature-to-tests.sh" 2>/dev/null || true)"
    STATUS="$(echo "$OUT" | grep '^AI_AGILE_STATUS:' | tail -1)"
    if [[ "$STATUS" == "AI_AGILE_STATUS: blocked" ]]; then
        pass "feature-to-tests blocks when the inventory cannot be published"
    else
        fail "expected blocked when the post fails, got '${STATUS}'"
    fi
    rm -rf "$TMP"
}

test_missing_delivered_case_blocks
test_feature_to_tests_blocks_when_the_post_fails
test_feature_to_tests_reruns_post_a_headed_copy
test_unadopted_repository_completes

echo "${PASS} passed, ${FAIL} failed"
[[ "$FAIL" -eq 0 ]]
