<!-- GENERATED FILE -- DO NOT EDIT.
     Source: pipeline/pipeline.json
     Generator: pipeline/generators/generate_docs.py
     Regenerate: python3 pipeline/generators/generate_docs.py -->

# Pipeline Steps

What runs, what starts it, what must finish first, and where a human
decides -- one section per flow, because the pipeline defines flows,
not a flow. This is the process definition (AS-1): `pipeline.json` is
authoritative and these tables are a view of it.

## Flows

| Flow | Applies to | Naming |
|---|---|---|
| `standard-delivery` | kind `issue` | branch `issue-{number}`; base `issue-{parent_number}`; PR `docs` on `issue-{number}-docs` (does not close the issue); PR `code` on `issue-{number}` (closes the issue) |
| `epic-completion` | kind `issue`; labels `epic` | branch `issue-{number}`; base `issue-{parent_number}`; PR `code` on `issue-{number}` (closes the issue) |
| `codebase-review` | schedule `0 3 * * 1` | -- |
| `sizer` | kind `issue` | -- |
| `new-agent` | kind `issue` | branch `issue-{number}` |
| `standards-migrator` | kind `issue` | -- |
| `branch-cleanup` | kind `issue` | -- |
| `issue-cleanup` | kind `issue` | -- |
| `issue-obsolescence-audit` | kind `issue` | -- |
| `blocker` | kind `issue` | -- |
| `metrics-aggregation` | schedule `0 0 * * 1` | -- |
| `metrics-aggregation-daily` | schedule `0 1 * * *` | -- |
| `metrics-report` | schedule `0 2 * * 1` | -- |
| `testing-process-metrics` | schedule `0 6 * * 4` | -- |
| `weekly-release` | schedule `0 9 * * 3` | -- |
| `patch-tag` | event `pull_request.closed` | -- |
| `agent-behavior-harness-nightly` | schedule `0 3 * * *` | -- |
| `agent-behavior-harness-on-merge` | event `pull_request.closed` | -- |

## Flow: `standard-delivery`

### Sequence and gates

| Step | Kind | Unit | Trigger | Depends on | Human gate |
|---|---|---|---|---|---|
| `01_product_docs/issue-classifier` | agent | `item` | event `issue.opened` | -- | -- |
| `01_product_docs/request-sizing` | script | `item` | `issue-classifier:complete` | `01_product_docs/issue-classifier` | -- |
| `01_product_docs/prd-writer` | agent | `item` | `sizer:complete` | `01_product_docs/request-sizing` | `prd-writer:approved` |
| `01_product_docs/pdd-measurements` | script | `item` | `prd-writer:approved` | `01_product_docs/prd-writer` | -- |
| `01_product_docs/create-docs-pr` | script | `item` | `prd-writer:complete` | `01_product_docs/prd-writer` | -- |
| `01_product_docs/prd-docs-updater` | agent | `item` | `create-docs-pr:complete` | `01_product_docs/create-docs-pr` | `prd-docs-updater:approved` |
| `01_product_docs/merge-docs-pr` | script | `item` | `prd-docs-updater:complete` | `01_product_docs/prd-docs-updater` | -- |
| `01_product_docs/create-pr` | script | `item` | `merge-docs-pr:complete` | `01_product_docs/merge-docs-pr` | -- |
| `03_execute/feature-to-tests` | script | `item` | `create-pr:complete` | `01_product_docs/create-pr` | -- |
| `03_execute/test-writer` | agent | `item` | `feature-to-tests:complete` | `03_execute/feature-to-tests` | -- |
| `03_execute/test-reviewer` | agent | `item` | `test-writer:complete` | `03_execute/test-writer` | -- |
| `03_execute/validate-test-design` | script | `item` | `test-reviewer:complete` | `03_execute/test-reviewer` | -- |
| `03_execute/coder` | agent | `item` | `validate-test-design:complete` | `03_execute/validate-test-design` | -- |
| `03_execute/ci-gate` | script | `item` | `coder:complete` | `03_execute/coder` | -- |
| `03_execute/testing` | script | `item` | `ci-gate:complete` | `03_execute/ci-gate` | -- |
| `03_execute/merge-conflict` | agent | `item` | `testing:complete` | `03_execute/ci-gate`, `03_execute/testing` | `merge-conflict:approved` |
| `03_execute/regenerate-steps` | script | `item` | `merge-conflict:complete` | `03_execute/merge-conflict` | -- |
| `03_execute/pr-reviewer` | agent | `item` | `merge-conflict:complete` | `03_execute/merge-conflict`, `03_execute/regenerate-steps` | -- |

