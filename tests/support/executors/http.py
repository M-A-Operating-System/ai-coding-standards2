"""HTTP executor.

run()   -- make an HTTP request and evaluate the oracle directly.
           Accepts a requests.Session so unit tests can inject a mock.
check() -- read the last response from world and evaluate the oracle.
           For hand-written steps that run first and keep the result in the world;
           generated steps call run() directly.
"""
from __future__ import annotations

import json
from typing import Any, Optional

import requests

from . import ExecutorResult, apply_oracle


def run(
    url: str,
    observable: str,
    oracle: str,
    expected: Any,
    method: str = "GET",
    headers: Optional[dict] = None,
    session: Optional[requests.Session] = None,
) -> ExecutorResult:
    """Make an HTTP request and evaluate the oracle. Returns ExecutorResult."""
    if session is None:
        session = requests.Session()

    try:
        response = session.request(method, url, headers=headers or {}, timeout=30)
    except requests.ConnectionError as exc:  # includes ConnectTimeout
        return ExecutorResult(False, None, expected, "setup_failure", str(exc))
    except requests.ReadTimeout as exc:
        return ExecutorResult(False, None, expected, "error", str(exc))
    except Exception as exc:
        return ExecutorResult(False, None, expected, "error", str(exc))

    try:
        observed = _read_observable(response, observable)
    except ValueError as exc:
        return ExecutorResult(False, None, expected, "error", str(exc))
    except Exception as exc:
        return ExecutorResult(False, None, expected, "unreadable", str(exc))

    passed = apply_oracle(oracle, _for_oracle(observed, oracle), expected)
    if not passed:
        return ExecutorResult(False, observed, expected, "assertion_failure")
    return ExecutorResult(True, observed, expected)


def check(world: dict, observable: str, oracle: str, expected: Any) -> ExecutorResult:
    """Read the last HTTP response from world and evaluate the oracle."""
    response = world.get("response")
    if response is None:
        return ExecutorResult(False, None, expected, "unreadable", "no response in world")

    try:
        observed = _read_observable(response, observable)
    except ValueError as exc:
        return ExecutorResult(False, None, expected, "error", str(exc))
    except Exception as exc:
        return ExecutorResult(False, None, expected, "unreadable", str(exc))

    passed = apply_oracle(oracle, _for_oracle(observed, oracle), expected)
    if not passed:
        return ExecutorResult(False, observed, expected, "assertion_failure")
    return ExecutorResult(True, observed, expected)


def _for_oracle(observed: Any, oracle: str) -> Any:
    """For the count oracle a JSON array body is counted by items, anything else as it is."""
    if oracle == "count" and isinstance(observed, str):
        try:
            parsed = json.loads(observed)
        except ValueError:
            return observed
        if isinstance(parsed, list):
            return parsed
    return observed


def _read_observable(response: Any, observable: str) -> Any:
    if observable == "response.body":
        return response.text
    if observable == "response.status":
        return response.status_code
    if observable.startswith("response.header."):
        name = observable[len("response.header."):]
        return response.headers.get(name)
    raise ValueError(f"unknown observable: {observable!r}")
