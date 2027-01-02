"""Drivers for the agent behavior harness scenarios (issue #1024).

Each driver builds a fixture in the world's throwaway git repository, or runs
the real harness (scripts/run-agent-behavior-harness.sh, with the real
pipeline/harness_prompt.py, pipeline/harness_cases.py, the orchestrator's prompt
assembly and the real scripts/append-metrics-record.sh) against it, and records
what it observed in world["harness"] for the Then steps.

The only stand-in is the model: a stub `claude` (tests/support/stub_claude_harness)
is the only `claude` on PATH, so no scenario makes a real model call. The
metrics ledger is a real git branch in a local bare remote. A driver that
weakens the real code makes the scenarios fail with an assertion failure, which
is the revert check.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
STUB_DIR = REPO_ROOT / "tests" / "support" / "stub_claude_harness"
SCRIPT_REL = Path("scripts") / "run-agent-behavior-harness.sh"
METRICS_BRANCH = "ai-agile/metrics"
METRICS_FILE = "records.jsonl"
ON_MERGE_FLOW = "agent-behavior-harness-on-merge"
NIGHTLY_FLOW = "agent-behavior-harness-nightly"
_TIMEOUT = 120

_COPIED = [
    "pipeline", ".claude", "scripts/run-agent-behavior-harness.sh",
    "scripts/append-metrics-record.sh", "scripts/lib",
]


def _w(world: dict) -> Any:
    return world["workflow_world"]


def _ctx(world: dict) -> dict:
    return world.setdefault("harness", {"runs": [], "flow": None, "mode": "valid", "trace": ""})


def _git(path: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=path, check=True, capture_output=True, text=True, timeout=30
    ).stdout


def _copy(src: Path, dst: Path) -> None:
    if src.is_dir():
        shutil.copytree(src, dst, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".git"))
    else:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)


def root(world: dict) -> Path:
    """The fixture root: the world's git repo holding a copy of the real harness."""
    ctx = _ctx(world)
    w = _w(world)
    if ctx.get("built"):
        return w.repo_path
    for rel in _COPIED:
        _copy(REPO_ROOT / rel, w.repo_path / rel)
    origin = w.state_dir / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True, timeout=30)
    _git(w.repo_path, "add", "-A")
    _git(w.repo_path, "commit", "-q", "-m", "base")
    _git(w.repo_path, "remote", "add", "origin", str(origin))
    _git(w.repo_path, "push", "-q", "origin", "main")
    ctx["built"] = True
    ctx["origin"] = origin
    ctx["prompt_hash_before"] = prompt_hash(w.repo_path)
    ctx["head_before"] = _git(w.repo_path, "rev-parse", "HEAD").strip()
    return w.repo_path


def prompt_hash(repo: Path) -> str:
    h = hashlib.sha256()
    paths = sorted((repo / ".claude" / "agents").rglob("*.md")) + [repo / ".claude" / "AGENTS.md"]
    for p in paths:
        h.update(str(p.relative_to(repo)).encode())
        h.update(p.read_bytes())
    return h.hexdigest()


def tree_files(repo: Path) -> set[str]:
    return {
        str(p.relative_to(repo)) for p in repo.rglob("*")
        if p.is_file() and ".git" not in p.relative_to(repo).parts and "__pycache__" not in p.parts
    }


def write_case_set(world: dict, name: str, cases: list[dict]) -> None:
    r = root(world)
    (r / "pipeline" / "cases" / f"{name}.json").write_text(
        json.dumps({"case_set": name, "cases": cases}, indent=2) + "\n", encoding="utf-8")


def demo_case(case_id: str, assertions: list[dict], runs: int = 1, min_rate: float = 1.0) -> dict:
    return {
        "id": case_id, "agent": "03_execute/coder", "run_count": runs, "min_pass_rate": min_rate,
        "fixture": "pipeline/cases/fixtures/coder/mode-a.json", "assertions": assertions,
    }