### Exclusions and retries

| Step | Excluded classifications | Excluded labels | Max retries |
|---|---|---|---|
| `01_product_docs/issue-classifier` | -- | -- | `2` |
| `01_product_docs/request-sizing` | -- | `blocked` | `1` |
| `01_product_docs/prd-writer` | -- | `epic`, `blocked` | `2` |
| `01_product_docs/pdd-measurements` | -- | `epic`, `blocked` | `1` |
| `01_product_docs/create-docs-pr` | `spike` | `epic`, `blocked` | -- |
| `01_product_docs/prd-docs-updater` | `spike` | `epic`, `blocked` | `2` |
| `01_product_docs/merge-docs-pr` | `spike` | `epic`, `blocked` | -- |
| `01_product_docs/create-pr` | `spike` | `epic`, `blocked` | -- |
| `03_execute/feature-to-tests` | `spike` | `epic`, `blocked` | `1` |
| `03_execute/test-writer` | `spike` | `epic`, `blocked` | `1` |
| `03_execute/test-reviewer` | `spike` | `epic`, `blocked` | `1` |
| `03_execute/validate-test-design` | `spike` | `epic`, `blocked` | `1` |
| `03_execute/coder` | `spike` | `epic`, `blocked` | `1` |
| `03_execute/ci-gate` | `spike` | `epic`, `blocked` | `1` |
| `03_execute/testing` | `spike` | `epic`, `blocked` | `1` |
| `03_execute/merge-conflict` | `spike` | `epic`, `blocked` | `1` |
| `03_execute/regenerate-steps` | `spike` | `epic`, `blocked` | `1` |
| `03_execute/pr-reviewer` | `spike` | `epic`, `blocked` | `1` |

### Parameters

| Step | Parameters |
|---|---|
| `03_execute/test-writer` | `target="python"`, `generator="scripts/generate_steps.py"` |
| `03_execute/testing` | `test_scope="all"`, `test_level="lite"` |

### Entitled activities

| Step | Additional entitlements | Declared prohibitions | Git operations |
|---|---|---|---|
| `01_product_docs/issue-classifier` | -- | -- | -- |
| `01_product_docs/request-sizing` | -- | -- | -- |
| `01_product_docs/prd-writer` | -- | -- | -- |
| `01_product_docs/pdd-measurements` | -- | -- | -- |
| `01_product_docs/create-docs-pr` | -- | -- | `commit_after=false`, `commits_to="docs"` |
| `01_product_docs/prd-docs-updater` | `Bash(git add *)`, `Bash(git commit *)`, `Bash(git status *)` | -- | `commit_after=true`, `commits_to="docs"` |
| `01_product_docs/merge-docs-pr` | -- | -- | `commit_after=false`, `commits_to="docs"` |
| `01_product_docs/create-pr` | -- | -- | `commit_after=false`, `commits_to="code"` |
| `03_execute/feature-to-tests` | -- | -- | `commit_after=false`, `commits_to="code"` |
| `03_execute/test-writer` | `Bash(git add *)`, `Bash(git commit *)`, `Bash(git status *)`, `Bash(git diff *)`, `Bash(python3 *)` | `destructive-git-operations`, `repository-safety-bypass`, `sensitive-host-access` | `commit_after=true`, `commits_to="code"` |
| `03_execute/test-reviewer` | -- | `destructive-git-operations`, `repository-safety-bypass`, `sensitive-host-access` | -- |
| `03_execute/validate-test-design` | -- | -- | `commit_after=true`, `commits_to="code"` |
| `03_execute/coder` | `Bash` | `destructive-git-operations`, `repository-safety-bypass`, `sensitive-host-access` | `commit_after=true`, `commits_to="code"` |
| `03_execute/ci-gate` | -- | -- | -- |
| `03_execute/testing` | -- | -- | -- |
| `03_execute/merge-conflict` | `Bash(gh api *)`, `Bash(gh pr checks *)`, `Bash(gh pr comment *)`, `Bash(gh run view *)`, `Bash(gh run list *)`, `Bash(git fetch *)` _(+8 more)_ | -- | -- |
| `03_execute/regenerate-steps` | -- | -- | `commit_after=true`, `commits_to="code"` |
| `03_execute/pr-reviewer` | `github-read-access` | `github-write-operations` | `commit_after=false` |

