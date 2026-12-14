# AI-First Product Engineering Process

**Version:** 1.0  
**Status:** Draft Process Standard  
**Folder:** `docs/product/_process`

---

## Purpose

The **Product-Led Design and Software Development Lifecycle (PDLC)** is the delivery process shipped with AI Agile. It defines the steps, approval gates, and evidence for taking a change from product intent through release. The separate [Orchestration Harness](../orchestrator/README.md) runs this process or another process configured by a repository.

Product owners set direction and approve behaviour. AI drafts designs, prepares tests, implements changes, and helps review evidence. Pipeline checks validate the work. The [delivery loop](01_ai-first-product-engineering.md#ai-first-delivery-loop) gives the sequence and handoffs.

## Product and implementation hierarchies

The product hierarchy is **Product → Capability → Feature**. A feature owns its scenarios and concrete test cases. The implementation hierarchy is **Product → Component → File → Function**. A feature can exercise several components through their supported interfaces. Stable case IDs connect the approved behaviour to evidence even when the code moves.

For this product, **PDLC → Product Verification → Test Design Before Build** is a feature. Its implementation spans the shipped pipeline, case compiler, test-writing instructions, and evidence validation. A fixture repository can verify the feature by driving an approved change through the workflow and checking the gate decisions. See the [worked example](06_testing-strategy.md#58-verifying-the-pdlc-itself).

## How to follow a change

Start with the capability and feature. Follow the approved Gherkin to the concrete case IDs and runner evidence, then to the revision and release. The [roadmap](03_roadmap-specification.md) uses that evidence to show progress against the required milestone. Technical debt is tracked against the standard and evidence that identify it.

## Documents in this Folder

| File | Purpose |
| --- | --- |
| `01_ai-first-product-engineering.md` | Defines the foundational AI-first engineering operating model |
| `02_product-led-design.md` | Defines how product documentation describes the desired end state |
| `03_roadmap-specification.md` | Defines how roadmap progress is calculated from capability evidence |
| `04_ai-agile-implementation.md` | Defines the AI-first implementation loop |
| `05_product-architecture-and-technical-architecture.md` | Defines how product architecture and technical architecture operate in parallel |
| `06_testing-strategy.md` | Defines the flow from approved Gherkin through case compilation, test design, execution, and evidence |
| `07_step-catalogue.md` | Defines the design-owned step catalogue, the generators that write step definitions for each target, and the test library structure |

The [AI-First Delivery Loop](01_ai-first-product-engineering.md#ai-first-delivery-loop) defines the end-to-end sequence. The companion documents specify the responsibilities and evidence for each stage.

---

