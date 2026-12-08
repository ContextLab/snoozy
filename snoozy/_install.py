"""Run pip or uv safely from inside a Python process."""

from __future__ import annotations

import importlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence

from ._versions import imported_distributions

#: Base URL of the PyTorch wheel indexes.
TORCH_INDEX = "https://download.pytorch.org/whl/"

#: CUDA driver version -> wheel index tag. Checked on 2026-12-08: each index
#: answers at ``TORCH_INDEX + tag + "/torch/"``.
CUDA_WHEEL_TAGS = {(13, 2): "cu132", (13, 0): "cu130", (12, 6): "cu126"}


class RestartRequiredError(ImportError):
    """The install needs another version of a package this process has loaded.

    Nothing was installed. The message names the loaded packages in the way and
    the command to run after restarting the Python process.
    """


def _under(path: str, root: str) -> bool:
    try:
        return os.path.commonpath([path, root]) == root
    except ValueError:  # different drives
        return False


def find_executable(name: str, candidates: Sequence[str] = ()) -> str | None:
    """Locate the program ``name`` on ``PATH``, never in the current directory.

    Relative and empty ``PATH`` entries are skipped, as is any entry inside the
    current working directory and any file that resolves into it. On Windows
    the extensions in ``PATHEXT`` are tried.

    Parameters
    ----------
    name : str
        The program name without an extension, for example ``"uv"``.
    candidates : sequence of str, optional
        Absolute paths to fall back on when ``PATH`` has no match.

    Returns
    -------
    str or None
        The path found, or ``None``.

    Examples
    --------
    >>> find_executable("no-such-program-xyz") is None
    True
    """
    cwd = os.path.realpath(os.getcwd())
    exts = [""]
    if sys.platform == "win32":
        pathext = os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD")
        exts = [ext for ext in pathext.split(";") if ext]
    for d in os.environ.get("PATH", "").split(os.pathsep):
        if not d or not os.path.isabs(d) or _under(os.path.realpath(d), cwd):
            continue
        for ext in exts:
            path = os.path.join(d, name + ext)
            if os.path.isfile(path) and os.access(path, os.X_OK):
                real = os.path.realpath(path)
                if os.path.isabs(real) and not _under(real, cwd):
                    return path
    return next((c for c in candidates if os.path.isfile(c)), None)


def find_nvidia_smi() -> str | None:
    """Locate ``nvidia-smi`` without ever consulting the current directory.

    Returns
    -------
    str or None
        The path on ``PATH`` or at one of the standard install locations, or
        ``None`` when there is no NVIDIA driver tool.
    """
    candidates = ["/usr/bin/nvidia-smi"]
    root = os.environ.get("SystemRoot")
    if root:
        candidates.append(os.path.join(root, "System32", "nvidia-smi.exe"))
    files = os.environ.get("ProgramFiles")
    if files:
        candidates.append(
            os.path.join(files, "NVIDIA Corporation", "NVSMI", "nvidia-smi.exe")
        )
    return find_executable("nvidia-smi", candidates)


def torch_index_url(nvidia_smi_output: str | None, system: str) -> str | None:
    """PyTorch wheel index suited to the NVIDIA driver, or None for the default.

    Parameters
    ----------
    nvidia_smi_output : str or None
        What ``nvidia-smi`` printed, or ``None`` if it is absent or failed.
    system : str
        ``platform.system()``: ``"Linux"``, ``"Windows"`` or ``"Darwin"``.

    Returns
    -------
    str or None
        The index for the newest supported CUDA version the driver can run, the
        CPU-only index when the driver is older than every supported version,
        or ``None`` (use the installer's default index) on macOS and when no
        CUDA driver is reported.

    Examples
    --------
    >>> torch_index_url("| Driver Version: 580.82  CUDA Version: 12.8 |", "Linux")
    'https://download.pytorch.org/whl/cu126'
    >>> torch_index_url("| Driver Version: 470.1  CUDA Version: 11.4 |", "Linux")
    'https://download.pytorch.org/whl/cpu'
    >>> torch_index_url(None, "Linux") is None
    True
    """
    if system == "Darwin" or not nvidia_smi_output:
        return None
    match = re.search(r"CUDA Version:\s*(\d+)\.(\d+)", nvidia_smi_output)
    if match is None:
        return None
    driver = (int(match.group(1)), int(match.group(2)))
    for version in sorted(CUDA_WHEEL_TAGS, reverse=True):
        if version <= driver:
            return TORCH_INDEX + CUDA_WHEEL_TAGS[version]
    return TORCH_INDEX + "cpu"