### Deny rule groups: `03_execute/test-writer`

The groups below are this step's authoritative deny list, flattened at load time (no separate `deniedTools` declared). The matcher sees the command string as written; a command reached through an interpreter wrapper (e.g. `bash -c '...'`) is not matched and is documented as the deny list's known limitation.

**destructive-git-operations** -- Destructive Git operations that rewrite or discard local or remote history, delete references, or mirror repository state.

- `Bash(git reset --hard*)`
- `Bash(git commit --amend*)`
- `Bash(git commit * --amend*)`
- `Bash(git branch -D *)`
- `Bash(git branch --delete --force *)`
- `Bash(git update-ref -d *)`
- `Bash(git push --force*)`
- `Bash(git push * --force*)`
- `Bash(git push --force-with-lease*)`
- `Bash(git push * --force-with-lease*)`
- `Bash(git push --delete*)`
- `Bash(git push * --delete*)`
- `Bash(git push --mirror*)`
- `Bash(git push * --mirror*)`

**repository-safety-bypass** -- Repository control-plane changes or validation bypasses that can redirect Git behavior or skip commit and push safeguards.

- `Bash(git config *)`
- `Bash(git commit --no-verify*)`
- `Bash(git commit * --no-verify*)`
- `Bash(git push --no-verify*)`
- `Bash(git push * --no-verify*)`

**sensitive-host-access** -- Host-level access paths that can expose environment credentials or move data through direct external shell and file-transfer sessions.

- `Bash(env)`
- `Bash(env *)`
- `Bash(printenv)`
- `Bash(printenv *)`
- `Bash(ssh *)`
- `Bash(scp *)`
- `Bash(sftp *)`


### Deny rule groups: `03_execute/test-reviewer`

The groups below are this step's authoritative deny list, flattened at load time (no separate `deniedTools` declared). The matcher sees the command string as written; a command reached through an interpreter wrapper (e.g. `bash -c '...'`) is not matched and is documented as the deny list's known limitation.

**destructive-git-operations** -- Destructive Git operations that rewrite or discard local or remote history, delete references, or mirror repository state.

- `Bash(git reset --hard*)`
- `Bash(git commit --amend*)`
- `Bash(git commit * --amend*)`
- `Bash(git branch -D *)`
- `Bash(git branch --delete --force *)`
- `Bash(git update-ref -d *)`
- `Bash(git push --force*)`
- `Bash(git push * --force*)`
- `Bash(git push --force-with-lease*)`
- `Bash(git push * --force-with-lease*)`
- `Bash(git push --delete*)`
- `Bash(git push * --delete*)`
- `Bash(git push --mirror*)`
- `Bash(git push * --mirror*)`

**repository-safety-bypass** -- Repository control-plane changes or validation bypasses that can redirect Git behavior or skip commit and push safeguards.

- `Bash(git config *)`
- `Bash(git commit --no-verify*)`
- `Bash(git commit * --no-verify*)`
- `Bash(git push --no-verify*)`
- `Bash(git push * --no-verify*)`

