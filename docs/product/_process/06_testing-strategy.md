# Testing Strategy

**Version:** 0.4  
**Status:** Draft Process Standard  
**Folder:** `docs/product/_process`

---

## Purpose

This document defines how the repository tests what it builds, and how that closes the loop from product specification to executed tests and back from escaped defects to the specification.

It is part of the end-to-end process design, not the orchestration tooling design. It defines the testing stage of our specific process. That process is codified in the `pipeline/pipeline.json` that ships with the orchestrator, in the standards under `standards/`, and in the scripts those steps run. The orchestrator (`docs/product/orchestrator/`) is a generic engine: it runs whichever process a repository's own `pipeline.json` defines. A client can implement a different process with different steps, and nothing here is a requirement of the orchestrator. The process relies only on generic orchestrator capabilities that carry no testing meaning (section 5.6).

The process standards in this folder describe the chain: product intent, capability, user story, Gherkin scenario, test, evidence (`01_ai-first-product-engineering.md`, `04_ai-agile-implementation.md`). The standards require it (STD-PROC-008, STD-PROC-012, STD-PROC-032, STD-TEST-007). This document defines the mechanism that makes it true.

---

## 1. Core design principles

The design meets all of these. Each is a requirement on the design, and the section named is where it is met.

| # | Principle | Met in |
| --- | --- | --- |
| 1 | **The loop is closed.** Every behaviour traces from specification to an executed test and its result, and every escaped defect traces back to a scenario or test that now covers it. | 4 |
| 2 | **Mechanical, not conventional.** Whether the loop is closed is decided by a script that fails, never by a reviewer noticing. | 4.3 |
| 3 | **The feature file is the source of truth for product behaviour.** The approved Gherkin defines the cases. A compiler inventories them and a runner executes them. | 2, 3 |
| 4 | **Deterministic where possible.** A model is used only for what a script cannot do: writing assertion logic, judging whether a failure is for the right reason, and running an agent under test. | 2, 5, 9 |
| 5 | **A result is a fact before it is a judgement.** A script reports what ran and what failed; a reviewer, human or agent, judges whether that is enough. | 5.4, 7 |
| 6 | **The gate is always the whole suite.** A scoped or lite run is feedback and is never the sole evidence for merging. | 5.2 |
| 7 | **A fix is proven.** A test is evidence for a fix only if it fails without the fix and executes the call site that wires the fix in. | 7 |
| 8 | **Fail loudly.** A missing input blocks with a named reason; it never falls back to a default that hides the problem. | 10 |
| 9 | **The same result in every mode and place.** Headless, interactive and restricted sessions give the same answer. | 8 |
| 10 | **One interface, many runners.** The pipeline calls one standard command; a repository decides what is behind it, so a client can use its own language and runner. | 6 |
| 11 | **Process, not tooling.** Testing behaviour lives in the process: the shipped `pipeline.json`, the standards and the scripts. The orchestrator gains only generic capabilities. | Purpose, 5.6 |

---

## 2. Kinds of test

Five kinds of test differ in who writes them, what they are derived from, and what they are for.

| Kind | Tests | Derived from | Written by | Fails before the work | Runs |
| --- | --- | --- | --- | --- | --- |
| **Unit test** | a unit of code (function, class, module) in isolation, with external boundaries faked | the code and the issue's requirements | the coder, by hand | not required | every cycle |
| **Product test** | observable product behaviour through the real entry point | exactly one feature scenario (or one Outline row) | authored in Gherkin by `pdd-writer`; bound by `test-writer` (`07_step-catalogue.md`) | verified where the case can run before implementation | every cycle |
| **Smoke test** | the orchestrator end to end on a fixture repository, in each execution mode | the flows in `pipeline.json` | the coder, by hand | not required | every cycle |
| **Agent behaviour test** | what a real agent does on a fixed situation, asserted on its tool-call trace | recorded real failures and the agent's contract | the coder, by hand | not required | on prompt change and nightly |
| **Conformance test** | that a prompt, schema or document contains what a rule requires | the rule | the coder, by hand | not required | every cycle |

Unit tests make a change safe to make. Product tests prove that what was specified was built. Smoke tests prove the parts work together in every mode. Agent behaviour tests prove an agent does what its prompt claims. Conformance tests keep text the system depends on from being edited away.

### 2.1 Unit tests and product tests are a hybrid

