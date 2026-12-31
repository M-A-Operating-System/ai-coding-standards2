# source: docs/features/product-verification/_steps/repository.yaml and workflow.yaml
# Hand-written code-backed steps for the case-identity scenarios.  Each phrase is a
# code_backed catalogue entry; the work is done in tests/support/executors/case_identity.py.

from pytest_bdd import given, parsers, when

from tests.support.executors import case_identity as ci
from tests.support.executors import unquote


@given("a fixture repository with an approved feature file")
def step_fixture_with_approved_feature_file(world):
    ci.given_fixture_with_approved_feature_file(world)


@given(parsers.parse("a capability folder {capability} with a feature file {feature}"))
def step_capability_folder_with_feature_file(world, capability, feature):
    ci.given_capability_folder_with_feature_file(world, unquote(capability), unquote(feature))


@given(parsers.parse("an outline tagged {scenario_id} with a row {row}"))
def step_outline_tagged_with_row(world, scenario_id, row):
    ci.given_outline_tagged_with_row(world, unquote(scenario_id), unquote(row))


@given("a scenario with no identity tag")
def step_scenario_with_no_identity_tag(world):
    ci.given_scenario_with_no_identity_tag(world)


@given("a scenario whose identity tag contains an uppercase letter")
def step_scenario_with_uppercase_identity(world):
    ci.given_scenario_with_uppercase_identity(world)


@given("two scenarios in one feature file with the same identity tag")
def step_two_scenarios_same_identity(world):
    ci.given_two_scenarios_with_same_identity(world)


@given("an outline with a row that has no row key")
def step_outline_row_without_key(world):
    ci.given_outline_row_without_key(world)


@given("a scenario whose identity tag exists on main")
def step_identity_exists_on_main(world):
    ci.given_scenario_identity_exists_on_main(world)


@given("the change renames that identity tag")
def step_change_renames_identity(world):
    ci.given_change_renames_identity_tag(world)


@given("an identity listed as retired")
def step_identity_listed_as_retired(world):
    ci.given_identity_listed_as_retired(world)


@given("a new scenario that uses the retired identity")
def step_new_scenario_uses_retired_identity(world):
    ci.given_new_scenario_uses_retired_identity(world)


@when("the workflow validates the design")
def step_workflow_validates_design(world):
    ci.when_workflow_validates_design(world)


@when("the workflow compiles the approved cases")
def step_workflow_compiles_approved_cases(world):
    ci.when_workflow_compiles_approved_cases(world)


# ---------------------------------------------------------------------------
# Step-catalogue scenarios (drivers in tests/support/executors/step_catalogue.py)
# ---------------------------------------------------------------------------

from tests.support.executors import step_catalogue as sc  # noqa: E402


@given("a fixture repository with an approved feature file and a step catalogue")
def step_fixture_with_feature_file_and_catalogue(world):
    sc.given_fixture_with_feature_file_and_catalogue(world)


@given("every step of every scenario matches exactly one catalogue entry")
def step_every_step_matches_one_entry(world):
    sc.given_every_step_matches_one_entry(world)


@given("a catalogue entry for a Then step that declares no oracle")
def step_entry_with_no_oracle(world):
    sc.given_entry_with_no_oracle(world)


@given("a catalogue entry for a Then step whose expected value is empty")
def step_entry_with_empty_expected_value(world):
    sc.given_entry_with_empty_expected_value(world)


@given("a Then step that matches only a precondition entry")
def step_then_matches_only_precondition(world):
    sc.given_then_step_matches_only_precondition(world)


@given("a phrase defined in the catalogues of two capabilities")
def step_phrase_defined_in_two_capabilities(world):
    sc.given_phrase_defined_in_two_capabilities(world)


@given("a phrase defined in the shared library")
def step_phrase_defined_in_shared_library(world):
    sc.given_phrase_defined_in_shared_library(world)


@given("a scenario in a capability that uses the phrase")
def step_scenario_in_capability_uses_phrase(world):
    sc.given_scenario_in_capability_uses_phrase(world)


@given("a step catalogue")
def step_a_step_catalogue(world):
    sc.given_a_step_catalogue(world)


@given("committed step definitions that differ from the generator output")
def step_committed_definitions_differ(world):
    sc.given_committed_definitions_differ_from_generator_output(world)


@given("generated step definitions for a phrase")
def step_generated_definitions_for_a_phrase(world):
    sc.given_generated_definitions_for_a_phrase(world)


@given("the phrase is removed from the catalogue")
def step_phrase_removed_from_catalogue(world):
    sc.given_the_phrase_is_removed_from_catalogue(world)


@given("a code-backed catalogue entry with no stated reason")
def step_code_backed_entry_no_reason(world):
    sc.given_code_backed_entry_with_no_reason(world)


@given("a step whose parameter value contains shell metacharacters")
def step_step_with_shell_metacharacters(world):
    sc.given_step_with_shell_metacharacters(world)


@when("the workflow validates the catalogue")
def step_workflow_validates_catalogue(world):
    sc.when_workflow_validates_catalogue(world)


@when("the generator runs twice")
def step_generator_runs_twice(world):
    sc.when_generator_runs_twice(world)


@when("CI regenerates the step definitions")
def step_ci_regenerates_step_definitions(world):
    sc.when_ci_regenerates_step_definitions(world)


@when("the generator runs")
def step_generator_runs(world):
    sc.when_generator_runs(world)


@when("the executor runs the step")
def step_executor_runs_the_step(world):
    sc.when_executor_runs_the_step(world)
