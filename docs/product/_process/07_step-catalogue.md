# Step Catalogue and Generated Bindings

**Version:** 0.3  
**Status:** Draft Process Standard  
**Folder:** `docs/product/_process`

## Purpose

Approved native Gherkin `.feature` files are the authoritative product test definition for both code and agent outcomes. This document defines how the steps of those scenarios get their meaning, and how a deterministic script turns the approved design into executable step bindings for each supported implementation target, such as Python with pytest-bdd or TypeScript with Cucumber.js.

A step is a phrase in the product's own language. What the phrase does to the system, what it observes, and what makes a `Then` pass or fail are product-design decisions. They are held as data owned by design, approved at the design gate with the scenarios that use them, matched to scenario text by a script, and executed by a small set of generic executors. Code is written once per kind of observable and once per target, not once per sentence.

The repository's standard runner executes the feature files. See [Testing Strategy](06_testing-strategy.md) for the case inventory, case identity, and the evidence gates.

## 1. Core design principles

The design meets all of these. Each is a requirement on the design, and the section named is where it is met.

| # | Principle | Met in |
| --- | --- | --- |
| 1 | **Step meaning is a design artefact.** What a step does and what makes it pass is written down by design, in data, and approved with the scenarios. | 2 |
| 2 | **Every outcome declares its oracle.** A `Then` step cannot exist without a stated, checkable comparison. A step that asserts nothing cannot be expressed. | 2.3 |
| 3 | **Matching is deterministic.** A step matches exactly one catalogue entry, or the scenario is rejected. A script decides, not a reader. | 3 |
| 4 | **An untestable design is blocked at the design gate.** A scenario that uses an unknown phrase, has no outcome, or needs a kind of observable with no executor is escalated and blocked before approval. | 3, 7 |
| 5 | **Design to code is a script where possible.** For each supported target a generator writes the step definitions from the catalogue, so the same inputs always give the same code. | 4 |
| 6 | **Few kinds of code, reviewed hard.** Executors, one per kind of observable and target, carry all assertion logic. Their number is small, so each is reviewed and tested with the care a per-sentence step cannot get. | 4.2 |
| 7 | **The escape hatch is visible and priced.** A step the catalogue cannot express is hand-written deliberately, with a stated reason, and the share of such steps is measured. | 5 |
| 8 | **The vocabulary stays small.** A new phrase is a reviewed design change, and the catalogue is measured for sprawl. | 8, 10 |

## 2. The step catalogue

### 2.1 What it is

The catalogue is the product's step vocabulary: a set of entries, each defining one phrase. It is data. Each capability holds its own phrases in `docs/features/<capability>/_steps/<kind>.yaml`, one file per kind of observable, and the common phrases that several capabilities use live in a shared library in `docs/features/_steps/<kind>.yaml`. A phrase is defined in exactly one place in the repository. When a second capability needs a phrase, it moves to the shared library in the same change. The `_steps` folders are reserved and are not features. The catalogue is read by scripts and by people, and it is reviewed as product documentation. It names no language and no runner.

### 2.2 An entry

| Field | Meaning |
| --- | --- |
| `phrase` | The step text with typed parameters, for example `the issue has label {label}`. The keyword (Given, When, Then) is not part of the phrase. |
| `role` | `precondition` (arranges state), `action` (does something), or `observation` (checks an outcome). A Given matches a precondition, a When an action, a Then an observation. |
| `kind` | The kind of observable the phrase concerns, and so the executor that runs it. |
| `parameters` | The name and type of each parameter: string, integer, enumeration, regular expression, or a named table. |
| `oracle` | For an observation only: how the observed value is compared, and what it is compared with. |
| `description` | One sentence, in the product's own words, for the reader of a scenario. |
| `code_backed` | Only for an entry the catalogue cannot express (section 5): the named function and the reason. |

An entry, in the catalogue's own format:

```yaml
- phrase: the response status is {status}
  role: observation
  kind: http
  parameters:
    status: integer
  oracle: { observable: response.status, compare: equals, expected: "{status}" }
  description: The HTTP status of the last response equals the stated status.
```

The vocabulary is the one the product documentation uses. A phrase states intent in domain terms (`the issue is closed`), not the mechanism that produces it (`the response field state equals closed`). The expected value is a parameter of the phrase and never a code constant whose meaning is hidden. An outcome that is a presence or an absence is two phrases, or an enumerated parameter, never a magic value.

### 2.3 The oracle

Every observation declares one oracle from a closed set:

| Oracle | Passes when |
| --- | --- |
| `equals` | the observed value is exactly the expected value |
| `contains` | the observed text or collection includes the expected value |
| `matches` | the observed text matches the expected regular expression |
| `absent` | the expected value is not present |
| `count` | the number of observed items is exactly, at least, or at most the expected number |
| `exists` | the expected object (a file, a label, a branch) exists |

The mode is stated in the phrase's wording, so a reader of the scenario sees it. `the output contains X` and `the output equals X` are different phrases. An oracle that only checks that something ran, or only that nothing failed, is not valid. An observation whose expected value is empty is rejected when the catalogue is validated.

### 2.4 Kinds of observable

A kind names a category of product state that an executor can set up or read. The catalogue declares the kinds a product uses. The executor libraries (section 4.2) ship a standard set that any product can use (`http`, `file`, `process`), and a product adds its own kinds. This repository's workflow behaviour uses `records`, `exit`, `repository`, `content`, `labels`, `comments`, `agent` (an agent's response, actions and result file) and `workflow` (step outcomes, blocks, the case inventory, and gate decisions).

## 3. Matching and validation

A validator script matches each step of each feature file to the catalogue.

- The step's keyword selects the role. The rest of the line is matched against the phrases of that role. `And` and `But` take the role of the step before them.
- Parameters are typed, so a value that does not fit its type is a non-match.
- A step is matched against the entries of its own capability and the shared library, and it matches **exactly one** entry. A phrase that is defined in two places is rejected, so no runner sees two definitions of one sentence. Zero matches is an unknown phrase. More than one is an ambiguous catalogue. Either rejects the scenario and names the file, the line, and the phrases involved. The script never picks one.
- In a `Scenario Outline`, matching is checked on the step as written and again on each `Examples` row after substitution. A row whose value does not fit its parameter type is reported against that row.
- The script returns its own exit status, zero only when every step of every scenario matches exactly one entry. It does not rely on a runner's dry-run exit status.

A scenario is also rejected when the file does not parse as Gherkin, when the scenario has no `Then`, when a `Then` matches a role other than `observation`, or when it needs a kind of observable that has no executor for the repository's targets.

The validator runs in three places:

- `prd-writer` runs it on the acceptance criteria it writes and does not request approval while it fails.
- `prd-docs-updater` runs it again before the feature file is committed.
- CI runs it over every feature file, so a catalogue change that breaks an approved scenario fails there.

It also reports, without failing, the phrases that only one scenario uses, so the reader sees them at authoring time.

## 4. Targets, generators and executors

### 4.1 A generator per target

A target is a language and runner pair, for example Python with pytest-bdd or TypeScript with Cucumber.js. For each target the repository has one generator, a deterministic script. It reads the catalogue and writes the target's step definitions: one function per catalogue phrase, registered with the runner under the phrase's matching expression, and calling the executor for the phrase's kind with the entry's typed parameters and oracle.

- The generator writes step definitions and not tests. The runner reads the approved feature files and executes them, so the case inventory, case identity, and tag selection in `06_testing-strategy.md` are the runner's own.
- The same catalogue gives the same output. Generation needs no model.
- Generated files are committed to the build branch by the `test-writer`, so the coder can read exactly what will run and the baseline and candidate runs use the same files. CI regenerates them and fails when a committed file differs from the generator's output.
- Generated files sit under one directory, carry a generated-file marker on the first line, and are never edited by hand. Regeneration overwrites them and removes the definitions of phrases that no longer exist.
- The repository declares its targets and generator in the `parameters` of the `test-writer` step in its own `pipeline.json`.
- Adding a target means writing its generator and its executor library once. Every product test then comes from the catalogue.

### 4.2 An executor library per target

An executor is the code behind one kind. It is a function or small class in a library for the target, taking the entry's typed parameters and the declared oracle, and returning pass, or fail with the observed and expected values.

- **One per kind.** All phrases of a kind share one executor.
- **Observe, never assume.** An observation executor reads real state through the same interface a user or caller uses. When it cannot read the state it fails with a named reason, and it never returns pass on a missing observation. It distinguishes an assertion failure from an unreadable response, a setup failure, or another execution error.
- **The world is a fixture.** Preconditions and actions act on a test world, and observations read the same world. For this repository's workflow behaviour the world is a throwaway repository with a fake of the hosting service holding in-memory state and a stub standing in for the agent runtime, the same fixture as the workflow regression test.
- **Each executor is tested against its oracles.** For every oracle an executor supports, a unit test shows it passes when the expectation holds and fails when it does not, including an empty or missing observation. A deliberate change to an executor's comparison is caught by those tests.
- **Executors get the strongest review.** They are the only place an assertion can be written wrongly, so a new or changed executor is reviewed by the independent `test-reviewer` before the coder starts (`06_testing-strategy.md`, section 5.4).
- **Parameters are data.** An executor treats a parameter value as data and never builds a shell command, a query or code from it, because the value comes from the text of an issue.

