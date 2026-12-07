# Feature: Sizer Orchestrator

## Scenario: Orchestrator creates integration branch and applies epic labels after sizer decomposition
**Given** no branch named `issue-{N}` exists on the remote
**When** the sizer completes with a result containing sub-issues for issue N
**Then** the orchestrator creates branch `issue-{N}` from the default branch on the remote, applies `epic` and `blocked` labels to issue N, and records both operations in the audit trail

## Scenario: Orchestrator skips branch creation when integration branch already exists
**Given** a branch named `issue-{N}` already exists on the remote
**When** the sizer completes with a result containing sub-issues for issue N
**Then** the orchestrator applies `epic` and `blocked` labels to issue N without creating the branch again, and records both operations in the audit trail

## Scenario: Orchestrator halts with recovery command when branch creation fails
**Given** the orchestrator cannot create branch `issue-{N}` on the remote
**When** the sizer completes with a result containing sub-issues for issue N
**Then** the orchestrator halts without applying labels and outputs the exact git command a person must run to create the branch manually

## Scenario: The sizer does not block when it cannot create git refs
**Given** the sizer runs in a sandbox that refuses REST ref creation
**When** the sizer decomposes issue N into sub-issues
**Then** it does not attempt to create `issue-{N}`, does not end `blocked`, and reports the sub-issues it created, leaving the branch to the orchestrator

## Scenario: Applying the epic labels is idempotent
**Given** issue N already carries `epic` and `blocked`, because the sizer requested them or a person applied them
**When** the orchestrator accepts the sizer's decomposition result
**Then** it creates no duplicate and raises no error, and the labels remain as they were
