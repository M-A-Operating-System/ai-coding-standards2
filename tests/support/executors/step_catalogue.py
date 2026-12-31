"""Drivers for the step-catalogue scenarios.

Each function builds a fixture catalogue and feature files in the world's
throwaway repository, or runs the real code under test against it, and records
the outcome in the world under the observable names the catalogue's Then steps
read (validation.result, block.reason, step_definitions.diff, ci.result, ...).

The code under test is pipeline/validate_catalogue.py, scripts/generate_steps.py
and tests/support/executors/process.py. Nothing here re-implements any of them.
"""
from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
VALIDATE_CATALOGUE = REPO_ROOT / "pipeline" / "validate_catalogue.py"
GENERATE_STEPS = REPO_ROOT / "scripts" / "generate_steps.py"
FEATURES = Path("docs") / "features"
COMMITTED = Path("tests") / "product" / "python" / "steps" / "generated"

# Real catalogue-validator message -> the block reason the approved scenarios name.
REASONS = [
    (re.compile(r"observation has no oracle"), "observation has no oracle"),
    (re.compile(r"oracle expected value is empty"), "expected value is empty"),
    (re.compile(r"duplicate phrase"), "phrase is defined in two places"),
    (re.compile(r"'reason' is a required property"), "code-backed entry has no reason"),
]

READY = "a fixture is ready"
IS_READY = "the fixture is ready"


def entry(phrase: str, role: str = "precondition", **extra: Any) -> dict:
    data = {"phrase": phrase, "role": role, "kind": "file", "description": f"Test entry: {phrase}."}
    if role == "observation":
        data["oracle"] = {"observable": "ready.txt", "compare": "exists", "expected": "yes"}
    data.update(extra)
    return data


BASE_ENTRIES = [entry(READY), entry(IS_READY, "observation")]


def _wworld(world: dict) -> Any:
    return world["workflow_world"]


def _ctx(world: dict) -> dict:
    return world.setdefault("step_catalogue", {})


def write_catalogue(w: Any, rel: Path, entries: list[dict]) -> Path:
    path = w.repo_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(entries, sort_keys=False), encoding="utf-8")
    return path


def install_base_catalogue(w: Any) -> None:
    write_catalogue(w, FEATURES / "_steps" / "base.yaml", BASE_ENTRIES)


def write_feature(w: Any, rel: Path, given: str, then: str, tag: str = "a-scenario") -> Path:
    path = w.repo_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"Feature: Sample\n\n  @id:{tag}\n  Scenario: A scenario\n"
        f"    Given {given}\n    Then {then}\n",
        encoding="utf-8",
    )
    return path


def run_validate_catalogue(w: Any) -> tuple[int, list[str]]:
    """Run the real catalogue validator on every feature file in the fixture repository."""
    files = sorted(str(p) for p in (w.repo_path / FEATURES).rglob("*.feature"))
    if not files:
        return 0, []
    proc = subprocess.run(
        [sys.executable, str(VALIDATE_CATALOGUE), *files, "--root", str(w.repo_path / FEATURES)],
        cwd=w.repo_path, capture_output=True, text=True, timeout=60,
    )
    messages = [ln for ln in proc.stderr.splitlines() if ln.strip()]
    return proc.returncode, messages


def reason_for(messages: list[str]) -> str:
    for message in messages:
        for pattern, reason in REASONS:
            if pattern.search(message):
                return reason
    return messages[0] if messages else "none"


def record_validation(w: Any, rc: int, messages: list[str]) -> None:
    w.record_step_outcome("validation.result", "pass" if rc == 0 else "fail")
    w.record_step_outcome("block.reason", reason_for(messages) if rc else "none")


# ---------------------------------------------------------------------------
# Preconditions
# ---------------------------------------------------------------------------

def given_fixture_with_feature_file_and_catalogue(world: dict) -> None:
    from tests.support.executors import case_identity

    case_identity.given_fixture_with_approved_feature_file(world)


def given_every_step_matches_one_entry(world: dict) -> None:
    w = _wworld(world)
    write_feature(w, FEATURES / "sample-capability" / "matching.feature", READY, IS_READY, "matching-scenario")


def given_entry_with_no_oracle(world: dict) -> None:
    w = _wworld(world)
    bad = entry("an outcome with no oracle", "observation")
    del bad["oracle"]
    write_catalogue(w, FEATURES / "_steps" / "no-oracle.yaml", [bad])


def given_entry_with_empty_expected_value(world: dict) -> None:
    w = _wworld(world)
    bad = entry("an outcome with nothing expected", "observation")
    bad["oracle"]["expected"] = ""
    write_catalogue(w, FEATURES / "_steps" / "empty-expected.yaml", [bad])
    write_feature(w, FEATURES / "sample-capability" / "empty-expected.feature",
                  READY, bad["phrase"], "empty-expected-scenario")