## 5. Code-backed steps

Some behaviour cannot be expressed in the catalogue's kinds and oracles. A step for that behaviour is code-backed.

- A code-backed entry names a function in the target's test support. The function receives the same typed parameters and returns pass or fail with observed and expected values.
- An entry is code-backed only with a stated reason, which is approved with the catalogue change at the design gate.
- A code-backed observation still declares its oracle, so a reader and a reviewer see what it must prove.
- Code-backed entries are listed by the validator and counted (section 10). A change that adds one is shown to the approver with its reason.
- A code-backed function is a unit under test, with a test that shows it fails when its expectation does not hold.
- A change that contains a code-backed observation, or a new or changed executor, is also reviewed by the independent `test-reviewer` step before the coder starts (`06_testing-strategy.md`, section 5.4). A change with only catalogue steps needs no such step, because the approved catalogue already states what each step checks.

## 6. Test library structure

Approved specifications follow Product -> Capability -> Feature. Executable support follows the repository's runner and is shared by features. In a multi-product repository each capability ID identifies its owning product unambiguously.

```text
<product-repository>/
|-- docs/
|   `-- features/
|       |-- _steps/
|       |   `-- <kind>.yaml
|       |-- _retired-ids.yaml
|       `-- <capability>/
|           |-- _steps/
|           |   `-- <kind>.yaml
|           `-- <feature>.feature
|-- tests/
|   |-- product/
|   |   |-- python/
|   |   |   |-- steps/generated/
|   |   |   |-- steps/code_backed/
|   |   |   `-- fixtures/
|   |   `-- typescript/
|   |       |-- steps/generated/
|   |       |-- steps/code_backed/
|   |       `-- support/
|   `-- unit/
`-- scripts/
    `-- test.sh
```

| Location | Contents |
| --- | --- |
| `docs/features/<capability>/_steps/<kind>.yaml` | The capability's own catalogue entries for one kind, approved at the design gate. |
| `docs/features/_steps/<kind>.yaml` | The shared library: phrases that several capabilities use. |
| `docs/features/<capability>/<feature>.feature` | Approved Gherkin. |
| `docs/features/_retired-ids.yaml` | Retired case IDs and the reason for each. |
| `tests/product/<target>/steps/generated/` | Step definitions written by the target's generator. |
| `tests/product/<target>/steps/code_backed/` | Hand-written functions for code-backed entries. |
| `tests/product/<target>/fixtures/` or `support/` | The test world, API clients, environment adapters, and the target's executor library or its configuration. |
| `tests/unit/` | Implementation tests, organised by the repository's component and language conventions. |
| `scripts/test.sh` | Standard pipeline entry point for the repository's runners. |

The runner paths are repository choices. A repository can use one runner or several, and an API or Azure Function can be tested through its supported interface using either Python or TypeScript.

## 7. Handoff and validation

After approval, the `test-writer` supplies what the generators cannot: fixtures for the test world, an executor for a new kind of observable, and code-backed functions. It writes only to the paths its entitlement allows (`06_testing-strategy.md`, section 5.7). It runs the target's generator, commits the result, and does not hand-edit generated files.

`test-reviewer` reviews code-backed steps and executors before the baseline run. `validate-test-design` is a script. It checks that every case in the inventory is discovered and that every concrete step resolves to exactly one entry, and it runs the cases on the baseline. Section 7 of the Testing Strategy states the outcome each change type requires. An undefined step, an ambiguous match, a fixture failure, or a case that does not fail on baseline with an assertion failure is a test-design failure that returns to the `test-writer`.

A design that cannot be tested is not accepted. When the validator finds an unknown phrase, an ambiguous match, or a kind with no executor, `prd-writer` blocks with a named reason and does not request approval. A person decides how to resolve it: change the design, or make it depend on the issue that adds the executor.

## 8. Adding to the vocabulary

| Need | What happens |
| --- | --- |
| The phrase exists | Nothing to add. The scenario matches and the step definition already exists. |
| A new phrase of an existing kind | `prd-writer` writes the catalogue entry in the same block as the scenario, after searching its capability's catalogue and the shared library for a phrase that means the same thing. The entry goes in the capability's catalogue, or in the shared library when it is a common phrase. The approver sees the entry and its oracle with the scenario. The generator then writes its step definition. No hand-written code is needed. |
| A new kind of observable | The kind is added to the catalogue and to the executor library of each target, in an issue the design depends on. The design is blocked until the executor exists. |
| A change to what an existing phrase does or checks | A design change. A change to a shared phrase lists the scenarios of every capability that uses it. The validator lists every scenario that uses the phrase, and those scenarios are treated as changed (`06_testing-strategy.md`, section 3.5). |
| A behaviour the catalogue cannot express | A code-backed entry (section 5), with a reason. |

## 9. Worked example of a Scenario Outline

A soft-delete enhancement to a record API shows the flow in one repository using Python.

### Design

The approved design adds the feature file `docs/features/soft-delete/read-deleted-concept.feature` and the catalogue entries its phrases need. The case IDs are `soft-delete/read-deleted-concept/read-by-visibility/default` and `.../opt-in`. A script adds `@pending` to the scenario when the design merges, so the specification is on `main` and the unbuilt cases do not run.

```gherkin
Feature: Reading soft-deleted concepts

  @id:read-by-visibility
  Scenario Outline: A deleted concept is returned only when deleted concepts are requested
    Given a deleted concept exists
    When the concept is read with visibility "<visibility>"
    Then the response status is <status>
    And the response <presence> the seeded concept

    Examples:
      | row     | visibility      | status | presence |
      | default | default         | 404    | omits    |
      | opt-in  | include deleted | 200    | includes |