def nvidia_smi_output() -> str | None:
    """What ``nvidia-smi`` prints, or None if it is absent, fails or hangs."""
    exe = find_nvidia_smi()
    if not exe:
        return None
    try:
        run = subprocess.run(
            [exe],
            capture_output=True,
            text=True,
            errors="replace",
            check=False,
            timeout=10,
            stdin=subprocess.DEVNULL,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    return run.stdout if run.returncode == 0 else None


def _succeeds(cmd: list[str], cwd: str) -> bool:
    try:
        run = subprocess.run(
            cmd, capture_output=True, check=False, cwd=cwd, stdin=subprocess.DEVNULL
        )
    except OSError:
        return False
    return run.returncode == 0


def installer_command(cwd: str, notice: Callable[[str], None]) -> list[str]:
    """Command prefix that installs packages into this interpreter's environment.

    pip if it works; else uv (a bare ``uv venv`` has no pip); else pip
    bootstrapped with ensurepip. pip runs without ``-q``: its output is
    captured, and only a failed run's is shown, which then includes the
    constraint that blocked the resolution.

    Parameters
    ----------
    cwd : str
        The private directory the probes run in.
    notice : callable
        Called with one line of text when pip is not available.

    Returns
    -------
    list of str
        The command, to be followed by ``-c constraints.txt`` and requirements.

    Raises
    ------
    ImportError
        If pip is missing, uv is not on ``PATH`` and ensurepip fails.
    """
    # -I keeps a planted pip.py off sys.path; pip still reads the user's and
    # the global pip.conf (a corporate index keeps working), never the cwd.
    pip = [sys.executable, "-I", "-m", "pip"]
    if _succeeds([*pip, "--version"], cwd):
        return [*pip, "install"]
    uv = find_executable("uv")
    if uv is not None:
        notice(f"pip is not available; installing with {uv}")
        # uv reads uv.toml / pyproject.toml [tool.uv] from the cwd and every
        # parent, which could redirect the index; --no-config ignores them. It
        # also ignores the user's own uv.toml (UV_* environment variables, such
        # as UV_INDEX_URL, still apply).
        return [uv, "--no-config", "pip", "install", "-q", "--python", sys.executable]
    notice("pip is not available; bootstrapping it with ensurepip")
    if _succeeds([sys.executable, "-I", "-m", "ensurepip"], cwd) and _succeeds(
        [*pip, "--version"], cwd
    ):
        return [*pip, "install"]
    raise ImportError(
        f"no installer works for {sys.executable}: pip is missing, uv is not on "
        "PATH and ensurepip failed. Install pip (`apt-get install python3-pip` "
        "on Debian/Ubuntu, or `python -m ensurepip`) or uv, then rerun"
    )


def restart_required(changed: list[str], manual: str) -> RestartRequiredError:
    """The error for an install that would replace the loaded ``changed``."""
    return RestartRequiredError(
        f"the automatic install would replace {', '.join(changed)}, already "
        "imported in this Python process, and a loaded package cannot be replaced "
        "safely. Restart the process (in Jupyter or Colab: restart the kernel or "
        f"runtime), then run `{manual}` before importing anything else."
    )


def pip_install(
    args: list[str], manual: str, notice: Callable[[str], None], tmp_prefix: str
) -> None:
    """Install ``args`` without changing any distribution that is loaded.

    Every distribution with an imported module is pinned to its installed
    version through a constraints file, so the installer either leaves them
    alone or fails before changing anything. The installer runs in a fresh
    private directory that is removed afterwards.

    Parameters
    ----------
    args : list of str
        Requirement strings and installer options.
    manual : str
        The command a person would run instead, for the error message.
    notice : callable
        Called with one line of text when pip is not available.
    tmp_prefix : str
        Prefix of the private working directory's name.

    Raises
    ------
    RestartRequiredError
        If the failed run's output names one of the pins.
    subprocess.CalledProcessError
        If the installer fails for another reason. Its output is printed to
        standard error first.
    ImportError
        If no installer works.
    """
    pins = imported_distributions()
    # A fresh private directory as cwd: nothing in the shared temp dir is read.
    work = tempfile.mkdtemp(prefix=tmp_prefix)
    try:
        constraints = os.path.join(work, "constraints.txt")
        with open(constraints, "w", encoding="utf-8") as f:
            f.writelines(f"{name}=={version}\n" for name, version in pins.items())
        cmd = [*installer_command(work, notice), "-c", constraints, *args]
        run = subprocess.run(
            cmd,
            cwd=work,
            capture_output=True,
            text=True,
            errors="replace",
            stdin=subprocess.DEVNULL,
        )
    finally:
        shutil.rmtree(work, ignore_errors=True)
    importlib.invalidate_caches()
    if run.returncode != 0:
        output = run.stdout + run.stderr
        print(output, end="", file=sys.stderr, flush=True)
        # pip and uv both quote the constraint that blocks the resolution.
        blocked = [
            f"{name} {version}"
            for name, version in pins.items()
            if re.search(
                rf"(?<![\w.-]){re.escape(name)}=={re.escape(version)}(?![\w.+-])",
                output,
                re.IGNORECASE,
            )
        ]
        if blocked:
            raise restart_required(blocked, manual)
        raise subprocess.CalledProcessError(run.returncode, cmd, run.stdout, run.stderr)
