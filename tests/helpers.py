"""Shared pieces of the test suite: a throwaway host package and real venvs.

snoozy-snake has no heavy extras of its own, so the tests write a tiny host
distribution (``snoozy-host``) to disk and install it for real: into a target
directory for the in-process tests, and into fresh virtual environments for the
tests that run pip or uv.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent

HOST_PYPROJECT = """\
[build-system]
requires = ["flit_core>=3.9"]
build-backend = "flit_core.buildapi"

[project]
name = "snoozy-host"
version = "1.0"
description = "Throwaway host package for the snoozy-snake tests"
requires-python = ">=3.10"
dependencies = ["snoozy-snake"]

[project.optional-dependencies]
images = ["pillow>=10", "tifffile>=2023.1"]
draw = ["pillow>=10.1"]
toml = ["tomli>=2.0.1"]
web = ["requests>=2.31"]
api = ["pyproject-api>=1.6"]
gpu = ["torch>=2.2"]
never = ["tomli>=1; python_version < '3'"]
mixed = ["tomli>=2.0.1", "colorama>=0.4; python_version < '3'"]
under_score = ["idna>=3"]
pair = ["tomli>=2.0.1", "idna>=3"]
all = ["snoozy-host[toml,draw]"]
loop = ["snoozy-host[loop]", "snoozy-host[toml]"]

"""

# What a host package's own module looks like: the shim from the README.
HOST_INIT = '''\
"""Throwaway host package for the snoozy-snake tests."""

from snoozy_snake import LazyImporter

EXTRA_FOR_MODULE = {"tomli": "toml", "tifffile": "images", "torch": "gpu"}

_lazy = LazyImporter(
    "snoozy-host",
    extra_for_module=EXTRA_FOR_MODULE,
    set_autoinstall_name="snoozy_host.set_autoinstall",
)
lazy_import = _lazy.lazy_import
require = _lazy.require
set_autoinstall = _lazy.set_autoinstall
autoinstall_enabled = _lazy.autoinstall_enabled
subprocess_env = _lazy.subprocess_env
extra_requirements = _lazy.extra_requirements
declared_requirement = _lazy.declared_requirement
install_command = _lazy.install_command
outdated_requirements = _lazy.outdated_requirements
ensure_torch = _lazy.ensure_torch


def ensure_toolbox():
    """A host-specific provisioning step built on the public API.

    Stands in for something like "download a browser for static image export":
    it imports what it needs through ``lazy_import``, and does its own extra
    step only when installation is allowed, announcing it with ``notice``.
    """
    json = lazy_import("json", purpose="the toolbox")
    if not autoinstall_enabled():
        raise RuntimeError(
            "the toolbox is not provisioned; run `"
            + install_command("toml")
            + "` and provision it yourself"
        )
    _lazy.notice("provisioning the toolbox ...")
    return json
'''


def write_host(directory: Path) -> Path:
    """Write the throwaway host project to ``directory`` and return it."""
    package = directory / "snoozy_host"
    package.mkdir(parents=True, exist_ok=True)
    (directory / "pyproject.toml").write_text(HOST_PYPROJECT, encoding="utf-8")
    (package / "__init__.py").write_text(HOST_INIT, encoding="utf-8")
    return directory


def venv_python(env: Path) -> Path:
    return env / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")


def find_uv() -> str:
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is not on PATH")
    return uv


def system_path(*, with_uv: bool) -> str:
    """A PATH with only the system directories, and uv's directory if asked."""
    if sys.platform == "win32":
        root = os.environ.get("SystemRoot", r"C:\Windows")
        dirs = [os.path.join(root, "System32"), root]
    else:
        dirs = ["/usr/bin", "/bin"]
    if with_uv:
        dirs.insert(0, os.path.dirname(find_uv()))
    return os.pathsep.join(dirs)


def make_venv(
    tmp_path: Path,
    *packages: str,
    seed: bool = False,
    host: bool = True,
    editable_host: bool = False,
) -> Path:
    """A fresh uv venv with snoozy-snake, the host and ``packages`` installed.

    With ``seed`` the venv has pip; without it has none (a bare ``uv venv``).
    Returns the venv's interpreter.
    """
    uv = find_uv()
    env = tmp_path / "venv"
    subprocess.run(
        [
            uv,
            "venv",
            "-q",
            *(["--seed"] if seed else []),
            "-p",
            sys.executable,
            str(env),
        ],
        check=True,
        timeout=600,
    )
    py = venv_python(env)
    install = [uv, "pip", "install", "--python", str(py), "-q", "-e", str(REPO)]
    if host:
        host_dir = write_host(tmp_path / "host-src")
        install += ["-e", str(host_dir)] if editable_host else [str(host_dir)]
    install += packages
    subprocess.run(install, check=True, timeout=900)
    pip = subprocess.run(
        [str(py), "-m", "pip", "--version"], capture_output=True, text=True
    )
    assert (pip.returncode == 0) == seed, f"pip in the venv: {pip.returncode == 0}"
    return py


def run_python(
    py: Path | str,
    code: str,
    *,
    path: str | None = None,
    cwd: Path | None = None,
    tmpdir: Path | None = None,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run ``code`` in the interpreter ``py`` with the opt-out variables unset."""
    full = dict(os.environ)
    for name in ("SNOOZY_HOST_AUTO_INSTALL", "SNOOZY_SNAKE_AUTO_INSTALL"):
        full.pop(name, None)
    full.pop("PYTHONPATH", None)
    if path is not None:
        full["PATH"] = path
    if tmpdir is not None:
        for name in ("TMPDIR", "TEMP", "TMP"):
            full[name] = str(tmpdir)
    full.update(env or {})
    out = subprocess.run(
        [str(py), "-c", code],
        capture_output=True,
        text=True,
        timeout=1800,
        env=full,
        # never the repository: its egg-info would shadow the installed metadata
        cwd=cwd if cwd is not None else Path(py).parent.parent,
    )
    print(out.stdout, out.stderr)
    return out
