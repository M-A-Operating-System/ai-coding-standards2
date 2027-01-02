# source: docs/features/agent-behavior-harness/_steps/agent.yaml and workflow.yaml
# Hand-written code-backed steps for the agent behavior harness scenarios (issue #1024).
# Each phrase is a code_backed catalogue entry; the work is done in
# tests/support/executors/harness.py, which runs the real harness script against
# a fixture repository with a stub agent in place of the model.

from pytest_bdd import given, then, when

from tests.support.executors import harness as h


@given("a harness case that declares an expected result schema and a required case ID")
def step_01_given(world):
    h.given_case_expects_schema_and_case_id(world)


@given("a harness case that declares an expected specific action in the agent tool trace")
def step_02_given(world):
    h.given_case_expects_tool_action(world)


@given("a harness case with a deliberately wrong expected value that the agent output cannot satisfy")
def step_03_given(world):
    h.given_case_with_wrong_expected_value(world)


@given("a harness case definition names a fixed fixture and a nominated agent")
def step_04_given(world):
    h.given_case_names_fixture_and_agent(world)


@given("a harness case that declares three runs and a minimum pass rate")
def step_05_given(world):
    h.given_case_with_three_runs_and_minimum(world)


@given("the coder case set containing Mode A, Mode B with blocking findings, and Mode B with no blocking findings, each with its declared run count and minimum pass rate")
def step_06_given(world):
    h.given_real_case_set(world, "coder")


@given("the pr-reviewer case set containing the injected-instructions PR case, the clean PR case, and the ADR exception case, each with its declared run count and minimum pass rate")
def step_07_given(world):
    h.given_real_case_set(world, "pr-reviewer")


@given("a pull request is opened against the repository")
def step_08_given(world):
    h.given_pull_request_opened(world)


@given("a pull request merges to main that changes an agent prompt file, a prompt assembly file, or a case file")
def step_09_given(world):
    h.given_merge_changes_prompt_assembly_or_case(world)


@given("the orchestrator's nightly schedule trigger fires")
def step_10_given(world):
    h.given_nightly_trigger_fires(world)


@given("a valid local environment with orchestrator dependencies installed")
def step_11_given(world):
    h.given_local_environment(world)


@given("the harness is running a case that surfaces an agent quality issue")
def step_12_given(world):
    h.given_run_surfaces_quality_issue(world)


@given("the harness implementation is complete")
def step_13_given(world):
    h.given_harness_implementation_complete(world)


@given("a feature file scenario that exercises harness behaviour")
def step_14_given(world):
    h.given_scenario_exercises_harness(world)


@given("a harness run has completed for a case set")
def step_15_given(world):
    h.given_run_completed_for_case_set(world)


@given("the harness emits the numbers of cases and runs, the number passed, the number failed and the pass rate")
def step_16_given(world):
    h.given_harness_emitted_numbers(world)


@when("the agent completes a run and its result file contains a valid schema and the declared case ID")
def step_17_when(world):
    h.when_run_with_mode(world, "valid")


@when("the agent completes a run and its result file fails schema validation or omits the required case ID")
def step_18_when(world):
    h.when_run_with_mode(world, "invalid")


@when("the agent completes a run and the declared action appears in the recorded tool trace")
def step_19_when(world):
    h.when_run_with_mode(world, "valid", "session: ran git commit -m fixture")


@when("the agent completes a run and the declared action does not appear in the recorded tool trace")
def step_20_when(world):
    h.when_run_with_mode(world, "valid", "session: ran git status")


@when("the harness evaluates the run result against the declared expectation")
def step_21_when(world):
    h.when_run_with_mode(world, "valid")


@when("the harness invokes the agent using the orchestrator's own prompt assembly")
def step_22_when(world):
    h.when_run(world)


@when("the harness completes all three runs")
def step_23_when(world):
    h.when_run(world)


@when("the harness runs the coder case set")
def step_24_when(world):
    h.when_run_case_set(world, "coder")


@when("the harness runs the pr-reviewer case set")
def step_25_when(world):
    h.when_run_case_set(world, "pr-reviewer")


@when("no agent prompt file, prompt assembly file, or case file has changed in the pull request")
def step_26_when(world):
    h.when_no_guarded_file_changed(world)


@when("the merge is processed")
def step_27_when(world):
    h.when_merge_processed(world)


@when("the trigger fires")
def step_28_when(world):
    h.when_trigger_fires(world)


@when("a developer invokes the harness for a single named case")
def step_29_when(world):
    h.when_developer_runs_single_case(world)


@when("the harness run completes")
def step_30_when(world):
    h.when_run_completes(world)


