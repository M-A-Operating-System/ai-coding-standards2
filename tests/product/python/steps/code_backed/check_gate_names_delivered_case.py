# source: docs/features/product-verification/_steps/workflow.yaml

from pytest_bdd import then

from tests.support.executors.code_backed import check_gate_names_delivered_case


@then("the gate names the delivered case")
def step_the_gate_names_delivered_case(world):
    result = check_gate_names_delivered_case(world.get("workflow_world", None))
    assert result.passed, f"{result.failure_kind}: {result.reason or result.observed!r}"
