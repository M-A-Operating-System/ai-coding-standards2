# Step Definitions and Bindings

**Version:** 0.2  
**Status:** Draft Process Standard  
**Folder:** `docs/product/_process`

## Purpose

Approved native Gherkin `.feature` files are the authoritative product test definition for both code and agent outcomes. The runner bindings implement the approved steps. The Cucumber Gherkin compiler expands approved scenarios into concrete cases for the shared inventory. The repository's test runner executes those scenarios through reusable bindings. This document defines what the `test-writer` supplies after PDD approval and before product implementation. See [Testing Strategy](06_testing-strategy.md).

## 1. Step definition contract

A binding connects a Gherkin phrase to an operation in the repository's test harness. It declares its match expression, accepted arguments, and the operation it performs. Parameterised expressions let one binding support multiple scenarios and example values. Search existing bindings before adding a new one.

| Step role | What the binding does |
| --- | --- |
| Given | Establishes isolated starting state and makes fixture data available to the scenario. |
| When | Exercises the product through the intended interface and records the response or observed effect. |
| Then | Reads a named observable and compares it with an explicit expected value or condition. |

Each concrete step must resolve to exactly one binding under the selected runner's matching rules. Given, When, and Then express the roles in the scenario. The runner determines how its bindings match. Cucumber ignores those keywords when looking up bindings, so a repository using Cucumber must avoid overlapping expressions across roles.

For an agent scenario, a binding can invoke a real agent and evaluate its response, actions, or generated artefacts using the criteria in the approved feature. A binding may delegate judgment-based criteria to an independent `qa-test-agent`, using the approved scenario and captured evidence as inputs. The binding retains exact assertions and records the evaluator's structured verdict. See [QA evaluation of product-specific agents](06_testing-strategy.md#91-optional-qa-evaluator-for-product-specific-agents). An observation must distinguish an assertion failure from an unreadable response, setup failure, or other execution error. A code-backed binding can perform specialised setup or assertion logic. A repository may also implement bindings as declarative catalogue entries backed by shared executors. Both forms follow the same review and validation contract.

## 2. Handoff and validation

The `test-writer` takes the approved scenarios, commits their case registration and executable support to the build branch, and reuses or adds bindings and fixtures. The registration points to the approved specification revision and determines when each case enters the regression suite. If the test requires a product interface still to be built, record the interface, what the test will observe, and the comparison that earns a pass. If test design exposes an unresolved product decision, return the scenario to PDD approval.

During test design, verify case discovery and unique step resolution with the actual runner or a validator that applies its matching rules. Run cases before implementation where the environment and interface are available. A product assertion can show that the approved behaviour is missing. An undefined step, ambiguous binding, or fixture failure requires test rework. CI verifies that the build registered all applicable cases from the approved inventory at the approved specification revision. It executes the registered cases against the candidate and correlates their results to stable case IDs.

For example, a soft-delete feature can use the same parameterised read binding for default and opt-in reads. The default assertion checks the expected not-found response. The opt-in assertion checks the identity and status of the same seeded record. This proves the visibility rule even if the internal CRUD implementation moves.

## 3. Test library structure

Approved specifications follow Product → Capability → Feature. The PDLC uses the same layout for specifications of its own workflow behaviour, as illustrated in the [Testing Strategy](06_testing-strategy.md#57-verifying-the-pdlc-itself). Executable support follows the repository's test runner and can be reused by several features. In a multi-product repository, each capability ID identifies its owning product unambiguously.

```text
<product-repository>/
├── docs/
│   └── features/
│       └── <capability>/
│           └── <feature>.feature
├── tests/
│   ├── product/
│   │   ├── python/
│   │   │   ├── test_features.py
│   │   │   ├── steps/
│   │   │   └── fixtures/
│   │   └── typescript/
│   │       ├── steps/
│   │       └── support/
│   └── unit/
└── scripts/
    └── test.sh
```

| Location | Contents |
| --- | --- |
| `docs/features/<capability>/<feature>.feature` | Approved Gherkin with scenario IDs and stable example row keys for outlines. |
| `tests/product/python/test_features.py` | Feature registration for a repository that uses pytest-bdd. |
| `tests/product/<runner>/steps/` | Shared bindings grouped by behaviour or interface. |
| `fixtures/` or `support/` | Scenario data, API clients, environment adapters and teardown. |
| `tests/unit/` | Implementation tests organised using the repository's component and language conventions. |
| `scripts/test.sh` | Standard pipeline entry point for the repository's test runners. |

The runner paths are illustrative. Repositories can retain their existing layout and use one or several runners. An API or Azure Function can be tested through its supported interface using either Python or TypeScript. The derived Pickle inventory and runner results are build artefacts associated with a revision and concrete case ID.

## References

- [Testing Strategy](06_testing-strategy.md)
- [Gherkin Reference](https://cucumber.io/docs/gherkin/reference/)
- [Cucumber Gherkin compiler](https://github.com/cucumber/gherkin)
- [Cucumber Expressions](https://cucumber.io/docs/cucumber/cucumber-expressions/)
