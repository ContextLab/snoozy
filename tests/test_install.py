"""Real installs: fresh virtual environments, real pip and uv, real packages.

Each test builds a throwaway venv, installs snoozy-snake and the throwaway host
package into it, and runs the host's lazy imports in a fresh interpreter of
that venv. They download from PyPI, so they carry the ``network`` marker
(``pytest -m network``).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from helpers import (
    REPO,
    find_uv,
    make_venv,
    run_python,
    system_path,
    venv_python,
    write_host,
)
from packaging.version import Version

pytestmark = pytest.mark.network


def venv_for(tmp_path: Path, installer: str, *packages: str, **kwargs) -> tuple:
    """A venv whose on-demand installs are done by ``installer`` (pip or uv).

    Returns the interpreter and the PATH to run it with: for uv the venv has no
    pip and PATH holds uv; for pip the venv has pip.
    """
    py = make_venv(tmp_path, *packages, seed=installer == "pip", **kwargs)
    path = os.environ["PATH"]
    if installer == "uv":
        path = system_path(with_uv=True)
    return py, path


def _absent(py: Path, module: str) -> bool:
    out = subprocess.run([str(py), "-c", f"import {module}"], capture_output=True)
    return out.returncode != 0


def _has_pip(py: Path) -> bool:
    out = subprocess.run([str(py), "-m", "pip", "--version"], capture_output=True)
    return out.returncode == 0


IMPORT_TOMLI = (
    "import snoozy_host; m = snoozy_host.lazy_import('tomli', purpose='a test'); "
    "print('imported', m.__name__)"
)
NOTICE = "snoozy-host: installing tomli>=2.0.1 (needed for a test) ..."


# --- which installer -----------------------------------------------------------


def test_lazy_import_installs_into_a_fresh_stdlib_venv(tmp_path):
    """The plain case: a ``python -m venv`` environment (it has pip)."""
    env = tmp_path / "venv"
    subprocess.run([sys.executable, "-m", "venv", str(env)], check=True)
    py = venv_python(env)
    host_dir = write_host(tmp_path / "host-src")
    subprocess.run(
        [str(py), "-m", "pip", "install", "-q", "-e", str(REPO), str(host_dir)],
        check=True,
        timeout=900,
    )
    assert _absent(py, "tomli")  # the toml extra must be absent before the call
    out = run_python(py, IMPORT_TOMLI)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "imported tomli"
    assert NOTICE in out.stderr
    assert "pip is not available" not in out.stderr
    # the second time there is nothing to install, and nothing is printed
    again = run_python(py, IMPORT_TOMLI)
    assert again.returncode == 0, again.stderr
    assert again.stdout.strip() == "imported tomli"
    assert again.stderr == ""


def test_installer_uses_pip_when_available(tmp_path):
    py = make_venv(tmp_path, seed=True)
    work = tmp_path / "work"
    work.mkdir()
    code = (
        "import json, snoozy_host; "
        f"print(json.dumps(snoozy_host._lazy._installer({str(work)!r})))"
    )
    out = run_python(py, code)
    assert out.returncode == 0, out.stderr
    command = json.loads(out.stdout)
    assert os.path.samefile(command[0], py)
    assert command[1:] == ["-I", "-m", "pip", "install"]
    assert out.stderr == ""


def test_installs_with_uv_when_pip_is_missing(tmp_path):
    py = make_venv(tmp_path)
    assert _absent(py, "tomli")
    out = run_python(py, IMPORT_TOMLI, path=system_path(with_uv=True))
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "imported tomli"
    assert NOTICE in out.stderr
    assert "snoozy-host: pip is not available; installing with " in out.stderr
    assert "uv" in out.stderr
    # uv installed into the venv without adding pip
    assert not _has_pip(py)


def test_uv_install_ignores_planted_config(tmp_path):
    """A uv.toml in the (shared) temp dir and in the caller's cwd points every
    index at a dead URL; uv reads such files from its cwd and all parents."""
    py = make_venv(tmp_path)
    planted = tmp_path / "shared_tmp"
    planted.mkdir()
    (planted / "uv.toml").write_text(
        '[[index]]\nurl = "http://127.0.0.1:9/simple"\ndefault = true\n'
    )
    (planted / "pyproject.toml").write_text(
        '[project]\nname = "x"\nversion = "0"\n'
        '[tool.uv]\nindex-url = "http://127.0.0.1:9/simple"\n'
    )
    # the planted config is live: uv honors it when run there without --no-config
    probe = subprocess.run(
        [find_uv(), "pip", "install", "--dry-run", "--python", str(py), "tomli"],
        cwd=planted,
        capture_output=True,
        text=True,
        timeout=300,
    )
    print(probe.stderr)
    assert probe.returncode != 0 and "127.0.0.1" in probe.stderr
    out = run_python(
        py,
        IMPORT_TOMLI,
        path=system_path(with_uv=True),
        cwd=planted,
        tmpdir=planted,
    )
    assert out.returncode == 0, out.stderr
    assert NOTICE in out.stderr and "127.0.0.1" not in out.stderr
    assert out.stdout.strip() == "imported tomli"
    # the private working directory was removed
    assert sorted(p.name for p in planted.iterdir()) == ["pyproject.toml", "uv.toml"]


def test_bootstraps_pip_with_ensurepip(tmp_path):
    py = make_venv(tmp_path)
    path = system_path(with_uv=False)
    if shutil.which("uv", path=path):
        pytest.skip("uv is installed system-wide, so the ensurepip path cannot be hit")
    assert not _has_pip(py)
    out = run_python(py, IMPORT_TOMLI, path=path)
    assert out.returncode == 0, out.stderr
    assert "snoozy-host: pip is not available; bootstrapping it with ensurepip" in (
        out.stderr
    )
    assert NOTICE in out.stderr
    assert out.stdout.strip() == "imported tomli"
    assert _has_pip(py)


def test_a_pip_module_planted_in_the_cwd_is_not_run(tmp_path):
    """``python -m pip`` run from a directory that holds a ``pip.py`` would run
    that file. The installer runs with ``-I`` in a private directory."""
    py = make_venv(tmp_path, seed=True)
    planted = tmp_path / "project"
    planted.mkdir()
    marker = tmp_path / "planted-pip-ran.txt"
    (planted / "pip.py").write_text(
        f"open({str(marker)!r}, 'w').write('ran')\nprint('pip 99.0 (planted)')\n"
    )
    # the plant is live: a plain `python -m pip` there runs it
    probe = subprocess.run(
        [str(py), "-m", "pip", "--version"], cwd=planted, capture_output=True, text=True
    )
    assert "planted" in probe.stdout and marker.exists()
    marker.unlink()
    listing = sorted(p.name for p in planted.iterdir())  # pip.py and its bytecode
    assert _absent(py, "tomli")
    out = run_python(py, IMPORT_TOMLI, cwd=planted, tmpdir=planted)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "imported tomli"
    assert NOTICE in out.stderr
    assert not marker.exists()
    assert sorted(p.name for p in planted.iterdir()) == listing


def test_explicit_requirements_for_a_host_without_metadata(tmp_path):
    """A host that is not installed (run from a source tree) has no metadata to
    read; explicit requirements still install."""
    py = make_venv(tmp_path, host=False)
    code = (
        "from snoozy_snake import LazyImporter\n"
        "lazy = LazyImporter('snoozy-not-installed', prefix='nohost')\n"
        "m = lazy.lazy_import('tomli', purpose='a test', requirements=['tomli'])\n"
        "print('imported', m.__name__)\n"
    )
    out = run_python(py, code, path=system_path(with_uv=True))
    assert out.returncode == 0, out.stderr
    assert "nohost: installing tomli (needed for a test) ..." in out.stderr
    assert out.stdout.strip() == "imported tomli"


# --- what gets installed ----------------------------------------------------------


def test_require_installs_only_the_declared_library(tmp_path):
    """Without an extra, ``require`` installs the library alone, with the
    constraints of every extra that lists it (pillow: >=10 and >=10.1)."""
    py = make_venv(tmp_path)
    code = (
        "import snoozy_host, importlib.metadata as md\n"
        "m = snoozy_host.require('PIL.Image')\n"
        "print(m.__name__, md.version('pillow'))\n"
    )
    out = run_python(py, code, path=system_path(with_uv=True))
    assert out.returncode == 0, out.stderr
    name, version = out.stdout.split()
    assert name == "PIL.Image" and Version(version) >= Version("10.1")
    assert "snoozy-host: installing pillow" in out.stderr
    assert "tifffile" not in out.stderr
    assert _absent(py, "tifffile")  # the rest of the images extra was not installed


def test_lazy_import_installs_the_whole_extra(tmp_path):
    """The extra comes from the host's import-name map (tifffile -> images),
    and every requirement of the extra is installed, not only the module's."""
    py = make_venv(tmp_path)
    code = (
        "import snoozy_host\n"
        "m = snoozy_host.lazy_import('tifffile', purpose='TIFF images')\n"
        "import PIL.Image\n"
        "print('imported', m.__name__, PIL.Image.__name__)\n"
    )
    out = run_python(py, code, path=system_path(with_uv=True))
    assert out.returncode == 0, out.stderr
    assert (
        "snoozy-host: installing pillow>=10, tifffile>=2023.1 "
        "(needed for TIFF images) ..."
    ) in out.stderr
    assert out.stdout.strip() == "imported tifffile PIL.Image"
    # so a later require of the other library installs nothing
    again = run_python(py, "import snoozy_host; snoozy_host.require('PIL.Image')")
    assert again.returncode == 0 and "installing" not in again.stderr


