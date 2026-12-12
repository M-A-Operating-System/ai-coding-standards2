# AI-First Product Engineering Process

**Version:** 1.0  
**Status:** Draft Process Standard  
**Folder:** `docs/product/_process`

---

## Purpose

This repository ships two products.

| Product | What it delivers | Product design |
| --- | --- | --- |
| **Orchestration Harness** | Runs configured end-to-end AI-enabled processes. It provides generic execution capabilities for steps, agents, scripts, dependencies, and workflow state. | [Orchestration product design](../orchestrator/PRODUCT.md) |
| **Product-Led Design and Software Development Lifecycle (PDLC)** | Implements a specific process for taking a product change from intent through design, implementation, verification, and release. It defines the steps, activities, sequence, approval gates, and evidence. | This folder |

The PDLC uses the harness and is implemented through the shipped pipeline, standards, agent instructions, scripts, and evidence formats. The harness can also run other processes through repository configuration. Changes to the PDLC are managed as product changes. The product owner reviews feedback and decides whether to propose a change.

This repository is not intended to be a loose collection of documents, tickets, code, tests, and reports. It is intended to operate as a codified product knowledge system where humans define intent and provide oversight, while AI systems perform much of the analysis, generation, implementation, verification, and reporting work.

The standards in this folder establish the operating model for that system.

They are designed around one core idea:

> Every artifact is codified, machine-readable, human-readable, linearly generated from the previous layer where possible, and traceable backward to its source.

This approach allows product documentation, roadmap planning, capability definition, BDD specifications, test specifications, code, and evidence to remain connected throughout the product lifecycle.

---

## AI-First Operating Model

Traditional software delivery processes were designed for human execution. They assume that humans interpret requirements, break work into tickets, write specifications, write code, create tests, update documentation, and report progress manually.

This repository is designed for a different model.

Humans remain responsible for:

- Product vision
- Business direction
- Product intent
- Prioritization
- Governance
- Review
- Risk judgment
- Approval

AI systems are expected to assist with or perform:

- Product analysis
- Capability decomposition
- Specification generation
- Test generation
- Implementation planning
- Code generation
- Documentation generation
- Traceability analysis
- Progress reporting
- Gap analysis
- Technical debt analysis

The human role shifts from manual production to direction, review, and control.

The AI role shifts from assistant-at-the-edge to active execution engine operating against codified product intent.

---

## Product and implementation hierarchies

The product hierarchy is **Product → Capability → Feature**. A feature owns its scenarios and concrete test cases. The implementation hierarchy is **Product → Component → File → Function**. A feature can exercise several components through their supported interfaces. Stable case IDs connect the approved behaviour to evidence even when the code moves.

For this product, **PDLC → Product Verification → Test Design Before Build** is a feature. Its implementation spans the shipped pipeline, case compiler, test-writing instructions, and evidence validation. A fixture repository can verify the feature by driving an approved change through the workflow and checking the gate decisions. See the [worked example](06_testing-strategy.md#57-verifying-the-pdlc-itself).

## Machine Readable and Human Readable

Every important artifact should be usable by both humans and machines.

Human readability is required because product, engineering, architecture, security, and business stakeholders must be able to review and approve the work.

Machine readability is required because AI systems, validation tools, reporting pipelines, and automation workflows must be able to parse and reason over the work.

Recommended artifact forms include:

| Artifact | Recommended Form |
| --- | --- |
| Product Documentation | Markdown with stable headings and identifiers |
| Feature Definitions | Markdown and native Gherkin |
| Component Definitions | Markdown and/or YAML |
| Capability Definitions | YAML with companion Markdown where needed |
| Roadmaps | YAML, generated Markdown |
| BDD Specifications | Gherkin |
| Test Specifications | Code and structured test metadata |
| Evidence | JSON, test reports, CI artifacts |
| Generated Reports | Markdown, JSON, HTML |

Generated documents may be created for human consumption, but generated documents should not become the source of truth.

---

## Desired State, Current State, and Product Gap

Product documentation defines the desired state.

Code, tests, deployments, and evidence define the current state.

The roadmap represents the measured gap between the desired state and the current verified state.

```text
Roadmap Gap
=
Desired Product State
-
Current Verified State
```

Technical debt is related but distinct. Roadmap gap measures what has not been delivered. Technical debt measures what has been delivered but does not yet meet the required engineering, quality, security, reliability, or maintainability standard.

```text
Total Product Gap
=
Undelivered Capabilities
+
Technical Debt
```

This distinction is important because an organization can have a high percentage of delivered capabilities and still carry substantial technical debt.

---

## Repository as Product Knowledge Graph

The repository should function as a product knowledge graph.

Every major artifact should have a stable identifier and explicit links to adjacent artifacts.

Examples:

- A product defines capabilities, and a capability defines features.
- A feature references its Gherkin specifications and the interfaces or components it exercises.
- A BDD specification references test specifications.
- A test produces evidence.
- An outcome references capabilities.
- A roadmap phase references outcomes.

This creates a graph that can be traversed by humans, automation, and AI agents.

The graph is not separate from the repository. The graph is encoded in the repository through structured files, consistent naming, references, and generated indexes.

---

## Documents in this Folder

| File | Purpose |
| --- | --- |
| `01_ai-first-product-engineering.md` | Defines the foundational AI-first engineering operating model |
| `02_product-led-design.md` | Defines how product documentation describes the desired end state |
| `03_roadmap-specification.md` | Defines how roadmap progress is calculated from capability evidence |
| `04_ai-agile-implementation.md` | Defines the AI-first implementation loop |
| `05_product-architecture-and-technical-architecture.md` | Defines how product architecture and technical architecture operate in parallel |
| `06_testing-strategy.md` | Defines the flow from approved Gherkin through case compilation, test design, execution, and evidence |
| `07_step-catalogue.md` | Defines the test library structure and the contract for reusable step bindings across runners |

The [AI-First Delivery Loop](01_ai-first-product-engineering.md#ai-first-delivery-loop) defines the end-to-end sequence. The companion documents specify the responsibilities and evidence for each stage.

---

## Summary

This process establishes a product engineering model designed for AI-first implementation.

The core principles are:

- Humans define intent.
- AI performs execution work.
- Product documentation defines the desired state.
- Code and evidence define the current state.
- Capabilities connect product design, roadmap planning, implementation, and verification.
- Every artifact is codified for both humans and machines.
- Every artifact is generated from, linked to, or traceable back to the previous layer.
- Roadmap progress is calculated, not manually maintained.
- Technical debt is measured separately from undelivered capability gap.

The result is a repository that can be read by humans, reasoned over by AI, validated by machines, and used as the system of record for product engineering.