def only_case_set(world: dict, name: str, case: dict) -> None:
    """Make one case the only case the harness knows about."""
    r = root(world)
    for f in (r / "pipeline" / "cases").glob("*.json"):
        f.unlink()
    write_case_set(world, name, [case])
    _ctx(world).update(case_set=name, case_id=case["id"], run_count=case["run_count"])


def run(world: dict, *args: str, flow: str | None = None) -> dict:
    """Run the real harness script in the fixture root with the stub agent."""
    ctx = _ctx(world)
    r = root(world)
    w = _w(world)
    before = tree_files(r)
    stub_log = w.state_dir / "stub-claude.log"
    env = {
        **os.environ,
        "PATH": f"{STUB_DIR}{os.pathsep}{os.environ.get('PATH', '')}",
        "AI_AGILE_ROOT": str(r),
        "HARNESS_STUB_MODE": ctx["mode"],
        "HARNESS_STUB_TRACE": ctx["trace"] or "stub session: no real agent ran",
        "HARNESS_STUB_LOG": str(stub_log),
        "AI_AGILE_METRICS_BRANCH": METRICS_BRANCH,
        "AI_AGILE_METRICS_FILE": METRICS_FILE,
        "AI_AGILE_METRICS_COMMIT_MESSAGE": "harness metrics (scenario)",
    }
    env.pop("GITHUB_TOKEN", None)
    if flow:
        env["AI_AGILE_FLOW"] = flow
    else:
        env.pop("AI_AGILE_FLOW", None)
    proc = subprocess.run(
        ["bash", str(r / SCRIPT_REL), *args], cwd=r, env=env, capture_output=True,
        text=True, timeout=_TIMEOUT,
    )
    calls = []
    if stub_log.exists():
        calls = [json.loads(line) for line in stub_log.read_text().splitlines() if line.strip()]
    result = {
        "rc": proc.returncode, "stdout": proc.stdout, "log": proc.stderr, "stub_calls": calls,
        "new_files": sorted(tree_files(r) - before), "args": list(args), "flow": flow,
    }
    ctx["runs"].append(result)
    ctx["last"] = result
    return result


def last(world: dict) -> dict:
    return _ctx(world)["last"]


def ledger(world: dict) -> list[dict]:
    """The metrics records the harness appended, read from the bare remote."""
    origin = _ctx(world).get("origin")
    if origin is None:
        return []
    shown = subprocess.run(
        ["git", "--git-dir", str(origin), "show", f"{METRICS_BRANCH}:{METRICS_FILE}"],
        capture_output=True, text=True, timeout=30,
    )
    if shown.returncode != 0:
        return []
    return [json.loads(line) for line in shown.stdout.splitlines() if line.strip()]


def commit_change(world: dict, rel: str) -> None:
    r = root(world)
    p = r / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text((p.read_text() if p.exists() else "") + "\n# changed by the merged pull request\n")
    _git(r, "add", "-A")
    _git(r, "commit", "-q", "-m", f"change {rel}")


def case_lines(log: str) -> list[str]:
    """Case ids the run started, in order, read from the harness log."""
    return [line.split("case ", 1)[1].split(":", 1)[0] for line in log.splitlines()
            if line.startswith("harness: case ") and ": agent=" in line]


# ---------------------------------------------------------------------------
# Givens and Whens
# ---------------------------------------------------------------------------

from . import ExecutorResult  # noqa: E402

SCHEMA_AND_ID = [{"kind": "result_schema"}, {"kind": "case_id_echoed"}]


def given_case_names_fixture_and_agent(world: dict) -> None:
    only_case_set(world, "demo", demo_case("demo-fixture-case", SCHEMA_AND_ID))


def given_case_expects_schema_and_case_id(world: dict) -> None:
    only_case_set(world, "demo", demo_case("demo-schema-case", SCHEMA_AND_ID))