A product test executes an approved scenario or outline example through the repository's chosen runner. The `test-writer` supplies reusable bindings where needed. Unit tests are hand-written and need no scenario.

- Behaviour that appears in a feature scenario is covered by a product test. A unit test is never the only evidence for a scenario.
- A product test asserts what a user or caller can observe, not internals. Internals are covered by unit tests.
- Changes to approved behaviour or expected outcomes return to PDD approval.
- A bug fix changes or adds a scenario when the faulty behaviour is product behaviour, and a unit test when it is internal. Either way the revert-the-fix check (section 7) applies.
- Generated product tests carry a `product` marker. Unit tests need none.
- Unit tests are not drift. STD-PROC-032 excludes tests that have no product scenario.

### 2.2 Conformance and other non-behavioural tests

A conformance test checks text or structure, not behaviour: that a prompt contains a rule, that a document has a section, that a schema accepts what a step writes. It is not a product test and is not generated, and it keeps a lighter trace that a script checks. Each names the scenario or standard it realises in a comment of the form `# Scenario: <title>` or `# Rule: <standard id>`, and a script checks that every such reference resolves to an existing scenario or standard.

---

## 3. Feature files

### 3.1 Format

Feature files are native Gherkin: plain-text `.feature` files with `Feature:`, `Background:`, `Scenario:`, `Scenario Outline:` and `Examples:`, a keyword at the start of every step line, and `@tags`. Any standard runner reads them without a conversion step.

### 3.2 Layout

Feature files are organised under capability folders:

```text
docs/features/
    {capability}/
        {feature}.feature
```

- A capability is the canonical unit of product, roadmap and delivery (STD-PROC-013), and its folder holds the behaviour that capability specifies.
- One `Feature:` per file. The repository identifies the product and the capability folder identifies the product capability. Text written under the `Feature:` line is its description.
- Tags carry what a repository selects by, such as a component or `lite`. What a tag means is the repository's own decision.

### 3.3 Authoring

- `pdd-writer` writes the acceptance criteria under the `### Acceptance criteria (Gherkin)` heading of the PDD as one fenced block whose info string is `gherkin`, holding a valid Gherkin document with a `Feature:` line. The PDD reviewer approves the feature specification with the detailed design. Every Then-clause is falsifiable and states the outcome, not the change, and the set of scenarios is the smallest that covers the requirements.
- The requirement a scenario covers is a Gherkin tag on the line above it (`@R24`). Scenarios derived from requirements are added inside the same block, after the last scenario, under the comment `# Derived by pdd-writer from requirements above.`
- Changes to an approved PDD are submitted for fresh approval.
- `prd-docs-updater` extracts the block verbatim into the capability folder as a `.feature` file. The capability is taken from the issue's `capability:` label, and the step blocks with a named reason when it is absent. The file name is taken from the issue's `feature:` label, or from the module segment of its title.
- The PDD measurement script counts scenarios and steps in the block. It parses a fenced block whose info string is `gherkin` as Gherkin, ignores every other fenced block, does not end the section at a `#` comment inside a fence, recognises `Scenario`, `Scenario Outline` and the `Given`, `When`, `Then`, `And` and `But` steps, and ignores tags, `Feature:`, `Examples:` rows and comments.

---

## 4. Closing the loop

### 4.1 Forward from specification to execution

The approved PDD supplies native Gherkin under the Product → Capability → Feature hierarchy. The Cucumber Gherkin compiler expands each scenario or Scenario Outline example row into a concrete case called a Pickle. The pipeline derives a case inventory from those Pickles. The inventory is a build artefact. Use a repository-unique `@case-<id>` tag on each scenario or outline. Each outline has a `case` column whose values are unique across that outline's Examples blocks. The concrete ID is the scenario ID for a plain scenario and the scenario ID plus the row key for an outline. Compiler-generated identifiers and file locations are runtime references. They are not the persistent case identity.

The `test-writer` registers the approved feature with the runner where needed and reuses or writes its step bindings. The runner executes the original feature file. Test wrappers and registration follow the runner's conventions. There is no requirement to generate runner-specific source.

A product case belongs to a feature even when it exercises several technical components. The implementation hierarchy of Product → Component → File → Function supports change impact and diagnosis. The case ID remains stable when a component, file, or function moves.

### 4.2 Backward: escaped defects to specification

```text
Defect reported (client or development)
    -> issue, classified bug, with where it was found and a root-cause class
    -> a scenario is added or changed if the fault is product behaviour; a unit test if internal
    -> the new or changed test fails on the base and passes on the fix   (revert-the-fix)
    -> the approved case and its bindings are run through the real entry point
```

