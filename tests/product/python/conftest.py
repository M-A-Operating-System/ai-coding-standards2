"""pytest configuration for product-verification BDD tests.

Loads all step definition modules so pytest-bdd can resolve step phrases,
and provides the world fixture that BDD step functions receive.
"""
import importlib.util
import sys
from pathlib import Path

import pytest

_HERE = Path(__file__).parent
_REPO_ROOT = _HERE.parent.parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))


def _load_step_dir(d: Path, ns: dict) -> None:
    for p in sorted(d.glob("*.py")):
        if p.name.startswith("_"):
            continue
        mod_name = f"_steps_{d.parent.name}_{d.name}_{p.stem}"
        spec = importlib.util.spec_from_file_location(mod_name, p)
        if spec and spec.loader:
            mod = importlib.util.module_from_spec(spec)
            sys.modules[mod_name] = mod
            spec.loader.exec_module(mod)
            for name, val in vars(mod).items():
                if name.startswith("pytestbdd_stepdef"):
                    ns[name] = val


_load_step_dir(_HERE / "steps" / "generated", globals())
_load_step_dir(_HERE / "steps" / "code_backed", globals())


@pytest.fixture
def world(request):
    from tests.support.workflow_world import WorkflowWorld
    w = WorkflowWorld()
    w.setup()
    request.addfinalizer(w.teardown)
    return {"workflow_world": w}