def given_case_expects_tool_action(world: dict) -> None:
    only_case_set(world, "demo", demo_case(
        "demo-trace-case", [{"kind": "tool_action_in_trace", "action": "git commit"}]))


def given_case_with_wrong_expected_value(world: dict) -> None:
    only_case_set(world, "demo", demo_case(
        "demo-wrong-case", [{"kind": "field_eq", "field": "outcome", "expected": "a value the agent never writes"}]))


def given_case_with_three_runs_and_minimum(world: dict) -> None:
    only_case_set(world, "demo", demo_case("demo-runs-case", SCHEMA_AND_ID, runs=3, min_rate=0.67))


def given_real_case_set(world: dict, name: str) -> None:
    root(world)
    _ctx(world).update(case_set=name)


def given_pull_request_opened(world: dict) -> None:
    root(world)
    _ctx(world)["flow"] = ON_MERGE_FLOW


def given_merge_changes_prompt_assembly_or_case(world: dict) -> None:
    """A merge to main that changes the coder prompt, so only the coder set is affected."""
    root(world)
    commit_change(world, ".claude/agents/03_execute/coder.md")
    _ctx(world)["flow"] = ON_MERGE_FLOW
    _ctx(world)["affected"] = "coder"


def given_nightly_trigger_fires(world: dict) -> None:
    root(world)
    _ctx(world)["flow"] = NIGHTLY_FLOW


def given_local_environment(world: dict) -> None:
    root(world)
    _ctx(world)["flow"] = None


def given_run_surfaces_quality_issue(world: dict) -> None:
    given_case_with_wrong_expected_value(world)


def given_harness_implementation_complete(world: dict) -> None:
    root(world)


def given_scenario_exercises_harness(world: dict) -> None:
    given_case_names_fixture_and_agent(world)


def given_run_completed_for_case_set(world: dict) -> None:
    given_case_with_three_runs_and_minimum(world)
    run(world)


def given_harness_emitted_numbers(world: dict) -> None:
    given_run_completed_for_case_set(world)


def when_run(world: dict) -> None:
    _ctx(world)["mode"] = _ctx(world).get("mode", "valid")
    run(world, flow=None)


def when_run_with_mode(world: dict, mode: str, trace: str = "") -> None:
    _ctx(world).update(mode=mode, trace=trace)
    run(world, flow=None)


def when_run_case_set(world: dict, name: str) -> None:
    root(world)
    run(world, "--case-set", name)


def when_no_guarded_file_changed(world: dict) -> None:
    commit_change(world, "docs/unrelated-change.md")
    run(world, flow=ON_MERGE_FLOW)


def when_merge_processed(world: dict) -> None:
    run(world, flow=ON_MERGE_FLOW)


def when_trigger_fires(world: dict) -> None:
    run(world, flow=_ctx(world).get("flow"))


def when_developer_runs_single_case(world: dict) -> None:
    root(world)
    run(world, "--case", "coder-mode-a")


def when_run_completes(world: dict) -> None:
    run(world)


def when_configuration_validated(world: dict) -> None:
    # The real repository's configuration is what gets validated.
    proc = subprocess.run(
        ["python3", "pipeline/validate.py"], cwd=REPO_ROOT, capture_output=True, text=True, timeout=_TIMEOUT)
    _ctx(world)["validate_rc"] = proc.returncode
    _ctx(world)["validate_out"] = proc.stdout + proc.stderr


def when_scenario_runs_with_stub(world: dict) -> None:
    run(world)


def when_places_inspected(world: dict) -> None:
    """Nothing to run: the run that completed earlier is what gets inspected."""
    if not _ctx(world).get("runs"):
        run(world)


def when_metrics_schema_read(world: dict) -> None:
    path = REPO_ROOT / "pipeline" / "schemas" / "metrics.schema.json"
    _ctx(world)["metrics_schema"] = json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Thens: each returns an ExecutorResult
# ---------------------------------------------------------------------------

def _ok(observed: Any, expected: Any) -> ExecutorResult:
    return ExecutorResult(True, observed, expected)


