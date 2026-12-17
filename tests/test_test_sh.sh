#!/usr/bin/env bash
# Tests for scripts/test.sh
#
# Tests each CLI argument and all error cases.  A fake 'pytest' script records
# the arguments it was called with, so no real tests are executed.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
TEST_SH="$REPO_ROOT/scripts/test.sh"

PASS=0
FAIL=0

pass() { echo "PASS: $1"; PASS=$((PASS + 1)); }
fail() { echo "FAIL: $1" >&2; FAIL=$((FAIL + 1)); }

# --- setup: fake pytest in a temp bin dir ---

FAKE_BIN=$(mktemp -d)
ARGS_FILE="$FAKE_BIN/pytest_args.txt"

cat > "$FAKE_BIN/pytest" << PYEOF
#!/usr/bin/env bash
# Record all arguments to a file so tests can inspect them.
printf '%s\n' "\$@" > "$ARGS_FILE"
exit 0
PYEOF
chmod +x "$FAKE_BIN/pytest"

cleanup() {
    rm -rf "$FAKE_BIN"
}
trap cleanup EXIT

run_sh() {
    PATH="$FAKE_BIN:$PATH" bash "$TEST_SH" "$@"
}

args_contain() {
    # Check that the recorded args file contains the given string.
    # Use -- so patterns starting with '-' are not treated as flags.
    grep -qF -- "$1" "$ARGS_FILE" 2>/dev/null
}

# ---------------------------------------------------------------------------
# 1. No arguments: runs all, full (default)
# ---------------------------------------------------------------------------

rm -f "$ARGS_FILE"
if run_sh; then
    if args_contain "not pending"; then
        pass "no-args: excludes pending"
    else
        fail "no-args: should include 'not pending' in marker expr"
    fi
    if ! args_contain "lite"; then
        pass "no-args: does not filter by lite"
    else
        fail "no-args: should not include 'lite' marker"
    fi
    if args_contain "tests/"; then
        pass "no-args: runs tests/"
    else
        fail "no-args: should run tests/ by default"
    fi
else
    fail "no-args: should exit 0"
fi

# ---------------------------------------------------------------------------
# 2. --test-level lite: adds lite marker to expression
# ---------------------------------------------------------------------------

rm -f "$ARGS_FILE"
if run_sh --test-level lite; then
    if args_contain "lite" && args_contain "not pending"; then
        pass "--test-level lite: marker expr includes lite and not pending"
    else
        fail "--test-level lite: expected 'lite' and 'not pending' in marker expr"
    fi
else
    fail "--test-level lite: should exit 0"
fi

# ---------------------------------------------------------------------------
# 3. --test-level full (explicit): no lite filter
# ---------------------------------------------------------------------------

rm -f "$ARGS_FILE"
if run_sh --test-level full; then
    if args_contain "not pending" && ! args_contain "lite"; then
        pass "--test-level full: not pending, no lite"
    else
        fail "--test-level full: expected 'not pending' but no 'lite'"
    fi
else
    fail "--test-level full: should exit 0"
fi

# ---------------------------------------------------------------------------
# 4. --test-level invalid: exits non-zero with error message
# ---------------------------------------------------------------------------

err_output=$(run_sh --test-level invalid 2>&1 || true)
if echo "$err_output" | grep -qi "invalid"; then
    pass "--test-level invalid: error message mentions invalid"
else
    fail "--test-level invalid: should print error message"
fi

if ! run_sh --test-level invalid 2>/dev/null; then
    pass "--test-level invalid: exits non-zero"
else
    fail "--test-level invalid: should exit non-zero"
fi

# ---------------------------------------------------------------------------
# 5. --test-scope known component: adds component marker
# ---------------------------------------------------------------------------

rm -f "$ARGS_FILE"
if run_sh --test-scope testing; then
    if args_contain "testing" && args_contain "not pending"; then
        pass "--test-scope testing: marker expr includes testing and not pending"
    else
        fail "--test-scope testing: expected 'testing' and 'not pending' in args"
    fi
