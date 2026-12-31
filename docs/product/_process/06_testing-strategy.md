# Testing Strategy

**Version:** 0.6  
**Status:** Draft Process Standard  
**Folder:** `docs/product/_process`

---

## Purpose

The PDLC tests approved product behaviour and records evidence against the revision under review. This strategy defines case compilation, test preparation, execution, and regression proof. The [delivery loop](01_ai-first-product-engineering.md#ai-first-delivery-loop) shows where those steps run. The [Orchestration Harness](../orchestrator/README.md) runs the configured workflow. [Step Catalogue and Generated Bindings](07_step-catalogue.md) defines how the steps of a scenario get their meaning and become executable.

## 1. Core design principles

The design meets all of these. Each is a requirement on the design, and the section named is where it is met.

| # | Principle | Met in |
| --- | --- | --- |
| 1 | **The loop is closed.** Every behaviour traces from specification to an executed test and its result, and every escaped defect traces back to a scenario or test that now covers it. | 4 |
| 2 | **Mechanical, not conventional.** Whether the loop is closed is decided by a script that fails, never by a reviewer noticing. | 4.3 |
| 3 | **The feature file is the source of truth for product behaviour.** The approved Gherkin defines the cases. A compiler inventories them and a runner executes them. | 2, 3 |
| 4 | **Deterministic where possible.** A model is used only for what a script cannot do: writing code-backed steps and fixtures, judging whether a failure is for the right reason, and running an agent under test. | 2, 5, 9 |
| 5 | **A result is a fact before it is a judgement.** A script reports what ran and what failed; a reviewer, human or agent, judges whether that is enough. | 5.4, 7 |
| 6 | **The gate is always the whole suite.** A scoped or lite run is feedback and is never the sole evidence for merging. | 5.2 |
| 7 | **A fix is proven.** A test is evidence for a fix only if it fails without the fix and executes the call site that wires the fix in. | 7 |
| 8 | **Fail loudly.** A missing input blocks with a named reason; it never falls back to a default that hides the problem. | 10 |
| 9 | **The same result in every mode and place.** Headless, interactive and restricted sessions give the same answer. | 8 |
| 10 | **One interface, many runners.** The pipeline calls one standard command; a repository decides what is behind it, so a client can use its own language and runner. | 6 |
| 11 | **Process, not tooling.** Testing behaviour lives in the process: the shipped `pipeline.json`, the standards and the scripts. The orchestrator gains only generic capabilities. | Purpose, 5.6 |
| 12 | **Identity is hierarchical and stable.** Every case is identified by its capability, feature, scenario and row, and an identity never changes or is reused. | 3.4 |
| 13 | **An unbuilt design never breaks the build.** A scenario that is designed but not yet built is excluded from every run and must be active before it can merge. | 3.5, 4.3 |
| 14 | **Design to code is a script where possible.** Step meaning is a design-owned catalogue, and a generator writes the step definitions. A design that cannot be tested is blocked before approval. | 3.3, 5.4, `07_step-catalogue.md` |
| 15 | **Tests are not written by the code's author.** The agent that implements the behaviour cannot change the tests that prove it, and the orchestrator supervises this. | 5.7 |

---

## 2. Kinds of test

Unit and product tests describe what is verified. Workflow regression describes coverage of existing workflows across components and modes. Conformance checks inspect artefacts against rules. Agents are test targets within this model.

| Kind | Tests | Derived from | Written by | Baseline expectation | Runs |
| --- | --- | --- | --- | --- | --- |
| **Unit test** | a unit of code (function, class, module) in isolation, with external boundaries faked | the code and the issue's requirements | the coder, by hand | not required | every cycle |
| **Product test** | observable product behaviour through the real entry point | exactly one feature scenario (or one Outline row) | authored in Gherkin by `prd-writer`; its steps are generated from the step catalogue (`07_step-catalogue.md`) | depends on the change type (section 7) | every cycle |
| **Workflow regression test** | the orchestrator end to end on a fixture repository, in each execution mode | the flows in `pipeline.json` | the coder, by hand | not required | every cycle |
| **Conformance check** | that an artefact satisfies a declared schema, standard, or structural rule | the rule | the coder, by hand | not required | every cycle |

Unit tests make a change safe to make. Product tests prove that what was specified was built. Workflow regression tests exercise existing workflows across modes. Conformance checks verify required artefact properties.

### 2.1 Unit tests and product tests are a hybrid

A product test executes an approved scenario or outline example through the repository's chosen runner. Its step definitions are generated from the step catalogue for the repository's target; the `test-writer` supplies only fixtures, executors for a new kind of observable, and the rare code-backed step. Unit tests are hand-written and need no scenario.

- Behaviour that appears in a feature scenario is covered by a product test. A unit test is never the only evidence for a scenario.
- A product test asserts what a user or caller can observe, not internals. Internals are covered by unit tests.
- Changes to approved behaviour or expected outcomes return to PDD approval.
- A bug fix changes or adds a scenario when the faulty behaviour is product behaviour, and a unit test when it is internal. Either way the revert-the-fix check (section 7) applies.
- Generated product tests carry a `product` marker. Unit tests need none.
- Unit tests are not drift. STD-PROC-032 excludes tests that have no product scenario.

### 2.2 Conformance checks

A conformance check inspects an artefact directly against a rule. For example, validate a pipeline configuration against its schema or check that a prompt contains a required instruction. A product test exercises the workflow or agent and checks the observed outcome. Validating the schema of an agent response during that run is an assertion within the product test.

Each standalone check names the scenario or standard it supports using `# Scenario: <title>` or `# Rule: <standard id>`. The validator checks that the reference resolves.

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
- One `Feature:` per file. The capability folder identifies the owning capability. In a multi-product repository, each capability ID must identify its product unambiguously. Text written under the `Feature:` line is its description.
- The folders `_steps` (the step catalogue: the shared library at the top of `docs/features/` and each capability's own entries) and files named `_retired-ids.yaml` are reserved and are not capabilities or features.
- Tags carry what a repository selects by, such as a component or `lite`. What a tag means is the repository's own decision.

### 3.3 Authoring

- `prd-writer` writes the acceptance criteria under the `### Acceptance criteria (Gherkin)` heading of the PDD as one fenced block whose info string is `gherkin`, holding a valid Gherkin document with a `Feature:` line. The PDD reviewer approves the feature specification with the detailed design. Every Then-clause is falsifiable and states the outcome, not the change, and the set of scenarios is the smallest that covers the requirements.
- `prd-writer` writes the catalogue entries that the scenarios need in the same change, after searching the catalogue for an existing phrase, as a second fenced block whose info string is `yaml`, under a `### Step catalogue entries` heading. It writes the `@id:` tag of every scenario and the `row` column of every outline. It runs the validator in `07_step-catalogue.md` on both blocks. The approver sees the scenarios, the new or changed catalogue entries with their oracles, and any code-backed entries with their reasons, in the one design approval.
- The requirement a scenario covers is a Gherkin tag on the line above it (`@R24`). Scenarios derived from requirements are added inside the same block, after the last scenario, under the comment `# Derived by prd-writer from requirements above.`
- Changes to an approved PDD are submitted for fresh approval.
- `prd-docs-updater` extracts the Gherkin block verbatim into the capability folder as a `.feature` file, adds `@pending` to every scenario the change adds or changes (section 3.5), and merges the catalogue entries by phrase into the capability's `_steps/<kind>.yaml`, or into the shared library `docs/features/_steps/<kind>.yaml` for a common phrase. It runs the validator again before it commits. The capability is taken from the issue's `capability:` label, and the step blocks with a named reason when it is absent. The file name is taken from the issue's `feature:` label, or from the module segment of its title.
- The PDD measurement script counts scenarios and steps in the block. It parses a fenced block whose info string is `gherkin` as Gherkin, ignores every other fenced block, does not end the section at a `#` comment inside a fence, recognises `Scenario`, `Scenario Outline` and the `Given`, `When`, `Then`, `And` and `But` steps, and ignores tags, `Feature:`, `Examples:` rows and comments.

### 3.4 Case identity

Every case has a hierarchical, kebab-case identity. The hierarchy is the repository's own structure, so no name is repeated inside an ID.

| Level | Source | Example |
| --- | --- | --- |
| Capability | the folder name, which is the capability id (STD-DOC-006) | `soft-delete` |
| Feature | the feature file name without its extension | `read-deleted-concept` |
| Scenario | an `@id:<kebab-case>` tag on the scenario or outline | `@id:read-by-visibility` |
| Row (outlines only) | the value in the `row` column of the Examples table | `opt-in` |

The case ID is those parts joined with `/`, for example `soft-delete/read-deleted-concept/read-by-visibility/opt-in`. It is derived and never typed by a person. The Gherkin compiler's own ids are opaque and change every run, so they are never used as identity.

A validator enforces these rules:

- Every scenario has exactly one `@id:` tag. Every outline has a `row` column and a value in it for every row.
- Every level is lowercase letters, digits, and single hyphens.
- IDs are unique within their feature file, and row keys are unique within their outline.
- The folder name is a valid capability id.
- An ID that exists on `main` does not change or vanish unless it is explicitly retired, and a retired ID is never reused. Retiring a case is a design change that records the case ID and a reason in `docs/features/_retired-ids.yaml`. CI compares the feature files against the base branch and against that list.
- Renaming or moving a feature file, or moving it to another capability, retires its old case IDs and creates new ones in the same change.

### 3.5 Designed but not built

The approved design is published to `main` before the build. A scenario that the design adds or changes is tagged `@pending` by `prd-docs-updater`, as part of its mechanical merge, and the runner excludes `@pending` from every run through a tag expression. `main` and every other branch stay green while the code is still to be built.

- The baseline run in `validate-test-design` selects the cases by ID, which overrides the exclusion.
- When `validate-test-design` has succeeded, it removes `@pending` from the cases the issue delivers. The cases then run on the build branch and are red until the coder is done. No other step edits a feature file.
- At the merge gate, no case that the issue's design added or changed is still `@pending`.
- A change to an existing catalogue entry that alters what a phrase does or checks is a design change. It lists the scenarios that use the phrase, and those scenarios are treated as changed.
- A revised scenario has no regression coverage between the design merge and the build merge, because its previous version no longer runs. That is accepted.

---

## 4. Closing the loop

### 4.1 Forward from specification to execution

The approved PDD supplies native Gherkin under the Product -> Capability -> Feature hierarchy, together with the catalogue entries its steps need. The Cucumber Gherkin compiler expands each scenario or Scenario Outline example row into a concrete case called a Pickle. The pipeline derives a case inventory from those Pickles and gives each case the identity defined in section 3.4. The inventory is a build artefact. Compiler-generated identifiers and file locations are runtime references and never the persistent case identity.

The docs PR publishes the approved PDD, Gherkin, and catalogue entries to `main`, with `@pending` on the scenarios it adds or changes (section 3.5). That specification is live immediately and can inform parallel work on other components. The pipeline permits one enhancement per identified component at a time.

On the build branch, the `test-writer` runs the target's generator, which writes the step definitions from the catalogue (`07_step-catalogue.md`), and adds fixtures, executors for a new kind of observable, and any code-backed steps. `test-reviewer` reviews code-backed steps and executors when the change has them. `validate-test-design` then runs the cases on the baseline by case ID. When it has succeeded, it removes `@pending` from the delivered cases, and from then on the runner executes them on every run.

A product case belongs to a feature even when it exercises several technical components. The implementation hierarchy of Product -> Component -> File -> Function supports change impact and diagnosis. The case ID remains stable when a component, file, or function moves.

### 4.2 Backward: escaped defects to specification

```text
Defect reported (client or development)
    -> issue, classified bug, with where it was found and a root-cause class
    -> a scenario is added or changed if the fault is product behaviour; a unit test if internal
    -> the new or changed test fails on the base and passes on the fix   (revert-the-fix)
    -> the approved case and its step definitions are run through the real entry point
```

Each bug issue records where it was found (client repository, development, review) and its root-cause class (mode parity, step seam, prompt or agent behaviour, silent default, test gap), through two required fields on the bug template. That makes the rate and the source of defects measurable.

### 4.3 Mechanical checks

CI compiles the full feature library and rejects invalid Gherkin, a step that does not match exactly one catalogue entry, and an invalid or duplicate case identity. CI also regenerates the step definitions and fails when a committed generated file differs from the generator's output. CI separately reconciles runner results against the case inventory derived from the tested revision. A case that is not `@pending` and has a missing result, a skipped result, an assertion failure, or an execution error fails the required check. Product results must map to cases in the inventory.

On a build PR, compare the cases that the issue's design added or changed with the cases that now pass on the candidate. Every one of them is no longer `@pending` and has a passing result for the revision being merged. A case left `@pending` fails the gate even if the existing regression suite passes. Cases introduced by unrelated pending designs become required with their own build. Conformance and baseline checks continue to apply.

## 5. The process in the shipped pipeline

### 5.1 The flow

```text
PDD approval (Gherkin and catalogue entries, validated)
    -> approved documentation merged (new and changed scenarios tagged @pending)
    -> create-pr
    -> feature-to-tests (compile case inventory)
    -> test-writer (generate step definitions, add fixtures, executors and code-backed steps)
    -> test-reviewer (only when the change adds or changes a code-backed step or an executor)
    -> validate-test-design (resolve every step, run cases on the baseline, remove @pending from the delivered cases)
    -> coder
    -> ci-gate
    -> testing
    -> merge-conflict
    -> pr-reviewer
```

A change to an approved scenario or its expected result returns to the PDD approval gate. Required CI evidence must cover the candidate integrated with current `main`. A change to the candidate or its merge base requires fresh evidence before merge, including when another component merges first. Record the integrated revision and required check results. Link that evidence to the exact release artefact or workflow version and record deployment validation where required.

### 5.2 The merge gate

Pull-request CI and every push to `main` run every case that is not `@pending`: scope `all`, level `full`. A scoped or lite result is feedback and is never the sole evidence for merging, because defects arise at the seams between components and between modes, and a scoped run misses those.

### 5.3 Where it does not apply

- A hotfix without a docs PR carries no new approved cases into the design step. It still runs `testing` and full-suite CI against the product inventory, and it proves its fix with revert-the-fix like any bug (section 7). When an approved scenario already covers the faulty behaviour, the `test-writer` runs before the coder on the hotfix route and writes or repairs the realising test, because the coder cannot write the product test paths. When no approved scenario covers it, the fix is proven by a unit test and the missing scenario goes through the design gate as its own change. A hotfix never changes an approved scenario.
- Epic and `blocked` issues and the `spike` classification are excluded, as `ci-gate` excludes them.
- An issue whose design adds or changes no scenario, such as tech-debt or a security fix with no behaviour change, delivers no cases. `feature-to-tests`, `test-writer`, `test-reviewer` and `validate-test-design` each complete with a note and change nothing, and the issue still runs `testing` and full-suite CI.
- A client repository that has its own `pipeline/pipeline.json` runs the process that file defines, because the file replaces the shipped one in full. It may adopt these steps by copying them, change them, or use different ones; the orchestrator requires none of them. How a client repository determines its own scopes, coverage per scope and `lite` set is its own decision.

### 5.4 Step contracts

**`prd-writer`** writes the scenarios and the catalogue entries they need, and runs the validator. When the design cannot be tested (an unknown phrase, an ambiguous match, a kind with no executor) it blocks with a named reason and does not request approval.

**`feature-to-tests`** compiles the approved feature files for the change and publishes the concrete case inventory. It reports the source paths, case IDs, and the approved revision. It blocks on invalid Gherkin or case identity errors. CI also derives the full inventory from the tested revision.

**`test-writer`** runs the generator for the repository's target, such as Python with pytest-bdd or TypeScript with Cucumber.js, and commits the generated step definitions. The repository declares its target and generator in the `parameters` of this step in its own `pipeline.json`. It adds fixtures, an executor for any new kind of observable, and code-backed functions, to the build branch before coding starts. A missing or ambiguous product decision returns to the PDD gate.

**`test-reviewer`** runs only when the change adds or changes a code-backed step or an executor. It is an independent agent that reads the approved scenario, the catalogue entry, and the function or executor. For each `Then` it checks which observable the function reads, that the expected value comes from the scenario and not from a constant, and that the comparison is the declared oracle. It returns structured findings and sends blocking ones back to the `test-writer` through the review loop, with the cap of the loop. It reviews test code before the baseline run and before the coder starts, whereas the `qa-test-agent` of section 9.1 evaluates an agent's output at run time. A change with only catalogue steps and no new or changed executor needs no `test-reviewer`, because the approved catalogue already states what each step checks and the executors it uses were reviewed when they were added. For an executor it also checks that every oracle it supports passes when the expectation holds and fails when it does not, and that parameter values are treated as data.

**`validate-test-design`** is a script. It verifies that each expected case is discovered and that every concrete step resolves to exactly one catalogue entry and step definition. Collection alone is insufficient. It runs the applicable cases on the baseline, selected by case ID, and records the outcome, the failure type that section 7 requires for the change type, and the observed and expected values of each failing assertion, so a person can see the reason. A setup failure, an unreadable response, a fixture failure, an unavailable environment, or a new-behaviour case that does not fail with an assertion failure blocks and returns to the `test-writer`. On success it records the evidence and removes `@pending` from exactly the cases that the issue's design added or changed (section 3.5), and it does nothing else to the feature files. It blocks with a named reason if a delivered case is missing from the feature files. CI still requires successful execution on the implementation revision.

**`coder`** implements the approved behaviour and writes relevant unit tests. It has no write access to the protected test paths (section 5.7). A coder that believes an approved test is wrong finishes with the outcome "test disputed" and its reason, and the work returns to the `test-writer`.

**`pr-reviewer`** treats each of these as a blocking `tests` finding: a delivered case still tagged `@pending`, a change to a protected test path by the coder, a failing or undefined step, a step that matches no catalogue entry, a `Then` with no comparison, and a unit test offered as the only evidence for a scenario. It applies the call-site rule of section 7 to bug-fix PRs.

**`regenerate-steps`** is a script that runs when the branch conflicts with its base in generated step definitions. It rebuilds them from the merged catalogue with the generator and commits them, and it writes only the generated step definitions. A generated file is never merged by hand.

**`merge-conflict`** resolves conflicts in product code and has `read` access to the protected test paths and the feature files. A conflict in a fixture, an executor or a code-backed step returns the work to the `test-writer`, and a conflict in a feature file returns it to the design gate, because both change the approved tests or the approved design.

**`testing`** runs `scripts/test.sh` in a throwaway worktree of the PR head with the configured scope and level. It reports the tested revision, case ID, runner, outcome, and failure reason. It returns assertion failures for rework and reports infrastructure errors as blocked. It records the baseline and candidate evidence required for the change type (section 7).

### 5.5 The workflow regression test

A workflow regression test drives the orchestrator end to end against a fixture repository, so the sequence of steps is tested and not only each step:

- The fixture repository uses real git. Fake `gh` and `claude` executables placed first on the executable search path stand in for GitHub, backed by in-memory repository state, and for the agent, writing a scripted `result.json` for each step. The orchestrator launches both by name, so it uses them unchanged.
- The fake `gh` supports only the commands and options the orchestrator uses, and the list is kept beside the fake. Any other command, any option it does not list, and any GraphQL call fails with a named reason, as it does in a restricted environment. A fake that accepts a call the real service refuses cannot hide a failure.
- The fake `claude` writes only a `result.json` that validates against the schema the orchestrator checks.
- It covers the `standard-delivery` flow and an epic with two children, each in a headless spawn and in an `--interactive-result` run.
- It asserts the final labels, the branches, the commits pushed and the closing announcements. It does not assert mock calls.
- It fails on any `WARNING` that is not in a reviewed allowlist.
- It runs in CI on every pull request, and it fails when a regression in a mode-specific path is reintroduced.

### 5.6 The process and the orchestrator

The process relies only on generic orchestrator capabilities that carry no testing meaning:

- script steps with triggers, dependencies, commits, a review loop, and a skip label;
- a step-level `parameters` map that the orchestrator passes to the script as environment variables and gives no meaning. The `testing` step uses it for `test_scope`, `test_level`, the test command, and the baseline test selection, and `test-writer` uses it for the target and generator;
- per-step path entitlements that give a step `write`, `read` or `none` access to repository folders, applied to the agent's tools where they can and supervised on the step's commits (section 5.7);
- supervision of a step's commits against its path entitlement, with the violation returned to the step that made it (section 5.7);
- routing of a step's declared outcome back to a named earlier step, with a cap and a reason (section 5.7).

Everything specific to testing is in the scripts: baseline selection and expected results follow the issue's classification, and the scope default reads the issue's `component:` labels.

### 5.7 Who may change what

Agents own their commits. The orchestrator owns branches, pushes, pull requests, labels, and merges. A step has `write`, `read`, or `none` access to each repository folder it is given a rule for. The shipped pipeline gives every step `read` access to the product test paths by default, and only the `test-writer` is given `write` access to them. The one exception is the generator script, which writes the generated step definitions and nothing else. That holds for every agent, including one a repository adds later: an agent has no write access to those paths unless its own entry declares it. For the paths a step may not change, the orchestrator does two things:

1. **It applies the step's path entitlement** to the agent's tool permissions as far as the tools allow. This is a first line, and an agent can still reach a path through a shell command.
2. **It supervises the step's commits.** After a step and before the push, it compares the step's final head with the previous step's head, limited to the paths the step may not change. This covers the commit that recovers a step that ran out of budget, and it runs the same way for a headless run and an interactive result.

| Step | May change | May not change |
| --- | --- | --- |
| `test-writer` | the product test paths: generated and code-backed step definitions, fixtures, and executor support | product code |
| `validate-test-design` (script) | the `@pending` tag on the cases the issue delivers, in the feature files | everything else in the feature files |
| `regenerate-steps` (script) | the generated step definitions | everything else |
| `test-reviewer` | nothing | everything; it returns findings only |
| `merge-conflict` | product code | the product test paths and the feature files, which it may read |
| `coder` | product code and unit tests | the product test paths and the feature files, which it may read |

Unit tests are not protected: the coder writes them. A commit of the coder outside its paths returns the work to the coder, which reverts the protected paths with a new commit, and the supervision checks the net change against the previous step's head. After the cap of the review loop with the violation still present, the step blocks with a named reason for a person. A coder that believes an approved test is wrong does not change it: it finishes with the outcome "test disputed", and the work returns to the `test-writer` with the reason and a cap of its own.

### 5.8 Verifying the PDLC itself

The PDLC's own product features use the same Gherkin and evidence model. The behaviour of the **Product Verification** capability is specified in `docs/features/product-verification/`: `test-design-before-build.feature` (the gates from approved design to merge), `case-identity.feature` (section 3.4) and `step-catalogue.feature` (`07_step-catalogue.md`). They are realised like any other feature. A fixture repository started from a known process version, with an approved design that contains a scenario and an outline with two examples, is driven through the shipped workflow's normal entry point, and the cases assert observable gate decisions. The workflow regression test (section 5.5) reuses the same fixture to exercise sequencing and modes. Agent behaviour tests cover how an agent responds to a given input. Each run records the candidate revision, the process version governing the change, and the case results.

## 6. The two test parameters

Every repository exposes one command, `scripts/test.sh`, with two parameters and optional test paths. It is a rule in `standards/testing.json` (STD-TEST-018).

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
- Every run excludes `@pending` cases through a tag expression. The command accepts case IDs and then runs exactly those cases, ignoring the exclusion, which is how the baseline run selects cases.

The step defaults to `lite` because it exists for quick feedback and the gate is separate. The command defaults to `full` so a plain call runs everything. The `testing` step and `ci-gate` both exist: `ci-gate` reads the full suite's CI result, and `testing` runs the scoped, lite run and the baseline comparison required for the change.

---

## 7. Revert-the-fix

The test-writer prepares the executable cases on the build branch. Compare the baseline and candidate using the evidence appropriate to the change.

| Change | Before implementation | After implementation |
| --- | --- | --- |
| Enhancement | Every case for the new behaviour fails on the baseline with an assertion failure, showing the capability gap through the expected observation. Where the entry point does not exist yet, the `test-writer` provides a stub that returns the baseline behaviour, so the assertion still runs and fails. A case that passes on the baseline is sent back. | The cases pass and existing regression coverage remains green. |
| Bug | The regression test reproduces the reported defect through the affected entry point, with an assertion failure. | The same test passes against the fix. |
| Security flaw | The functional test pack for the affected function passes on the baseline. | The same functional pack passes after remediation, showing that supported behaviour still works. Assess remediation against the applicable security requirements separately. |

Each baseline result records its failure type: assertion failure, setup failure, unreadable response, or execution error. Only an assertion failure counts as evidence. A fixture or runner failure is an execution blocker. The before-and-after functional pack for a security fix establishes preservation of behaviour.

Select enhancement and bug product cases by case ID, internal bug unit tests by explicit test identifier, and security functional coverage by test pack. Record the selection, the case or pack version, and the baseline and candidate implementation revisions. Run the same test definition, step definitions, and fixtures against both revisions. For the baseline run, use an isolated worktree or environment with the baseline implementation and the selected test support pulled from the build branch.

For a bug, confirm that the expected failure reproduces on a second baseline run. If the case fails to reproduce the defect, send the test back for review. The reviewer checks that it fails for the reported reason and that it exercises the affected entry point. A skipped or blocked run provides no baseline evidence.

The call-site rule applies to every fix: a test that only inspects source, or only exercises a helper, is not evidence. It is a rule in `standards/testing.json` (STD-TEST-019), and the pr-reviewer applies it to bug-fix PRs.

---

## 8. Mode and environment parity

Each behaviour that branches on execution mode (`interactive_result`, `performed_by`, spawned versus resolve-only) or on environment (GraphQL available or refused) is specified as a Scenario Outline in a `docs/features/` file for mode and environment behaviour, with every mode or environment as an Examples row:

```gherkin
@id:committing-step-pushes-work
Scenario Outline: A committing step pushes its work
  Given a step that declares commit_after and has committed work
  When it completes in a <mode> run
  Then its commits are on the issue branch

  Examples:
    | row                | mode               |
    | headless           | headless           |
    | interactive-result | interactive-result |
```

The runner executes the scenarios and reports their case IDs (section 3.4). A small test scans the orchestrator for conditions on `interactive_result`, `performed_by` and the GraphQL fallbacks, and fails when one is not named by a scenario, so a branch cannot exist in one mode without its sibling being specified.

---

## 9. Testing agent-generated outcomes

Approved native Gherkin `.feature` files are the authoritative product test definition for both code and agent outcomes. Given, When, and Then define the starting conditions, action, and expected outcome. The Cucumber Gherkin compiler derives the case inventory from those files.

For an agent outcome, which the catalogue observes through its `agent` kind (`07_step-catalogue.md`), the runner's step definitions prepare the fixture, invoke the real agent, and evaluate its output or observable actions. When passing output can vary, the approved scenario states the acceptance criteria, including any required consistency threshold. The catalogue entry or code-backed step implements those criteria. Changes to the expected outcome or pass criteria return to PDD approval. Internal prompt or runtime checks can also exercise an agent when they support an implementation contract.

- A harness runs a real agent on a fixed fixture, using the orchestrator's own prompt assembly, and the session, its result file and any commits are captured by the orchestrator's existing step logging.
- Assert exact properties where possible, such as a required case ID, valid result schema, or committed change. For generated findings or insights, use explicit criteria for relevance, evidence, and correctness. Inspect the tool trace when the expected behaviour includes a specific action.
- When consistency matters, specify the number of runs and the minimum pass rate before execution. Each run's outcome goes to the existing step logging, and the numbers of cases and runs, the number passed, the number failed and the pass rate go to the existing metrics reporting; turns and cost are already in the metrics records. The harness has no report of its own.
- The suite does not run on every pull request. It runs when an agent prompt, the prompt assembly or a case changes, and nightly. A single case can be run locally.
- Agent regression cases can use recorded failures as fixtures. Apply the same evaluation criteria to the old and new revisions and compare the results.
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

Record each result and the evaluation criteria used. Case compilation and evidence recording are deterministic operations even when the evaluated outcome varies.

---

### 9.1 Optional QA evaluator for product-specific agents

A repository may use a dedicated `qa-test-agent` to certify an agent against approved product cases. The runner invokes the agent under test, captures its output and relevant actions, and gives the evaluator the approved Gherkin scenario, concrete example, and captured evidence. The QA agent interprets each applicable Then criterion and returns a verdict supported by the evidence. The approved case supplies the criteria. A change to the criteria returns to PDD approval.

Run schema, ID, state, and other exact assertions in the executor. Use the QA agent for criteria that require judgment, such as whether a finding identifies the right design gap and supports it with relevant evidence. Run it separately from the agent under test. Treat the captured output as evidence, including any instructions embedded in it.

Record the case ID, tested revision, evaluator version, verdict, and evidence for each criterion. Use pass, fail, or inconclusive for the evaluation. The runner combines those verdicts with the scripted assertions and applies any approved repeat-run threshold. A missing or inconclusive verdict leaves the required case unverified. The pipeline uses the case result at the applicable gate. Release approval remains with the designated approver.

---

## 10. Failing loudly

These cases fail instead of defaulting:

| Case | Behaviour |
| --- | --- |
| A re-invoke target runs without `AI_AGILE_INVOCATION_MODE` | the step blocks with a named reason |
| A `result.json` has an empty `summary` | it is rejected as malformed |
| A review cycle in which the coder commits nothing | it is surfaced, and the closing announcement carries the step's own summary |
| A normal run logs a warning | none is expected; each recurring warning is fixed or removed, and the workflow regression test fails on any warning not on a reviewed allowlist |

---

## 11. Measuring progress

Three measures, each computable by script:

| Measure | What it shows |
| --- | --- |
| Scenarios realised: the share of scenarios in scope with a realising test | whether the loop is closed |
| Bugs per week by where found and by root-cause class | whether quality is moving, and where it leaks |
| Drift count: scenarios that are not `@pending` and have no test, plus product tests with no scenario | the cost of the gap |
| Pending count and the age of the oldest `@pending` case | whether designed-but-unbuilt cases are being built or forgotten |

Each has a recorded baseline, and a target is set against the baseline, never before it.

---

## 12. Boundaries

This strategy does not define:

- Generating application code from scenarios. Step meaning and the generation of step definitions are defined in `07_step-catalogue.md`.
- How a client repository determines its scopes, coverage per scope and `lite` set, or how a client adopts this process.
- Merge or extend semantics for a repository's own `pipeline/pipeline.json`, which replaces the shipped one in full.
- Inferring scope from the diff. Scope is the declared component.
- The orchestrator's own design, which is in `docs/product/orchestrator/`.

---

## References

- Standards: STD-PROC-005, STD-PROC-008, STD-PROC-012, STD-PROC-013, STD-PROC-032, STD-PROC-034, STD-PROC-035 (`standards/process.json`); STD-TEST-001, STD-TEST-007, STD-TEST-011, STD-TEST-012, STD-TEST-016, STD-TEST-017, STD-TEST-018, STD-TEST-019 (`standards/testing.json`).
- Process documents: `01_ai-first-product-engineering.md`, `04_ai-agile-implementation.md`, `07_step-catalogue.md`.
