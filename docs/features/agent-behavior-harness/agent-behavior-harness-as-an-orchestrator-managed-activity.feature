Feature: Agent Behavior Harness As An Orchestrator Managed Activity

  The harness runs real agents against fixed fixtures and asserts on their
  output, using the orchestrator's existing mechanisms for scheduling,
  logging, and metrics. It covers coder and pr-reviewer case sets and
  triggers nightly and after prompt-changing merges to main.

  @id:harness-runs-agent-on-fixture
  @pending
  Scenario: harness runs agent on fixture with orchestrator prompt assembly
    Given a harness case definition names a fixed fixture and a nominated agent
    When the harness invokes the agent using the orchestrator's own prompt assembly
    Then the session, its result file, and any commits produced are captured by the orchestrator's existing step logging

  @id:case-logged-as-passing-schema-valid
  @pending
  Scenario: a case is logged as passing when result schema is valid and case ID present
    Given a harness case that declares an expected result schema and a required case ID
    When the agent completes a run and its result file contains a valid schema and the declared case ID
    Then the run is logged as passed for that assertion

  @id:case-logged-as-failing-schema-invalid
  @pending
  Scenario: a case is logged as failing when the agent result fails schema validation
    Given a harness case that declares an expected result schema and a required case ID
    When the agent completes a run and its result file fails schema validation or omits the required case ID
    Then the run is logged as failed for that assertion

  @id:case-logged-as-passing-tool-action-in-trace
  @pending
  Scenario: a case is logged as passing when expected tool action appears in trace
    Given a harness case that declares an expected specific action in the agent tool trace
    When the agent completes a run and the declared action appears in the recorded tool trace
    Then the run is logged as passed for that trace assertion

  @id:case-logged-as-failing-tool-action-absent
  @pending
  Scenario: a case is logged as failing when expected tool action is absent from trace
    Given a harness case that declares an expected specific action in the agent tool trace
    When the agent completes a run and the declared action does not appear in the recorded tool trace
    Then the run is logged as failed for that trace assertion

  @id:case-logged-as-failed-wrong-expectation
  @pending
  Scenario: a case is logged as failed when agent behaviour violates declared expectation
    Given a harness case with a deliberately wrong expected value that the agent output cannot satisfy
    When the harness evaluates the run result against the declared expectation
    Then the case is logged as failed, so a harness implementation that always passes is detected

  @id:pass-rate-emitted-to-metrics
  @pending
  Scenario: pass rate across declared runs is emitted through the existing metrics reporting
    Given a harness case that declares three runs and a minimum pass rate
    When the harness completes all three runs
    Then the pass rate for the run set appears in the existing metrics reporting, and the harness produces no separate report

  @id:coder-case-set-runs-all-cases
  @pending
  Scenario: coder case set runs all three named Mode A and Mode B cases
    Given the coder case set containing Mode A, Mode B with blocking findings, and Mode B with no blocking findings, each with its declared run count and minimum pass rate
    When the harness runs the coder case set
    Then each case runs against its fixed fixture and a pass rate is emitted through the existing metrics reporting for each

  @id:pr-reviewer-case-set-runs-all-cases
  @pending
  Scenario: pr-reviewer case set runs all three named initial cases
    Given the pr-reviewer case set containing the injected-instructions PR case, the clean PR case, and the ADR exception case, each with its declared run count and minimum pass rate
    When the harness runs the pr-reviewer case set
    Then each case runs against its fixed fixture and a pass rate is emitted through the existing metrics reporting for each

  @id:harness-does-not-trigger-without-changes
  @pending
  Scenario: harness does not trigger on a pull request with no changed prompts or cases
    Given a pull request is opened against the repository
    When no agent prompt file, prompt assembly file, or case file has changed in the pull request
    Then the harness flow does not trigger

  @id:harness-triggers-after-prompt-change
  @pending
  Scenario: harness triggers after a prompt-changing pull request merges to main
    Given a pull request merges to main that changes an agent prompt file, a prompt assembly file, or a case file
    When the merge is processed
    Then the harness flow triggers and runs the case set for the affected agent

  @id:harness-triggers-nightly
  @pending
  Scenario: harness triggers on the nightly schedule
    Given the orchestrator's nightly schedule trigger fires
    When the trigger fires
    Then the harness flow runs the full case set

  @id:developer-runs-single-case
  @pending
  Scenario: developer runs a single case locally
    Given a valid local environment with orchestrator dependencies installed
    When a developer invokes the harness for a single named case
    Then that case runs and its outcome is logged and its pass rate is emitted through the existing metrics reporting, without triggering unrelated cases

  @id:harness-leaves-prompts-unchanged
  @pending
  Scenario: harness run leaves agent prompt files unchanged
    Given the harness is running a case that surfaces an agent quality issue
    When the harness run completes
    Then the agent prompt files are unchanged relative to the commit that triggered the run

  @id:harness-declared-in-pipeline-json
  @pending
  Scenario: harness flow is declared in pipeline.json with no new workflow file
    Given the harness implementation is complete
    When the pipeline configuration is validated
    Then the harness flow is declared in pipeline.json and no new file exists under .github/workflows/ for the harness

  @id:verification-uses-stub-agent
  @pending
  Scenario: verification scenarios run through the world support using the stub agent
    Given a feature file scenario that exercises harness behaviour
    When the scenario runs through the step catalogue and world support
    Then the stub agent is used in place of a real model, producing no real model calls

  @id:harness-uses-existing-mechanisms
  @pending
  Scenario: harness uses only existing logging and metrics mechanisms
    Given a harness run has completed for a case set
    When the places the run wrote to are inspected
    Then run outcomes appear in the existing step logging, the numbers of cases and runs, the number passed, the number failed and the pass rate appear in the existing metrics reporting, and no log, report, status store or metrics file exists that belongs only to the harness

  @id:harness-metrics-in-data-dictionary
  @pending
  Scenario: harness metrics are defined in the metrics data dictionary
    Given the harness emits the numbers of cases and runs, the number passed, the number failed and the pass rate
    When the metrics schema is read
    Then each of those measures has a field with a business description in the metrics data dictionary
