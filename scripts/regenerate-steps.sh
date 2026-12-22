#!/usr/bin/env bash
# regenerate-steps.sh -- pipeline step 03_execute/regenerate-steps (issue #940).
#
# Rebuilds generated step definitions from the current catalogue state and
# commits only the generated-steps directory. Completes with a note and
# commits nothing when the generated files are already up to date.
#
# skip_if: scripts/not-adopted.sh -- exits cleanly when the testing process
# is not adopted (no scripts/test.sh or no docs/features/_steps/).
#
# Environment (set by orchestrator): AI_AGILE_ROOT
#
# Emits AI_AGILE_STATUS: complete | blocked on stdout as the final line.

set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="${AI_AGILE_ROOT:-$(cd -- "$SCRIPT_DIR/.." && pwd)}"
GENERATED_DIR="${REPO_ROOT}/tests/product/python/steps/generated"

log() { echo "regenerate-steps: $*" >&2; }

# STD-SEC-022: generate_steps.py is local file I/O and reads no credentials, so it
# runs under an empty environment with only PATH (to find python3).

# Check whether regeneration is needed; generator exits non-zero when stale.
EXIT_CODE=0
env -i PATH="${PATH}" python3 -I "${SCRIPT_DIR}/generate_steps.py" --target python --check >/dev/null 2>&1 \
    || EXIT_CODE=$?

if [[ "$EXIT_CODE" -eq 0 ]]; then
    log "generated step definitions are up to date -- no regeneration needed"
    echo "regenerate-steps: generated step definitions are up to date; no commits needed"
    echo "AI_AGILE_STATUS: complete"
    exit 0
fi

# Regeneration needed -- rebuild from the current catalogue state.
log "regenerating step definitions from catalogue"
ERR_FILE="$(mktemp "${AI_AGILE_SCRATCH:-${TMPDIR:-/tmp}}/regenerate-steps-err.XXXXXX")"
trap 'rm -f "${ERR_FILE}"' EXIT

if ! env -i PATH="${PATH}" python3 -I "${SCRIPT_DIR}/generate_steps.py" --target python 2>"${ERR_FILE}"; then
    ERR="$(cat "${ERR_FILE}" 2>/dev/null || true)"
    log "ERROR: generator failed: ${ERR}"
    echo "regenerate-steps: blocked -- generator failed: ${ERR}"
    echo "AI_AGILE_STATUS: blocked"
    exit 0
fi

# Stage only the generated-steps directory -- nothing else. An adopted repository
# with no generated files yet has no such directory, so there is nothing to stage.
if [[ ! -d "${GENERATED_DIR}" ]]; then
    log "no generated step definitions directory after regeneration; nothing to commit"
    echo "regenerate-steps: no generated step definitions directory; no commits needed"
    echo "AI_AGILE_STATUS: complete"
    exit 0
fi
if ! GIT_ERR="$(git -C "$REPO_ROOT" add "${GENERATED_DIR}" 2>&1)"; then
    log "ERROR: git add failed: ${GIT_ERR}"
    echo "regenerate-steps: blocked -- git add failed: ${GIT_ERR}"
    echo "AI_AGILE_STATUS: blocked"
    exit 0
fi
STAGED=$(git -C "$REPO_ROOT" diff --cached --name-only 2>/dev/null || true)

if [[ -z "$STAGED" ]]; then
    log "no changes staged after regeneration -- nothing to commit"
    echo "regenerate-steps: regenerated but no staged changes; nothing to commit"
    echo "AI_AGILE_STATUS: complete"
    exit 0
fi

# The pathspec limits the commit to the generated directory even if something else
# was already staged, so no other file can ride along.
if ! GIT_ERR="$(git -C "$REPO_ROOT" commit \
    -m "regenerate-steps: rebuild generated step definitions from catalogue" \
    -- "${GENERATED_DIR}" 2>&1)"; then
    log "ERROR: git commit failed: ${GIT_ERR}"
    echo "regenerate-steps: blocked -- git commit failed: ${GIT_ERR}"
    echo "AI_AGILE_STATUS: blocked"
    exit 0
fi
log "committed regenerated step definitions"
echo "AI_AGILE_STATUS: complete"