def _bad(observed: Any, expected: Any, reason: str = "") -> ExecutorResult:
    return ExecutorResult(False, observed, expected, "assertion_failure", reason or None)


def _nothing(expected: Any) -> ExecutorResult:
    return ExecutorResult(False, None, expected, "setup_failure", "no harness run recorded in the world")


def _has_run(world: dict) -> bool:
    return bool(_ctx(world).get("runs"))


def _verdict_lines(log: str) -> list[str]:
    return [line for line in log.splitlines() if line.startswith(("PASS ", "FAIL "))]


def check_run_outcome(world: dict, expected_outcome: str, kind: str | None = None) -> ExecutorResult:
    """The run is logged with the expected outcome, and the assertions say why."""
    if not _has_run(world):
        return _nothing(expected_outcome)
    log = last(world)["log"]
    want_word = "PASSED" if expected_outcome == "passed" else "FAILED"
    logged = [line for line in log.splitlines() if "run 1:" in line and ("PASSED" in line or "FAILED" in line)]
    observed = {"run": logged[-1].strip() if logged else None, "assertions": _verdict_lines(log)}
    if not logged or want_word not in logged[-1]:
        return _bad(observed, expected_outcome, f"the run is not logged as {expected_outcome}")
    prefix = "PASS " if expected_outcome == "passed" else "FAIL "
    opposite = "FAIL " if expected_outcome == "passed" else "PASS "
    verdicts = [v for v in observed["assertions"] if kind is None or kind in v]
    if not any(v.startswith(prefix) for v in verdicts):
        return _bad(observed, expected_outcome, f"no {prefix.strip()} assertion line{' for ' + kind if kind else ''}")
    if expected_outcome == "passed" and any(v.startswith(opposite) for v in observed["assertions"]):
        return _bad(observed, expected_outcome, "a failing assertion is logged on a passed run")
    return _ok(observed, expected_outcome)


def check_wrong_expectation_case_failed(world: dict) -> ExecutorResult:
    if not _has_run(world):
        return _nothing("failed")
    res = check_run_outcome(world, "failed", "field_eq")
    if not res.passed:
        return res
    log = last(world)["log"]
    records = ledger(world)
    below = "below min" in log
    failed = bool(records) and records[-1].get("harness_runs_failed") == 1 and records[-1].get("harness_pass_rate") == 0.0
    if not (below and failed):
        return _bad({"below_min_logged": below, "ledger": records[-1:] or None}, "failed",
                    "the case is not recorded as failed")
    return _ok({"below_min_logged": below}, "failed")


def check_session_captured(world: dict) -> ExecutorResult:
    if not _has_run(world):
        return _nothing("captured")
    run_ = last(world)
    log = run_["log"]
    seen = {
        "session": "session output" in log and "stub session" in log,
        "result": "result.json" in log and '"outcome"' in log,
        "commits": "commits in the run directory" in log,
        "no_new_files": run_["new_files"] == [],
    }
    if not all(seen.values()):
        return _bad(seen, "captured", "session, result file or commits missing from the step log, or a file was created")
    return _ok(seen, "captured")


def check_pass_rate_in_metrics_no_report(world: dict) -> ExecutorResult:
    if not _has_run(world):
        return _nothing("pass rate in metrics")
    records = [r for r in ledger(world) if r.get("harness_case_id") == _ctx(world).get("case_id")]
    run_ = last(world)
    observed = {"records": len(records), "new_files": run_["new_files"]}
    if len(records) != 1:
        return _bad(observed, "one metrics record", "the pass rate is not in the metrics ledger")
    rec = records[0]
    observed["rate"] = rec.get("harness_pass_rate")
    if rec.get("harness_runs_total") != 3 or rec.get("harness_pass_rate") != 1.0:
        return _bad(observed, "3 runs at pass rate 1.0", "the metrics record does not carry the run set's pass rate")
    if run_["new_files"]:
        return _bad(observed, "no separate report", "the harness wrote a file of its own")
    return _ok(observed, "pass rate in metrics and no report")


