"""Process executor.

run()   -- run a command (always as a list, never via shell) and evaluate oracle.
check() -- read process_command from world and evaluate the oracle.
           For hand-written steps that run first and keep the result in the world;
           generated steps call run() directly.

Parameters are always passed as data -- the command is a list and shell=False,
so no shell interprets a parameter value as a command or metacharacter sequence.
"""
from __future__ import annotations

import subprocess
from typing import Any

from . import ExecutorResult, apply_oracle


def run(command: list, observable: str, oracle: str, expected: Any) -> ExecutorResult:
    """Run command (as list, never shell) and evaluate oracle. Returns ExecutorResult."""
    if not isinstance(command, list):
        return ExecutorResult(False, None, expected, "error", "command must be a list")

    try:
        proc = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=30,
            shell=False,
        )
    except FileNotFoundError as exc:
        return ExecutorResult(False, None, expected, "setup_failure", str(exc))
    except PermissionError as exc:
        return ExecutorResult(False, None, expected, "setup_failure", str(exc))
    except subprocess.TimeoutExpired as exc:
        return ExecutorResult(False, None, expected, "error", str(exc))
    except Exception as exc:
        return ExecutorResult(False, None, expected, "error", str(exc))

    try:
        observed = _read_observable(proc, observable)
    except ValueError as exc:
        return ExecutorResult(False, None, expected, "error", str(exc))

    passed = apply_oracle(oracle, observed, expected)
    if not passed:
        return ExecutorResult(False, observed, expected, "assertion_failure")
    return ExecutorResult(True, observed, expected)


def check(world: dict, observable: str, oracle: str, expected: Any) -> ExecutorResult:
    """Read command from world and evaluate the oracle."""
    command = world.get("process_command")
    if command is None:
        return ExecutorResult(False, None, expected, "unreadable", "no command in world")
    return run(command, observable, oracle, expected)


def _read_observable(proc: subprocess.CompletedProcess, observable: str) -> Any:
    if observable == "stdout":
        return proc.stdout.rstrip("\n")
    if observable == "stderr":
        return proc.stderr.rstrip("\n")
    if observable == "exit_code":
        return proc.returncode
    raise ValueError(f"unknown observable: {observable!r}")
