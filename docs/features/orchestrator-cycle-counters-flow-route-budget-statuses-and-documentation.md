# Feature: Orchestrator Cycle Counters Flow Route Budget Statuses And Documentation

## Scenario: Max-cycles limit halts route and leaves step under review

**Given** a pipeline flow has a route entry for step "build" with key "quality" and max_cycles set to 3
**When** the orchestrator evaluates the routing step after "build" has been routed via "quality" exactly 3 times
**Then** step "build" remains at status ":review"
**And** a comment on the work item names the route key and the current cycle count

## Scenario: Route budget exhaustion halts routing and leaves routing step under review

**Given** a pipeline flow has a route_budget of 5
**And** the orchestrator has performed 5 route transitions in the current flow run
**When** the orchestrator evaluates the routing step
**Then** the routing step remains at status ":review"
**And** a comment on the work item states that the route budget has been spent
