"""Repository-state executor for the repository observable kind.

run() wraps check_repository from the shared workflow executor module,
providing the standard executor interface expected by generated step definitions.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from tests.support.executors.workflow import check_repository

if TYPE_CHECKING:
    from tests.support.workflow_world import WorkflowWorld


def run(world: "WorkflowWorld", observable: str, oracle: str, expected: Any):
    """Check git repository state via the WorkflowWorld."""
    return check_repository(world, observable, oracle, expected)
