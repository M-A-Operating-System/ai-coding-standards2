"""pytest configuration for product-verification BDD tests.

Loads all step definition modules so pytest-bdd can resolve step phrases,
and provides the world fixture that BDD step functions receive.
"""
import importlib.util
import sys
from pathlib import Path

import pytest

from tests.support.workflow_world import WorkflowWorld

_HERE = Path(__file__).parent


def _load_step_dir(d: Path) -> None:
    for p in sorted(d.glob("*.py")):
        if p.name.startswith("_"):
            continue
        mod_name = f"_steps_{d.parent.name}_{d.name}_{p.stem}"
        spec = importlib.util.spec_from_file_location(mod_name, p)
        if spec and spec.loader:
            mod = importlib.util.module_from_spec(spec)
            sys.modules[mod_name] = mod
            spec.loader.exec_module(mod)


_load_step_dir(_HERE / "steps" / "generated")
_load_step_dir(_HERE / "steps" / "code_backed")


@pytest.fixture
def world():
    return {"workflow_world": WorkflowWorld()}
