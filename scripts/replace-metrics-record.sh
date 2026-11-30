#!/usr/bin/env bash
# replace-metrics-record.sh -- replace one record in the metrics ledger.
#
# Usage: replace-metrics-record.sh <path-to-record-line>
#
# Like append-metrics-record.sh, but removes any existing row whose
# record_type equals AI_AGILE_METRICS_RECORD_TYPE and github_issue_number
# equals AI_AGILE_METRICS_ISSUE_NUMBER before appending the new record.
# Every other row in the ledger is preserved, including rows written by
# concurrent writers whose push landed between our fetch and our push --
# a push rejection triggers a re-fetch and redo against the updated tip.
#
# NOT a pipeline step -- does not emit AI_AGILE_STATUS:.
#
# Required env (same keys as append-metrics-record.sh, plus):
#   AI_AGILE_METRICS_BRANCH          -- the orphan branch holding the ledger
#   AI_AGILE_METRICS_FILE            -- the ledger path on that branch
#   AI_AGILE_METRICS_COMMIT_MESSAGE  -- the commit message for this replace
#   AI_AGILE_METRICS_RECORD_TYPE     -- record_type of the row to remove
#   AI_AGILE_METRICS_ISSUE_NUMBER    -- github_issue_number of the row to remove
#
# Optional env:
#   AI_AGILE_METRICS_RETRIES         -- push retries on rejection (default 2)

set -euo pipefail

RECORD_FILE="${1:?usage: replace-metrics-record.sh <path-to-record-line>}"
BRANCH="${AI_AGILE_METRICS_BRANCH:?AI_AGILE_METRICS_BRANCH is required}"
RECORDS_FILE="${AI_AGILE_METRICS_FILE:?AI_AGILE_METRICS_FILE is required}"
COMMIT_MESSAGE="${AI_AGILE_METRICS_COMMIT_MESSAGE:?AI_AGILE_METRICS_COMMIT_MESSAGE is required}"
RECORD_TYPE="${AI_AGILE_METRICS_RECORD_TYPE:?AI_AGILE_METRICS_RECORD_TYPE is required}"
ISSUE_NUMBER="${AI_AGILE_METRICS_ISSUE_NUMBER:?AI_AGILE_METRICS_ISSUE_NUMBER is required}"
RETRIES="${AI_AGILE_METRICS_RETRIES:-2}"

if [[ ! -f "$RECORD_FILE" ]]; then
    echo "replace-metrics-record: ERROR: no record at ${RECORD_FILE}" >&2
    exit 1
fi

# ---------------------------------------------------------------------------
# Git auth: same url.insteadOf rewrite pattern as append-metrics-record.sh
# (issue #717). Credential lives only in GIT_CONFIG_* env vars.
# ---------------------------------------------------------------------------
# shellcheck source=lib/github-identity.sh
. "$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)/lib/github-identity.sh"
echo "replace-metrics-record: identity source: ${AI_AGILE_GH_IDENTITY:-unset}" >&2

export GIT_AUTHOR_NAME="github-actions[bot]"
export GIT_AUTHOR_EMAIL="github-actions[bot]@users.noreply.github.com"
export GIT_COMMITTER_NAME="${GIT_AUTHOR_NAME}"
export GIT_COMMITTER_EMAIL="${GIT_AUTHOR_EMAIL}"

if [[ -n "${GITHUB_TOKEN:-}" ]]; then
    export GIT_CONFIG_COUNT=1
    export GIT_CONFIG_KEY_0="url.https://x-access-token:${GITHUB_TOKEN}@github.com/.insteadOf"
    export GIT_CONFIG_VALUE_0="https://github.com/"
fi

CONTENT=$(mktemp)
FILTERED=$(mktemp)
INDEX=$(mktemp)
trap 'rm -f -- "$CONTENT" "$FILTERED" "$INDEX"' EXIT

attempt=0
while :; do
    parent_sha=""
    parent_arg=""
    if git fetch origin "$BRANCH" >/dev/null 2>&1; then
        parent_sha=$(git rev-parse "origin/${BRANCH}")
        parent_arg="-p ${parent_sha}"
    fi

    if [[ -n "${parent_sha}" ]] && git show "${parent_sha}:${RECORDS_FILE}" > "$CONTENT" 2>/dev/null; then
        :
    else
        : > "$CONTENT"
    fi

    # Keep every row except the one matching both record_type and github_issue_number.
    python3 -c "
import sys, json
rtype = sys.argv[1]
issue = int(sys.argv[2])
for line in sys.stdin:
    stripped = line.strip()
    if not stripped:
        continue
    try:
        r = json.loads(stripped)
        if r.get('record_type') == rtype and r.get('github_issue_number') == issue:
            continue
    except (json.JSONDecodeError, ValueError):
        pass
    sys.stdout.write(line)
" "$RECORD_TYPE" "$ISSUE_NUMBER" < "$CONTENT" > "$FILTERED"
    cat -- "$RECORD_FILE" >> "$FILTERED"

    blob_sha=$(git hash-object -w --stdin < "$FILTERED")

    # Scratch index -- does not disturb the checkout this run is in.
    export GIT_INDEX_FILE="$INDEX"
    if [[ -n "${parent_sha}" ]]; then
        git read-tree "$parent_sha"
    else
        git read-tree --empty
    fi
    git update-index --add --cacheinfo "100644,${blob_sha},${RECORDS_FILE}"
    tree_sha=$(git write-tree)
    unset GIT_INDEX_FILE
    : > "$INDEX"

    # shellcheck disable=SC2086
    commit_sha=$(git commit-tree "$tree_sha" $parent_arg -m "$COMMIT_MESSAGE")

    if push_err=$(git push origin "${commit_sha}:refs/heads/${BRANCH}" 2>&1); then
        echo "replace-metrics-record: replaced in ${BRANCH}:${RECORDS_FILE}"
        exit 0
    fi

    if (( attempt < RETRIES )); then
        attempt=$(( attempt + 1 ))
        echo "replace-metrics-record: push rejected (concurrent writer?), retrying (attempt ${attempt}): ${push_err}" >&2
        sleep 1
        continue
    fi
    echo "replace-metrics-record: ERROR: git push to ${BRANCH} failed: ${push_err}" >&2
    exit 1
done
