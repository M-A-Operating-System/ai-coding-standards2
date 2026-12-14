# AI-First Product Engineering Standard

**Version:** 1.0  
**Status:** Draft Process Standard  
**Folder:** `docs/product/_process`

---

## Purpose

This standard defines the operating model and delivery sequence for the shipped [PDLC product](00_README.md). The [Orchestration Harness](../orchestrator/README.md) executes the configured process. Stable identifiers and structured evidence connect each approved change to its implementation and release.

## Human Responsibilities

Humans remain accountable for product and engineering outcomes.

Humans are responsible for:

- Product vision
- Business strategy
- Outcome definition
- Product direction
- Prioritization
- Governance
- Risk judgment
- Architecture approval
- Security approval
- User experience approval
- Release approval

Humans do not disappear from the process. They move higher in the control model.

The human role becomes direction, judgment, review, and approval.

---

## AI Responsibilities

AI systems are expected to assist with or perform a large portion of the execution work.

AI systems may be used to:

- Analyze product documentation
- Identify missing capabilities
- Generate capability definitions
- Generate BDD specifications
- Generate test specifications
- Generate implementation plans
- Generate code
- Refactor code
- Generate documentation
- Produce traceability reports
- Produce roadmap progress reports
- Identify technical debt
- Identify missing test coverage
- Explain delivery gaps

AI should operate against codified product intent and engineering standards rather than isolated prompts or disconnected tickets.

---

## The Codification Principle

Every important artifact should be codified.

Codified does not mean unreadable. It means the artifact has enough structure to be interpreted consistently by humans, tools, and AI systems.

Examples:

| Artifact | Codified Form |
| --- | --- |
| Product Overview | Markdown with stable sections |
| Product Feature | Markdown or Gherkin |
| Implementation Component | Markdown or YAML |
| Capability | YAML with optional Markdown narrative |
| Roadmap | YAML |
| BDD Specification | Gherkin |
| Test Specification | Code and structured metadata |
| Evidence | JSON, CI output, test reports |
| Generated Reports | Markdown, HTML, JSON |

The objective is not to replace human-readable documentation with machine data. The objective is to make the same product knowledge usable by both humans and machines.

---

## Traceability

Link the capability and feature to product intent. Link each approved scenario to its concrete cases, implementation interfaces, and evidence. Record the revision tested. Roadmap outcomes reference capabilities and derive status from the evidence they require.

## AI-First Delivery Loop

Delivery runs in **two sequenced phases -- design, then build** -- with the
approved design published to `main` before any code is written:

```text
Human defines product intent and priorities
    ↓
prd-writer drafts the detailed design and Gherkin acceptance criteria
    ↓
Human approves the capability scope and Gherkin together
    ↓
Approved design and native .feature files merge to main and become live
    ↓
Build branch starts from the approved design
    ↓
feature-to-tests compiles the concrete case inventory with Cucumber
    ↓
test-writer generates step definitions from the step catalogue and commits fixtures and executors to the build branch
    ↓
validate-test-design resolves every step and runs the cases on the baseline, and activate-cases then activates the delivered cases
    ↓
Coder implements the approved behaviour
    ↓
CI verifies that every delivered case is active and passes on the candidate integrated with current main
    ↓
Human reviews evidence and approves merge as required
    ↓
Implementation and activated cases merge together
    ↓
Release links verification to the released artefact and records deployment validation where required
    ↓
Roadmap status and operational feedback inform the next product decision
```

Capability scope and Gherkin scenarios are approved together, in the same issue review. There is
no separate capability-approval step: the issue carries both, and human approval of the issue is
the single gate that lets scenarios become a durable, versioned spec. Copying the approved
scenarios into `docs/features/{capability}/{feature}.feature` is a mechanical step, not a second approval -- it
preserves what was already approved.

**Why two phases.** The design phase ends by merging the approved documentation
(the `docs/product/` + `docs/features/` changes) to `main`, *before* the build
phase starts. This keeps `main` continuously carrying the latest approved
*desired state* while the *current state* (code) catches up -- the product-led
model made real across the design-to-build boundary. Two concrete benefits:

- **Parallel builds see the latest design.** A build started (or refreshed)
  after another issue's design has merged inherits that approved design instead
  of working blind against a stale tree.
- **Design conflicts surface early.** Two changes that touch the same design
  (e.g. the same `docs/features/{capability}/{feature}.feature` scenario) collide at the small
  docs merge, at design time -- not late, when both changes' code *and* docs
  would conflict at once.

Publishing approved design ahead of its implementation is consistent with the
product-led model: the documentation is the destination and the still-open
issue is the tracked gap until the code lands.

The test-design check verifies execution readiness after product approval. A change to the approved behaviour goes back to the product approver. The [Testing Strategy](06_testing-strategy.md) defines the checks and evidence, and [Step Definitions and Bindings](07_step-catalogue.md) describes the test library.

---

## Changing the PDLC

For a change to the PDLC itself, record the approved design revision and the active process version governing the work. Run the candidate pipeline and its gates in an isolated fixture repository. The active merge policy governs approval of the candidate. A candidate gate cannot waive an active requirement.

At release, record the PDLC version and source revision, compatibility with supported runner and pipeline configurations, and any migration or rollback instructions. Repositories using their own pipeline adopt the change explicitly. Record deployment or adoption validation against the version actually in use.

The product owner reviews defects, rework, and user feedback against the affected capability and feature and decides what to prioritise. This is a human-led process. Automated self-improvement is outside the implemented capability set.

## Governance

AI-first does not mean unguided automation.

Governance should apply at key control points:

- Product intent approval
- Issue/PRD approval (covers capability scope and Gherkin scenarios in one gate)
- Architecture pattern approval
- Security review
- Test evidence review
- Release approval

The process should make those control points visible and traceable.

---