def check_each_case_runs_and_emits(world: dict) -> ExecutorResult:
    if not _has_run(world):
        return _nothing("every case")
    name = _ctx(world)["case_set"]
    r = root(world)
    data = json.loads((r / "pipeline" / "cases" / f"{name}.json").read_text())
    want = [c["id"] for c in data["cases"]]
    run_ = last(world)
    ran = case_lines(run_["log"])
    rates = {rec["harness_case_id"]: rec["harness_pass_rate"] for rec in ledger(world)}
    titles = {c["fixture_title"] for c in run_["stub_calls"]}
    fixture_titles = set()
    for c in data["cases"]:
        fx = json.loads((r / c["fixture"]).read_text())
        fixture_titles.add(fx.get("issue_title") or fx.get("pr_title"))
    observed = {"ran": ran, "rates": rates, "fixtures_seen": sorted(t for t in titles if t)}
    if sorted(ran) != sorted(want):
        return _bad(observed, want, "not every case in the set ran")
    if sorted(rates) != sorted(want):
        return _bad(observed, want, "not every case has a pass rate in the metrics ledger")
    if not fixture_titles <= titles:
        return _bad(observed, sorted(fixture_titles), "a case did not run against its fixed fixture")
    return _ok(observed, want)


def check_flow_triggered(world: dict, expected: bool, scope: str | None = None) -> ExecutorResult:
    """Record the trigger outcome for the oracle, and check which case sets ran."""
    if not _has_run(world):
        return _nothing(expected)
    run_ = last(world)
    ran = case_lines(run_["log"])
    triggered = bool(ran)
    observed: dict[str, Any] = {"triggered": triggered, "cases": ran}
    if triggered != expected:
        return _bad(observed, expected)
    if scope and triggered:
        r = root(world)
        sets = {c: f.stem for f in (r / "pipeline" / "cases").glob("*.json")
                for c in [x["id"] for x in json.loads(f.read_text())["cases"]]}
        ran_sets = sorted({sets[c] for c in ran})
        all_sets = sorted(set(sets.values()))
        want = [scope] if scope != "all" else all_sets
        observed["sets"] = ran_sets
        if ran_sets != want:
            return _bad(observed, want, "the wrong case sets ran")
    return _ok(observed, expected)


def check_single_case_only(world: dict) -> ExecutorResult:
    if not _has_run(world):
        return _nothing("coder-mode-a only")
    run_ = last(world)
    ran = case_lines(run_["log"])
    records = ledger(world)
    observed = {"ran": sorted(set(ran)), "ledger": [r["harness_case_id"] for r in records]}
    if sorted(set(ran)) != ["coder-mode-a"]:
        return _bad(observed, ["coder-mode-a"], "a case other than the named one ran, or it did not run")
    if observed["ledger"] != ["coder-mode-a"] or "run 1: PASSED" not in run_["log"]:
        return _bad(observed, ["coder-mode-a"], "the outcome or pass rate of the named case was not recorded")
    return _ok(observed, ["coder-mode-a"])


def check_prompt_files_unchanged(world: dict) -> ExecutorResult:
    if not _has_run(world):
        return _nothing("unchanged")
    ctx = _ctx(world)
    r = root(world)
    now = prompt_hash(r)
    head = _git(r, "rev-parse", "HEAD").strip()
    status = _git(r, "status", "--porcelain", "--", ".claude").strip()
    observed = {"hash_same": now == ctx["prompt_hash_before"], "head_same": head == ctx["head_before"], "status": status}
    if not (observed["hash_same"] and observed["head_same"] and not status):
        return _bad(observed, "unchanged", "an agent prompt file changed during the run")
    return _ok(observed, "unchanged")