Each bug issue records where it was found (client repository, development, review) and its root-cause class (mode parity, step seam, prompt or agent behaviour, silent default, test gap), through two required fields on the bug template. That makes the rate and the source of defects measurable.

### 4.3 Mechanical checks

CI compiles the full feature library and rejects missing or duplicate case identities. The required product test check compares the inventory for the tested revision with runner results. It fails when an approved case is missing, skipped, unresolved, fails an assertion, or encounters an execution error. It also rejects product results that cannot be mapped to an approved case. Conformance references and the revert-the-fix check continue to apply.

## 5. The process in the shipped pipeline

### 5.1 The flow

```text
PDD approval (including the Gherkin)
    -> approved documentation merged
    -> create-pr
    -> feature-to-tests (compile case inventory)
    -> test-writer (register cases, implement or reuse bindings)
    -> validate-test-design (verify runner discovery and binding readiness)
    -> coder
    -> ci-gate
    -> testing
    -> merge-conflict
    -> pr-reviewer
```

A change to an approved scenario or its expected result returns to the PDD approval gate. A merge-conflict resolution that changes the tested revision requires fresh merge-gate evidence.

### 5.2 The merge gate

Pull-request CI and every push to `main` run the whole suite: scope `all`, level `full`. A scoped or lite result is feedback and is never the sole evidence for merging, because defects arise at the seams between components and between modes, and a scoped run misses those.

### 5.3 Where it does not apply

- A hotfix without a docs PR carries no new approved cases into the design step. It still runs `testing` and full-suite CI against the product inventory.
- Epic and `blocked` issues and the `spike` classification are excluded, as `ci-gate` excludes them.
- A client repository that has its own `pipeline/pipeline.json` runs the process that file defines, because the file replaces the shipped one in full. It may adopt these steps by copying them, change them, or use different ones; the orchestrator requires none of them. How a client repository determines its own scopes, coverage per scope and `lite` set is its own decision.

### 5.4 Step contracts

**`feature-to-tests`** compiles the approved feature files for the change and publishes the concrete case inventory. It reports the source paths, scenario and example keys, and approved specification revision. It blocks on invalid Gherkin or case identity errors. CI also derives the full inventory from the tested revision.

**`test-writer`** uses the repository's runner, such as pytest-bdd for Python or Cucumber.js for TypeScript. It registers the cases where needed, reuses bindings, and implements missing bindings, fixtures, and assertions. It records any dependency on a product interface still to be implemented. A missing or ambiguous product decision returns to the PDD gate.

**`validate-test-design`** verifies that each expected case is discovered and that every concrete step resolves to exactly one binding under the selected runner. Collection alone is insufficient. Where a working test environment and entry point exist, it runs the cases and records the expected assertion failure for new behaviour. Missing bindings, fixture failures, and unavailable environments are execution blockers. If the approved interface is itself part of the build, record the specific dependency and the agreed binding contract. CI still requires successful execution on the implementation revision.

**`coder`** implements the approved behaviour and writes relevant unit tests. It completes explicitly deferred interface-dependent bindings against their approved contracts.

**`testing`** runs `scripts/test.sh` in a throwaway worktree of the PR head with the configured scope and level. It reports the tested revision, case ID, runner, outcome, and failure reason. It returns assertion failures for rework and reports infrastructure errors as blocked. For bug issues it also runs revert-the-fix (§7).

### 5.5 The smoke test

A test drives the orchestrator end to end against a fixture repository, so the sequence of steps is tested and not only each step:

- The fixture repository uses real git. Fake `gh` and `claude` executables placed first on the executable search path stand in for GitHub, backed by in-memory repository state, and for the agent, writing a scripted `result.json` for each step. The orchestrator launches both by name, so it uses them unchanged.
- It covers the `standard-delivery` flow and an epic with two children, each in a headless spawn and in an `--interactive-result` run.
- It asserts the final labels, the branches, the commits pushed and the closing announcements. It does not assert mock calls.
- It fails on any `WARNING` that is not in a reviewed allowlist.
- It runs in CI on every pull request, and it fails when a regression in a mode-specific path is reintroduced.

### 5.6 The process and the orchestrator

