#!/usr/bin/env bash
# merge-docs-pr.sh
#
# Merges the design pull request (issue-{N}-docs) to main at the
# prd-docs-updater:approved gate, ahead of the build phase (issue #247,
# two-phase design->build delivery). Publishing the approved design to main
# first means every subsequent (and parallel) build is cut from a tree that
# already carries the latest approved docs, and design conflicts surface at
# this small docs merge rather than late at the code merge.
#
# Idempotent: if no open design PR exists (already merged, or none was created),
# emits complete and exits. If the design PR cannot be merged cleanly (conflicts
# against main, or a protected-branch rule blocks it), it does NOT force the
# merge -- it posts a note and emits review so a human resolves it, leaving the
# build phase to proceed only once the design is on main.
#
# Environment (set by orchestrator): REPO, ISSUE_NUMBER, GITHUB_TOKEN,
#   optionally the system identity resolved by lib/github-identity.sh.

set -euo pipefail

# The identity every headless system action on GitHub uses (MI-7): the
# dedicated bot when the repository configures one, otherwise exactly the token
# this script used before. Resolved in one place, never here.
# shellcheck source=lib/github-identity.sh
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)/lib/github-identity.sh"
# shellcheck source=lib/pr-ready.sh
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)/lib/pr-ready.sh"

: "${REPO:?REPO must be set}"
: "${ISSUE_NUMBER:?ISSUE_NUMBER must be set}"

if [[ ! "${ISSUE_NUMBER}" =~ ^[0-9]+$ ]]; then
  echo "ERROR: ISSUE_NUMBER is not a valid integer: ${ISSUE_NUMBER}" >&2
  exit 1
fi

# The design PR's branch, resolved by the orchestrator from this step's flow
# naming (its git_ops.commits_to names the flow's "docs" pull request) -- never
# derived from the issue number here (issue #406).
DOCS_BRANCH="${BRANCH:?BRANCH is required -- the design branch declared by this step flow naming}"

# Find the open design PR for this issue's docs branch.
PR_NUMBER=$(
  gh api "repos/${REPO}/pulls?head=${REPO%%/*}:${DOCS_BRANCH}&state=open&per_page=1" \
    --jq '.[0].number // empty' 2>/dev/null || true
)

if [[ -z "${PR_NUMBER}" ]]; then
  echo "No open design PR for ${DOCS_BRANCH} -- already merged or never created; nothing to do."
  echo "AI_AGILE_STATUS: complete"
  exit 0
fi

# A PAT may be required where org policy blocks GITHUB_TOKEN from merging.
# Resolved once by lib/github-identity.sh, sourced at the top.
_MERGE_TOKEN="${GH_TOKEN:-}"

PR_URL="https://github.com/${REPO}/pull/${PR_NUMBER}"

# Refuse to auto-merge a PR that conflicts with main -- a human resolves it.
# GitHub reports mergeable_state 'unknown' for a few seconds after the PR is
# opened/updated while it recomputes mergeability; re-fetch a few times so a real
# conflict surfaces as 'dirty' here rather than as a raw 405 at merge (mirrors
# merge-pr.sh).
MERGEABLE=""
_tries=0
while [[ ( -z "${MERGEABLE}" || "${MERGEABLE}" == "unknown" || "${MERGEABLE}" == "UNKNOWN" ) && ${_tries} -lt 3 ]]; do
  [[ ${_tries} -gt 0 ]] && sleep 2
  MERGEABLE=$(gh api "repos/${REPO}/pulls/${PR_NUMBER}" --jq '.mergeable_state' 2>/dev/null || echo "UNKNOWN")
  _tries=$((_tries + 1))
done

if [[ "${MERGEABLE}" == "dirty" ]]; then
  echo "Design PR #${PR_NUMBER} conflicts with main -- needs human resolution." >&2
  # gh issue comment is GraphQL-backed and 403s when this script runs as a
  # direct subprocess (not inside a nested `claude` agent invocation).
  gh api --method POST "repos/${REPO}/issues/${ISSUE_NUMBER}/comments" -f body="$(cat <<EOF
<!-- ai-agile/announcement/v1 by 01_product_docs/merge-docs-pr -->
Design PR [#${PR_NUMBER}](${PR_URL}) cannot be merged to \`main\` automatically -- it conflicts with the current \`main\`. Resolve the conflicts on \`${DOCS_BRANCH}\`, then re-trigger this step.
EOF
)" >/dev/null || true
  echo "AI_AGILE_STATUS: review \"Design PR #${PR_NUMBER} conflicts with main; needs human resolution before the docs merge.\""
  exit 0
