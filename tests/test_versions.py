"""Version floors and loaded distributions, on really installed distributions."""

from __future__ import annotations

import importlib.metadata as metadata
import json
import subprocess
import sys

import pytest

from snoozy_snake import (
    imported_distributions,
    imported_modules_of,
    meets_floor,
    outdated_requirements,
)


def test_a_satisfied_requirement_is_not_reported():
    have = metadata.version("packaging")
    assert outdated_requirements(["packaging>=1.0"]) == []
    assert outdated_requirements([f"packaging>={have}"]) == []
    assert outdated_requirements([f"packaging=={have}"]) == []
    assert outdated_requirements([]) == []
    assert outdated_requirements(None) == []


def test_a_requirement_above_the_installed_version_is_reported():
    have = metadata.version("packaging")
    assert outdated_requirements(["packaging>=999"]) == [
        ("packaging>=999", "packaging", have)
    ]
    # every requirement is checked, and only the failing ones come back
    assert outdated_requirements(["pytest>=1.0", "packaging>=999", "ruff>999"]) == [
        ("packaging>=999", "packaging", have),
        ("ruff>999", "ruff", metadata.version("ruff")),
    ]


def test_distribution_names_in_any_spelling(_host_module):
    # the check goes by the DISTRIBUTION name the requirement declares, in any
    # spelling pip accepts, with or without extras
    assert (
        outdated_requirements(
            [
                "snoozy-snake>=0.0.1",
                "snoozy_snake>=0.0.1",
                "Snoozy.Snake>=0.0.1",
                "snoozy-host[images]>=0.1",
            ]
        )
        == []
    )
    have = metadata.version("snoozy-snake")
    assert outdated_requirements(["snoozy_snake>=999"]) == [
        ("snoozy_snake>=999", "snoozy_snake", have)
    ]
    assert outdated_requirements(["snoozy-host[images]>=999"]) == [
        ("snoozy-host[images]>=999", "snoozy-host", "1.0")
    ]


def test_a_distribution_that_is_not_installed_is_not_too_old():
    # "missing" is the import's business, not the version check's
    assert outdated_requirements(["snoozy-no-such-dist-xyz>=3"]) == []


def test_an_upper_bound_or_an_unparseable_requirement_is_not_too_old():
    have = metadata.version("packaging")
    # only a FLOOR can make an installed version "too old"
    assert outdated_requirements(["packaging<0.1", f"packaging!={have}"]) == []
    assert outdated_requirements(["this is not a requirement >= 3"]) == []
    # a marker that does not apply to this interpreter
    assert outdated_requirements(['packaging>=999; python_version < "3.0"']) == []


@pytest.mark.parametrize(
    "installed, requirement, ok",
    [
        ("5.24.1", "plotly>=6.1.1", False),
        ("6.1.0", "plotly>=6.1.1", False),
        ("6.1.1", "plotly>=6.1.1", True),
        ("6.3.0", "plotly>=6.1.1", True),
        ("0.2.1", "kaleido>=1.0", False),
        ("1.0.0", "kaleido>=1.0", True),
        # a development / pre-release / local build OF the floor version is that
        # version for this purpose
        ("6.1.1.dev0", "plotly>=6.1.1", True),
        ("6.1.1rc1", "plotly>=6.1.1", True),
        ("6.1.1.dev3+g1a2b3c4", "plotly>=6.1.1", True),
        ("7.0.0a1", "plotly>=6.1.1", True),
        ("6.1.1.post1", "plotly>=6.1.1", True),
        ("6.1.0rc2", "plotly>=6.1.1", False),
        # "unknown version" placeholders carry no information: never an alarm
        ("0+unknown", "plotly>=6.1.1", True),
        ("0.0.0", "plotly>=6.1.1", True),
        ("0.0.0.dev0+g1a2b3c4", "plotly>=6.1.1", True),
        ("not-a-version", "plotly>=6.1.1", True),
        ("", "plotly>=6.1.1", True),
        # other floor-setting operators
        ("2.0", "x>2.0", False),
        ("2.1", "x>2.0", True),
        ("2.3", "x~=2.4", False),
        ("2.5", "x~=2.4", True),
        ("2.3", "x==2.4", False),
        ("2.4", "x==2.4", True),
        ("2.3", "x==2.*", True),  # no single floor to compare
        ("1.0", "x>=2.0,<3", False),
        ("9.0", "x>=2.0,<3", True),  # too NEW is not too old
        ("5.0", "x", True),
        ("5.0", "not a requirement >= 3", True),
    ],
)
def test_floor_comparison(installed, requirement, ok):
    assert meets_floor(installed, requirement) is ok


def test_imported_modules_of():
    import packaging  # noqa: F401

    assert imported_modules_of("packaging") == ["packaging"]
    assert imported_modules_of("Packaging") == ["packaging"]
    assert "twine" not in sys.modules
    assert imported_modules_of("twine") == []  # installed, not imported
    assert imported_modules_of("snoozy-no-such-dist-xyz") == []
    # pytest's distribution provides more than one top-level module
    assert {"pytest", "_pytest"} <= set(imported_modules_of("pytest"))


def test_imported_distributions_pins_only_loaded_packages():
    # A clean interpreter: packaging is imported (by snoozy-snake itself);
    # pytest and twine are installed but not imported.
    code = (
        "import json, snoozy_snake; "
        "print(json.dumps(snoozy_snake.imported_distributions()))"
    )
    out = subprocess.run(
        [sys.executable, "-I", "-c", code], capture_output=True, text=True
    )
    print(out.stdout, out.stderr)
    assert out.returncode == 0, out.stderr
    pins = json.loads(out.stdout)
    assert pins["packaging"] == metadata.version("packaging")
    assert pins["snoozy-snake"] == metadata.version("snoozy-snake")
    assert "pytest" not in pins
    assert "twine" not in pins
    assert "json" not in pins  # the standard library has no distribution


def test_imported_distributions_in_this_process():
    pins = imported_distributions()
    assert pins["pytest"] == metadata.version("pytest")
    assert pins["packaging"] == metadata.version("packaging")
    assert list(pins) == sorted(pins)
    # keys are canonical names, values are versions that can be written as pins
    assert all(name == name.lower() and "_" not in name for name in pins)
