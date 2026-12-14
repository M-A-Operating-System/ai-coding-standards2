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

  @id:untestable-design-blocks-approval
  @pending
  Scenario Outline: A design that cannot be tested is blocked before approval
    Given an approved case whose <defect>
    When the workflow validates the design
    Then the workflow blocks with the reason "<reason>"
    And the design is not requested for approval

    Examples:
      | row            | defect                                  | reason                          |
      | unknown-phrase | step matches no catalogue entry         | step matches no catalogue entry |
      | ambiguous      | step matches two catalogue entries      | step matches several entries    |
      | no-executor    | step needs a kind with no executor      | no executor for kind            |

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
    And the coder step may start

  @id:passing-baseline-case-is-rejected
  @pending
  Scenario: A new-behaviour case that passes on the baseline is rejected
    Given a case for new behaviour that passes on the baseline
    When the workflow validates the test design
    Then the workflow blocks with the reason "case does not fail on baseline"

  @id:pending-case-not-run-on-main
  @pending
  Scenario: A designed but unbuilt case does not run on main
    Given main carries a case tagged pending
    When full CI runs on main
    Then the pending case is not run
    And the CI result is green

  @id:undelivered-case-closes-gate
  @pending
  Scenario Outline: The merge gate stays closed when delivered cases lack evidence
    Given a build that delivers an approved case
    And <condition>
    When the merge gate runs
    Then the gate is closed
    And the gate names the case "<case>"

    Examples:
      | row            | condition                              | case                                                |
      | still-pending  | the case is still tagged pending       | fixture-capability/fixture-feature/plain-scenario    |
      | missing-result | the case has no result                 | fixture-capability/fixture-feature/plain-scenario    |
      | stale-result   | the case result is from an older revision | fixture-capability/fixture-feature/plain-scenario |

  @id:delivered-cases-open-gate
  @pending
  Scenario: A build that delivers every approved case with passing results opens the gate
    Given a build that delivers every approved case
    And every delivered case passed on the revision being merged
    When the merge gate runs
    Then the gate is open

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