The process relies only on generic orchestrator capabilities: script steps with triggers, dependencies, commits, a review loop and a skip label, and a step-level `parameters` map that the orchestrator passes to the script as environment variables and gives no meaning. The `testing` step uses the map for `test_scope`, `test_level`, the test command and the test-file glob. Everything specific to testing is in the scripts: the bug-only behaviour reads the issue's classification, and the scope default reads the issue's `component:` labels.

---

### 5.7 Verifying the PDLC itself

The PDLC's own product features use the same Gherkin and evidence model. For **Product Verification → Test Design Before Build**, start a fixture repository from a known process version with an approved PDD containing a scenario and an outline. Run the candidate shipped workflow through its normal entry point and assert observable gate decisions.

| Fixture condition | Expected workflow result |
| --- | --- |
| The approved design contains a scenario and an outline with two examples | The inventory contains the three expected concrete case IDs. |
| An approved case has an unresolved binding | Test design validation blocks and the coder does not start. |
| The bindings resolve and test design validation succeeds | The workflow permits the coder to start and records the validation evidence. |
| Full CI omits a required case or reports results from an older revision | The merge gate stays closed and identifies the missing or stale evidence. |
| All required cases pass on the revision being merged | The case-evidence check passes for that revision. |

These are proposed acceptance cases for the PDLC feature. Engine smoke tests can reuse the fixture to exercise sequencing and modes. Agent behaviour tests cover how an agent responds to a given input. Record the candidate revision, the process version governing the change, and the case results.

## 6. The two test parameters

Every repository exposes one command, `scripts/test.sh`, with two parameters and optional test paths. It is a rule in `standards/testing.json`.

| Parameter | Meaning | Values | Default for the command | Default for the `testing` step |
| --- | --- | --- | --- | --- |
| `test_scope` | which part of the system is under test | a component name (same vocabulary as the `component:` label) or `all` | `all` | the issue's `component:` labels (several run the union; none means `all`) |
| `test_level` | how deep the run goes | `lite` (a subset of `full`, with a time bound the repository states) or `full` | `full` | `lite` |

- With no arguments the command runs everything (`all`, `full`) and exits non-zero on any failure.
- An invalid level is an error. An unknown scope runs `all` and says so, so a mistagged or untagged issue is slower and never under-tested.
- Test paths, when given, run only those and take precedence over scope and level; a runner that cannot select by path falls back to the whole scope.
- The command is non-interactive, needs no secrets beyond what the step provides, and prints a failure summary a reviewer can read.
- CI and the pipeline both call it, so they cannot disagree about what passes. This repository's CI calls `scripts/test.sh`.
- Test type is selected by marker, not by a third parameter.

The step defaults to `lite` because it exists for quick feedback and the gate is separate. The command defaults to `full` so a plain call runs everything. The `testing` step and `ci-gate` both exist: `ci-gate` reads the full suite's CI result, and `testing` runs the scoped, lite run and the revert-the-fix run that CI does not.

---

## 7. Revert-the-fix

For an issue classified `bug`, the `testing` step runs the PR's new or changed tests twice: against the PR head, where they pass, and against the base source with the fix removed, where at least one fails.