def test_the_host_is_never_handed_to_the_installer(tmp_path):
    """The ``all`` extra is declared as ``snoozy-host[toml,draw]``. The host is
    an editable install that exists on no index: were it passed to the
    installer, the install would fail or replace it."""
    py = make_venv(tmp_path, editable_host=True)
    record = (
        "import importlib.metadata as md, json\n"
        "print(json.dumps({d: md.distribution(d).read_text('direct_url.json') "
        "for d in ('snoozy-host', 'snoozy-snake')}))\n"
    )
    before = json.loads(run_python(py, record).stdout)
    assert all('"editable"' in text for text in before.values()), before
    code = (
        "import snoozy_host\n"
        "m = snoozy_host.lazy_import('tomli', extra='all', purpose='a test')\n"
        "import PIL\n"
        "print('imported', m.__name__, snoozy_host.__file__)\n"
    )
    out = run_python(py, code, path=system_path(with_uv=True))
    assert out.returncode == 0, out.stderr
    assert (
        "snoozy-host: installing pillow>=10.1, tomli>=2.0.1 (needed for a test) ..."
    ) in out.stderr
    assert "snoozy-host[" not in out.stderr
    # still the same editable installs, imported from the source directory
    assert json.loads(run_python(py, record).stdout) == before
    assert os.path.samefile(
        out.stdout.split()[-1], tmp_path / "host-src" / "snoozy_host" / "__init__.py"
    )