fi

# The design PR is opened as a draft (by create-docs-pr). A draft cannot be
# merged, so mark it ready first. `gh pr ready` is GraphQL-only; mark_pr_ready
# falls back to the REST route in a restricted session. A failure here is not
# fatal on its own (the PR may already be ready), so the draft state is checked
# explicitly below instead of being assumed.
GH_TOKEN="${_MERGE_TOKEN}" mark_pr_ready "${REPO}" "${PR_NUMBER}" || true

# Never attempt the merge while the PR is still a draft: GitHub answers 405 and the
# real cause is lost in the generic merge-failure path. "unknown" (the lookup
# itself failed) falls through to the merge, whose own failure path covers it.
_DRAFT_NOW=$(GH_TOKEN="${_MERGE_TOKEN}" gh api "repos/${REPO}/pulls/${PR_NUMBER}" --jq '.draft' 2>/dev/null || echo "unknown")
if [[ "${_DRAFT_NOW}" == "true" ]]; then
  echo "Design PR #${PR_NUMBER} is still a draft and could not be marked ready." >&2
  gh api --method POST "repos/${REPO}/issues/${ISSUE_NUMBER}/comments" -f body="$(cat <<EOF
<!-- ai-agile/announcement/v1 by 01_product_docs/merge-docs-pr -->
Design PR [#${PR_NUMBER}](${PR_URL}) is still a draft, so it cannot be merged to \`main\`: marking it ready failed both through \`gh pr ready\` and through the REST route. Mark it ready for review by hand, then re-trigger this step.
EOF
)" >/dev/null || true
  echo "AI_AGILE_STATUS: review \"Design PR #${PR_NUMBER} is still a draft; mark it ready, then re-trigger this step.\""
  exit 0
fi

# Merge to main and delete the docs branch. A merge commit keeps the design
# publication visible in main's history (matching the repo's merge convention).
if MERGE_OUTPUT=$(GH_TOKEN="${_MERGE_TOKEN}" gh api --method PUT \
  "repos/${REPO}/pulls/${PR_NUMBER}/merge" -f merge_method=merge 2>&1); then
  # --delete-branch equivalent: best-effort ref deletion (may be blocked; must not fail the script).
  GH_TOKEN="${_MERGE_TOKEN}" gh api --method DELETE "repos/${REPO}/git/refs/heads/${DOCS_BRANCH}" 2>/dev/null || true
  echo "Merged design PR #${PR_NUMBER} (${DOCS_BRANCH}) to main."
else
  echo "Could not merge design PR #${PR_NUMBER}: ${MERGE_OUTPUT}" >&2
  gh api --method POST "repos/${REPO}/issues/${ISSUE_NUMBER}/comments" -f body="$(cat <<EOF
<!-- ai-agile/announcement/v1 by 01_product_docs/merge-docs-pr -->
Design PR [#${PR_NUMBER}](${PR_URL}) could not be merged to \`main\` automatically (a branch-protection rule or required check may be blocking it). Merge it by hand, then re-trigger this step so the build phase proceeds from an updated \`main\`.
EOF
)" >/dev/null || true
  echo "AI_AGILE_STATUS: review \"Design PR #${PR_NUMBER} could not be merged automatically; needs a human merge.\""
  exit 0
fi

# Post the design-merge announcement on the issue (idempotent -- skip if the
# merge note is already present from a prior run).
ALREADY_COMMENTED=$(
  gh api "repos/${REPO}/issues/${ISSUE_NUMBER}/comments" --paginate --jq '.[]' 2>/dev/null \
    | jq -s '[.[] | select(.body | contains("01_product_docs/merge-docs-pr")) | select(.body | contains("merged to `main`"))] | length' 2>/dev/null || echo "0"
)

if [[ "${ALREADY_COMMENTED}" -eq 0 ]]; then
  gh api --method POST "repos/${REPO}/issues/${ISSUE_NUMBER}/comments" -f body="$(cat <<EOF
<!-- ai-agile/announcement/v1 by 01_product_docs/merge-docs-pr -->
Approved design documentation merged to \`main\` via [#${PR_NUMBER}](${PR_URL}), ahead of the build phase. The code branch (\`issue-${ISSUE_NUMBER}\`) will be cut from the now-updated \`main\`.
EOF
)" >/dev/null || true
fi

echo "AI_AGILE_STATUS: complete"
