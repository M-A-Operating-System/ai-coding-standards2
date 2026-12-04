# Feature: Fix Sizer Step 0 Rest Migration Blocked Path Label Gap And Step 5 Verification

## Scenario: re-run ignores metrics comment false positive
**Given** no genuine sizer artefact comment exists on the issue, and the first run's metrics comment contains the Step 0 detection command verbatim
**When** the sizer runs Step 0 artefact detection on that issue
**Then** no prior decomposition is detected and the sizer proceeds from Step 1, not Step 5

## Scenario: re-run after Step 4c2 block completes decomposition
**Given** the sizer's previous run exited with outcome "blocked" at Step 4c2, and the parent issue lacks the `epic` and `blocked` labels and the sub-issue tracking table
**When** the sizer is re-run on the same parent issue
**Then** the parent issue receives the `epic` and `blocked` labels and the sub-issue tracking table is present in its body

## Scenario: Step 5 detects absent labels and tracking table
**Given** a sizer re-run where the parent issue is missing the `epic` label, the `blocked` label, or the sub-issue tracking table
**When** Step 5 executes
**Then** the sizer does not report "no changes needed" and either applies the missing items or exits with outcome "blocked" naming what is missing

## Scenario: Step 0 completes using REST API in a restricted session
**Given** a session where `gh issue view --json comments` is refused because GraphQL is not served
**When** the sizer agent executes Step 0 to check for a prior artefact
**Then** Step 0 completes without error using the REST equivalent endpoint
