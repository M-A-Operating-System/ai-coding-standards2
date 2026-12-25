# Feature: Standards

## Scenario: An ADR can record a decision that overrides no standard

**Given** a repo wants to record an architecture decision that contradicts no standard
**When** an entry is added to `adrs/adrs.json` with no `authorises_exception_to`
**Then** `validate_standards.py` accepts the file

## Scenario: Override behaviour is unchanged

**Given** an ADR that lists a standard in `authorises_exception_to`
**When** `pr-reviewer` raises a finding against that standard
**Then** it cites the ADR ID and downgrades the finding to Informational, exactly as today

## Scenario: A decision-only ADR does not waive anything

**Given** an ADR with no `authorises_exception_to`
**When** `pr-reviewer` raises a finding against any standard
**Then** the finding is not downgraded, and the ADR is available as context only

## Scenario: A consuming repo can record its own decisions

**Given** a consuming repo with the seeded project-owned `adrs/adrs.json`
**When** it adds a decision-only ADR about its own application architecture
**Then** the file validates and the entry survives a framework update, because `adrs/` is never overwritten

## Scenario: The decision is legible, not just asserted

**Given** a decision-only ADR
**When** it is reviewed
**Then** it carries the context that prompted it, the decision, and its consequences -- not only a one-line rationale

## Scenario: STD-PROC-036 is present in process.json with the required properties

**Given** `standards/process.json` exists with its current list of standards
**When** the diff adds `STD-PROC-036` to the standards array
**Then** the new entry has `scope` `org`, `applies_to` `["coder", "pr-reviewer"]`, and `adr_overridable` `false`

## Scenario: A root-level submodule path passes the standard

**Given** the pr-reviewer evaluates a diff under STD-PROC-036
**When** the diff adds or changes a `.gitmodules` `path` value that is a single segment with no `/` (e.g. `path = ai-coding-standards2`)
**Then** no violation is reported for that entry

## Scenario: A nested submodule path fails the standard

**Given** the pr-reviewer evaluates a diff under STD-PROC-036
**When** the diff adds or changes a `.gitmodules` `path` value that contains a `/` (e.g. `path = vendor/ai-coding-standards2`)
**Then** a violation citing STD-PROC-036 is reported

## Scenario: Moving an existing submodule to a subdirectory fails the standard

**Given** an existing `.gitmodules` entry whose `path` is a single segment with no `/`
**When** the diff changes that `path` value to one containing a `/` (e.g. `tools/ai-coding-standards2`)
**Then** a violation citing STD-PROC-036 is reported

## Scenario: The updated process.json passes schema validation

**Given** `standards/process.json` has been updated to include `STD-PROC-036`
**When** the schema validator runs against the file
**Then** validation reports no errors
