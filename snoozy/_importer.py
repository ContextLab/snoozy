"""`LazyImporter`: import optional dependencies, installing them on demand."""

from __future__ import annotations

import importlib
import importlib.metadata
import importlib.util
import os
import platform
import re
import subprocess
import sys
import threading
from collections.abc import Callable, Iterable, Mapping
from types import ModuleType

from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name

from ._install import (
    RestartRequiredError,
    nvidia_smi_output,
    pip_install,
    torch_index_url,
)
from ._install import installer_command as _installer_command
from ._switch import GLOBAL_ENV_VAR, AutoinstallSetting, Switch
from ._versions import imported_modules_of
from ._versions import outdated_requirements as _outdated_requirements

#: Import names whose distribution has another name. A name not listed here is
#: looked up as itself (``sentence_transformers`` matches the distribution
#: ``sentence-transformers``: case, ``-``, ``_`` and ``.`` do not matter).
DEFAULT_DISTRIBUTIONS: dict[str, str] = {
    "PIL": "pillow",
    "sklearn": "scikit-learn",
    "skimage": "scikit-image",
    "cv2": "opencv-python",
    "yaml": "pyyaml",
    "bs4": "beautifulsoup4",
    "dateutil": "python-dateutil",
    "attr": "attrs",
    "Bio": "biopython",
    "git": "gitpython",
    "serial": "pyserial",
    "zmq": "pyzmq",
    "docx": "python-docx",
    "pptx": "python-pptx",
    "dotenv": "python-dotenv",
    "jwt": "pyjwt",
    "umap": "umap-learn",
    "chronos": "chronos-forecasting",
    "mpl_toolkits": "matplotlib",
    "pkg_resources": "setuptools",
}

# One install at a time in a process, whichever host asks. The count goes up
# after each install, so a thread that waited for the lock can tell that the
# environment changed and look again before installing anything itself.
_INSTALL_LOCK = threading.RLock()
_INSTALL_COUNT = [0]

_RESTART = " and restart Python (in a notebook, restart the kernel or runtime)"


def default_env_var(distribution: str) -> str:
    """The default opt-out environment variable for a host distribution.

    Parameters
    ----------
    distribution : str
        The host's distribution name.

    Returns
    -------
    str
        The name upper-cased, each character that is not a letter or a digit
        replaced by ``_``, followed by ``_AUTO_INSTALL``.

    Examples
    --------
    >>> default_env_var("mypackage")
    'MYPACKAGE_AUTO_INSTALL'
    >>> default_env_var("pydata-wrangler")
    'PYDATA_WRANGLER_AUTO_INSTALL'
    """
    return re.sub(r"[^A-Za-z0-9]", "_", distribution).upper() + "_AUTO_INSTALL"


def _find_spec(module: str) -> bool:
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