else
    fail "--test-scope testing: should exit 0"
fi

# ---------------------------------------------------------------------------
# 6. --test-scope all (explicit): no component filter
# ---------------------------------------------------------------------------

rm -f "$ARGS_FILE"
if run_sh --test-scope all; then
    if args_contain "not pending"; then
        pass "--test-scope all: excludes pending"
    else
        fail "--test-scope all: should include not pending"
    fi
else
    fail "--test-scope all: should exit 0"
fi

# ---------------------------------------------------------------------------
# 7. --test-scope unknown: warns and runs all
# ---------------------------------------------------------------------------

warn_output=$(run_sh --test-scope unknown-component 2>&1 || true)
if echo "$warn_output" | grep -qi "unknown"; then
    pass "--test-scope unknown: prints warning"
else
    fail "--test-scope unknown: should print warning about unknown scope"
fi

rm -f "$ARGS_FILE"
run_sh --test-scope unknown-component 2>/dev/null || true
if args_contain "not pending"; then
    pass "--test-scope unknown: still excludes pending (runs all)"
else
    fail "--test-scope unknown: should still run all tests with not pending"
fi

# ---------------------------------------------------------------------------
# 8. --case-id: passed through to pytest alongside the pending exclusion
# ---------------------------------------------------------------------------

rm -f "$ARGS_FILE"
if run_sh --case-id auth/login/valid-credentials; then
    if args_contain "--case-id"; then
        pass "--case-id: passed to pytest"
    else
        fail "--case-id: should pass --case-id to pytest"
    fi
    if args_contain "auth/login/valid-credentials"; then
        pass "--case-id: value passed correctly"
    else
        fail "--case-id: value should appear in pytest args"
    fi
    if args_contain "not pending"; then
        pass "--case-id: still passes -m not pending (the plugin overrides it)"
    else
        fail "--case-id: every run should pass -m not pending"
    fi
else
    fail "--case-id: should exit 0"
fi

# ---------------------------------------------------------------------------
# 9. --test-scope and --test-level combined
# ---------------------------------------------------------------------------

rm -f "$ARGS_FILE"
if run_sh --test-scope orchestrator --test-level lite; then
    if args_contain "orchestrator" && args_contain "lite" && args_contain "not pending"; then
        pass "--test-scope + --test-level: all three parts present"
    else
        fail "--test-scope + --test-level: expected orchestrator, lite, not pending"
    fi
else
    fail "--test-scope + --test-level: should exit 0"
fi

# ---------------------------------------------------------------------------
# 10. Explicit path argument
# ---------------------------------------------------------------------------

rm -f "$ARGS_FILE"
if run_sh tests/test_validate_standards.py; then
    if args_contain "tests/test_validate_standards.py"; then
        pass "explicit path: forwarded to pytest"
    else
        fail "explicit path: should be forwarded to pytest"
    fi
else
    fail "explicit path: should exit 0"
fi

# ---------------------------------------------------------------------------
# 11. --case-id combined with --test-scope
#
# test.sh always builds a -m expr that includes the scope marker; it passes
# both -m and --case-id to pytest.  The pytest_cases plugin's pytest_configure
# then clears config.option.markexpr so the scope filter does not deselect
# an explicitly named case -- that is a plugin-layer concern, not test.sh's.
# ---------------------------------------------------------------------------

rm -f "$ARGS_FILE"
if run_sh --test-scope testing --case-id auth/login/foo; then
    if args_contain "--case-id" && args_contain "auth/login/foo"; then
        pass "--case-id + --test-scope: --case-id forwarded to pytest"
    else
        fail "--case-id + --test-scope: --case-id and value should appear in pytest args"
    fi
    if args_contain "testing"; then
        pass "--case-id + --test-scope: scope marker included in -m expression by test.sh"
    else
        fail "--case-id + --test-scope: test.sh should include scope marker in -m expression"
    fi
else
    fail "--case-id + --test-scope: should exit 0"
fi

# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------

echo ""
echo "Results: $PASS passed, $FAIL failed"
[[ $FAIL -eq 0 ]]
