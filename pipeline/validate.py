#!/usr/bin/env python3
"""
validate.py — validate pipeline.json against the schema, then check what the
schema cannot express.

The JSON Schema says what shape the file has. Everything below is a claim the
schema has no way to state: that the dependency graph is acyclic and names
steps that exist, that every agent prompt and every named script is on disk,
that every naming pattern uses a token the orchestrator can resolve, and that
no step's declared allowances cover a label only the orchestrator may write.
All of it serves AS-1 — pipeline.json is the authoritative definition, so a
definition it cannot honour must fail here, not partway through a run.

AS-3's structural thinness (a command names one target and contains no
procedure, conditional or retry loop) is deliberately NOT checked here: it is
a check over `.claude/commands/`, not over pipeline.json, and it already lives
in `tests/test_command_thinness.py` and `tests/test_promise_conformance.py`.
Two implementations of one check drift; one is enough.

Usage:
    python pipeline/validate.py [--pipeline PATH]

Exits 0 if valid, 1 if not. Prints findings to stderr.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import sys
from pathlib import Path

try:
    import jsonschema
except ImportError:
    print("ERROR: jsonschema not installed. Run: pip install jsonschema", file=sys.stderr)
    sys.exit(2)


HERE = Path(__file__).parent
DEFAULT_PIPELINE = HERE / "pipeline.json"
DEFAULT_SCHEMA = HERE / "schemas" / "pipeline.schema.json"
DEFAULT_AGENTS_DIR = HERE.parent / ".claude" / "agents"
DEFAULT_REPO_ROOT = HERE.parent
DEFAULT_STATUSES = HERE / "statuses.json"

# The tokens pipeline_orchestrator.resolve_naming_pattern can substitute. A
# branch pattern using anything else raises mid-flow rather than at load, so
# it is caught here instead (AS-1: a definition the file cannot express is a
# file that does not parse, not a failure to discover later).
NAMING_TOKENS = frozenset({"number", "parent_number"})
_NAMING_TOKEN_RE = re.compile(r"\{([a-zA-Z_][a-zA-Z0-9_]*)\}")

VALID_MODELS = frozenset({
    "claude-opus-4-7",
    "claude-sonnet-4-6",
    "claude-haiku-4-5-20251001",
})


def _load(path: Path) -> dict:
    with open(path) as f:
        return json.load(f)


def steps(pipeline: dict) -> list[dict]:
    """Every step in the file, in declaration order, across all flows.

    pipeline.json declares flows, not a flow (PRODUCT.md, "The pipeline
    defines flows, not a flow"); the checks below are about steps, so they
    walk the flows once here rather than each knowing the file's shape.
    """
    out: list[dict] = []
    for flow in (pipeline.get("flows") or {}).values():
        out.extend(flow.get("steps") or [])
    return out


def flow_of(pipeline: dict, step: dict) -> str:
    """The name of the flow a step was declared in."""
    for name, flow in (pipeline.get("flows") or {}).items():
        if step in (flow.get("steps") or []):
            return name
    return "<unknown>"


def validate_schema(pipeline: dict, schema: dict) -> list[str]:
    """Return a list of schema-violation messages; empty if valid."""
    validator = jsonschema.Draft7Validator(schema)
    errors = sorted(validator.iter_errors(pipeline), key=lambda e: e.path)
    return [f"{'/'.join(str(p) for p in e.absolute_path)}: {e.message}" for e in errors]


def validate_dependency_references(pipeline: dict) -> list[str]:
    """Every dependency must reference an agent declared in the same file."""
    errors = []
    for flow_name, flow in (pipeline.get("flows") or {}).items():
        # A step depends on other steps in its OWN flow (the schema:
        # "Other steps in this flow that must be complete first").
        in_flow = {s["agent"] for s in (flow.get("steps") or [])}
        for entry in flow.get("steps") or []:
            for dep in entry.get("dependencies", []):
                if dep not in in_flow:
                    errors.append(
                        f"step '{entry['agent']}' in flow '{flow_name}' depends on "
                        f"'{dep}', which is not a step of that flow"
                    )
    return errors


def validate_acyclic(pipeline: dict) -> list[str]:
    """Topological sort (Kahn's algorithm); report a cycle if one exists.

    indegree[n] = number of OPEN dependencies n still has. A node with
    indegree 0 has no remaining dependencies and is processable. We
    drain such nodes; each time we drain n, we decrement the indegree
    of every node that depends on n.
    """
    graph = {a["agent"]: list(a.get("dependencies", [])) for a in steps(pipeline)}
    # Count only deps that exist in the graph (unknown deps are caught
    # by validate_dependency_references, not here).
    indegree = {n: sum(1 for d in deps if d in graph) for n, deps in graph.items()}
    queue = [n for n, d in indegree.items() if d == 0]
    visited = 0
    while queue:
        n = queue.pop()
        visited += 1
        for m, m_deps in graph.items():
            if n in m_deps:
                indegree[m] -= 1
                if indegree[m] == 0:
                    queue.append(m)
    if visited != len(graph):
        cyclic = [n for n, d in indegree.items() if d > 0]
        return [f"dependency graph has a cycle involving: {sorted(cyclic)}"]
    return []


def validate_agent_names_unique(pipeline: dict) -> list[str]:
    seen = set()
    dupes = []
    for entry in steps(pipeline):
        if entry["agent"] in seen:
            dupes.append(entry["agent"])
        seen.add(entry["agent"])
    return [f"duplicate agent name: {d}" for d in dupes]


def validate_agent_phase_prefix(pipeline: dict) -> list[str]:
    """The phase prefix in the agent name must equal the `phase` field.

    e.g. agent: "product-docs/prd-writer" must have phase: "product-docs".
    """
    errors = []
    for entry in steps(pipeline):
        agent_name = entry.get("agent", "")
        phase = entry.get("phase", "")
        if "/" not in agent_name:
            errors.append(
                f"agent '{agent_name}' is missing phase prefix; expected '{phase}/<short-name>'"
            )
            continue
        prefix, _, short = agent_name.partition("/")
        if prefix != phase:
            errors.append(
                f"agent '{agent_name}' phase prefix '{prefix}' does not match phase field '{phase}'"
            )
        if not short:
            errors.append(
                f"agent '{agent_name}' has empty short-name after the phase prefix"
            )
    return errors


def validate_agent_files(pipeline: dict, agents_dir: Path) -> list[str]:
    """For each agent in the pipeline, verify the prompt file exists and
    pipeline.json declares a valid model for it.

    Model lives in pipeline.json, not the agent's frontmatter (AS-1: a step
    does not choose its own model, and the frontmatter declares only name and
    description). Only runs when agents_dir exists on disk; silently passes
    when the directory is absent (e.g. consuming repos that haven't synced yet).
    """
    if not agents_dir.is_dir():
        return []
    errors = []
    for entry in steps(pipeline):
        # Script steps run a bash script directly — no agent prompt file, no model.
        if entry.get("type") == "script":
            continue
        agent_name = entry["agent"]
        agent_file = agents_dir / f"{agent_name}.md"
        if not agent_file.exists():
            errors.append(
                f"agent '{agent_name}': prompt file not found at {agent_file.relative_to(agents_dir.parent.parent)}"
            )
            continue
        model = entry.get("model")
        if not model:
            errors.append(
                f"agent '{agent_name}': missing 'model' field in pipeline.json"
            )
        elif model not in VALID_MODELS:
            errors.append(
                f"agent '{agent_name}': model '{model}' not in approved set "
                f"({', '.join(sorted(VALID_MODELS))})"
            )
    return errors


def validate_flow_naming(pipeline: dict) -> list[str]:
    """A step's git_ops.commits_to must name a pull request its flow declares.

    Branch and pull-request names are declared, never computed (AS-1), so a
    commits_to pointing at nothing is a broken declaration, not a runtime
    surprise -- catch it here rather than mid-flow.
    """
    errors = []
    for flow_name, flow in (pipeline.get("flows") or {}).items():
        naming = flow.get("naming") or {}
        pr_ids = {pr["id"] for pr in naming.get("pull_requests", [])}
        for entry in flow.get("steps") or []:
            git_ops = entry.get("git_ops") or {}
            commits_to = git_ops.get("commits_to")
            if commits_to is not None and commits_to not in pr_ids:
                errors.append(
                    f"step '{entry['agent']}' in flow '{flow_name}' commits_to "
                    f"'{commits_to}', which names no pull request in that flow's "
                    f"naming.pull_requests ({sorted(pr_ids) or 'none declared'})"
                )
            if git_ops.get("commit_after") and not naming.get("branch"):
                errors.append(
                    f"step '{entry['agent']}' in flow '{flow_name}' commits but the "
                    f"flow declares no naming.branch to commit to"
                )
            if git_ops.get("commit_after") and commits_to is None and len(pr_ids) > 1:
                errors.append(
                    f"step '{entry['agent']}' in flow '{flow_name}' commits but "
                    f"declares no git_ops.commits_to, and the flow declares more "
                    f"than one pull request ({sorted(pr_ids)})"
                )
    return errors


def validate_naming_tokens(pipeline: dict) -> list[str]:
    """Every naming pattern uses only tokens the orchestrator can resolve.

    AS-1: branch and pull-request names are declared in pipeline.json and
    resolved from it, never built in code. The schema can say a pattern is a
    string; only this file knows which tokens exist. A pattern naming a token
    the orchestrator cannot substitute would raise partway through a flow,
    after the step had already been dispatched -- so it is refused up front.
    """
    errors = []
    for flow_name, flow in (pipeline.get("flows") or {}).items():
        naming = flow.get("naming") or {}
        patterns = [("naming.branch", naming.get("branch")), ("naming.base", naming.get("base"))]
        for pr in naming.get("pull_requests") or []:
            patterns.append((f"naming.pull_requests[{pr.get('id')}].branch", pr.get("branch")))
        for where, pattern in patterns:
            if not isinstance(pattern, str):
                continue
            unknown = sorted(set(_NAMING_TOKEN_RE.findall(pattern)) - NAMING_TOKENS)
            if unknown:
                errors.append(
                    f"flow '{flow_name}' {where} '{pattern}' uses unknown token(s) "
                    f"{unknown}; the orchestrator resolves only "
                    f"{sorted(NAMING_TOKENS)}"
                )
    return errors


def validate_named_scripts_exist(pipeline: dict, repo_root: Path) -> list[str]:
    """Every script the file names exists on disk.

    The counterpart to validate_agent_files, for the other kind of step the
    pipeline names: a script step's `script`, a step's `post_steps`, and the
    global `defaults.agent_lifecycle` hooks. AS-2 puts every piece of
    value-add work in a script named here; a name pointing at nothing is a
    step that fails when it is finally reached rather than when it was
    declared.
    """
    if not repo_root.is_dir():
        return []
    errors = []
    for entry in steps(pipeline):
        named = []
        if entry.get("type") == "script" and entry.get("script"):
            named.append(("script", entry["script"]))
        named += [("post_steps", p) for p in entry.get("post_steps") or []]
        for field, rel in named:
            if not (repo_root / rel).is_file():
                errors.append(
                    f"step '{entry['agent']}' names {field} '{rel}', which does not exist"
                )
    lifecycle = (pipeline.get("defaults") or {}).get("agent_lifecycle") or {}
    for when in ("before", "after"):
        for rel in lifecycle.get(when) or []:
            if not (repo_root / rel).is_file():
                errors.append(
                    f"defaults.agent_lifecycle.{when} names '{rel}', which does not exist"
                )
    return errors


# The orchestrator runs a skip_if script with bash, so only bash suffixes qualify.
_SCRIPT_SUFFIXES = frozenset({".sh", ".bash"})


def validate_skip_if_scripts(pipeline: dict, repo_root: Path) -> list[str]:
    """Every skip_if.script path must exist and be a recognized script file.

    Checks two things the JSON Schema cannot: that the declared path exists on
    disk, and that the file at that path is a script (by suffix or executable
    bit). A bare string instead of an object is also caught here with a named
    error, complementing the schema's type check.
    """
    if not repo_root.is_dir():
        return []
    errors = []
    for entry in steps(pipeline):
        skip_if = entry.get("skip_if")
        if skip_if is None:
            continue
        agent = entry.get("agent", "<unknown>")
        if not isinstance(skip_if, dict) or "script" not in skip_if:
            errors.append(
                f"step '{agent}' skip_if must be an object with a 'script' key"
            )
            continue
        rel = skip_if["script"]
        if not isinstance(rel, str):
            errors.append(
                f"step '{agent}' skip_if.script must be a string"
            )
            continue
        if not rel:
            errors.append(
                f"step '{agent}' skip_if.script must not be empty"
            )
            continue
        if Path(rel).is_absolute() or ".." in Path(rel).parts:
            errors.append(
                f"step '{agent}' skip_if.script '{rel}' must be a repo-relative path"
            )
            continue
        target = repo_root / rel
        if not target.is_file():
            errors.append(
                f"step '{agent}' skip_if.script '{rel}' does not exist"
            )
        elif target.suffix not in _SCRIPT_SUFFIXES and not os.access(target, os.X_OK):
            errors.append(
                f"step '{agent}' skip_if.script '{rel}' is not a recognized script file"
            )
    return errors


_VALID_ACCESS_LEVELS = frozenset({"write", "read", "none"})
# Strip valid [...] character classes before checking for unmatched '['.
_CHAR_CLASS_RE = re.compile(r"\[[^\]]*\]")

_PARAM_KEY_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_CREDENTIAL_SEGMENTS = frozenset({"token", "secret", "password", "key"})


def _param_errors(params: dict, context: str) -> list[str]:
    errors = []
    for key, value in params.items():
        if not _PARAM_KEY_RE.match(key):
            errors.append(
                f"{context}: key '{key}' does not match ^[a-z][a-z0-9_]*$"
            )
        elif _CREDENTIAL_SEGMENTS & set(key.split("_")):
            matched = sorted(_CREDENTIAL_SEGMENTS & set(key.split("_")))
            errors.append(
                f"{context}: key '{key}' contains a credential-like segment "
                f"({', '.join(matched)})"
            )
        if isinstance(value, (dict, list)):
            errors.append(
                f"{context}: key '{key}' has a non-scalar value "
                f"(nested objects and arrays are not allowed)"
            )
    return errors


def _glob_is_valid(pattern: str) -> bool:
    """Return True when the glob pattern is syntactically usable.

    Null bytes are invalid in any path. An unmatched opening bracket would
    silently become a literal '[' under fnmatch but is almost certainly a
    typo, so it is flagged here before enforcement is in place.
    """
    if "\x00" in pattern:
        return False
    stripped = _CHAR_CLASS_RE.sub("", pattern)
    return "[" not in stripped


def _path_rule_errors(rules: list, context: str) -> list[str]:
    errors = []
    for i, rule in enumerate(rules):
        if not isinstance(rule, dict):
            errors.append(
                f"{context}[{i}]: entry must be an object, got {type(rule).__name__}"
            )
            continue
        access = rule.get("access")
        glob = rule.get("glob")
        if isinstance(access, str) and access not in _VALID_ACCESS_LEVELS:
            errors.append(
                f"{context}[{i}]: unknown access level '{access}' "
                f"(must be one of: {', '.join(sorted(_VALID_ACCESS_LEVELS))})"
            )
        if isinstance(glob, str) and glob and not _glob_is_valid(glob):
            errors.append(
                f"{context}[{i}]: invalid glob pattern '{glob}'"
            )
    return errors


def validate_path_rules(pipeline: dict) -> list[str]:
    """Validate path_rules entries in defaults and in each step.

    Checks that every access level is one of write, read, or none, and
    that every glob pattern is syntactically valid.
    """
    errors = []
    defaults_rules = (pipeline.get("defaults") or {}).get("path_rules") or []
    errors += _path_rule_errors(defaults_rules, "defaults.path_rules")
    for entry in steps(pipeline):
        agent = entry.get("agent", "<unknown>")
        rules = entry.get("path_rules") or []
        errors += _path_rule_errors(rules, f"step '{agent}' path_rules")
    return errors


def validate_parameters(pipeline: dict) -> list[str]:
    """Reject parameters whose keys or values violate naming and type rules.

    The JSON Schema enforces key pattern and scalar type; this function adds
    the credential-like key check the schema cannot express (whole-word segment
    matching on underscore-delimited names).
    """
    errors = []
    defaults_params = (pipeline.get("defaults") or {}).get("parameters") or {}
    errors += _param_errors(defaults_params, "defaults.parameters")
    for entry in steps(pipeline):
        agent = entry.get("agent", "<unknown>")
        params = entry.get("parameters") or {}
        errors += _param_errors(params, f"step '{agent}' parameters")
    return errors


def merge_parameters(pipeline: dict, step: dict) -> dict:
    """Return the effective parameters for a step: defaults overridden by step values."""
    defaults_params = (pipeline.get("defaults") or {}).get("parameters") or {}
    step_params = step.get("parameters") or {}
    return {**defaults_params, **step_params}


_VALID_VALUE_ADD = frozenset({"NEVER", "FIRST", "ALL"})


def validate_value_add_field(pipeline: dict) -> list[str]:
    """Every step must declare value_add as one of NEVER, FIRST, or ALL.

    Absent or invalid values are both rejected: absent means the step was
    added before this field existed and was never classified, and an integer
    or lowercase string signals a copy-paste error that must not silently
    pass validation (R2, R3 from issue #762 -- supersedes issue #130's
    value_classification approach).
    """
    errors = []
    for entry in steps(pipeline):
        agent = entry.get("agent", "<unknown>")
        value_add = entry.get("value_add")
        if value_add is None:
            errors.append(
                f"step '{agent}' is missing required 'value_add' field "
                f"(must be one of: {', '.join(sorted(_VALID_VALUE_ADD))})"
            )
        elif value_add not in _VALID_VALUE_ADD:
            errors.append(
                f"step '{agent}' has invalid value_add '{value_add}' "
                f"(must be one of: {', '.join(sorted(_VALID_VALUE_ADD))})"
            )
    return errors


def validate_no_step_grants_itself_a_lifecycle_or_gate_label(
    pipeline: dict, statuses_path: Path,
) -> list[str]:
    """No step's allowed_labels may cover a gate label or a lifecycle label.

    AS-1 says everything a step may do is declared here and nowhere else, so
    the declaration itself must not grant what the orchestrator alone may
    write. Two families:

      - a `{step}:approved`-style human gate label, which only a person's own
        application (or the orchestrator recording a relayed confirmation)
        may put on an issue -- a step able to request one has an approval
        path of its own (MI-7);
      - a `{step}:{status}` lifecycle label, which the orchestrator applies
        as it moves the step through its states -- a step writing its own
        would be reporting its outcome twice, in two voices (MI-6).

    Patterns are matched with the orchestrator's own glob convention, so a
    wildcard broad enough to sweep one of these in is caught as readily as a
    literal.
    """
    try:
        suffixes = [
            s["label_suffix"] for s in json.loads(statuses_path.read_text())["statuses"]
        ]
    except (OSError, KeyError, json.JSONDecodeError) as exc:
        return [f"could not read statuses from {statuses_path}: {exc}"]

    all_steps = steps(pipeline)
    gate_labels = {
        entry["human_gate_label"] for entry in all_steps if entry.get("human_gate_label")
    }
    lifecycle_labels = {
        f"{entry['agent'].split('/')[-1]}:{suffix}"
        for entry in all_steps for suffix in suffixes
    }

    errors = []
    for entry in all_steps:
        for op in ("add", "remove"):
            for pattern in (entry.get("allowed_labels") or {}).get(op) or []:
                for family, labels in (
                    ("a human gate label", gate_labels),
                    ("a lifecycle status label", lifecycle_labels),
                ):
                    covered = sorted(
                        lbl for lbl in labels if fnmatch.fnmatchcase(lbl, pattern)
                    )
                    if covered:
                        errors.append(
                            f"step '{entry['agent']}' allowed_labels.{op} pattern "
                            f"'{pattern}' covers {family}: {covered[:3]} -- only the "
                            f"orchestrator may write those"
                        )
    return errors


def validate_routing_config(pipeline: dict) -> list[str]:
    """Validate outcome routing fields that the JSON Schema cannot express.

    Checks:
    - route_budget on a flow is in [1, 30]
    - each step's outcomes entries have no duplicate key values
    - an outcome entry that declares route must also declare key
    - route.re_invoke names an earlier step (by position) in the same flow
    - each route.also_clear entry names a step in the same flow
    - a step that declares outcomes with routes must not also declare review_loop
    """
    errors = []
    for flow_name, flow in (pipeline.get("flows") or {}).items():
        route_budget = flow.get("route_budget")
        if route_budget is not None and not (1 <= route_budget <= 30):
            errors.append(
                f"flow '{flow_name}' route_budget {route_budget} is out of range "
                f"(must be 1 to 30)"
            )

        flow_steps = flow.get("steps") or []
        all_step_names = {s.get("agent", "") for s in flow_steps} - {""}

        for step_index, entry in enumerate(flow_steps):
            agent = entry.get("agent", "<unknown>")
            outcomes = entry.get("outcomes")
            if not outcomes:
                continue

            seen_keys: set[str] = set()
            earlier_steps = {s.get("agent", "") for s in flow_steps[:step_index]} - {""}

            has_route = any(o.get("route") for o in outcomes)
            if has_route and entry.get("review_loop"):
                errors.append(
                    f"step '{agent}' declares outcomes with routes and review_loop; "
                    f"these are mutually exclusive"
                )

            for outcome in outcomes:
                key = outcome.get("key")
                route = outcome.get("route")

                if key is not None:
                    if key in seen_keys:
                        errors.append(
                            f"step '{agent}' has duplicate outcome key '{key}'"
                        )
                    seen_keys.add(key)

                if route is not None:
                    if key is None:
                        errors.append(
                            f"step '{agent}' declares a route without a key; "
                            f"route requires key"
                        )

                    re_invoke = route.get("re_invoke", "")
                    if re_invoke not in earlier_steps:
                        errors.append(
                            f"step '{agent}' route re_invoke '{re_invoke}' is not "
                            f"an earlier step in flow '{flow_name}'"
                        )

                    for clear_name in route.get("also_clear") or []:
                        if clear_name not in all_step_names:
                            errors.append(
                                f"step '{agent}' route also_clear '{clear_name}' "
                                f"names no step in flow '{flow_name}'"
                            )

    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate pipeline.json")
    parser.add_argument("--pipeline", type=Path, default=DEFAULT_PIPELINE)
    parser.add_argument("--schema", type=Path, default=DEFAULT_SCHEMA)
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=DEFAULT_REPO_ROOT,
        help="Repository root the file's script paths are relative to "
             "(default: the parent of pipeline/). Pass an empty string to skip.",
    )
    parser.add_argument(
        "--statuses",
        type=Path,
        default=DEFAULT_STATUSES,
        help="statuses.json, for the lifecycle-label grant check "
             "(default: pipeline/statuses.json).",
    )
    parser.add_argument(
        "--agents-dir",
        type=Path,
        default=DEFAULT_AGENTS_DIR,
        help="Directory containing agent prompt files (default: .claude/agents/). "
             "Pass an empty string to skip agent file validation.",
    )
    args = parser.parse_args()

    pipeline = _load(args.pipeline)
    schema = _load(args.schema)

    all_errors = []
    all_errors += validate_schema(pipeline, schema)
    all_errors += validate_path_rules(pipeline)
    all_errors += validate_parameters(pipeline)
    all_errors += validate_agent_names_unique(pipeline)
    all_errors += validate_agent_phase_prefix(pipeline)
    all_errors += validate_dependency_references(pipeline)
    all_errors += validate_acyclic(pipeline)
    all_errors += validate_flow_naming(pipeline)
    all_errors += validate_naming_tokens(pipeline)
    all_errors += validate_value_add_field(pipeline)
    all_errors += validate_routing_config(pipeline)
    all_errors += validate_no_step_grants_itself_a_lifecycle_or_gate_label(
        pipeline, args.statuses,
    )
    if args.repo_root:
        all_errors += validate_named_scripts_exist(pipeline, args.repo_root)
        all_errors += validate_skip_if_scripts(pipeline, args.repo_root)
    if args.agents_dir:
        all_errors += validate_agent_files(pipeline, args.agents_dir)

    if all_errors:
        print(f"FAIL: {args.pipeline}", file=sys.stderr)
        for err in all_errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    print(
        f"OK: {args.pipeline} "
        f"({len(pipeline.get('flows') or {})} flows, {len(steps(pipeline))} steps)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
