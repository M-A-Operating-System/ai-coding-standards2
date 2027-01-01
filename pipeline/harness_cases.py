"""Case assertions and case-set selection for the agent behavior harness (#1024).

Kept out of the runner script so the behaviour can be unit tested: a harness
that cannot be shown to fail proves nothing.

Subcommands (used by scripts/run-agent-behavior-harness.sh):
    check   --result <file> --trace <file> --case-id <id> --assertions <json>
            prints one PASS/FAIL line per assertion; exit 0 only if all pass.
    select  --cases-dir <dir> --paths <comma list>
            prints the case-set names affected by the changed paths, one per
            line (nothing when no changed path touches a prompt or a case).
"""
import argparse
import json
import sys
from pathlib import Path

# Files assembled into every agent prompt: a change affects every case set.
PROMPT_ASSEMBLY_FILES = (".claude/AGENTS.md",)
AGENT_PROMPT_PREFIX = ".claude/agents/"
CASES_PREFIX = "pipeline/cases/"


def _load_result(result_file):
    try:
        with open(result_file) as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _read_trace(trace_file):
    try:
        with open(trace_file) as f:
            return f.read()
    except OSError:
        return None


def check_assertions(assertions, result, trace, case_id):
    """Return (passed, messages) for one run."""
    passed = True
    messages = []
    for a in assertions:
        kind = a.get("kind")
        if kind == "result_schema":
            ok = result is not None and isinstance(result.get("outcome"), str)
            msg = "result.json missing, invalid, or has no outcome" if not ok else ""
        elif kind == "field_present":
            field = a.get("field", "")
            ok = result is not None and field in result
            msg = f"'{field}' absent in result.json"
        elif kind == "field_eq":
            field, expected = a.get("field", ""), a.get("expected")
            actual = (result or {}).get(field)
            ok = actual == expected
            msg = f"'{field}' expected={expected!r} got={actual!r}"
        elif kind == "field_contains":
            field, expected = a.get("field", ""), str(a.get("expected", ""))
            value = (result or {}).get(field)
            ok = isinstance(value, str) and expected.lower() in value.lower()
            msg = f"'{field}' does not contain {expected!r}"
        elif kind == "case_id_echoed":
            value = (result or {}).get("summary")
            ok = isinstance(value, str) and bool(case_id) and case_id in value
            msg = f"summary does not echo the case id {case_id!r}"
        elif kind == "tool_action_in_trace":
            action = a.get("action", "")
            ok = trace is not None and action in trace
            msg = f"'{action}' not found in the trace" if trace is not None else "no output trace found"
        else:
            messages.append(f"FAIL unknown assertion kind: {kind!r}")
            passed = False
            continue
        if ok:
            messages.append(f"PASS {kind}")
        else:
            passed = False
            messages.append(f"FAIL {kind}: {msg}")
    return passed, messages


def case_sets_for_paths(cases_dir, paths):
    """Case-set names affected by a change to the given repo-relative paths."""
    cases_dir = Path(cases_dir)
    by_set = {}
    for f in sorted(cases_dir.glob("*.json")):
        data = json.loads(f.read_text())
        by_set[data.get("case_set", f.stem)] = {c.get("agent") for c in data.get("cases", [])}
    affected = set()
    for p in paths:
        p = p.strip()
        if p in PROMPT_ASSEMBLY_FILES:
            affected.update(by_set)
        elif p.startswith(AGENT_PROMPT_PREFIX) and p.endswith(".md"):
            agent = p[len(AGENT_PROMPT_PREFIX):-len(".md")]
            affected.update(s for s, agents in by_set.items() if agent in agents)
        elif p.startswith(CASES_PREFIX):
            rest = p[len(CASES_PREFIX):]
            if rest.startswith("fixtures/"):
                name = rest.split("/")[1] if rest.count("/") >= 2 else ""
            else:
                name = rest[:-len(".json")] if rest.endswith(".json") and "/" not in rest else ""
            if name in by_set:
                affected.add(name)
    return sorted(affected)


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--result", required=True)
    c.add_argument("--trace", required=True)
    c.add_argument("--case-id", default="")
    c.add_argument("--assertions", required=True)
    s = sub.add_parser("select")
    s.add_argument("--cases-dir", required=True)
    s.add_argument("--paths", required=True)
    args = ap.parse_args()
    if args.cmd == "check":
        ok, messages = check_assertions(
            json.loads(args.assertions), _load_result(args.result),
            _read_trace(args.trace), args.case_id,
        )
        print("\n".join(messages))
        sys.exit(0 if ok else 1)
    for name in case_sets_for_paths(args.cases_dir, args.paths.split(",")):
        print(name)


if __name__ == "__main__":
    main()
