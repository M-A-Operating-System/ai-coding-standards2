"""Drivers for the case-identity scenarios.

Each function builds a fixture in the world's throwaway git repository, or runs
the real code under test against it, and records the outcome in the world under
the observable names the catalogue's Then steps read (case_inventory,
block.reason, validation.result).

The code under test is pipeline/validate_cases.py (case-identity rules) and
pipeline/feature_to_tests.compile_inventory (case inventory). Nothing here
re-implements either: a driver that stubs the real code makes the scenarios
fail with an assertion failure, which is the revert check.
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from . import step_catalogue

REPO_ROOT = Path(__file__).resolve().parents[3]
VALIDATE_CASES = REPO_ROOT / "pipeline" / "validate_cases.py"
FEATURES = Path("docs") / "features"

# Real validator message -> the block reason the approved scenarios name.
REASONS = [
    (re.compile(r"scenario has no @id: tag"), "scenario has no id"),
    (re.compile(r"@id: value '.*' is not kebab-case"), "id is not kebab-case"),
    (re.compile(r"duplicate @id: value"), "duplicate id"),
    (re.compile(r"'row' column value must not be empty|has no 'row' column"), "row has no key"),
    (re.compile(r"base-branch ID .* removed or changed"), "id changed without retirement"),
    (re.compile(r"is listed as retired"), "id is retired"),
]


def _wworld(world: dict) -> Any:
    return world["workflow_world"]


def _ctx(world: dict) -> dict:
    return world.setdefault("case_identity", {"target": None})


def _git(w: Any, *args: str) -> None:
    subprocess.run(
        ["git", *args], cwd=w.repo_path, check=True, capture_output=True, text=True, timeout=30
    )


def _write(w: Any, rel: Path, text: str) -> Path:
    path = w.repo_path / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _commit_main(w: Any, message: str) -> None:
    _git(w, "add", "-A")
    _git(w, "commit", "-q", "-m", message)


def _scenario(tag: str | None, title: str = "A scenario") -> str:
    tag_line = f"  @id:{tag}\n" if tag else ""
    return f"{tag_line}  Scenario: {title}\n    Given a fixture is ready\n    Then the fixture is ready\n"


def _feature(*scenarios: str) -> str:
    return "Feature: Sample\n\n" + "\n".join(scenarios)


def _outline(tag: str, rows: list[str], header: str = "row") -> str:
    body = "".join(f"      | {r} | 1 |\n" for r in rows)
    return (
        f"  @id:{tag}\n  Scenario Outline: An outline\n    Given a fixture is ready\n"
        f"    Then the fixture is ready\n\n    Examples:\n      | {header} | v |\n{body}"
    )


def _append(world: dict, text: str) -> None:
    w, ctx = _wworld(world), _ctx(world)
    path = w.repo_path / ctx["target"]
    path.write_text(path.read_text(encoding="utf-8").rstrip("\n") + "\n\n" + text, encoding="utf-8")


def _use_new_file(world: dict, name: str, text: str) -> None:
    w, ctx = _wworld(world), _ctx(world)
    ctx["target"] = FEATURES / "sample-capability" / f"{name}.feature"
    _write(w, ctx["target"], text)


# ---------------------------------------------------------------------------
# Preconditions
# ---------------------------------------------------------------------------

def given_fixture_with_approved_feature_file(world: dict) -> None:
    """A repository on main that already holds one valid approved feature file."""
    w = _wworld(world)
    step_catalogue.install_base_catalogue(w)
    _write(w, FEATURES / "sample-capability" / "approved-feature.feature",
           _feature(_scenario("approved-scenario")))
    _commit_main(w, "approved feature file and step catalogue")


def given_capability_folder_with_feature_file(world: dict, capability: str, feature: str) -> None:
    w, ctx = _wworld(world), _ctx(world)
    ctx["target"] = FEATURES / capability / f"{feature}.feature"
    _write(w, ctx["target"], "Feature: Sample\n")


def given_outline_tagged_with_row(world: dict, scenario_id: str, row: str) -> None:
    _append(world, _outline(scenario_id, [row]))


def given_scenario_with_no_identity_tag(world: dict) -> None:
    _use_new_file(world, "untagged", _feature(_scenario(None)))


def given_scenario_with_uppercase_identity(world: dict) -> None:
    _use_new_file(world, "uppercase", _feature(_scenario("Bad-Id")))


def given_two_scenarios_with_same_identity(world: dict) -> None:
    _use_new_file(world, "duplicate", _feature(_scenario("same-id", "One"), _scenario("same-id", "Two")))


def given_outline_row_without_key(world: dict) -> None:
    _use_new_file(world, "keyless", _feature(_outline("an-outline", [""])))


def given_scenario_identity_exists_on_main(world: dict) -> None:
    w, ctx = _wworld(world), _ctx(world)
    ctx["target"] = FEATURES / "sample-capability" / "on-main.feature"
    _write(w, ctx["target"], _feature(_scenario("existing-id")))
    _commit_main(w, "scenario with an identity on main")


def given_change_renames_identity_tag(world: dict) -> None:
    w, ctx = _wworld(world), _ctx(world)
    _write(w, ctx["target"], _feature(_scenario("renamed-id")))


def given_identity_listed_as_retired(world: dict) -> None:
    w = _wworld(world)
    _write(w, FEATURES / "_retired-ids.yaml", "- retired-id\n")
    _commit_main(w, "retire an identity")


def given_new_scenario_uses_retired_identity(world: dict) -> None:
    _use_new_file(world, "reuses-retired", _feature(_scenario("retired-id")))


# ---------------------------------------------------------------------------
# Actions (run the real code)
# ---------------------------------------------------------------------------

def _feature_files(world: dict) -> list[Path]:
    w = _wworld(world)
    return sorted((w.repo_path / FEATURES).rglob("*.feature"))


def _reason_for(messages: list[str]) -> str:
    for message in messages:
        for pattern, reason in REASONS:
            if pattern.search(message):
                return reason
    return messages[0] if messages else "none"


def when_workflow_validates_design(world: dict) -> None:
    """Run the real case-identity and catalogue validators on the fixture repository."""
    w = _wworld(world)
    proc = subprocess.run(
        [sys.executable, str(VALIDATE_CASES), "--root", str(w.repo_path), "--base", "main"],
        cwd=w.repo_path, capture_output=True, text=True, timeout=60,
    )
    messages = [line for line in proc.stderr.splitlines() if line.strip()]
    catalogue_rc, catalogue_messages = step_catalogue.run_validate_catalogue(w)
    rc = proc.returncode or catalogue_rc
    w.record_step_outcome("validation.result", "pass" if rc == 0 else "fail")
    reason = _reason_for(messages) if proc.returncode else step_catalogue.reason_for(catalogue_messages)
    w.record_step_outcome("block.reason", reason if rc else "none")


def when_workflow_compiles_approved_cases(world: dict) -> None:
    """Compile the case inventory from the fixture repository with the real code."""
    w = _wworld(world)
    if str(REPO_ROOT / "pipeline") not in sys.path:
        sys.path.insert(0, str(REPO_ROOT / "pipeline"))
    from feature_files import FeatureFileError
    from feature_to_tests import compile_inventory

    try:
        inventory = compile_inventory(
            [str(p) for p in _feature_files(world)], root=str(w.repo_path / FEATURES)
        )
    except FeatureFileError as exc:
        w.record_step_outcome("case_inventory", [])
        w.record_step_outcome("block.reason", _reason_for(str(exc).splitlines()))
        return
    w.record_step_outcome("case_inventory", inventory["cases"])
    w.record_step_outcome("block.reason", "none")
