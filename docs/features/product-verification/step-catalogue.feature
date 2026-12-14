Feature: Step catalogue

  The meaning of every step is a design-owned catalogue entry. A script matches
  each step to exactly one entry, and a generator writes the step definitions
  from the catalogue, so the same catalogue always gives the same code.

  Background:
    Given a fixture repository with an approved feature file and a step catalogue

  @id:step-matches-one-entry
  @pending
  Scenario: A step that matches exactly one catalogue entry is accepted
    Given every step of every scenario matches exactly one catalogue entry
    When the workflow validates the design
    Then the validation passes

  @id:then-without-oracle-is-rejected
  @pending
  Scenario: An observation with no declared oracle is rejected
    Given a catalogue entry for a Then step that declares no oracle
    When the workflow validates the catalogue
    Then the workflow blocks with the reason "observation has no oracle"

  @id:empty-expected-value-is-rejected
  @pending
  Scenario: An observation whose expected value is empty is rejected
    Given a catalogue entry for a Then step whose expected value is empty
    When the workflow validates the catalogue
    Then the workflow blocks with the reason "expected value is empty"

  @id:role-mismatch-is-rejected
  @pending
  Scenario: A Then step that matches a precondition entry is rejected
    Given a Then step that matches only a precondition entry
    When the workflow validates the design
    Then the workflow blocks with the reason "step role does not match"

  @id:generator-is-deterministic
  @pending
  Scenario: The generator gives the same step definitions every time
    Given a step catalogue
    When the generator runs twice
    Then the two sets of step definitions are identical

  @id:generator-removes-stale-definitions
  @pending
  Scenario: The generator removes step definitions for phrases that no longer exist
    Given generated step definitions for a phrase
    And the phrase is removed from the catalogue
    When the generator runs
    Then the step definition for that phrase no longer exists

  @id:code-backed-entry-needs-reason
  @pending
  Scenario: A code-backed entry with no reason is rejected
    Given a code-backed catalogue entry with no stated reason
    When the workflow validates the catalogue
    Then the workflow blocks with the reason "code-backed entry has no reason"

  @id:changed-entry-marks-scenarios-changed
  @pending
  Scenario: A change to an existing catalogue entry marks the scenarios that use it as changed
    Given a catalogue entry used by an approved scenario
    And the change alters what the entry checks
    When the workflow validates the design
    Then the validation lists the approved scenario as changed
