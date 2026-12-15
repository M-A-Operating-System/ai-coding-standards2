Feature: Case identity

  Every case is identified by its capability, feature, scenario and row. The
  identity is derived from the repository structure and a tag on the scenario,
  it never changes once it is on main, and a retired identity is never reused.

  Background:
    Given a fixture repository with an approved feature file

  @id:case-id-is-derived-from-hierarchy
  @pending
  Scenario: The case ID is derived from the folder, the file, the tag and the row
    Given a capability folder "soft-delete" with a feature file "read-deleted-concept"
    And an outline tagged "read-by-visibility" with a row "opt-in"
    When the workflow compiles the approved cases
    Then the case inventory lists "soft-delete/read-deleted-concept/read-by-visibility/opt-in"

  @id:scenario-without-id-is-rejected
  @pending
  Scenario: A scenario with no identity tag is rejected
    Given a scenario with no identity tag
    When the workflow validates the design
    Then the workflow blocks with the reason "scenario has no id"

  @id:invalid-id-is-rejected
  @pending
  Scenario: An identity that is not kebab-case is rejected
    Given a scenario whose identity tag contains an uppercase letter
    When the workflow validates the design
    Then the workflow blocks with the reason "id is not kebab-case"

  @id:duplicate-id-is-rejected
  @pending
  Scenario: Two scenarios with the same identity in one feature file are rejected
    Given two scenarios in one feature file with the same identity tag
    When the workflow validates the design
    Then the workflow blocks with the reason "duplicate id"

  @id:outline-row-without-key-is-rejected
  @pending
  Scenario: An outline row with no row key is rejected
    Given an outline with a row that has no row key
    When the workflow validates the design
    Then the workflow blocks with the reason "row has no key"

  @id:changed-id-is-rejected
  @pending
  Scenario: An identity that exists on main cannot be changed
    Given a scenario whose identity tag exists on main
    And the change renames that identity tag
    When the workflow validates the design
    Then the workflow blocks with the reason "id changed without retirement"

  @id:retired-id-is-not-reusable
  @pending
  Scenario: A retired identity cannot be reused
    Given an identity listed as retired
    And a new scenario that uses the retired identity
    When the workflow validates the design
    Then the workflow blocks with the reason "id is retired"