**sensitive-host-access** -- Host-level access paths that can expose environment credentials or move data through direct external shell and file-transfer sessions.

- `Bash(env)`
- `Bash(env *)`
- `Bash(printenv)`
- `Bash(printenv *)`
- `Bash(ssh *)`
- `Bash(scp *)`
- `Bash(sftp *)`


### Deny rule groups: `03_execute/coder`

The groups below are this step's authoritative deny list, flattened at load time (no separate `deniedTools` declared). The matcher sees the command string as written; a command reached through an interpreter wrapper (e.g. `bash -c '...'`) is not matched and is documented as the deny list's known limitation.

**destructive-git-operations** -- Destructive Git operations that rewrite or discard local or remote history, delete references, or mirror repository state.

- `Bash(git reset --hard*)`
- `Bash(git commit --amend*)`
- `Bash(git commit * --amend*)`
- `Bash(git branch -D *)`
- `Bash(git branch --delete --force *)`
- `Bash(git update-ref -d *)`
- `Bash(git push --force*)`
- `Bash(git push * --force*)`
- `Bash(git push --force-with-lease*)`
- `Bash(git push * --force-with-lease*)`
- `Bash(git push --delete*)`
- `Bash(git push * --delete*)`
- `Bash(git push --mirror*)`
- `Bash(git push * --mirror*)`

**repository-safety-bypass** -- Repository control-plane changes or validation bypasses that can redirect Git behavior or skip commit and push safeguards.

- `Bash(git config *)`
- `Bash(git commit --no-verify*)`
- `Bash(git commit * --no-verify*)`
- `Bash(git push --no-verify*)`
- `Bash(git push * --no-verify*)`

**sensitive-host-access** -- Host-level access paths that can expose environment credentials or move data through direct external shell and file-transfer sessions.

- `Bash(env)`
- `Bash(env *)`
- `Bash(printenv)`
- `Bash(printenv *)`
- `Bash(ssh *)`
- `Bash(scp *)`
- `Bash(sftp *)`


### Deny rule groups: `03_execute/pr-reviewer`

The groups below are this step's authoritative deny list, flattened at load time (no separate `deniedTools` declared). The matcher sees the command string as written; a command reached through an interpreter wrapper (e.g. `bash -c '...'`) is not matched and is documented as the deny list's known limitation.

**github-write-operations** -- GitHub CLI commands that change pull request, review, issue or repository state, for steps that are read only and leave GitHub writes to the orchestrator. The write flags of gh api are matched in the spaced, equals-delimited and attached-value forms. This is defense in depth on the command as written, not enforced read-only access; a read-only credential is the real boundary.

- `Bash(gh pr review *)`
- `Bash(gh pr ready *)`
- `Bash(gh pr comment *)`
- `Bash(gh issue comment *)`
- `Bash(gh issue edit *)`
- `Bash(gh api* -X*)`
- `Bash(gh api* --method*)`
- `Bash(gh api* -f*)`
- `Bash(gh api* -F*)`
- `Bash(gh api* --field*)`
- `Bash(gh api* --raw-field*)`
- `Bash(gh api* --input*)`


### Allow rule groups: `03_execute/pr-reviewer`

The groups below are additive to this step's `extra_allowedTools` above (not an alternative to it) -- the same named group can be an allow reference here and a deny reference for another step.

**github-read-access** -- Read access to GitHub through the REST API, check status and workflow run logs, for steps that inspect a pull request and its CI.

- `Bash(gh api *)`
- `Bash(gh pr checks *)`
- `Bash(gh run view *)`


## Flow: `epic-completion`

### Sequence and gates