@when("the pipeline configuration is validated")
def step_31_when(world):
    h.when_configuration_validated(world)


@when("the scenario runs through the step catalogue and world support")
def step_32_when(world):
    h.when_scenario_runs_with_stub(world)


@when("the places the run wrote to are inspected")
def step_33_when(world):
    h.when_places_inspected(world)


@when("the metrics schema is read")
def step_34_when(world):
    h.when_metrics_schema_read(world)


@then("the run is logged as passed for that assertion")
def step_35_then(world):
    result = h.check_run_outcome(world, "passed", "result_schema")
    assert result.passed, f"{result.failure_kind}: {result.reason or result.observed!r}"


@then("the run is logged as failed for that assertion")
def step_36_then(world):
    result = h.check_run_outcome(world, "failed", "result_schema")
    assert result.passed, f"{result.failure_kind}: {result.reason or result.observed!r}"


@then("the run is logged as passed for that trace assertion")
def step_37_then(world):
    result = h.check_run_outcome(world, "passed", "tool_action_in_trace")
    assert result.passed, f"{result.failure_kind}: {result.reason or result.observed!r}"


@then("the run is logged as failed for that trace assertion")
def step_38_then(world):
    result = h.check_run_outcome(world, "failed", "tool_action_in_trace")
    assert result.passed, f"{result.failure_kind}: {result.reason or result.observed!r}"


@then("the case is logged as failed, so a harness implementation that always passes is detected")
def step_39_then(world):
    result = h.check_wrong_expectation_case_failed(world)
    assert result.passed, f"{result.failure_kind}: {result.reason or result.observed!r}"


@then("the session, its result file, and any commits produced are captured by the orchestrator's existing step logging")
def step_40_then(world):
    result = h.check_session_captured(world)
    assert result.passed, f"{result.failure_kind}: {result.reason or result.observed!r}"


@then("the pass rate for the run set appears in the existing metrics reporting, and the harness produces no separate report")
def step_41_then(world):
    result = h.check_pass_rate_in_metrics_no_report(world)
    assert result.passed, f"{result.failure_kind}: {result.reason or result.observed!r}"


@then("each case runs against its fixed fixture and a pass rate is emitted through the existing metrics reporting for each")
def step_42_then(world):
    result = h.check_each_case_runs_and_emits(world)
    assert result.passed, f"{result.failure_kind}: {result.reason or result.observed!r}"


@then("the harness flow does not trigger")
def step_43_then(world):
    result = h.check_flow_triggered(world, False)
    assert result.passed, f"{result.failure_kind}: {result.reason or result.observed!r}"


@then("the harness flow triggers and runs the case set for the affected agent")
def step_44_then(world):
    result = h.check_flow_triggered(world, True, "coder")
    assert result.passed, f"{result.failure_kind}: {result.reason or result.observed!r}"


@then("the harness flow runs the full case set")
def step_45_then(world):
    result = h.check_flow_triggered(world, True, "all")
    assert result.passed, f"{result.failure_kind}: {result.reason or result.observed!r}"


@then("that case runs and its outcome is logged and its pass rate is emitted through the existing metrics reporting, without triggering unrelated cases")
def step_46_then(world):
    result = h.check_single_case_only(world)
    assert result.passed, f"{result.failure_kind}: {result.reason or result.observed!r}"


@then("the agent prompt files are unchanged relative to the commit that triggered the run")
def step_47_then(world):
    result = h.check_prompt_files_unchanged(world)
    assert result.passed, f"{result.failure_kind}: {result.reason or result.observed!r}"


@then("the harness flow is declared in pipeline.json and no new file exists under .github/workflows/ for the harness")
def step_48_then(world):
    result = h.check_declared_in_pipeline_json(world)
    assert result.passed, f"{result.failure_kind}: {result.reason or result.observed!r}"


@then("the stub agent is used in place of a real model, producing no real model calls")
def step_49_then(world):
    result = h.check_stub_used_no_real_calls(world)
    assert result.passed, f"{result.failure_kind}: {result.reason or result.observed!r}"


@then("run outcomes appear in the existing step logging, the numbers of cases and runs, the number passed, the number failed and the pass rate appear in the existing metrics reporting, and no log, report, status store or metrics file exists that belongs only to the harness")
def step_50_then(world):
    result = h.check_existing_mechanisms_only(world)
    assert result.passed, f"{result.failure_kind}: {result.reason or result.observed!r}"


@then("each of those measures has a field with a business description in the metrics data dictionary")
def step_51_then(world):
    result = h.check_metrics_in_data_dictionary(world)
    assert result.passed, f"{result.failure_kind}: {result.reason or result.observed!r}"
