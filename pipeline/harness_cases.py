"""Case assertions and case-set selection for the agent behavior harness (#1024).

Kept out of the runner script so the behaviour can be unit tested: a harness
that cannot be shown to fail proves nothing.

Subcommands (used by scripts/run-agent-behavior-harness.sh):
    check   --result <file> --trace <file> --case-id <id> --assertions <json>
            prints one PASS/FAIL line per assertion; exit 0 only if all pass.
    list    --case-file <file> [--case <id>]
            prints one tab-separated row per case: id, agent, run count,
            minimum pass rate, fixture, assertions (compact JSON).
    rate    --passed <n> --failed <n>          prints the pass rate.
    meets   --rate <r> --min <m>               exit 0 when rate >= min.
    metrics-record --case-id ... --runs ... --passed ... --failed ...
            --pass-rate ...                    prints one metrics record.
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
            # Convention: a case set's fixtures live in pipeline/cases/fixtures/<case set>/,
            # so the directory name is the case set name.
            rest = p[len(CASES_PREFIX):]
            if rest.startswith("fixtures/"):
                name = rest.split("/")[1] if rest.count("/") >= 2 else ""
            else:
                name = rest[:-len(".json")] if rest.endswith(".json") and "/" not in rest else ""
            if name in by_set:
                affected.add(name)
    return sorted(affected)


def list_cases(case_file, only=""):
    data = json.loads(Path(case_file).read_text())
    rows = []
    for c in data.get("cases", []):
        if only and c["id"] != only:
            continue
        rows.append("\t".join([
            c["id"], c["agent"], str(c.get("run_count", 1)), str(c.get("min_pass_rate", 1.0)),
            c.get("fixture", ""), json.dumps(c.get("assertions", []), separators=(",", ":")),
        ]))
    return rows


def pass_rate(passed, failed):
    total = passed + failed
    return 0.0 if total == 0 else round(passed / total, 4)


def metrics_record(case_id, runs, passed, failed, rate, now):
    """One metrics record for a case, in the existing metrics schema."""
    return {
        "timestamp_start": now, "timestamp_end": now,
        "github_issue_number": None,
        "agent_id": f"harness/{case_id}",
        "cycle_id": f"{case_id}-runs-{runs}",
        "duration_ms": 0, "input_tokens": None, "output_tokens": None,
        "retry_count": 0, "retry_errors": [],
        "classification": "harness",
        "harness_case_id": case_id,
        "harness_cases_total": 1,
        "harness_runs_total": runs,
        "harness_runs_passed": passed,
        "harness_runs_failed": failed,
        "harness_pass_rate": rate,
    }


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--result", required=True)
    c.add_argument("--trace", required=True)
    c.add_argument("--case-id", default="")
    c.add_argument("--assertions", required=True)
    ls = sub.add_parser("list")
    ls.add_argument("--case-file", required=True)
    ls.add_argument("--case", default="")
    r = sub.add_parser("rate")
    r.add_argument("--passed", type=int, required=True)
    r.add_argument("--failed", type=int, required=True)
    m = sub.add_parser("meets")
    m.add_argument("--rate", type=float, required=True)
    m.add_argument("--min", type=float, required=True)
    mr = sub.add_parser("metrics-record")
    mr.add_argument("--case-id", required=True)
    mr.add_argument("--runs", type=int, required=True)
    mr.add_argument("--passed", type=int, required=True)
    mr.add_argument("--failed", type=int, required=True)
    mr.add_argument("--pass-rate", type=float, required=True)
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
    if args.cmd == "list":
        for row in list_cases(args.case_file, args.case):
            print(row)
        return
    if args.cmd == "rate":
        print(pass_rate(args.passed, args.failed))
        return
    if args.cmd == "meets":
        sys.exit(0 if args.rate >= args.min else 1)
    if args.cmd == "metrics-record":
        import datetime
        now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        print(json.dumps(metrics_record(args.case_id, args.runs, args.passed, args.failed, args.pass_rate, now)))
        return
    for name in case_sets_for_paths(args.cases_dir, args.paths.split(",")):
        print(name)


if __name__ == "__main__":
    main()