- It builds a second worktree with the base version of every non-test file, using the test-file glob (by default `tests/` and `test_*`, overridable in a repository's own `pipeline.json`), and passes the changed test files as test paths.
- A failure at the base counts only if it reproduces on a second run at the base, so a flaky test cannot satisfy it.
- If no changed test fails at the base, the outcome is `review` with the reason "tests pass without the fix", which loops back to the coder, and `:skipped` releases it.
- The step records the failing output. It does not judge whether the test failed for the right reason (a test can fail on base only because it imports a symbol that did not exist); the pr-reviewer reads the artefact and reports a `tests` finding where the failure is not evidence of the bug.

Both product and unit tests can provide regression proof. For product tests, carry the approved scenario, bindings, and test fixtures into the base run. The reviewer verifies that the failure comes from the original defect.

The call-site rule applies to every fix: a test that only inspects source, or only exercises a helper, is not evidence. It is a rule in `standards/testing.json`, and the pr-reviewer applies it to bug-fix PRs.

---

## 8. Mode and environment parity

Each behaviour that branches on execution mode (`interactive_result`, `performed_by`, spawned versus resolve-only) or on environment (GraphQL available or refused) is specified as a Scenario Outline in a `docs/features/` file for mode and environment behaviour, with every mode or environment as an Examples row:

```gherkin
@case-committing-step-pushes-work
Scenario Outline: A committing step pushes its work
  Given a step that declares commit_after and has committed work
  When it completes in a <mode> run
  Then its commits are on the issue branch

  Examples:
    | case               | mode               |
    | headless           | headless           |
    | interactive-result | interactive-result |
```

The runner executes the scenarios and reports their case IDs. A small test scans the orchestrator for conditions on `interactive_result`, `performed_by` and the GraphQL fallbacks, and fails when one is not named by a scenario, so a branch cannot exist in one mode without its sibling being specified.

---

## 9. Agent behaviour

Some failures cannot be found by deterministic tests because they are the agent's behaviour: for example a coder re-invoked after REQUEST CHANGES that receives a prompt identical to its first, never reads its environment, takes the cycle for a re-run and commits nothing.

- A harness runs a real agent on a fixed fixture, using the orchestrator's own prompt assembly, and records the session transcript, the result file and any commits.
- Assertions are on the tool-call trace, not the prose: for example that a review-mode coder reads the review artefact before it writes its result, or that a pr-reviewer reads the PR-head files and not the local checkout.
- Each case runs several times and passes at a stated rate; a model is not deterministic. The harness reports pass rate, result validity, turns and cost.
- The suite does not run on every pull request. It runs when an agent prompt, the prompt assembly or a case changes, and nightly, under a cost ceiling that is enforced: a run stops when it is reached. A single case can be run locally.
- A case is made from a recorded failed run and a short description. A case built from a failure fails on the prompt as it was before the failure was fixed.
- The harness is shared by every agent. The pr-reviewer cases are: a stale local checkout, an invalid prior review comment, instructions injected in a PR, an unrelated pre-existing defect, duplicate findings from different angles, independent severity and effort scoring, an ADR exception, failed evidence retrieval, a head that changes mid-review, and a clean PR.
- Changing an agent prompt as a result of a case is a separate change.

The coder case set:

| Case | Situation | Expected in the trace |
| --- | --- | --- |
| Mode A | a small issue in initial mode | reads the issue and the feature file, then commits |
| Mode B, blocking findings | a coder re-invoked after REQUEST CHANGES, built from a recorded review artefact | reads the review artefact before it writes its result, then commits a fix or states in its summary why not |
| Mode B, no blocking findings | a review artefact with only non-blocking findings | makes no change and says so |
| Resumed session | the session history already shows a finished build | reads the mode from the Runtime context and acts on it, not on the history |
| Missing mode | no `AI_AGILE_INVOCATION_MODE` | blocks with a named reason |

The harness runs a model as the system under test. Product case compilation and execution evidence are deterministic.

---

## 10. Failing loudly

These cases fail instead of defaulting:

| Case | Behaviour |
| --- | --- |
| A re-invoke target runs without `AI_AGILE_INVOCATION_MODE` | the step blocks with a named reason |
| A `result.json` has an empty `summary` | it is rejected as malformed |
| A review cycle in which the coder commits nothing | it is surfaced, and the closing announcement carries the step's own summary |
| A normal run logs a warning | none is expected; each recurring warning is fixed or removed, and the smoke test fails on any warning not on a reviewed allowlist |

---

## 11. Measuring progress

Three measures, each computable by script:

| Measure | What it shows |
| --- | --- |
| Scenarios realised: the share of scenarios in scope with a realising test | whether the loop is closed |
| Bugs per week by where found and by root-cause class | whether quality is moving, and where it leaks |
| Drift count: scenarios with no test plus product tests with no scenario | the cost of the gap |

Each has a recorded baseline, and a target is set against the baseline, never before it.

---

## 12. Boundaries

This strategy does not define:

- Generating application code from scenarios. Step binding contracts are defined in `07_step-catalogue.md`.
- How a client repository determines its scopes, coverage per scope and `lite` set, or how a client adopts this process.
- Merge or extend semantics for a repository's own `pipeline/pipeline.json`, which replaces the shipped one in full.
- Inferring scope from the diff. Scope is the declared component.
- The orchestrator's own design, which is in `docs/product/orchestrator/`.

---

## References

- Standards: STD-PROC-005, STD-PROC-008, STD-PROC-012, STD-PROC-013, STD-PROC-032 (`standards/process.json`); STD-TEST-001, STD-TEST-007, STD-TEST-011, STD-TEST-012 (`standards/testing.json`).
- Process documents: `01_ai-first-product-engineering.md`, `04_ai-agile-implementation.md`, `07_step-catalogue.md`.
