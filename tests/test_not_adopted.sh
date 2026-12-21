#!/usr/bin/env bash
# Tests for scripts/not-adopted.sh
#
# Covers the three acceptance scenarios from issue #896:
#   R1: no scripts/test.sh -> exits 0 (skip)
#   R2: no docs/features/_steps/ -> exits 0 (skip)
#   R3: both present -> exits 1 (run)

set -euo pipefail

PASS=0
FAIL=0

pass() { echo "PASS: $1"; PASS=$((PASS + 1)); }
fail() { echo "FAIL: $1" >&2; FAIL=$((FAIL + 1)); }

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
SCRIPT="${REPO_ROOT}/scripts/not-adopted.sh"

# ---------------------------------------------------------------------------
# Test R1: no scripts/test.sh -> exits 0 (skip)
# ---------------------------------------------------------------------------
test_no_test_script_exits_0() {
    TMP="$(mktemp -d)"
    mkdir -p "${TMP}/docs/features/_steps"
    # No scripts/test.sh; _steps/ exists but test.sh is absent.

    EXIT_CODE=0
    AI_AGILE_ROOT="$TMP" bash "$SCRIPT" || EXIT_CODE=$?

    if [[ "$EXIT_CODE" -eq 0 ]]; then
        pass "R1: exits 0 when scripts/test.sh is absent"
    else
        fail "R1: expected exit 0 when scripts/test.sh is absent, got ${EXIT_CODE}"
    fi

    rm -rf "$TMP"
}

# ---------------------------------------------------------------------------
# Test R2: no docs/features/_steps/ -> exits 0 (skip)
# ---------------------------------------------------------------------------
test_no_step_catalogue_exits_0() {
    TMP="$(mktemp -d)"
    mkdir -p "${TMP}/scripts"
    touch "${TMP}/scripts/test.sh"
    # No docs/features/_steps/; test.sh exists but _steps/ is absent.

    EXIT_CODE=0
    AI_AGILE_ROOT="$TMP" bash "$SCRIPT" || EXIT_CODE=$?

    if [[ "$EXIT_CODE" -eq 0 ]]; then
        pass "R2: exits 0 when docs/features/_steps/ is absent"
    else
        fail "R2: expected exit 0 when docs/features/_steps/ is absent, got ${EXIT_CODE}"
    fi

    rm -rf "$TMP"
}

# ---------------------------------------------------------------------------
# Test R3: both scripts/test.sh and docs/features/_steps/ present -> exits 1 (run)
# ---------------------------------------------------------------------------
test_adopted_repo_exits_1() {
    TMP="$(mktemp -d)"
    mkdir -p "${TMP}/scripts"
    mkdir -p "${TMP}/docs/features/_steps"
    touch "${TMP}/scripts/test.sh"

    EXIT_CODE=0
    AI_AGILE_ROOT="$TMP" bash "$SCRIPT" || EXIT_CODE=$?

    if [[ "$EXIT_CODE" -eq 1 ]]; then
        pass "R3: exits 1 when both scripts/test.sh and docs/features/_steps/ are present"
    else
        fail "R3: expected exit 1 for adopted repo, got ${EXIT_CODE}"
    fi

    rm -rf "$TMP"
}

# ---------------------------------------------------------------------------
# Run all tests
# ---------------------------------------------------------------------------
test_no_test_script_exits_0
test_no_step_catalogue_exits_0
test_adopted_repo_exits_1

echo ""
echo "Results: ${PASS} passed, ${FAIL} failed"
[[ "${FAIL}" -eq 0 ]]
