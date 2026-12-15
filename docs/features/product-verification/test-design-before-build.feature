Feature: Test design before build

  The workflow compiles the approved cases, designs and validates the tests for
  them, and only then lets the coder start. The merge gate proves that every
  approved case ran and passed on the revision being merged.

  Background:
    Given a fixture repository started from a known process version
    And an approved design with one scenario and one outline with two examples

  @id:inventory-lists-every-case
  @pending
  Scenario Outline: The case inventory lists every concrete case
    When the workflow compiles the approved cases
    Then the case inventory lists "<case>"

    Examples:
      | row           | case                                                     |
      | plain         | fixture-capability/fixture-feature/plain-scenario         |
      | outline-first | fixture-capability/fixture-feature/outline-scenario/first |
      | outline-second| fixture-capability/fixture-feature/outline-scenario/second|

  @id:unknown-phrase-blocks-approval
  @pending
  Scenario: A design with a step that matches no catalogue entry is blocked before approval
    Given an approved case with a step that matches no catalogue entry
    When the workflow validates the design
    Then the workflow blocks with the reason "step matches no catalogue entry"
    And the design is not requested for approval

  @id:ambiguous-phrase-blocks-approval
  @pending
  Scenario: A design with a step that matches two catalogue entries is blocked before approval
    Given an approved case with a step that matches two catalogue entries
    When the workflow validates the design
    Then the workflow blocks with the reason "step matches several entries"
    And the design is not requested for approval

  @id:missing-executor-blocks-approval
  @pending
  Scenario: A design that needs a kind of observable with no executor is blocked before approval
    Given an approved case that needs a kind of observable with no executor
    When the workflow validates the design
    Then the workflow blocks with the reason "no executor for kind"
    And the design is not requested for approval

  @id:unresolved-binding-blocks-coder
  @pending
  Scenario: A test design failure stops the coder from starting
    Given an approved case that fails on the baseline for a setup reason
    When the workflow validates the test design
    Then the workflow blocks with the reason "setup failure"
    And the coder step has not started

  @id:valid-test-design-starts-coder
  @pending
  Scenario: A valid test design lets the coder start
    Given every approved case fails on the baseline with an assertion failure
    When the workflow validates the test design
    Then the validation evidence is recorded
    And the delivered cases are no longer tagged pending
    And the coder step may start

  @id:passing-baseline-case-is-rejected
  @pending
  Scenario: A new-behaviour case that passes on the baseline is rejected
    Given a case for new behaviour that passes on the baseline
    When the workflow validates the test design
    Then the workflow blocks with the reason "case does not fail on baseline"

  @id:design-merge-tags-changed-scenarios-pending
  @pending
  Scenario: A design merge tags the scenarios it adds or changes as pending
    Given a design that adds one scenario and changes another and leaves a third unchanged
    When the approved design is merged to main
    Then the added scenario is tagged pending
    And the changed scenario is tagged pending
    And the unchanged scenario is not tagged pending

  @id:pending-case-not-run-on-main
  @pending
  Scenario: A designed but unbuilt case does not run on main
    Given main carries a case tagged pending
    When full CI runs on main
    Then the pending case is not run
    And the CI result is green

  @id:pending-case-closes-gate
  @pending
  Scenario: The merge gate stays closed when a delivered case is still pending
    Given a build that delivers an approved case
    And the delivered case is still tagged pending
    When the merge gate runs
    Then the gate is closed
    And the gate names the delivered case

  @id:missing-result-closes-gate
  @pending
  Scenario: The merge gate stays closed when a delivered case has no result
    Given a build that delivers an approved case
    And the delivered case has no result
    When the merge gate runs
    Then the gate is closed
    And the gate names the delivered case

  @id:stale-result-closes-gate
  @pending
  Scenario: The merge gate stays closed when a delivered case result is from an older revision
    Given a build that delivers an approved case
    And the delivered case has a result from an older revision
    When the merge gate runs
    Then the gate is closed
    And the gate names the delivered case

  @id:delivered-cases-open-gate
  @pending
  Scenario: A build that delivers every approved case with passing results opens the gate
    Given a build that delivers every approved case
    And every delivered case passed on the revision being merged
    When the merge gate runs
    Then the gate is open

  @id:code-backed-step-is-reviewed-before-coder
  @pending
  Scenario: A change with a code-backed step is reviewed before the coder starts
    Given an approved design that adds a code-backed step
    When the workflow validates the test design
    Then the test-reviewer step runs before the coder step
    And the coder step has not started

  @id:no-case-issue-completes-test-steps-with-a-note
  @pending
  Scenario: An issue that delivers no cases completes the test steps with a note
    Given an issue whose design adds or changes no scenario
    When the workflow runs the test steps
    Then each test step completes with a note
    And no test file is changed
    And the testing step still runs

  @id:generated-file-conflict-is-regenerated
  @pending
  Scenario: A conflict in generated step definitions is resolved by the generator
    Given a build branch that conflicts with its base in a generated step definition
    When the workflow resolves the conflict
    Then the generated step definitions are rebuilt from the merged catalogue
    And no agent edits the generated file

  @id:test-path-conflict-returns-to-test-writer
  @pending
  Scenario: A conflict in a fixture or executor returns to the test-writer
    Given a build branch that conflicts with its base in a fixture
    When the workflow resolves the conflict
    Then the work returns to the test-writer
    And the merge-conflict step does not change the fixture

  @id:executor-change-is-reviewed-before-coder
  @pending
  Scenario: A new or changed executor is reviewed before the coder starts
    Given a change that adds a new executor
    When the workflow validates the test design
    Then the test-reviewer step runs before the coder step

  @id:hotfix-with-approved-scenario-runs-test-writer
  @pending
  Scenario: A hotfix for behaviour with an approved scenario runs the test-writer first
    Given a hotfix for a defect in behaviour that an approved scenario covers
    When the hotfix route starts
    Then the test-writer step runs before the coder step
    And the realising test fails on the baseline for the reported reason

  @id:hotfix-without-scenario-uses-unit-test
  @pending
  Scenario: A hotfix for behaviour with no approved scenario is proven by a unit test
    Given a hotfix for a defect in behaviour that no approved scenario covers
    When the hotfix route starts
    Then the fix is proven by a unit test that fails on the baseline
    And a design issue is required for the missing scenario

  @id:coder-cannot-change-protected-tests
  @pending
  Scenario: A coder commit that changes protected test files goes back to the coder
    Given the coder committed a change to a protected test path
    When the orchestrator supervises the coder's commits
    Then the work returns to the coder
    And the response names the protected path
    And nothing is pushed

  @id:disputed-test-returns-to-test-writer
  @pending
  Scenario: A coder that disputes a test sends the work to the test-writer
    Given the coder believes an approved test is wrong
    When the coder finishes with the outcome "test disputed"
    Then the test-writer step runs again with the coder's reason
