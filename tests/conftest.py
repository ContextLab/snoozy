"""Fixtures: the throwaway host package, really built and really installed."""

from __future__ import annotations

import importlib
import os
import subprocess
import sys

import pytest
from helpers import write_host


@pytest.fixture(scope="session")
def host_site(tmp_path_factory):
    """Directory holding a real install of the host (built with setuptools).

    pip builds the wheel from the project on disk and installs it with
    ``--target``; nothing is downloaded (the build backend is the setuptools of
    the development environment) and the environment itself is not changed.
    """
    source = write_host(tmp_path_factory.mktemp("host-src"))
    target = tmp_path_factory.mktemp("host-site")
    run = subprocess.run(
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "-q",
            "--no-build-isolation",
            "--no-deps",
            "--no-index",
            "--target",
            str(target),
            str(source),
        ],
        capture_output=True,
        text=True,
        timeout=600,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    return target


@pytest.fixture(scope="session")
def _host_module(host_site):
    sys.path.insert(0, str(host_site))
    importlib.invalidate_caches()
    try:
        yield importlib.import_module("snoozy_host")
    finally:
        sys.path.remove(str(host_site))


@pytest.fixture
def host(_host_module, monkeypatch):
    """The imported host module, with its switch and the variables reset."""
    monkeypatch.delenv("SNOOZY_HOST_AUTO_INSTALL", raising=False)
    monkeypatch.delenv("SNOOZY_SNAKE_AUTO_INSTALL", raising=False)
    _host_module._lazy.reset_autoinstall()
    yield _host_module
    _host_module._lazy.reset_autoinstall()


@pytest.fixture
def child_env(host_site):
    """Environment for a child interpreter that can import the host."""
    env = dict(os.environ)
    env.pop("SNOOZY_HOST_AUTO_INSTALL", None)
    env.pop("SNOOZY_SNAKE_AUTO_INSTALL", None)
    env["PYTHONPATH"] = str(host_site)
    return env
