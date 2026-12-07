#!/usr/bin/env bash
set -euo pipefail

# The identity every headless system action on GitHub uses (MI-7): the
# dedicated bot when the repository configures one, otherwise exactly the token
# this script used before. Resolved in one place, never here.
# shellcheck source=lib/github-identity.sh
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)/lib/github-identity.sh"
# shellcheck source=lib/pr-ready.sh
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)/lib/pr-ready.sh"

: "${REPO:?REPO must be set}"

# The orchestrator already resolves PR_NUMBER for this invocation (issue
# #431/#433) -- pr-reviewer, whose post_step this is, declares
# resolve_pr_number, so PR_NUMBER arrives set whether the work item is the
# PR itself or the issue it's for. No re-derivation, no WORK_ITEM_KIND branch.
if [ -z "${PR_NUMBER:-}" ]; then
    echo "mark-pr-ready: no PR_NUMBER resolved — skipping" >&2
    exit 0
fi
pr_number="${PR_NUMBER}"

# Check whether the PR is already ready (draft: false) before attempting the call.
# The idempotency check avoids a deterministic failure when the PR was already
# marked ready, by a person or by an earlier run of this step.
_pr_draft=$(gh api "repos/${REPO}/pulls/${pr_number}" --jq '.draft')
if [ "${_pr_draft}" = "false" ]; then
    echo "mark-pr-ready: PR #${pr_number} is already ready for review — skipping"
    exit 0
fi

echo "mark-pr-ready: marking PR #${pr_number} ready for review"
# `gh pr ready` is GraphQL-only and fails in restricted interactive sessions;
# mark_pr_ready falls back to the REST route there. If both fail the PR is still a
# draft, so fail loudly rather than report a success that did not happen.
if ! mark_pr_ready "${REPO}" "${pr_number}"; then
    echo "mark-pr-ready: could not mark PR #${pr_number} ready by either route" >&2
    exit 1
fi