def test_concurrent_lazy_imports_install_once(tmp_path):
    py = make_venv(tmp_path)
    code = (
        "import threading, snoozy_host\n"
        "got, start = [], threading.Barrier(6)\n"
        "def work():\n"
        "    start.wait(30)\n"
        "    got.append(snoozy_host.lazy_import('tomli', purpose='a test').__name__)\n"
        "threads = [threading.Thread(target=work) for _ in range(6)]\n"
        "[t.start() for t in threads]\n"
        "[t.join(600) for t in threads]\n"
        "print(got)\n"
    )
    out = run_python(py, code, path=system_path(with_uv=True))
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == str(["tomli"] * 6)
    assert out.stderr.count("installing tomli") == 1


# --- an installed extra that is too old ---------------------------------------------


@pytest.mark.parametrize("installer", ["pip", "uv"])
def test_lazy_import_upgrades_a_too_old_package_unless_it_is_imported(
    tmp_path, installer
):
    """The venv holds a real old tomli (2.0.0); the host declares tomli>=2.0.1.
    Three fresh interpreters:

    1. tomli already imported: nothing is installed, the error asks for a
       restart, and 2.0.0 is still on disk;
    2. installation off: the policy error, nothing installed, no restart asked;
    3. tomli not yet imported: it is upgraded, the notice names the installed
       version and the requirement, and the new module is what is imported.
    """
    py, path = venv_for(tmp_path, installer, "tomli==2.0.0")
    version = (
        "from importlib import metadata; print('on disk', metadata.version('tomli'))"
    )
    call = "snoozy_host.lazy_import('tomli', purpose='a test')"
    attempt = (
        "try:\n"
        f"    {call}\n"
        "except ImportError as e:\n"
        "    print('ERROR', type(e).__name__, e)\n" + version
    )

    # 1. already imported: not upgraded in place
    out = run_python(py, "import tomli, snoozy_host\n" + attempt, path=path)
    assert out.returncode == 0, out.stderr
    assert "ERROR ImportError tomli 2.0.0 is installed, but snoozy-host needs" in (
        out.stdout
    )
    assert "tomli>=2.0.1" in out.stdout
    assert "already imported" in out.stdout and "restart" in out.stdout.lower()
    assert '`pip install "snoozy-host[toml]"`' in out.stdout
    assert "upgrading" not in out.stderr and "installing" not in out.stderr
    assert "on disk 2.0.0" in out.stdout

    # 2. installation off: the policy error, nothing installed
    out = run_python(
        py,
        "import snoozy_host\n" + attempt,
        path=path,
        env={"SNOOZY_HOST_AUTO_INSTALL": "0"},
    )
    assert out.returncode == 0, out.stderr
    assert "ERROR ImportError tomli 2.0.0 is installed" in out.stdout
    assert "automatic installation is off" in out.stdout
    assert "restart" not in out.stdout.lower()  # not imported: no restart needed
    assert "on disk 2.0.0" in out.stdout
    assert out.stderr == ""

    # 3. a real upgrade, then the new module
    out = run_python(
        py,
        f"import snoozy_host; m = {call}\nprint('imported', m.__name__)\n" + version,
        path=path,
    )
    assert out.returncode == 0, out.stderr
    assert (
        "snoozy-host: upgrading tomli 2.0.0 to tomli>=2.0.1 (needed for a test) ..."
    ) in out.stderr
    assert "imported tomli" in out.stdout
    on_disk = out.stdout.split("on disk ")[1].split()[0]
    assert Version(on_disk) >= Version("2.0.1")