class LazyImporter:
    """Imports a host package's optional dependencies, installing missing ones.

    Create one per host package, at import time, and call its methods from
    inside the functions that need an optional library. What is installed is
    read from the host's installed package metadata, so the extras declared in
    the host's ``pyproject.toml`` are the single source of truth.

    Parameters
    ----------
    distribution : str
        The host's distribution name (what ``pip install`` takes), for example
        ``"mypackage"``.
    env_var : str, optional
        Environment variable that turns installation off for this host when set
        to ``0``, ``false``, ``no`` or ``off``. Defaults to the distribution
        name upper-cased, non-alphanumerics replaced by ``_``, plus
        ``_AUTO_INSTALL`` (see `default_env_var`).
    extra_for_module : mapping of str to str, optional
        Top-level import name -> the host extra that provides it. Used by
        `lazy_import` when no ``extra`` is passed.
    distribution_for_module : mapping of str to str, optional
        Top-level import name -> distribution name, for names that differ.
        Added to `DEFAULT_DISTRIBUTIONS` (``PIL`` -> ``pillow``, ``sklearn`` ->
        ``scikit-learn``, ...); an entry here replaces a default.
    prefix : str, optional
        How the host is named in notices and error messages. Defaults to
        ``distribution``.
    torch_extra : str, optional
        The host extra named in the manual command when torch is missing.
        Defaults to ``extra_for_module["torch"]`` if there is one; otherwise the
        command installs the torch requirement itself.
    torch_requirement : str, optional
        The requirement `ensure_torch` installs. Defaults to what the host's
        metadata declares for torch, or ``"torch"`` if it declares nothing.
    set_autoinstall_name : str, optional
        The dotted name under which the host publishes `set_autoinstall`, for
        example ``"mypackage.set_autoinstall"``. When given, the "automatic
        installation is off" errors add how to turn it on.

    Attributes
    ----------
    distribution : str
        The host's distribution name.
    env_var : str
        The host's opt-out environment variable.
    prefix : str
        The host's name in messages.

    Examples
    --------
    snoozy itself is used as the host here, because it is certain to be
    installed where this example runs.

    >>> from snoozy import LazyImporter
    >>> lazy = LazyImporter("snoozy", env_var="SNOOZY_EXAMPLE_AUTO_INSTALL")
    >>> lazy.lazy_import("json").__name__
    'json'
    >>> lazy.install_command("dev")
    'pip install "snoozy[dev]"'
    >>> "pytest>=8" in lazy.extra_requirements("dev")
    True
    >>> with lazy.set_autoinstall(False):
    ...     lazy.autoinstall_enabled()
    False
    """

    def __init__(
        self,
        distribution: str,
        *,
        env_var: str | None = None,
        extra_for_module: Mapping[str, str] | None = None,
        distribution_for_module: Mapping[str, str] | None = None,
        prefix: str | None = None,
        torch_extra: str | None = None,
        torch_requirement: str | None = None,
        set_autoinstall_name: str | None = None,
    ) -> None:
        if not isinstance(distribution, str) or not distribution.strip():
            raise ValueError(
                f"LazyImporter needs a distribution name, got {distribution!r}"
            )
        self.distribution = distribution
        self.env_var = env_var or default_env_var(distribution)
        self.prefix = prefix or distribution
        self._canonical = canonicalize_name(distribution)
        self._extra_for_module = dict(extra_for_module or {})
        self._distribution_for_module = {
            **DEFAULT_DISTRIBUTIONS,
            **(distribution_for_module or {}),
        }
        self._torch_extra = torch_extra or self._extra_for_module.get("torch")
        self._torch_requirement = torch_requirement
        self._set_autoinstall_name = set_autoinstall_name
        self._switch = Switch(self.env_var)
        #: (top-level module, extra, explicit requirements or None) keys whose
        #: versions were checked and whose module imported. Only a passed check
        #: is remembered.
        self._verified: set[tuple[str, str | None, tuple[str, ...] | None]] = set()

    def __repr__(self) -> str:
        return f"LazyImporter({self.distribution!r})"

    # -- the switch ------------------------------------------------------
    def set_autoinstall(self, enabled: bool = True) -> AutoinstallSetting:
        """Turn on-demand installation of optional dependencies on or off.

        Use it in two ways. Called as a statement, it changes the setting until
        the next call. Used in a ``with`` statement, it changes the setting for
        that block only.

        The setting is shared by every thread of the process. The newest call
        still in force decides: a ``with`` block removes its own setting on exit
        and leaves any other block that is still open in force, so two threads
        each inside ``with set_autoinstall(False)`` both keep installation off
        until the last of them exits. Calls are ordered by when
        ``set_autoinstall(...)`` was called, not by when a handle enters its
        block.

        The call overrides this host's environment variable in both directions.
        It cannot turn installation on while ``SNOOZY_AUTO_INSTALL`` turns
        it off (see `autoinstall_enabled`).

        Parameters
        ----------
        enabled : bool, default True
            ``True`` allows installation; ``False`` makes a missing dependency
            raise ``ImportError`` with the ``pip install`` command to run.

        Returns
        -------
        AutoinstallSetting
            The setting, usable as a context manager; ``.enabled`` is the value.

        Raises
        ------
        TypeError
            If ``enabled`` is not ``True`` or ``False``.

        Examples
        --------
        >>> from snoozy import LazyImporter
        >>> lazy = LazyImporter("snoozy", env_var="SNOOZY_EXAMPLE_AUTO_INSTALL")
        >>> lazy.set_autoinstall(False)
        set_autoinstall(False)
        >>> lazy.autoinstall_enabled()
        False
        >>> with lazy.set_autoinstall(True):
        ...     lazy.autoinstall_enabled()
        True
        >>> lazy.autoinstall_enabled()
        False
        >>> lazy.reset_autoinstall()
        """
        return AutoinstallSetting(self._switch, enabled)

    def reset_autoinstall(self) -> None:
        """Forget every `set_autoinstall` call; the environment decides again.

        Meant for test fixtures of host packages.

        Examples
        --------
        >>> from snoozy import LazyImporter
        >>> lazy = LazyImporter("snoozy", env_var="SNOOZY_EXAMPLE_AUTO_INSTALL")
        >>> _ = lazy.set_autoinstall(False)
        >>> lazy.reset_autoinstall()
        >>> lazy.autoinstall_enabled()
        True
        """
        self._switch.reset()

    def autoinstall_enabled(self) -> bool:
        """Whether missing optional dependencies may be installed right now.

        Decided in this order; the first rule that applies wins:

        1. ``SNOOZY_AUTO_INSTALL`` set to ``0``, ``false``, ``no`` or
           ``off``: installation is off for every host, and nothing below can
           turn it on.
        2. The newest `set_autoinstall` call still in force: its value.
        3. This host's environment variable (`env_var`) set to ``0``,
           ``false``, ``no`` or ``off``: off.
        4. Otherwise on.

        Both variables are read each time, so a change to ``os.environ`` takes
        effect at once. Any other value of either variable (``1``, ``true``,
        empty) means "not off"; it never forces installation on.

        Returns
        -------
        bool
            ``True`` if a missing dependency may be installed.

        Examples
        --------
        >>> from snoozy import LazyImporter
        >>> lazy = LazyImporter("snoozy", env_var="SNOOZY_EXAMPLE_AUTO_INSTALL")
        >>> lazy.autoinstall_enabled()
        True
        """
        return self._switch.enabled()

    def subprocess_env(self, env: Mapping[str, str] | None = None) -> dict[str, str]:
        """Environment for a child Python process, carrying the effective setting.

        A `set_autoinstall` call lives in this interpreter only; a child process
        starts from the environment variables. The copy returned has this
        host's variable set to ``"1"`` or ``"0"`` from `autoinstall_enabled`,
        so the child starts where the parent stands.

        Parameters
        ----------
        env : mapping, optional
            The environment to start from; defaults to ``os.environ``. It is
            not modified.

        Returns
        -------
        dict
            A copy of ``env`` with this host's variable set.

        Examples
        --------
        >>> from snoozy import LazyImporter
        >>> lazy = LazyImporter("snoozy", env_var="SNOOZY_EXAMPLE_AUTO_INSTALL")
        >>> with lazy.set_autoinstall(False):
        ...     lazy.subprocess_env({})
        {'SNOOZY_EXAMPLE_AUTO_INSTALL': '0'}
        """
        result = dict(os.environ if env is None else env)
        result[self.env_var] = "1" if self.autoinstall_enabled() else "0"
        return result

    def notice(self, text: str) -> None:
        """Print one line to standard error, prefixed with the host's name.

        Every install prints such a line first. A host can use it for notices
        of its own provisioning steps.

        Parameters
        ----------
        text : str
            The line, without the prefix.
        """
        print(f"{self.prefix}: {text}", file=sys.stderr, flush=True)

    def _off_hint(self) -> str:
        if self._switch.global_off():
            return (
                f"(automatic installation is off: {GLOBAL_ENV_VAR}="
                f"{os.environ.get(GLOBAL_ENV_VAR, '').strip()} turns it off for "
                "every package)"
            )
        if self._set_autoinstall_name:
            return (
                "(automatic installation is off; "
                f"{self._set_autoinstall_name}(True) turns it on)"
            )
        return "(automatic installation is off)"

    # -- what the host declares -------------------------------------------
    def _requires(self) -> list[str]:
        return importlib.metadata.requires(self.distribution) or []

    def _extra_requirements(self, extra: str, seen: frozenset[str]) -> list[str]:
        spellings = {extra, canonicalize_name(extra)}
        spellings |= {s.replace("-", "_") for s in spellings}
        found: list[str] = []
        for line in self._requires():
            req = Requirement(line)
            if req.marker is None or req.marker.evaluate({"extra": ""}):
                continue
            if not any(req.marker.evaluate({"extra": s}) for s in spellings):
                continue
            if canonicalize_name(req.name) == self._canonical:
                # "host[other]" inside an extra: take other's requirements, so
                # the host itself is never handed to the installer.
                for sub in sorted(req.extras):
                    key = canonicalize_name(sub)
                    if key not in seen:
                        found += self._extra_requirements(sub, seen | {key})
                continue
            req.marker = None
            found.append(str(req))
        return list(dict.fromkeys(found))

    def extra_requirements(self, extra: str) -> list[str]:
        """Requirement strings the host's metadata declares for ``extra``.

        Requirements whose environment marker does not apply to this
        interpreter are left out. A requirement on the host itself (``host[a]``
        listed inside extra ``b``) is replaced by the requirements of the extras
        it names, so the result never contains the host.

        Parameters
        ----------
        extra : str
            The name of an optional-dependency group of the host.

        Returns
        -------
        list of str
            For example ``["pillow>=10", "tifffile>=2023.1"]``.

        Raises
        ------
        ValueError
            If the host declares no such extra, or nothing in it applies here.
        importlib.metadata.PackageNotFoundError
            If the host distribution is not installed.

        Examples
        --------
        >>> from snoozy import LazyImporter
        >>> lazy = LazyImporter("snoozy")
        >>> [r for r in lazy.extra_requirements("dev") if r.startswith("pytest")]
        ['pytest>=8']
        """
        found = self._extra_requirements(extra, frozenset({canonicalize_name(extra)}))
        if not found:
            raise ValueError(
                f"{self.prefix} declares no optional extra named {extra!r}"
            )
        return found

    def declared_requirement(self, module: str) -> str:
        """Requirement the host's metadata declares for the library ``module``.

        The import name is turned into a distribution name with the
        ``distribution_for_module`` map (``PIL`` -> ``pillow``). The version
        constraints of every extra and dependency that lists the distribution
        are combined.

        Parameters
        ----------
        module : str
            An import name, for example ``"PIL.Image"``.

        Returns
        -------
        str
            For example ``"pillow>=10.1,>=10"``.

        Raises
        ------
        ImportError
            If the host does not declare the library anywhere.

        Examples
        --------
        >>> from snoozy import LazyImporter
        >>> LazyImporter("snoozy").declared_requirement("packaging.version")
        'packaging>=21'
        """
        top = module.split(".")[0]
        name = canonicalize_name(self._distribution_for_module.get(top, top))
        found = None
        spec = SpecifierSet()
        dist = importlib.metadata.distribution(self.distribution)
        extras = ["", *(dist.metadata.get_all("Provides-Extra") or [])]
        for line in dist.requires or []:
            req = Requirement(line)
            if canonicalize_name(req.name) != name:
                continue
            marker = req.marker
            if marker is not None and not any(
                marker.evaluate({"extra": extra}) for extra in extras
            ):
                continue  # declared for another interpreter or platform only
            found = req.name
            spec &= req.specifier
        if found is None:
            raise ImportError(
                f"{module} is not installed, and {self.prefix} does not declare it "
                "in any extra, so it is not installed automatically; install it "
                f"yourself, or pass the {self.prefix} extra that provides it"
            )
        return f"{found}{spec}"

    def install_command(self, extra: str) -> str:
        """The command a person runs to install (or upgrade) ``extra``.

        Parameters
        ----------
        extra : str
            The name of a host extra.

        Returns
        -------
        str
            ``pip install "<distribution>[<extra>]"``.

        Examples
        --------
        >>> from snoozy import LazyImporter
        >>> LazyImporter("mypackage").install_command("plot")
        'pip install "mypackage[plot]"'
        """
        return f'pip install "{self.distribution}[{extra}]"'

    def _manual_command(
        self, extra: str | None, requirements: Iterable[str] | None
    ) -> str | None:
        # the extra's command, or the explicit requirements quoted for a shell
        # (an unquoted ">=" is a redirection)
        if extra:
            return self.install_command(extra)
        if requirements:
            return "pip install " + " ".join(f'"{r}"' for r in requirements)
        return None

    # -- versions ----------------------------------------------------------
    def outdated_requirements(
        self, requirements: Iterable[str] | None = None, *, extra: str | None = None
    ) -> list[tuple[str, str, str]]:
        """Requirements whose installed distribution is below the declared floor.

        `lazy_import` runs this check on every requirement of the extra before
        importing, and upgrades what is too old unless one of its modules is
        already imported (a loaded package is never replaced; the call then
        raises ``ImportError`` asking for a restart).

        Parameters
        ----------
        requirements : iterable of str, optional
            Requirement strings to check.
        extra : str, optional
            Check the requirements the host declares for this extra instead.

        Returns
        -------
        list of (str, str, str)
            ``(requirement, distribution name, installed version)`` for each
            requirement that is not met. A distribution that is not installed
            is not reported.

        Examples
        --------
        >>> from snoozy import LazyImporter
        >>> lazy = LazyImporter("snoozy")
        >>> lazy.outdated_requirements(["packaging>=1"])
        []
        >>> lazy.outdated_requirements(extra="dev")
        []
        """
        if requirements is None and extra is not None:
            requirements = self.extra_requirements(extra)
        return _outdated_requirements(requirements)

    def _too_old_text(self, outdated: list[tuple[str, str, str]]) -> str:
        return "; ".join(
            f"{name} {have} is installed, but {self.prefix} needs {req}"
            for req, name, have in outdated
        )

    def _install(self, args: list[str], manual: str) -> None:
        pip_install(args, manual, self.notice, self._tmp_prefix())

    def _tmp_prefix(self) -> str:
        return re.sub(r"[^A-Za-z0-9_.-]", "_", self.prefix) + "-install-"

    def _installer(self, cwd: str) -> list[str]:
        """Command prefix that installs into this interpreter (pip, uv, ensurepip)."""
        return _installer_command(cwd, self.notice)

    def _upgrade_outdated(
        self,
        outdated: list[tuple[str, str, str]],
        requirements: list[str],
        extra: str | None,
        need: str,
    ) -> None:
        """Upgrade the distributions in ``outdated``, or raise saying what to run."""
        what = self._too_old_text(outdated) + need
        manual = self._manual_command(extra, requirements) or ""
        imported = sorted(
            {name for _req, name, _have in outdated if imported_modules_of(name)}
        )
        if not self.autoinstall_enabled():
            since = (
                f"{_RESTART}, since {', '.join(imported)} is already imported in "
                "this process"
                if imported
                else ""
            )
            raise ImportError(
                f"{what}. Upgrade with `{manual}`{since} {self._off_hint()}."
            )
        if imported:
            # An imported package cannot be replaced under a running
            # interpreter. Nothing is installed.
            raise ImportError(
                f"{what}. {', '.join(imported)} is already imported in this "
                f"Python process, so {self.prefix} did not upgrade it in place. "
                f"Run `{manual}`{_RESTART}."
            )
        self.notice(
            "upgrading "
            + ", ".join(f"{name} {have} to {req}" for req, name, have in outdated)
            + f"{need} ..."
        )
        try:
            self._install(list(requirements), manual)
        except subprocess.CalledProcessError as err:
            raise ImportError(
                f"{what}, and upgrading automatically failed "
                f"({type(err).__name__}). Run `{manual}` and try again."
            ) from err
        still = _outdated_requirements(requirements)
        if still:
            raise ImportError(
                f"{self._too_old_text(still)}{need}, and upgrading automatically "
                f"left it in place. Run `{manual}` and try again."
            )

    # -- importing -----------------------------------------------------------
    def _import_or_install(
        self,
        module: str,
        need: str,
        plan: Callable[[ImportError], tuple[list[str], str, bool]],
    ) -> ModuleType:
        """Import ``module``; if that fails, install what ``plan`` says and retry.

        Only ``ModuleNotFoundError`` counts as a failed import here: any other
        ``ImportError`` is raised unchanged, because it comes from a package
        that is installed and broken, which an install would not repair.
        ``plan`` is called with the import's error and returns the requirements
        to install, the manual command, and whether torch goes through the
        wheel-index selection; it raises ``ImportError`` when there is nothing
        to install. The lock is held for the install only, never for an import:
        a module that calls `lazy_import` while it is being imported must not
        wait on a thread that waits for that import.
        """
        while True:
            seen = _INSTALL_COUNT[0]
            try:
                return importlib.import_module(module)
            except ModuleNotFoundError as first:
                # Only a module that cannot be found is a reason to install. Any
                # other ImportError (a binary built against another library
                # version, a name that is not there) comes from a package that
                # is installed but does not import; installing would hide that,
                # so it propagates unchanged.
                requirements, manual, torch = plan(first)
                if not self.autoinstall_enabled():
                    raise ImportError(
                        f"{module} is not installed{need}. Install it with "
                        f"`{manual}` {self._off_hint()}."
                    ) from first
                with _INSTALL_LOCK:
                    if _INSTALL_COUNT[0] != seen:
                        continue  # another thread installed meanwhile: look again
                    try:
                        if torch:
                            self._install_torch(need, manual)
                            requirements = [
                                r
                                for r in requirements
                                if canonicalize_name(Requirement(r).name) != "torch"
                            ]
                        if requirements:
                            self.notice(
                                f"installing {', '.join(requirements)}{need} ..."
                            )
                            self._install(list(requirements), manual)
                    except RestartRequiredError:
                        raise
                    except (
                        subprocess.CalledProcessError,
                        ImportError,
                        ValueError,
                    ) as second:
                        raise self._failed(module, need, manual, second) from second
                    _INSTALL_COUNT[0] += 1
            try:
                return importlib.import_module(module)
            except ImportError as second:
                raise self._failed(module, need, manual, second) from second

    @staticmethod
    def _failed(module: str, need: str, manual: str, err: Exception) -> ImportError:
        return ImportError(
            f"{module} is not installed{need}, and installing it automatically "
            f"failed ({type(err).__name__}: {err}). Install it with `{manual}`."
        )

    def lazy_import(
        self,
        module: str,
        extra: str | None = None,
        purpose: str | None = None,
        requirements: Iterable[str] | None = None,
    ) -> ModuleType:
        """Import ``module``, installing or upgrading what provides it if needed.

        If the module is missing, the requirements of the host extra that
        provides it are installed into the running interpreter's environment,
        and the module is imported. If the extra is installed but one of its
        distributions is older than the host declares, that distribution is
        upgraded first, unless one of its modules is already imported.

        An install never changes a distribution that has a module loaded in
        this process, and never installs the host itself. It prints one line to
        standard error first.

        Parameters
        ----------
        module : str
            The import name, for example ``"PIL.Image"`` or ``"plotly"``.
        extra : str, optional
            The host extra to install. Defaults to the ``extra_for_module``
            entry for the top-level name.
        purpose : str, optional
            What needs the module, for the notice and the error, for example
            ``"reading images"``.
        requirements : iterable of str, optional
            Explicit requirement strings to install and check instead of the
            extra's. With ``extra`` also given, the manual command in error
            messages still names the extra.

        Returns
        -------
        module
            The imported module.

        Raises
        ------
        RestartRequiredError
            If the install would have to replace a distribution that is already
            imported. Nothing is installed. A subclass of ``ImportError``.
        ImportError
            If the module is missing and cannot be installed (installation is
            off, no extra provides it, or the installer failed), or an
            installed distribution is below its declared requirement and cannot
            be upgraded. The message names the command to run.

        Notes
        -----
        Every requirement of the extra is checked, not only the distribution
        behind ``module``. A passed check is remembered for the life of the
        process, so later calls only import. torch is installed as by
        `ensure_torch` (from the wheel index that matches the NVIDIA driver)
        unless ``requirements`` is given.

        Examples
        --------
        >>> from snoozy import LazyImporter
        >>> lazy = LazyImporter("snoozy", env_var="SNOOZY_EXAMPLE_AUTO_INSTALL")
        >>> lazy.lazy_import("json.decoder", purpose="an example").__name__
        'json.decoder'
        >>> with lazy.set_autoinstall(False):
        ...     lazy.lazy_import("no_such_module_xyz", extra="dev", purpose="a demo")
        Traceback (most recent call last):
            ...
        ImportError: no_such_module_xyz is not installed (needed for a demo). \
Install it with `pip install "snoozy[dev]"` (automatic installation is off).
        """
        top = module.split(".")[0]
        extra = extra or self._extra_for_module.get(top)
        explicit = None if requirements is None else tuple(requirements)
        key = (top, extra, explicit)
        if key in self._verified:
            try:
                return importlib.import_module(module)
            except ImportError:
                pass  # for example a missing submodule: decided below
        need = f" (needed for {purpose})" if purpose else ""
        declared: list[str] | None = None if explicit is None else list(explicit)
        problem: Exception | None = None
        if declared is None and extra is not None:
            try:
                declared = self.extra_requirements(extra)
            except (ValueError, importlib.metadata.PackageNotFoundError) as err:
                # An unknown extra, or a host with no installed metadata:
                # nothing to check an installed module against. A missing
                # module still reports this, below.
                problem = err
        if declared and _outdated_requirements(declared):
            # before the import: an upgrade is only possible while the old
            # version is not imported yet
            with _INSTALL_LOCK:
                outdated = _outdated_requirements(declared)  # another thread?
                if outdated:
                    self._upgrade_outdated(outdated, declared, extra, need)
                    _INSTALL_COUNT[0] += 1

        def plan(first: ImportError) -> tuple[list[str], str, bool]:
            if problem is not None and extra and not self.autoinstall_enabled():
                # off: the command is all there is to say
                return [], self.install_command(extra), False
            if problem is not None:
                raise ImportError(
                    f"{module} is not installed{need}, and what to install "
                    f"could not be read from the package metadata of "
                    f"{self.prefix} ({type(problem).__name__}: {problem})."
                ) from first
            if declared is None:
                raise ImportError(
                    f"{module} is not installed{need}, and {self.prefix} "
                    "declares no extra that provides it."
                ) from first
            manual = self._manual_command(extra, declared) or ""
            return declared, manual, top == "torch" and explicit is None

        imported = self._import_or_install(module, need, plan)
        self._verified.add(key)
        return imported

    def require(self, module: str, extra: str | None = None) -> ModuleType:
        """Import a library the host declares, installing it on first use.

        Meant to be published by the host (``mypackage.require``) for its users'
        own code. Only libraries the host declares are ever installed.

        Parameters
        ----------
        module : str
            An absolute module name, for example ``"matplotlib.pyplot"``.
        extra : str, optional
            The host extra to install if ``module`` is missing (as
            `lazy_import` does). By default only the library itself is
            installed, with the constraints the host's metadata declares for it
            (see `declared_requirement`). torch is always installed as by
            `ensure_torch`.

        Returns
        -------
        module
            The imported module.

        Raises
        ------
        ValueError
            If ``module`` is empty or a relative name.
        ImportError
            If the module is missing and cannot be installed: installation is
            off, the host does not declare it, or the installer failed. The
            message names the command to run.

        Examples
        --------
        >>> from snoozy import LazyImporter
        >>> lazy = LazyImporter("snoozy", env_var="SNOOZY_EXAMPLE_AUTO_INSTALL")
        >>> lazy.require("packaging.version").__name__
        'packaging.version'
        >>> lazy.require("no_such_module_xyz")
        Traceback (most recent call last):
            ...
        ImportError: no_such_module_xyz is not installed, and snoozy does \
not declare it in any extra, so it is not installed automatically; install it \
yourself, or pass the snoozy extra that provides it
        """
        if not isinstance(module, str) or not module or module.startswith("."):
            raise ValueError(f"require needs an absolute module name, got {module!r}")
        if module.split(".")[0] == "torch":
            self.ensure_torch()  # picks the wheel index that matches the driver
            return importlib.import_module(module)
        if extra is not None:
            return self.lazy_import(module, extra)

        def plan(first: ImportError) -> tuple[list[str], str, bool]:
            spec = self.declared_requirement(module)  # ImportError if undeclared
            return [spec], f'pip install "{spec}"', False

        return self._import_or_install(module, "", plan)

    # -- torch -----------------------------------------------------------------
    def _torch_spec(self) -> str:
        if self._torch_requirement:
            return self._torch_requirement
        try:
            return self.declared_requirement("torch")
        except ImportError:  # not declared, or the host has no metadata
            return "torch"

    def _torch_manual(self) -> str:
        if self._torch_extra:
            return self.install_command(self._torch_extra)
        return f'pip install "{self._torch_spec()}"'

    def _install_torch(self, need: str, manual: str) -> None:
        url = torch_index_url(nvidia_smi_output(), platform.system())
        if url is not None and url.endswith("/cpu"):
            self.notice(
                "the CUDA driver is older than the oldest supported wheels "
                "(12.6); installing CPU-only torch."
            )
        spec = self._torch_spec()
        source = f" from {url}" if url else ""
        self.notice(
            f"installing {spec}{source}{need} (this can be a large download) ..."
        )
        self._install([spec] + (["--index-url", url] if url else []), manual)

    def ensure_torch(self, purpose: str | None = None) -> ModuleType:
        """Return the torch module, installing a suitable build first if needed.

        On hosts other than macOS where ``nvidia-smi`` is found and reports a
        CUDA driver, torch is installed from the PyTorch wheel index for the
        newest supported CUDA version the driver can run, or from the CPU-only
        index when the driver is older than every supported version (see
        `torch_index_url`). Otherwise the installer's default index is used.

        Parameters
        ----------
        purpose : str, optional
            What needs torch, for the notice and the error.

        Returns
        -------
        module
            The ``torch`` module.

        Raises
        ------
        RestartRequiredError
            If the install would replace a distribution that is imported.
        ImportError
            If torch is missing and installation is off or fails.
        """
        if _find_spec("torch"):
            return importlib.import_module("torch")
        need = f" (needed for {purpose})" if purpose else ""
        manual = self._torch_manual()
        if not self.autoinstall_enabled():
            raise ImportError(
                f"torch is not installed{need}. Install it with `{manual}` "
                f"{self._off_hint()}."
            )
        try:
            with _INSTALL_LOCK:
                if not _find_spec("torch"):  # another thread may have installed it
                    self._install_torch(need, manual)
                    _INSTALL_COUNT[0] += 1
            return importlib.import_module("torch")
        except RestartRequiredError:
            raise
        except (subprocess.CalledProcessError, ImportError) as err:
            raise ImportError(
                f"torch could not be installed automatically{need} "
                f"({type(err).__name__}). Install it with `{manual}`."
            ) from err