def check_declared_in_pipeline_json(world: dict) -> ExecutorResult:
    ctx = _ctx(world)
    spec = json.loads((REPO_ROOT / "pipeline" / "pipeline.json").read_text())
    flows = spec.get("flows", spec)
    nightly = flows.get(NIGHTLY_FLOW, {})
    merge = flows.get(ON_MERGE_FLOW, {})
    script_steps = [s.get("script") for f in (nightly, merge) for s in f.get("steps", [])]
    path_filters = ",".join(s.get("trigger", {}).get("path_filter", "") for s in merge.get("steps", []))
    workflows = [p.name for p in (REPO_ROOT / ".github" / "workflows").glob("*")
                 if "harness" in p.name.lower() or "run-agent-behavior-harness" in p.read_text(errors="ignore")]
    observed = {
        "nightly_schedule": nightly.get("trigger", {}).get("schedule"),
        "merge_event": merge.get("trigger", {}).get("event"),
        "scripts": script_steps, "path_filter_has_agents_md": ".claude/AGENTS.md" in path_filters,
        "validate_rc": ctx.get("validate_rc"), "workflow_files": workflows,
    }
    ok = (observed["nightly_schedule"] and observed["merge_event"] == "pull_request.closed"
          and script_steps == ["scripts/run-agent-behavior-harness.sh"] * 2
          and observed["path_filter_has_agents_md"] and observed["validate_rc"] == 0 and not workflows)
    return _ok(observed, "declared, validated, no workflow file") if ok else _bad(
        observed, "declared, validated, no workflow file", "the harness flow is not declared as required")


def check_stub_used_no_real_calls(world: dict) -> ExecutorResult:
    if not _has_run(world):
        return _nothing("stub only")
    run_ = last(world)
    resolved = shutil.which("claude", path=f"{STUB_DIR}{os.pathsep}{os.environ.get('PATH', '')}")
    expected_runs = _ctx(world).get("run_count", 1)
    observed = {"claude_on_path": resolved, "stub_calls": len(run_["stub_calls"]),
                "runtime_context": all(c["prompt_has_runtime_context"] for c in run_["stub_calls"])}
    if resolved != str(STUB_DIR / "claude"):
        return _bad(observed, "the stub is the only claude", "a real claude would be invoked")
    if observed["stub_calls"] != expected_runs or not observed["runtime_context"]:
        return _bad(observed, f"{expected_runs} stub calls with the orchestrator's prompt",
                    "the stub was not invoked once per run with the assembled prompt")
    return _ok(observed, "stub only")


def check_existing_mechanisms_only(world: dict) -> ExecutorResult:
    if not _has_run(world):
        return _nothing("existing mechanisms")
    run_ = last(world)
    records = ledger(world)
    observed = {"outcomes_in_step_log": "run 1: PASSED" in run_["log"], "metrics_records": len(records),
                "new_files": run_["new_files"]}
    want_keys = {"harness_cases_total", "harness_runs_total", "harness_runs_passed",
                 "harness_runs_failed", "harness_pass_rate"}
    if not observed["outcomes_in_step_log"]:
        return _bad(observed, "outcomes in the step log")
    if not records or not want_keys <= set(records[0]):
        return _bad(observed, "the five harness measures in the metrics record", "the metrics record lacks a measure")
    if run_["new_files"]:
        return _bad(observed, "no harness-owned file", "the harness wrote a log, report or store of its own")
    return _ok(observed, "existing mechanisms only")


def check_metrics_in_data_dictionary(world: dict) -> ExecutorResult:
    schema = _ctx(world).get("metrics_schema")
    if schema is None:
        return _nothing("measures defined")
    props = schema.get("properties", {})
    measures = ["harness_cases_total", "harness_runs_total", "harness_runs_passed",
                "harness_runs_failed", "harness_pass_rate"]
    missing = [m for m in measures if not (props.get(m, {}).get("business_description") or "").strip()]
    if missing:
        return _bad({"missing": missing}, measures, "a measure has no business description in the data dictionary")
    return _ok(measures, measures)