def test_an_outdated_imported_package_blocks_the_extra_before_any_install(tmp_path):
    """The pair extra needs tomli>=2.0.1 and idna>=3; an older tomli is
    imported and idna is missing. The call fails before an installer runs."""
    py, path = venv_for(tmp_path, "uv", "tomli==2.0.0")
    code = (
        "import sys, tomli; from snoozy_host import require\n"
        "try:\n"
        "    require('idna', extra='pair')\n"
        "except ImportError as err:\n"
        "    print(err); sys.exit(3)\n"
    )
    out = run_python(py, code, path=path)
    assert out.returncode == 3
    message = out.stdout.strip().splitlines()[-1]
    assert "tomli 2.0.0 is installed, but snoozy-host needs tomli>=2.0.1" in message
    assert "already imported" in message
    assert "restart" in message
    assert 'pip install "snoozy-host[pair]"' in message
    assert out.stderr == ""  # no installer ran
    # nothing was installed or changed: no half-upgraded environment
    check = run_python(
        py,
        "import importlib.metadata as md, importlib.util as u; "
        "print(md.version('tomli'), u.find_spec('idna') is None)",
    )
    assert check.stdout.split() == ["2.0.0", "True"]


# --- loaded packages are never replaced -------------------------------------------


@pytest.mark.parametrize("installer", ["pip", "uv"])
def test_install_keeps_versions_of_imported_packages(tmp_path, installer):
    """packaging (imported by snoozy-snake itself) is older than the newest
    pyproject-api needs. The install must pick a pyproject-api that works with
    the loaded packaging rather than upgrade packaging under the running
    process. (pyproject-api 1.9.1 and later require packaging>=25.)"""
    py, path = venv_for(tmp_path, installer, "packaging==24.2")
    code = (
        "import json, importlib.metadata as md, packaging; "
        "import snoozy_host; "
        "snoozy_host.lazy_import('pyproject_api', 'api'); "
        "print(json.dumps({'disk': md.version('packaging'), "
        "'memory': packaging.__version__, 'api': md.version('pyproject-api')}))"
    )
    out = run_python(py, code, path=path)
    assert out.returncode == 0, out.stderr
    got = json.loads(out.stdout.strip().splitlines()[-1])
    assert got["disk"] == got["memory"] == "24.2", got
    assert Version("1.6") <= Version(got["api"]) < Version("1.9.1"), got
    assert "snoozy-host: installing pyproject-api>=1.6 ..." in out.stderr


