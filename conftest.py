"""Root pytest configuration: doctests and tests start from a clean environment."""

import pytest


@pytest.fixture(autouse=True)
def _no_opt_out_variables(monkeypatch):
    for name in ("SNOOZY_SNAKE_AUTO_INSTALL", "SNOOZY_EXAMPLE_AUTO_INSTALL"):
        monkeypatch.delenv(name, raising=False)
