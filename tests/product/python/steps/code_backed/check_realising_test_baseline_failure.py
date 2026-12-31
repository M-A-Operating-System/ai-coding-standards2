# source: docs/features/product-verification/_steps/workflow.yaml

from pytest_bdd import then

from tests.support.executors.code_backed import check_realising_test_baseline_failure


@then("the realising test fails on the baseline for the reported reason")
def step_the_realising_test_fails_on_the_baseline_for_the_reported_reason(world):
    result = check_realising_test_baseline_failure(world.get("workflow_world", None))
    assert result.passed, f"{result.failure_kind}: {result.reason or result.observed!r}"