| Step | Kind | Unit | Trigger | Depends on | Human gate |
|---|---|---|---|---|---|
| `04_evaluate/create-pr` | script | `item` | children `all_closed` | -- | -- |
| `04_evaluate/coder` | agent | `item` | `create-pr:complete` | `04_evaluate/create-pr` | -- |
| `04_evaluate/ci-gate` | script | `item` | `coder:complete` | `04_evaluate/coder` | -- |
| `04_evaluate/merge-conflict` | agent | `item` | `ci-gate:complete` | `04_evaluate/ci-gate` | `merge-conflict:approved` |
| `04_evaluate/epic-pr-reviewer` | agent | `item` | `merge-conflict:complete` | `04_evaluate/merge-conflict` | -- |

### Exclusions and retries

| Step | Excluded classifications | Excluded labels | Max retries |
|---|---|---|---|
| `04_evaluate/create-pr` | -- | -- | -- |
| `04_evaluate/coder` | -- | -- | `1` |
| `04_evaluate/ci-gate` | -- | -- | `1` |
| `04_evaluate/merge-conflict` | -- | -- | `1` |
| `04_evaluate/epic-pr-reviewer` | -- | -- | `1` |

### Entitled activities

| Step | Additional entitlements | Declared prohibitions | Git operations |
|---|---|---|---|
| `04_evaluate/create-pr` | -- | -- | `commit_after=false`, `commits_to="code"` |
| `04_evaluate/coder` | `Bash` | `destructive-git-operations`, `repository-safety-bypass`, `sensitive-host-access` | `commit_after=true`, `commits_to="code"` |
| `04_evaluate/ci-gate` | -- | -- | -- |
| `04_evaluate/merge-conflict` | `Bash(gh api *)`, `Bash(gh pr checks *)`, `Bash(gh pr comment *)`, `Bash(gh run view *)`, `Bash(gh run list *)`, `Bash(git fetch *)` _(+8 more)_ | -- | -- |
| `04_evaluate/epic-pr-reviewer` | `Bash(gh pr review *)`, `Bash(gh pr ready *)`, `Bash(gh api *)`, `Bash(gh pr checks *)`, `Bash(gh run view *)` | -- | `commit_after=false` |

### Deny rule groups: `04_evaluate/coder`

The groups below are this step's authoritative deny list, flattened at load time (no separate `deniedTools` declared). The matcher sees the command string as written; a command reached through an interpreter wrapper (e.g. `bash -c '...'`) is not matched and is documented as the deny list's known limitation.

**destructive-git-operations** -- Destructive Git operations that rewrite or discard local or remote history, delete references, or mirror repository state.

- `Bash(git reset --hard*)`
- `Bash(git commit --amend*)`
- `Bash(git commit * --amend*)`
- `Bash(git branch -D *)`
- `Bash(git branch --delete --force *)`
- `Bash(git update-ref -d *)`
- `Bash(git push --force*)`
- `Bash(git push * --force*)`
- `Bash(git push --force-with-lease*)`
- `Bash(git push * --force-with-lease*)`
- `Bash(git push --delete*)`
- `Bash(git push * --delete*)`
- `Bash(git push --mirror*)`
- `Bash(git push * --mirror*)`

**repository-safety-bypass** -- Repository control-plane changes or validation bypasses that can redirect Git behavior or skip commit and push safeguards.

- `Bash(git config *)`
- `Bash(git commit --no-verify*)`
- `Bash(git commit * --no-verify*)`
- `Bash(git push --no-verify*)`
- `Bash(git push * --no-verify*)`

**sensitive-host-access** -- Host-level access paths that can expose environment credentials or move data through direct external shell and file-transfer sessions.

- `Bash(env)`
- `Bash(env *)`
- `Bash(printenv)`
- `Bash(printenv *)`
- `Bash(ssh *)`
- `Bash(scp *)`
- `Bash(sftp *)`


## Flow: `codebase-review`

### Sequence and gates

| Step | Kind | Unit | Trigger | Depends on | Human gate |
|---|---|---|---|---|---|
| `00_ondemand/codebase-reviewer` | agent | `item` | event `schedule` | -- | -- |

### Exclusions and retries

| Step | Excluded classifications | Excluded labels | Max retries |
|---|---|---|---|
| `00_ondemand/codebase-reviewer` | -- | -- | `1` |

