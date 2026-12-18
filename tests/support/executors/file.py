"""File executor.

run()   -- read a file at a given path and evaluate the oracle.
check() -- read the target path from world and evaluate the oracle.
           For hand-written steps that run first and keep the result in the world;
           generated steps call run() directly.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from . import ExecutorResult, apply_oracle


def run(path: str, observable: str, oracle: str, expected: Any) -> ExecutorResult:
    """Read file content and evaluate oracle. Returns ExecutorResult."""
    try:
        content = Path(path).read_text(encoding="utf-8")
    except (FileNotFoundError, PermissionError, IsADirectoryError, OSError) as exc:
        return ExecutorResult(False, None, expected, "unreadable", str(exc))
    except Exception as exc:
        return ExecutorResult(False, None, expected, "error", str(exc))

    try:
        observed = _read_observable(content, observable)
    except ValueError as exc:
        return ExecutorResult(False, None, expected, "error", str(exc))

    passed = apply_oracle(oracle, observed, expected)
    if not passed:
        return ExecutorResult(False, observed, expected, "assertion_failure")
    return ExecutorResult(True, observed, expected)


def check(world: dict, observable: str, oracle: str, expected: Any) -> ExecutorResult:
    """Read the target file path from world and evaluate the oracle."""
    path = world.get("file_path")
    if path is None:
        return ExecutorResult(False, None, expected, "unreadable", "no file_path in world")
    return run(str(path), observable, oracle, expected)


def _read_observable(content: str, observable: str) -> Any:
    if observable == "content":
        return content
    raise ValueError(f"unknown observable: {observable!r}")
