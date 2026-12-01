import pytest

from twinio.config import ROOT, load_config


@pytest.fixture(scope="session")
def cfg():
    """config.yaml only (ignores config.user.yaml)."""
    return load_config(ROOT / "config.yaml")
