"""Compare installed distributions with the requirements a host declares."""

from __future__ import annotations

import importlib.metadata
import sys
from collections.abc import Iterable
from inspect import getmodulename

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version


def meets_floor(installed: str, requirement: str) -> bool:
    """Whether the version ``installed`` is at or above the floor of ``requirement``.

    Only the clauses that set a floor count (``>=``, ``>``, ``~=``, and ``==``
    without a wildcard); an upper bound or an exclusion cannot make an installed
    version too old. Versions are compared by their release numbers, so a
    development, pre-release, post-release or local build of the floor version
    meets the floor. Anything that carries no usable version (a string that is
    not a version, an all-zero placeholder such as ``0+unknown``, a requirement
    that does not parse) is treated as meeting the floor.

    Parameters
    ----------
    installed : str
        The installed version, for example ``"6.1.0"``.
    requirement : str
        A requirement string, for example ``"plotly>=6.1.1"``.

    Returns
    -------
    bool
        ``False`` only when ``installed`` is certainly below the floor.

    Examples
    --------
    >>> meets_floor("5.24.1", "plotly>=6.1.1")
    False
    >>> meets_floor("6.1.1rc1", "plotly>=6.1.1")
    True
    >>> meets_floor("9.0", "plotly>=6.1.1,<7")
    True
    >>> meets_floor("0+unknown", "plotly>=6.1.1")
    True
    """
    try:
        req = Requirement(requirement)
        have = Version(Version(installed).base_version)
    except (InvalidRequirement, InvalidVersion, TypeError):
        return True
    if not any(have.release):
        return True
    for clause in req.specifier:
        if clause.version.endswith(".*"):
            continue
        try:
            floor = Version(Version(clause.version).base_version)
        except InvalidVersion:
            continue
        if clause.operator in (">=", "~=", "==") and have < floor:
            return False
        if clause.operator == ">" and have <= floor:
            return False
    return True


def outdated_requirements(
    requirements: Iterable[str] | None,
) -> list[tuple[str, str, str]]:
    """The requirements whose installed distribution is below the declared floor.

    Each requirement is looked up by the distribution name it declares
    (``scikit-image``, not the import name ``skimage``) in the installed package
    metadata. A distribution that is not installed is not "too old", and neither
    is one whose marker does not apply to this interpreter or whose version
    cannot be compared (see `meets_floor`).

    Parameters
    ----------
    requirements : iterable of str or None
        Requirement strings, for example ``["plotly>=6.1.1", "kaleido>=1.0"]``.

    Returns
    -------
    list of (str, str, str)
        ``(requirement, distribution name, installed version)`` for each
        requirement the installed version does not meet, in order.

    Examples
    --------
    >>> outdated_requirements(["packaging>=1.0"])
    []
    >>> [(req, name) for req, name, _ in outdated_requirements(["packaging>=999"])]
    [('packaging>=999', 'packaging')]
    >>> outdated_requirements(["no-such-distribution-xyz>=3"])
    []
    """
    found = []
    for requirement in requirements or ():
        try:
            req = Requirement(requirement)
            if req.marker is not None and not req.marker.evaluate():
                continue
            installed = importlib.metadata.version(req.name)
        except (InvalidRequirement, importlib.metadata.PackageNotFoundError):
            continue
        except Exception:  # metadata that cannot be read is not "too old"
            continue
        if not meets_floor(installed, requirement):
            found.append((requirement, req.name, installed))
    return found


def _top_level_names(dist: importlib.metadata.Distribution) -> set[str]:
    """Top-level importable names in the file list of ``dist``."""
    names: set[str] = set()
    for path in dist.files or ():
        top = path.parts[0] if len(path.parts) > 1 else getmodulename(path.name)
        if top and "." not in top:  # skips *.dist-info and ../bin
            names.add(top)
    return names


def imported_modules_of(dist_name: str) -> list[str]:
    """Top-level modules of the distribution ``dist_name`` that are imported.

    Parameters
    ----------
    dist_name : str
        A distribution name, in any spelling pip accepts.

    Returns
    -------
    list of str
        The sorted top-level module names the installed distribution provides
        that are in ``sys.modules``; empty if it is not installed.

    Examples
    --------
    >>> import packaging
    >>> imported_modules_of("packaging")
    ['packaging']
    >>> imported_modules_of("no-such-distribution-xyz")
    []
    """
    try:
        dist = importlib.metadata.distribution(dist_name)
    except importlib.metadata.PackageNotFoundError:
        return []
    names = set((dist.read_text("top_level.txt") or "").split())
    names |= _top_level_names(dist)
    return sorted(n for n in names if n in sys.modules)


def imported_distributions() -> dict[str, str]:
    """Installed version of each distribution that provides a loaded module.

    Keys are canonical distribution names. A top-level name in ``sys.modules``
    is mapped to its distributions with ``packages_distributions`` and, as
    Python 3.11+ does, the top-level entries of each distribution's file list.
    A version that is not PEP 440 cannot be written as a pin and is left out.

    Returns
    -------
    dict of str to str
        ``{distribution name: installed version}``, sorted by name.

    Examples
    --------
    >>> import packaging, importlib.metadata
    >>> pins = imported_distributions()
    >>> pins["packaging"] == importlib.metadata.version("packaging")
    True
    >>> "json" in pins  # the standard library has no distribution
    False
    """
    providers = {
        module: set(dists)
        for module, dists in importlib.metadata.packages_distributions().items()
    }
    # Python 3.10's packages_distributions reads only top_level.txt, which
    # wheels not built by setuptools (numpy, packaging) do not have.
    for dist in importlib.metadata.distributions():
        name = dist.metadata["Name"]
        if not name:
            continue
        for top in _top_level_names(dist):
            providers.setdefault(top, set()).add(name)
    names = {
        canonicalize_name(dist)
        for module in list(sys.modules)
        if "." not in module
        for dist in providers.get(module, ())
    }
    pins: dict[str, str] = {}
    for name in sorted(names):
        try:
            version = importlib.metadata.version(name)
            Version(version)
        except (importlib.metadata.PackageNotFoundError, InvalidVersion):
            continue
        pins[name] = version
    return pins