def given_then_step_matches_only_precondition(world: dict) -> None:
    w = _wworld(world)
    write_feature(w, FEATURES / "sample-capability" / "wrong-role.feature", READY, READY, "wrong-role-scenario")


def given_phrase_defined_in_two_capabilities(world: dict) -> None:
    w = _wworld(world)
    for cap in ("alpha", "beta"):
        write_catalogue(w, FEATURES / cap / "_steps" / "dup.yaml", [entry("a twice defined thing")])
        write_feature(w, FEATURES / cap / "uses-dup.feature", "a twice defined thing", IS_READY, f"{cap}-scenario")


def given_phrase_defined_in_shared_library(world: dict) -> None:
    w = _wworld(world)
    write_catalogue(w, FEATURES / "_steps" / "library.yaml", [entry("a library phrase")])


def given_scenario_in_capability_uses_phrase(world: dict) -> None:
    w = _wworld(world)
    write_feature(w, FEATURES / "other-capability" / "uses-library.feature",
                  "a library phrase", IS_READY, "library-scenario")


def given_a_step_catalogue(world: dict) -> None:
    install_base_catalogue(_wworld(world))


def given_committed_definitions_differ_from_generator_output(world: dict) -> None:
    w = _wworld(world)
    install_base_catalogue(w)
    generate = _generate_module()
    out = w.repo_path / COMMITTED
    generate.generate(w.repo_path / FEATURES, out)
    victim = sorted(out.glob("*.py"))[0]
    victim.write_text(victim.read_text(encoding="utf-8") + "\n# edited by hand\n", encoding="utf-8")
    w.record_step_outcome("differing_file", victim.name)


def given_generated_definitions_for_a_phrase(world: dict) -> None:
    w, ctx = _wworld(world), _ctx(world)
    install_base_catalogue(w)
    generate = _generate_module()
    out = w.repo_path / COMMITTED
    generate.generate(w.repo_path / FEATURES, out)
    ctx["removed_file"] = generate._phrase_to_filename(IS_READY)


def given_the_phrase_is_removed_from_catalogue(world: dict) -> None:
    w = _wworld(world)
    write_catalogue(w, FEATURES / "_steps" / "base.yaml", [entry(READY)])


def given_code_backed_entry_with_no_reason(world: dict) -> None:
    w = _wworld(world)
    write_catalogue(w, FEATURES / "_steps" / "code-backed.yaml",
                    [entry("a hand written thing", code_backed={"function": "do_thing"})])


def given_step_with_shell_metacharacters(world: dict) -> None:
    w, ctx = _wworld(world), _ctx(world)
    ctx["sentinel"] = w.state_dir.parent / "command-ran"
    ctx["value"] = f"x; touch {ctx['sentinel']}; $(touch {ctx['sentinel']}) `touch {ctx['sentinel']}`"


# ---------------------------------------------------------------------------
# Actions (run the real code)
# ---------------------------------------------------------------------------

def _generate_module() -> Any:
    spec = importlib.util.spec_from_file_location("generate_steps_under_test", GENERATE_STEPS)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def when_workflow_validates_catalogue(world: dict) -> None:
    w = _wworld(world)
    rc, messages = run_validate_catalogue(w)
    record_validation(w, rc, messages)


def when_generator_runs_twice(world: dict) -> None:
    w = _wworld(world)
    generate = _generate_module()
    with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
        generate.generate(w.repo_path / FEATURES, Path(first))
        generate.generate(w.repo_path / FEATURES, Path(second))
        a = {p.name: p.read_text(encoding="utf-8") for p in Path(first).glob("*.py")}
        b = {p.name: p.read_text(encoding="utf-8") for p in Path(second).glob("*.py")}
    w.record_step_outcome("step_definitions.diff", "identical" if a and a == b else "differs")


def when_ci_regenerates_step_definitions(world: dict) -> None:
    w = _wworld(world)
    mismatches = _generate_module().check_freshness(w.repo_path / FEATURES, w.repo_path / COMMITTED)
    w.record_step_outcome("ci.result", "red" if mismatches else "green")
    w.record_step_outcome("ci.named_file", ", ".join(sorted(mismatches)))


def when_generator_runs(world: dict) -> None:
    w, ctx = _wworld(world), _ctx(world)
    out = w.repo_path / COMMITTED
    _generate_module().generate(w.repo_path / FEATURES, out)
    w.record_step_outcome(
        "step_definition.exists_for_removed_phrase",
        "true" if (out / ctx["removed_file"]).exists() else "false",
    )


def when_executor_runs_the_step(world: dict) -> None:
    """Pass the metacharacter value through the real process executor as one argument."""
    from tests.support.executors import process

    w, ctx = _wworld(world), _ctx(world)
    value = ctx["value"]
    result = process.run(["echo", value], observable="stdout", oracle="equals", expected=value)
    w.record_step_outcome("executor.comparison.mode", "text" if result.passed else "interpreted")
    w.record_step_outcome("executor.command_invocations_from_value", "1" if ctx["sentinel"].exists() else "0")
