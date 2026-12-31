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