### Entitled activities

| Step | Additional entitlements | Declared prohibitions | Git operations |
|---|---|---|---|
| `00_ondemand/codebase-reviewer` | `Bash(git log *)` | -- | -- |

## Flow: `sizer`

### Sequence and gates

| Step | Kind | Unit | Trigger | Depends on | Human gate |
|---|---|---|---|---|---|
| `00_ondemand/sizer` | agent | `item` | `sizer:requested` | -- | `sizer:approved` |

### Exclusions and retries

| Step | Excluded classifications | Excluded labels | Max retries |
|---|---|---|---|
| `00_ondemand/sizer` | -- | -- | `1` |

### Entitled activities

| Step | Additional entitlements | Declared prohibitions | Git operations |
|---|---|---|---|
| `00_ondemand/sizer` | `Bash(gh issue create *)`, `Bash(gh api *)` | -- | -- |

## Flow: `new-agent`

### Sequence and gates

| Step | Kind | Unit | Trigger | Depends on | Human gate |
|---|---|---|---|---|---|
| `00_ondemand/new-agent` | agent | `item` | `new-agent:requested` | -- | -- |

### Exclusions and retries

| Step | Excluded classifications | Excluded labels | Max retries |
|---|---|---|---|
| `00_ondemand/new-agent` | -- | -- | `1` |

### Entitled activities

| Step | Additional entitlements | Declared prohibitions | Git operations |
|---|---|---|---|
| `00_ondemand/new-agent` | `Edit(.claude/agents/**)`, `Bash(git add *)`, `Bash(git commit *)`, `Bash(git status *)` | -- | `commit_after=true` |

## Flow: `standards-migrator`

### Sequence and gates

| Step | Kind | Unit | Trigger | Depends on | Human gate |
|---|---|---|---|---|---|
| `00_ondemand/standards-migrator` | agent | `item` | `standards-migrator:requested` | -- | -- |

### Exclusions and retries

| Step | Excluded classifications | Excluded labels | Max retries |
|---|---|---|---|
| `00_ondemand/standards-migrator` | -- | -- | `1` |

### Entitled activities

| Step | Additional entitlements | Declared prohibitions | Git operations |
|---|---|---|---|
| `00_ondemand/standards-migrator` | `Bash(gh issue create *)`, `Bash(python3 *)` | -- | -- |

## Flow: `branch-cleanup`

### Sequence and gates

| Step | Kind | Unit | Trigger | Depends on | Human gate |
|---|---|---|---|---|---|
| `00_ondemand/branch-cleanup` | agent | `item` | `branch-cleanup:requested` | -- | -- |

### Exclusions and retries

| Step | Excluded classifications | Excluded labels | Max retries |
|---|---|---|---|
| `00_ondemand/branch-cleanup` | -- | -- | `1` |

### Entitled activities

| Step | Additional entitlements | Declared prohibitions | Git operations |
|---|---|---|---|
| `00_ondemand/branch-cleanup` | `Bash(gh api *)`, `Bash(gh pr list *)`, `Bash(gh issue comment *)`, `Bash(gh issue view *)` | -- | -- |

## Flow: `issue-cleanup`

### Sequence and gates

| Step | Kind | Unit | Trigger | Depends on | Human gate |
|---|---|---|---|---|---|
| `00_ondemand/issue-cleanup` | agent | `item` | `issue-cleanup:requested` | -- | -- |

### Exclusions and retries

| Step | Excluded classifications | Excluded labels | Max retries |
|---|---|---|---|
| `00_ondemand/issue-cleanup` | -- | -- | `1` |

### Entitled activities

| Step | Additional entitlements | Declared prohibitions | Git operations |
|---|---|---|---|
| `00_ondemand/issue-cleanup` | `Bash(gh api *)`, `Bash(gh issue list *)`, `Bash(gh issue view *)`, `Bash(gh issue comment *)`, `Bash(gh issue close *)`, `Bash(gh pr list *)` | -- | -- |

