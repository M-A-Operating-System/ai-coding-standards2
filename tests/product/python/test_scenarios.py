"""Registers all product-verification feature files with pytest-bdd."""
from pathlib import Path

import pytest
from pytest_bdd import scenarios

# Marks every scenario test as a product test, so pytest_cases attaches its case ID.
pytestmark = pytest.mark.product

_FEAT_DIR = (
    Path(__file__).parent.parent.parent.parent
    / "docs" / "features" / "product-verification"
)

scenarios(str(_FEAT_DIR / "test-design-before-build.feature"))
scenarios(str(_FEAT_DIR / "step-catalogue.feature"))
scenarios(str(_FEAT_DIR / "case-identity.feature"))

_HARNESS_DIR = (
    Path(__file__).parent.parent.parent.parent
    / "docs" / "features" / "agent-behavior-harness"
)

scenarios(str(_HARNESS_DIR / "agent-behavior-harness-as-an-orchestrator-managed-activity.feature"))