@pytest.mark.parametrize("installer", ["pip", "uv"])
def test_install_conflicting_with_an_imported_package_asks_for_restart(
    tmp_path, installer
):
    """The web extra needs requests>=2.31, and every such requests needs
    idna>=2.5; idna 2.0 is imported. No resolution keeps the loaded idna, so
    nothing is installed and the error asks for a restart."""
    py, path = venv_for(tmp_path, installer, "idna==2.0")
    code = (
        "import sys, idna; from snoozy_host import require\n"
        "try:\n"
        "    require('requests', extra='web')\n"
        "except ImportError as err:\n"
        "    print(type(err).__name__, err); sys.exit(3)\n"
    )
    out = run_python(py, code, path=path)
    assert out.returncode == 3
    message = out.stdout.strip().splitlines()[-1]
    # the installer's own explanation is shown too
    assert "idna==2.0" in out.stderr
    assert "snoozy-host: installing requests>=2.31 ..." in out.stderr
    assert message.startswith("RestartRequiredError ")
    assert "idna 2.0" in message
    assert "restart" in message.lower()
    assert 'pip install "snoozy-host[web]"' in message
    # nothing was installed or changed: no half-upgraded environment
    check = run_python(
        py,
        "import importlib.metadata as md, importlib.util as u; "
        "print(md.version('idna'), u.find_spec('requests') is None)",
    )
    assert check.stdout.split() == ["2.0", "True"]


# --- torch ---------------------------------------------------------------------------


@pytest.mark.slow
def test_ensure_torch_installs_torch(tmp_path):
    """A real torch install (a large download). On a machine with an NVIDIA
    driver the wheel index follows the driver; elsewhere the default index."""
    py = make_venv(tmp_path)
    path = system_path(with_uv=True)
    assert _absent(py, "torch")
    code = (
        "import snoozy_host\n"
        "torch = snoozy_host.ensure_torch(purpose='a test')\n"
        "print('imported', torch.__name__, torch.__version__)\n"
        "print(float(torch.ones(3).sum()))\n"
    )
    out = run_python(py, code, path=path)
    assert out.returncode == 0, out.stderr
    assert "snoozy-host: installing torch>=2.2" in out.stderr
    assert "(needed for a test) (this can be a large download) ..." in out.stderr
    lines = out.stdout.strip().splitlines()
    assert lines[-2].startswith("imported torch ")
    assert Version(lines[-2].split()[-1].split("+")[0]) >= Version("2.2")
    assert lines[-1] == "3.0"
    # now present: require and lazy_import return it without installing
    again = run_python(
        py,
        "import snoozy_host\n"
        "print(snoozy_host.require('torch.nn').__name__)\n"
        "print(snoozy_host.lazy_import('torch', purpose='x').__name__)\n",
        path=path,
    )
    assert again.returncode == 0, again.stderr
    assert again.stdout.split() == ["torch.nn", "torch"]
    assert "installing" not in again.stderr
