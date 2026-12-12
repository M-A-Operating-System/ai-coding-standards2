# Orchestration Harness

## The 60-second summary

The Orchestration Harness runs configured AI-enabled workflows. It reads GitHub work-item state and the pipeline dependencies, selects the next eligible step, and records the result. Agents and scripts do the work. People approve changes at the configured gates.

## New here? Start here

- [Product design](PRODUCT.md) defines the harness's responsibilities, step contract, and guarantees.
- [Workflow reference](lifecycle.md) shows the standard flow in action.
- [Quick start](quick-start.md) gets a repository running.
- [PDLC design](../_process/00_README.md) describes the specific delivery process shipped with the harness.

---

## Document map

The docs fall into four groups. Start with **Core concepts**; treat the
rest as reference you consult when a question comes up.

### Core concepts — read to understand the system

| # | Document | What it tells you |
|---|---|---|
| — | [Vision](PRODUCT.md#vision) | The problem, and what the orchestrator promises |
| — | [The promises](PRODUCT.md#the-promises) | The architectural-separation guarantees (AS-1 to AS-3) and mode invariants (MI-1 to MI-8) the system is built on, cited by ID everywhere else |
| — | [Personas](PRODUCT.md#personas) | Who uses AI Agile; the enforced vocabulary lives in [`standards/personas.json`](../../../standards/personas.json) |
| 04 | [Lifecycle](lifecycle.md) | The five phases (four per-ticket + one continuous) plus on-demand agents, with an end-to-end walkthrough |

### How the machine works — reference

| # | Document | What it tells you |
|---|---|---|
| — | [Audit log](PRODUCT.md#mi-6----you-can-believe-what-the-system-tells-you) | The immutable JSONL event timeline: where it lives, and the shape of one record |

### Building & operating

| # | Document | What it tells you |
|---|---|---|
| 16 | [Onboarding](16-onboarding.md) | How `get_started.py` wires this repo into a consuming repo |
| — | [Quick Start](quick-start.md) | Shortest path to a first pipeline run, in either operating mode |
| — | [Standards](../standards/14-standards.md) | The two-tier standards system, taxonomy, and ADR scoping -- lives in its own `docs/product/standards/` area, not this one; standards enforcement is agent behaviour, not orchestrator mechanism |

### Planning & status

| # | Document | What it tells you |
|---|---|---|
| 15 | [Backlog](15-backlog.md) | Point-in-time snapshot of open issues (GitHub is authoritative) |
| — | [Glossary](glossary.md) | Plain-language definitions of every term used above |

---

## Generated views

Authoritative facts about the pipeline are declared once in
`pipeline/pipeline.json` and rendered for human reading by
`pipeline/generators/generate_phase_mermaid.py`. These files are never
hand-edited and are committed in the same PR as any change to the source
JSON (see [P-2](PRODUCT.md#as-1----one-file-tells-you-what-the-pipeline-does)).
The generated views are listed in
[`generated/README.md`](generated/README.md); whole-pipeline catalogues
(agents, gates) are tracked in [`backlog.md`](15-backlog.md).