```

The catalogue entries for the three observations and two other steps are approved with the scenario. The oracle of each `Then` is in its entry:

| Phrase | Role | Kind | Oracle |
| --- | --- | --- | --- |
| `a deleted concept exists` | precondition | `records` | none (arranges state) |
| `the concept is read with visibility {visibility}` | action | `http` | none (records the response) |
| `the response status is {status}` | observation | `http` | `equals` on `response.status` (a common phrase, held in the shared library) |
| `the response {presence:includes\|omits} the seeded concept` | observation | `http` | `exists` / `absent` on the seeded identity in the response body |

### Build

The generator writes the step definitions into `tests/product/python/steps/generated/`. The generated definition for the status step has this shape:

```python
# GENERATED from docs/features/_steps/http.yaml -- do not edit
@then(parsers.parse("the response status is {status:d}"))
def _(world, status):
    http.check(world, observable="response.status", oracle="equals", expected=status)
```

`validate-test-design` runs both cases by case ID on the baseline, overriding the `@pending` exclusion. It records the outcome, and on success removes `@pending` from the delivered cases.

| Check | `default` case | `opt-in` case |
| --- | --- | --- |
| Baseline | Passes with `404` and no concept in the response | Fails at the status assertion, with `404` observed and `200` expected |
| Candidate integrated with current `main` | Passes with `404` | Passes with `200` and the same deleted concept |

If the build leaves `@pending` on either case, the merge gate reports the case by ID even when every other test passes. The release record links the tested revision and results to the released artefact.

## 10. Measuring the vocabulary

| Measure | What it shows |
| --- | --- |
| Steps matched: the share of steps in all feature files that match exactly one entry | whether the catalogue covers the specification |
| Phrases per kind, and the share used by only one scenario | whether the vocabulary is growing without reuse |
| Code-backed share: code-backed entries as a share of all entries | how much behaviour needs hand-written code |
| Executor mutation score: the share of deliberate changes to an executor that its unit tests catch | whether an executor can silently pass |

Each has a recorded baseline, and a target is set against the baseline, never before it.

## 11. Boundaries

This document does not define:

- The orchestrator's own design, which is in `docs/product/orchestrator/`.
- How a client repository organises its catalogue, or whether it uses one. A repository that binds steps by hand still follows `06_testing-strategy.md`.
- The test world's fake of an external service beyond the state the kinds read.
- How product code is written. The coder writes product code to make the cases pass.

## References

- [Testing Strategy](06_testing-strategy.md)
- [Gherkin Reference](https://cucumber.io/docs/gherkin/reference/)
- [Cucumber Gherkin compiler](https://github.com/cucumber/gherkin)
- [Cucumber Expressions](https://cucumber.io/docs/cucumber/cucumber-expressions/)
- Standards: STD-PROC-005, STD-PROC-008, STD-PROC-012, STD-PROC-013, STD-PROC-032, STD-PROC-034, STD-PROC-035 (`standards/process.json`); STD-TEST-007, STD-TEST-011, STD-TEST-012, STD-TEST-016, STD-TEST-017 (`standards/testing.json`).