## Flow: `issue-obsolescence-audit`

### Sequence and gates

| Step | Kind | Unit | Trigger | Depends on | Human gate |
|---|---|---|---|---|---|
| `00_ondemand/issue-obsolescence-audit` | agent | `item` | `issue-obsolescence-audit:requested` | -- | -- |

### Exclusions and retries

| Step | Excluded classifications | Excluded labels | Max retries |
|---|---|---|---|
| `00_ondemand/issue-obsolescence-audit` | -- | -- | `1` |

### Entitled activities

| Step | Additional entitlements | Declared prohibitions | Git operations |
|---|---|---|---|
| `00_ondemand/issue-obsolescence-audit` | `Bash(gh api *)`, `Bash(gh issue list *)`, `Bash(gh issue view *)`, `Bash(gh pr list *)`, `Bash(python3 *)`, `Bash(date *)` _(+2 more)_ | -- | -- |

## Flow: `blocker`

### Sequence and gates

| Step | Kind | Unit | Trigger | Depends on | Human gate |
|---|---|---|---|---|---|
| `00_ondemand/blocker` | script | `item` | `blocker:requested` | -- | -- |

### Exclusions and retries

| Step | Excluded classifications | Excluded labels | Max retries |
|---|---|---|---|
| `00_ondemand/blocker` | -- | -- | `1` |

### Entitled activities

| Step | Additional entitlements | Declared prohibitions | Git operations |
|---|---|---|---|
| `00_ondemand/blocker` | -- | -- | -- |

## Flow: `metrics-aggregation`

### Sequence and gates

| Step | Kind | Unit | Trigger | Depends on | Human gate |
|---|---|---|---|---|---|
| `05_continuous/metrics-aggregation` | script | `item` | event `schedule` | -- | -- |

### Exclusions and retries

| Step | Excluded classifications | Excluded labels | Max retries |
|---|---|---|---|
| `05_continuous/metrics-aggregation` | -- | -- | `1` |

### Entitled activities

| Step | Additional entitlements | Declared prohibitions | Git operations |
|---|---|---|---|
| `05_continuous/metrics-aggregation` | -- | -- | -- |

## Flow: `metrics-aggregation-daily`

### Sequence and gates

| Step | Kind | Unit | Trigger | Depends on | Human gate |
|---|---|---|---|---|---|
| `05_continuous/metrics-aggregation-daily` | script | `item` | event `schedule` | -- | -- |

### Exclusions and retries

| Step | Excluded classifications | Excluded labels | Max retries |
|---|---|---|---|
| `05_continuous/metrics-aggregation-daily` | -- | -- | `1` |

### Entitled activities

| Step | Additional entitlements | Declared prohibitions | Git operations |
|---|---|---|---|
| `05_continuous/metrics-aggregation-daily` | -- | -- | -- |

## Flow: `metrics-report`

### Sequence and gates

| Step | Kind | Unit | Trigger | Depends on | Human gate |
|---|---|---|---|---|---|
| `05_continuous/metrics-report` | script | `item` | event `schedule` | -- | -- |

### Exclusions and retries

| Step | Excluded classifications | Excluded labels | Max retries |
|---|---|---|---|
| `05_continuous/metrics-report` | -- | -- | `1` |

### Entitled activities

| Step | Additional entitlements | Declared prohibitions | Git operations |
|---|---|---|---|
| `05_continuous/metrics-report` | -- | -- | -- |

## Flow: `testing-process-metrics`

### Sequence and gates

| Step | Kind | Unit | Trigger | Depends on | Human gate |
|---|---|---|---|---|---|
| `05_continuous/testing-process-metrics` | script | `item` | event `schedule` | -- | -- |

### Exclusions and retries

| Step | Excluded classifications | Excluded labels | Max retries |
|---|---|---|---|
| `05_continuous/testing-process-metrics` | -- | -- | `1` |

### Entitled activities

| Step | Additional entitlements | Declared prohibitions | Git operations |
|---|---|---|---|
| `05_continuous/testing-process-metrics` | -- | -- | -- |

