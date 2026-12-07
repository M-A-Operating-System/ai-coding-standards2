#!/usr/bin/env bash
# lib/pr-ready.sh -- mark a pull request ready for review, in restricted sessions too.
#
# Sourced, never executed:
#
#     . "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)/lib/pr-ready.sh"
#     mark_pr_ready "${REPO}" "${PR_NUMBER}"
#
# `gh pr ready` is GraphQL-only. Claude Code on the web (and other restricted
# sessions) refuses GraphQL, so it fails there and the PR stays a draft. The
# restricted-session proxy serves a REST route for the same action:
#
#     POST /repos/{owner}/{repo}/pulls/{n}/ccr/ready_for_review
#
# so this tries `gh pr ready` first (it is what works on the CI runner, where that
# route does not exist) and falls back to the REST route when it fails. It
# returns 0 only if the PR is no longer a draft afterwards, and prints the reason
# to stderr when it returns 1, so a caller can fail loudly. Both calls are made as
# whatever identity GH_TOKEN names; the caller sets that.
mark_pr_ready() {
    local repo="$1" pr="$2" draft
    if ! gh pr ready "${pr}" --repo "${repo}" >/dev/null 2>&1; then
        echo "pr-ready: 'gh pr ready' failed for PR #${pr} (GraphQL is refused in restricted sessions); trying the REST route" >&2
        if ! gh api -X POST "repos/${repo}/pulls/${pr}/ccr/ready_for_review" >/dev/null 2>&1; then
            echo "pr-ready: the REST route also failed for PR #${pr}; it is still a draft" >&2
            return 1
        fi
    fi
    draft=$(gh api "repos/${repo}/pulls/${pr}" --jq '.draft' 2>/dev/null || echo "unknown")
    if [[ "${draft}" == "true" ]]; then
        echo "pr-ready: PR #${pr} is still a draft after marking it ready" >&2
        return 1
    fi
    return 0
}
