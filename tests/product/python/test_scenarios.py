"""Registers all product-verification feature files with pytest-bdd."""
from pathlib import Path

from pytest_bdd import scenarios

_FEAT_DIR = (
    Path(__file__).parent.parent.parent.parent
    / "docs" / "features" / "product-verification"
)

scenarios(str(_FEAT_DIR / "test-design-before-build.feature"))
scenarios(str(_FEAT_DIR / "step-catalogue.feature"))
scenarios(str(_FEAT_DIR / "case-identity.feature"))