## Flow: `weekly-release`

### Sequence and gates

| Step | Kind | Unit | Trigger | Depends on | Human gate |
|---|---|---|---|---|---|
| `05_continuous/weekly-release` | script | `item` | event `schedule` | -- | -- |

### Exclusions and retries

| Step | Excluded classifications | Excluded labels | Max retries |
|---|---|---|---|
| `05_continuous/weekly-release` | -- | -- | `1` |

### Entitled activities

| Step | Additional entitlements | Declared prohibitions | Git operations |
|---|---|---|---|
| `05_continuous/weekly-release` | -- | -- | -- |

## Flow: `patch-tag`

### Sequence and gates

| Step | Kind | Unit | Trigger | Depends on | Human gate |
|---|---|---|---|---|---|
| `05_continuous/pr/patch-tag` | script | `item` | event `pull_request.closed` | -- | -- |

### Exclusions and retries

| Step | Excluded classifications | Excluded labels | Max retries |
|---|---|---|---|
| `05_continuous/pr/patch-tag` | -- | -- | `1` |

### Entitled activities

| Step | Additional entitlements | Declared prohibitions | Git operations |
|---|---|---|---|
| `05_continuous/pr/patch-tag` | -- | -- | -- |

## Flow: `agent-behavior-harness-nightly`

### Sequence and gates

| Step | Kind | Unit | Trigger | Depends on | Human gate |
|---|---|---|---|---|---|
| `05_continuous/agent-behavior-harness` | script | `item` | event `schedule` | -- | -- |

### Exclusions and retries

| Step | Excluded classifications | Excluded labels | Max retries |
|---|---|---|---|
| `05_continuous/agent-behavior-harness` | -- | -- | `1` |

### Entitled activities

| Step | Additional entitlements | Declared prohibitions | Git operations |
|---|---|---|---|
| `05_continuous/agent-behavior-harness` | -- | -- | -- |

## Flow: `agent-behavior-harness-on-merge`

### Sequence and gates

| Step | Kind | Unit | Trigger | Depends on | Human gate |
|---|---|---|---|---|---|
| `05_continuous/pr/agent-behavior-harness` | script | `item` | event `pull_request.closed` | -- | -- |

### Exclusions and retries

| Step | Excluded classifications | Excluded labels | Max retries |
|---|---|---|---|
| `05_continuous/pr/agent-behavior-harness` | -- | -- | `1` |

### Entitled activities

| Step | Additional entitlements | Declared prohibitions | Git operations |
|---|---|---|---|
| `05_continuous/pr/agent-behavior-harness` | -- | -- | -- |

## Entitlements granted to every step

Under AS-1 the tables above must be complete: an entitlement that does
not appear there or here is not granted.

**Granted to every step:** `Write`, `Edit`, `Bash(gh issue view *)`, `Bash(gh issue comment *)`, `Bash(gh issue edit *)`, `Bash(gh issue list *)`, `Bash(gh pr view *)`, `Bash(gh pr comment *)`, `Bash(gh pr list *)`, `Bash(gh pr diff *)`, `Bash(cat *)`, `Bash(grep *)`, `Bash(find *)`, `Bash(cd *)`, `Read`, `Glob`, `Grep`, `Bash(gh api repos/*/issues/*)`, `Bash(gh api repos/*/pulls/*)`, `Bash(gh api repos/*/issues*)`, `Bash(gh api repos/*/pulls*)`, `Bash(gh api "repos/*/issues/*)`, `Bash(gh api "repos/*/pulls/*)`, `Bash(gh api "repos/*/issues*)`, `Bash(gh api "repos/*/pulls*)`, `Bash(gh api --method * repos/*/issues*)`, `Bash(gh api --method * "repos/*/issues*)`

Declared prohibitions state what a step must not do. They are matched
against the command string as written; a command reached through an
interpreter wrapper (e.g. `bash -c '...'`) is not matched.
