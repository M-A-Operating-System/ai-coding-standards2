"""Executor library for product test step definitions.

An executor reads an observable, applies an oracle, and returns an ExecutorResult.
Failure kinds are strictly distinguished:
  assertion_failure  -- state was readable but oracle did not hold
  unreadable         -- the state could not be read (not a connection problem)
  setup_failure      -- could not establish the connection/resource before reading
  error              -- unexpected runtime error during the observation
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Optional


@dataclass
class ExecutorResult:
    passed: bool
    observed: Any
    expected: Any
    failure_kind: Optional[str] = None
    reason: Optional[str] = None


VALID_ORACLES = frozenset({"equals", "contains", "matches", "absent", "count", "exists"})


def apply_oracle(oracle: str, observed: Any, expected: Any) -> bool:
    """Return True when the oracle holds for (observed, expected).

    Never returns True when observed is None, except for the `absent` oracle,
    which treats a missing observable as absent and returns True.  For all
    other oracles, callers must handle the unreadable-state case before calling
    this function.
    """
    if oracle == "equals":
        return observed == expected
    if oracle == "contains":
        if observed is None:
            return False
        return expected in observed
    if oracle == "matches":
        if observed is None:
            return False
        return bool(re.search(str(expected), str(observed)))
    if oracle == "absent":
        if observed is None or observed == "":
            return True
        return expected not in observed
    if oracle == "count":
        if observed is None:
            return expected == 0
        return len(observed) == expected
    if oracle == "exists":
        return bool(observed)
    raise ValueError(f"unknown oracle: {oracle!r}")
