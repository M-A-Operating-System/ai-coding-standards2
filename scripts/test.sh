#!/usr/bin/env bash
# scripts/test.sh -- unified test entry point (STD-TEST-018)
#
# Usage:
#   scripts/test.sh [--test-scope SCOPE] [--test-level LEVEL]
#                   [--case-id CASE_ID]... [PATH]...
#
# SCOPE  : a component name from tests/scopes.yaml, or 'all' (default: all)
# LEVEL  : 'lite' or 'full' (default: full)
# CASE_ID: exact case identity; repeatable; runs exactly those cases, even if @pending
# PATH   : passed through to pytest
#
# With no arguments, runs everything (all, full) and exits non-zero on failure.

set -euo pipefail

SCOPE="all"
LEVEL="full"
CASE_IDS=()
PATHS=()

while [[ $# -gt 0 ]]; do
    case "$1" in
        --test-scope)
            SCOPE="$2"
            shift 2
            ;;
        --test-level)
            LEVEL="$2"
            shift 2
            ;;
        --case-id)
            CASE_IDS+=("$2")
            shift 2
            ;;
        -*)
            echo "error: unknown option '$1'" >&2
            exit 1
            ;;
        *)
            PATHS+=("$1")
            shift
            ;;
    esac
done

case "$LEVEL" in
    lite|full)
        ;;
    *)
        echo "error: invalid test level '$LEVEL' (expected 'lite' or 'full')" >&2
        exit 1
        ;;
esac

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
SCOPES_FILE="$REPO_ROOT/tests/scopes.yaml"

# Deliberate full ambient-environment inheritance (STD-SEC-022, ADR-006): this
# first-party test runner builds no environment; the tools it wraps need the
# caller's own PATH, PYTHONPATH and test variables.
SCOPE_MARKER=""
if [[ "$SCOPE" != "all" ]]; then
    SCOPE_MARKER=$(python3 -I -c "
import yaml, sys
with open(sys.argv[1]) as f:
    data = yaml.safe_load(f)
marker = data.get('scopes', {}).get(sys.argv[2], '')
sys.stdout.write(marker)
" "$SCOPES_FILE" "$SCOPE")
    if [[ -z "$SCOPE_MARKER" ]]; then
        echo "warning: unknown scope '$SCOPE', running all tests" >&2
        SCOPE="all"
    fi
fi

PYTEST_ARGS=()

# Every run excludes @pending cases; the --case-id plugin option overrides the
# -m filter, so a named pending case still runs.
MARK_EXPR="not pending"
if [[ "$LEVEL" == "lite" ]]; then
    MARK_EXPR="lite and $MARK_EXPR"
fi
if [[ -n "$SCOPE_MARKER" ]]; then
    MARK_EXPR="$SCOPE_MARKER and $MARK_EXPR"
fi
PYTEST_ARGS+=(-m "$MARK_EXPR")

if [[ "${#CASE_IDS[@]}" -gt 0 ]]; then
    for cid in "${CASE_IDS[@]}"; do
        PYTEST_ARGS+=(--case-id "$cid")
    done
fi

if [[ "${#PATHS[@]}" -gt 0 ]]; then
    PYTEST_ARGS+=("${PATHS[@]}")
else
    PYTEST_ARGS+=(tests/)
fi

# Inherits the ambient environment on purpose (STD-SEC-022, ADR-006).
exec pytest "${PYTEST_ARGS[@]}"
