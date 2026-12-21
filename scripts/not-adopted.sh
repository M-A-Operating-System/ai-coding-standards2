#!/usr/bin/env bash
# not-adopted.sh -- adoption check for the end-to-end testing process.
#
# Exits 0 (skip) when the repository has not adopted the testing process:
# no scripts/test.sh or no docs/features/_steps/ catalogue.
# Exits 1 (run) when the process is fully adopted.
#
# Used as the skip_if script for feature-to-tests, validate-test-design,
# test-writer, test-reviewer, and testing pipeline steps.
#
# AI_AGILE_ROOT overrides the repository root when set (used by the
# orchestrator and by tests that set up a temporary repo layout).

set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="${AI_AGILE_ROOT:-$(cd -- "$SCRIPT_DIR/.." && pwd)}"

if [[ ! -f "${REPO_ROOT}/scripts/test.sh" ]]; then
    exit 0
fi

if [[ ! -d "${REPO_ROOT}/docs/features/_steps" ]]; then
    exit 0
fi

exit 1
