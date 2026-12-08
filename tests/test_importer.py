"""LazyImporter against a really installed host; nothing here needs the network.

Every test that could reach an installer is arranged so that it must not: the
module is declared nowhere, installation is off, or the outdated distribution
is already imported. Each one then checks that no install notice was printed.
"""

from __future__ import annotations

import importlib.metadata as metadata
import importlib.util
import json
import os
import subprocess
import sys

import pytest

from snoozy import (
    DEFAULT_DISTRIBUTIONS,
    GLOBAL_ENV_VAR,
    LazyImporter,
    RestartRequiredError,
)

MISSING = "snoozy_no_such_module_xyz"


def _nothing_printed(capsys):
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == "", captured


# --- what the host declares -----------------------------------------------------


def test_the_host_is_really_installed(host, host_site):
    dist = metadata.distribution("snoozy-host")
    assert dist.version == "1.0"
    assert os.path.samefile(dist.locate_file(""), host_site)
    assert host._lazy.distribution == "snoozy-host"
    assert repr(host._lazy) == "LazyImporter('snoozy-host')"


def test_extra_requirements_reads_metadata(host):
    assert host.extra_requirements("images") == ["pillow>=10", "tifffile>=2023.1"]
    assert host.extra_requirements("toml") == ["tomli>=2.0.1"]
    assert host.extra_requirements("gpu") == ["torch>=2.2"]
    # another extra's requirements are not mixed in, nor the core dependencies
    assert not any("requests" in r for r in host.extra_requirements("images"))
    assert not any("snoozy" in r for r in host.extra_requirements("images"))


def test_extra_requirements_unknown_extra(host):
    with pytest.raises(ValueError, match="no optional extra named 'no-such-extra'"):
        host.extra_requirements("no-such-extra")
    with pytest.raises(ValueError, match="snoozy-host declares no optional extra"):
        host.extra_requirements("")


def test_extra_requirements_leaves_out_markers_that_do_not_apply(host):
    # colorama is declared for python_version < '3' only
    assert host.extra_requirements("mixed") == ["tomli>=2.0.1"]
    # an extra with nothing for this interpreter has nothing to install
    with pytest.raises(ValueError, match="no optional extra named 'never'"):
        host.extra_requirements("never")


@pytest.mark.parametrize("spelling", ["under_score", "under-score", "Under.Score"])
def test_extra_names_are_normalized(host, spelling):
    assert host.extra_requirements(spelling) == ["idna>=3"]


def test_extra_requirements_never_contain_the_host(host):
    # all = ["snoozy-host[toml,draw]"]: replaced by those extras' requirements
    assert sorted(host.extra_requirements("all")) == ["pillow>=10.1", "tomli>=2.0.1"]
    # an extra that names itself does not recurse forever
    assert host.extra_requirements("loop") == ["tomli>=2.0.1"]
    for extra in ("all", "loop", "images", "web"):
        assert not any("snoozy" in r for r in host.extra_requirements(extra))


def test_extra_requirements_of_a_host_that_is_not_installed():
    lazy = LazyImporter("snoozy-no-such-distribution-xyz")
    with pytest.raises(metadata.PackageNotFoundError):
        lazy.extra_requirements("images")


def test_declared_requirement_reads_metadata(host):
    pil = host.declared_requirement("PIL.Image")
    print(pil)
    # pillow is declared >=10 (images) and >=10.1 (draw): both are kept
    assert pil.startswith("pillow") and ">=10.1" in pil and ">=10" in pil
    assert host.declared_requirement("tomli") == "tomli>=2.0.1"
    assert host.declared_requirement("requests.adapters") == "requests>=2.31"
    # an import name with underscores finds the hyphenated distribution
    assert host.declared_requirement("pyproject_api") == "pyproject-api>=1.6"
    # a core dependency counts as declared
    assert host.declared_requirement("snoozy") == "snoozy"
    with pytest.raises(ImportError, match="does not declare"):
        host.declared_requirement(MISSING)


def test_distribution_map_defaults_and_extension():
    assert DEFAULT_DISTRIBUTIONS["PIL"] == "pillow"
    assert DEFAULT_DISTRIBUTIONS["sklearn"] == "scikit-learn"
    assert DEFAULT_DISTRIBUTIONS["skimage"] == "scikit-image"
    # an added entry, and one that replaces a default
    lazy = LazyImporter(
        "snoozy-host",
        distribution_for_module={"tomllib_backport": "tomli", "PIL": "requests"},
    )
    assert lazy.declared_requirement("tomllib_backport.x") == "tomli>=2.0.1"
    assert lazy.declared_requirement("PIL") == "requests>=2.31"
    # the defaults themselves were not changed
    assert DEFAULT_DISTRIBUTIONS["PIL"] == "pillow"
    assert "tomllib_backport" not in DEFAULT_DISTRIBUTIONS


def test_install_command(host):
    assert host.install_command("images") == 'pip install "snoozy-host[images]"'


# --- lazy_import: present modules --------------------------------------------------


def test_lazy_import_present_module(host, capsys):
    assert host.lazy_import("json", extra="images") is json
    assert host.lazy_import("json") is json
    assert host.lazy_import("json.decoder").__name__ == "json.decoder"
    assert host.lazy_import("json", "images", "tests") is json  # positional
    _nothing_printed(capsys)


def test_a_verified_import_is_checked_once_per_process(host):
    import packaging

    host._lazy._verified.clear()
    assert host.lazy_import("packaging", requirements=["packaging>=1.0"]) is packaging
    assert ("packaging", None, ("packaging>=1.0",)) in host._lazy._verified
    assert host.lazy_import("json", extra="images") is json
    assert ("json", "images", None) in host._lazy._verified
    # the extra comes from the map when it is not passed
    assert host.lazy_import("json.decoder").__name__ == "json.decoder"
    assert ("json", None, None) in host._lazy._verified


def test_a_missing_submodule_of_a_verified_module_still_raises(host):
    assert host.lazy_import("json") is json
    with pytest.raises(ImportError, match="declares no extra"):
        host.lazy_import("json.no_such_submodule_xyz")


# --- lazy_import: missing modules, without installing --------------------------------


def test_lazy_import_disabled_message(host, capsys):
    host.set_autoinstall(False)
    with pytest.raises(ImportError) as exc:
        host.lazy_import(MISSING, extra="images", purpose="tests")
    message = str(exc.value)
    assert message == (
        f"{MISSING} is not installed (needed for tests). Install it with "
        '`pip install "snoozy-host[images]"` (automatic installation is off; '
        "snoozy_host.set_autoinstall(True) turns it on)."
    )
    assert not isinstance(exc.value, RestartRequiredError)
    captured = capsys.readouterr()
    assert captured.err == ""  # no install notice: no installer ran


def test_disabled_by_the_host_variable(host, monkeypatch, capsys):
    monkeypatch.setenv("SNOOZY_HOST_AUTO_INSTALL", "0")
    with pytest.raises(ImportError) as exc:
        host.lazy_import(MISSING, purpose="a test", extra="toml")
    assert 'pip install "snoozy-host[toml]"' in str(exc.value)
    assert "a test" in str(exc.value)
    assert "automatic installation is off" in str(exc.value)
    _nothing_printed(capsys)


def test_disabled_message_without_a_published_set_autoinstall(monkeypatch, host):
    lazy = LazyImporter("snoozy-host")
    lazy.set_autoinstall(False)
    with pytest.raises(ImportError) as exc:
        lazy.lazy_import(MISSING, extra="images")
    assert str(exc.value).endswith(
        '`pip install "snoozy-host[images]"` (automatic installation is off).'
    )


def test_disabled_by_the_global_variable_names_it(host, monkeypatch, capsys):
    monkeypatch.setenv(GLOBAL_ENV_VAR, "0")
    host.set_autoinstall(True)  # cannot turn it back on
    with pytest.raises(ImportError) as exc:
        host.lazy_import(MISSING, extra="toml", requirements=[MISSING])
    message = str(exc.value)
    assert 'pip install "snoozy-host[toml]"' in message
    assert "SNOOZY_AUTO_INSTALL=0 turns it off for every package" in message
    assert "set_autoinstall(True)" not in message
    assert "automatically failed" not in message
    _nothing_printed(capsys)
    importlib.invalidate_caches()
    assert importlib.util.find_spec(MISSING) is None


def test_set_autoinstall_off_fails_with_the_manual_command_without_an_installer(
    host, capsys
):
    """With installation off, a missing module raises at once, before the
    install branch: no notice is printed, the error is the policy one (not the
    "installing it automatically failed" one), and the module is still absent."""
    assert importlib.util.find_spec(MISSING) is None
    with (
        host.set_autoinstall(False),
        pytest.raises(
            ImportError, match=r"snoozy-host\[toml\].*set_autoinstall\(True\)"
        ) as info,
    ):
        host.lazy_import(
            MISSING, purpose="a test", extra="toml", requirements=[MISSING]
        )
    assert "automatic installation is off" in str(info.value)
    assert "automatically failed" not in str(info.value)
    _nothing_printed(capsys)
    importlib.invalidate_caches()
    assert importlib.util.find_spec(MISSING) is None


@pytest.mark.parametrize("enabled", [True, False])
def test_an_installed_module_that_fails_to_import_is_not_installed_over(
    host, capsys, tmp_path, monkeypatch, enabled
):
    """A package that is there but broken raises its own error, with installation
    on or off; nothing is installed, although the extra named would provide it."""
    name = f"snoozy_broken_module_{'on' if enabled else 'off'}"
    (tmp_path / f"{name}.py").write_text(
        'raise ImportError("numpy.core.multiarray failed to import")\n'
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    importlib.invalidate_caches()
    assert importlib.util.find_spec(name) is not None
    host.set_autoinstall(enabled)
    with pytest.raises(ImportError) as exc:
        host.lazy_import(name, extra="images", purpose="tests")
    assert str(exc.value) == "numpy.core.multiarray failed to import"
    assert type(exc.value) is ImportError
    _nothing_printed(capsys)


def test_a_module_whose_own_dependency_is_missing_counts_as_missing(
    host, capsys, tmp_path, monkeypatch
):
    """The module is there but imports something that is not: that is what an
    extra is for, so it is reported (and, with installation on, installed)."""
    name = "snoozy_module_with_missing_dependency"
    (tmp_path / f"{name}.py").write_text(f"import {MISSING}\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    importlib.invalidate_caches()
    host.set_autoinstall(False)
    with pytest.raises(ImportError, match="is not installed") as exc:
        host.lazy_import(name, extra="images")
    assert '`pip install "snoozy-host[images]"`' in str(exc.value)
    assert isinstance(exc.value.__cause__, ModuleNotFoundError)
    assert exc.value.__cause__.name == MISSING
    _nothing_printed(capsys)


def test_a_module_no_extra_provides_fails_without_installing_anything(host, capsys):
    with pytest.raises(ImportError, match="declares no extra") as exc:
        host.lazy_import(MISSING)
    assert str(exc.value) == (
        f"{MISSING} is not installed, and snoozy-host declares no extra that "
        "provides it."
    )
    with pytest.raises(ImportError, match=r"\(needed for a test\), and snoozy-host"):
        host.lazy_import(MISSING, purpose="a test")
    _nothing_printed(capsys)


def test_an_unknown_extra_fails_without_installing_anything(host, capsys):
    with pytest.raises(ImportError) as exc:
        host.lazy_import(MISSING, extra="no-such-extra")
    message = str(exc.value)
    assert f"{MISSING} is not installed" in message
    assert "no optional extra named 'no-such-extra'" in message
    _nothing_printed(capsys)
    # a present module is still returned: there is nothing to install
    assert host.lazy_import("json", extra="no-such-extra") is json


def test_a_host_without_metadata_fails_without_installing_anything(capsys):
    lazy = LazyImporter("snoozy-no-such-distribution-xyz")
    assert lazy.lazy_import("json", extra="images") is json
    with pytest.raises(ImportError) as exc:
        lazy.lazy_import(MISSING, extra="images")
    assert "PackageNotFoundError" in str(exc.value)
    _nothing_printed(capsys)


def test_the_extra_map_supplies_the_extra(host):
    host.set_autoinstall(False)
    # tifffile -> images in the host's map; it is not installed here
    if importlib.util.find_spec("tifffile") is not None:
        pytest.skip("tifffile is installed, so the missing path cannot be hit")
    with pytest.raises(ImportError) as exc:
        host.lazy_import("tifffile.tifffile", purpose="TIFF images")
    assert 'pip install "snoozy-host[images]"' in str(exc.value)
    # an explicit extra wins over the map
    with pytest.raises(ImportError) as exc:
        host.lazy_import("tifffile", extra="web")
    assert 'pip install "snoozy-host[web]"' in str(exc.value)


# --- lazy_import: an installed but too old requirement ------------------------------


def test_too_old_with_installation_off_names_versions_and_the_command(host, capsys):
    have = metadata.version("packaging")
    with host.set_autoinstall(False), pytest.raises(ImportError) as info:
        host.lazy_import(
            "packaging",
            purpose="a test",
            extra="toml",
            requirements=["packaging>=999"],
        )
    msg = str(info.value)
    assert f"packaging {have} is installed, but snoozy-host needs" in msg
    assert "packaging>=999" in msg
    assert "a test" in msg
    assert host.install_command("toml") in msg
    assert 'pip install "snoozy-host[toml]"' in msg
    assert "automatic installation is off" in msg
    assert "set_autoinstall(True)" in msg
    assert "not installed" not in msg  # it IS installed: say so
    _nothing_printed(capsys)


def test_too_old_without_an_extra_quotes_the_requirements_in_the_command(host):
    with host.set_autoinstall(False), pytest.raises(ImportError) as info:
        host.lazy_import("packaging", requirements=["packaging>=999"])
    # quoted: an unquoted `>=999` is a shell redirection
    assert '`pip install "packaging>=999"`' in str(info.value)


def test_too_old_and_not_imported_with_installation_off_asks_for_no_restart(host):
    assert "twine" not in sys.modules
    have = metadata.version("twine")
    with host.set_autoinstall(False), pytest.raises(ImportError) as info:
        host.lazy_import("twine", requirements=["twine>=999"])
    msg = str(info.value)
    assert f"twine {have} is installed" in msg
    assert "restart" not in msg.lower()  # not imported: no restart needed
    assert "twine" not in sys.modules  # and the old version was not imported


def test_too_old_and_already_imported_is_not_upgraded_in_place(host, capsys):
    """packaging is imported in this process. A running interpreter cannot swap
    an imported package, so with installation ON nothing is installed either:
    the error says so and asks for a restart."""
    import packaging

    have = metadata.version("packaging")
    host.set_autoinstall(True)
    with pytest.raises(ImportError) as info:
        host.lazy_import(
            "packaging",
            purpose="a test",
            extra="toml",
            requirements=["packaging>=999"],
        )
    msg = str(info.value)
    assert f"packaging {have} is installed" in msg and "packaging>=999" in msg
    assert "already imported" in msg
    assert "restart" in msg.lower()
    assert 'pip install "snoozy-host[toml]"' in msg
    _nothing_printed(capsys)  # no "upgrading" or "installing" notice
    assert metadata.version("packaging") == have
    assert sys.modules["packaging"] is packaging


def test_every_requirement_of_the_extra_is_checked_not_only_the_module(host):
    """A feature needs the extra's packages together: asking for one module
    reports another requirement that is too old."""
    with host.set_autoinstall(False), pytest.raises(ImportError) as info:
        host.lazy_import(
            "pytest", purpose="a test", requirements=["pytest>=1.0", "packaging>=999"]
        )
    msg = str(info.value)
    assert f"packaging {metadata.version('packaging')} is installed" in msg
    assert "pytest" not in msg.split("`")[0]  # pytest itself is fine


def test_a_too_old_result_is_never_cached(host):
    for _ in range(2):
        with (
            host.set_autoinstall(False),
            pytest.raises(ImportError, match="packaging>=999"),
        ):
            host.lazy_import("packaging", requirements=["packaging>=999"])
    assert ("packaging", None, ("packaging>=999",)) not in host._lazy._verified


def test_outdated_requirements_method(host):
    have = metadata.version("packaging")
    assert host.outdated_requirements(["packaging>=1"]) == []
    assert host.outdated_requirements(["packaging>=999"]) == [
        ("packaging>=999", "packaging", have)
    ]
    assert host.outdated_requirements() == []
    # by extra: none of these is installed here below its floor
    for extra in ("images", "toml", "web", "api", "gpu", "all"):
        assert host.outdated_requirements(extra=extra) == [], extra
    with pytest.raises(ValueError, match="no optional extra"):
        host.outdated_requirements(extra="no-such-extra")


# --- require --------------------------------------------------------------------------


def test_require_present_module(host):
    assert host.require("json") is json
    assert host.require("json", extra="images") is json
    assert host.require("json.decoder").__name__ == "json.decoder"


def test_require_disabled_message_names_extra(host):
    host.set_autoinstall(False)
    with pytest.raises(ImportError) as exc:
        host.require(MISSING, extra="web")
    assert 'pip install "snoozy-host[web]"' in str(exc.value)
    assert "automatic installation is off" in str(exc.value)


def test_require_disabled_message_names_declared_spec(host):
    host.set_autoinstall(False)
    if importlib.util.find_spec("tifffile") is not None:
        pytest.skip("tifffile is installed, so the missing path cannot be hit")
    with pytest.raises(ImportError) as exc:
        host.require("tifffile.tifffile")
    assert '`pip install "tifffile>=2023.1"`' in str(exc.value)
    assert "automatic installation is off" in str(exc.value)


def test_require_undeclared_module_is_not_installed(host, capsys):
    # installation is on, but nothing the host does not declare is installed
    assert host.autoinstall_enabled() is True
    with pytest.raises(ImportError) as exc:
        host.require(MISSING)
    assert "snoozy-host does not declare it in any extra" in str(exc.value)
    assert "installing" not in capsys.readouterr().err


@pytest.mark.parametrize("name", [".x", "", "..snoozy_host", None, 3])
def test_require_rejects_relative_names(host, name):
    with pytest.raises(ValueError, match="absolute module name"):
        host.require(name)


# --- torch ---------------------------------------------------------------------


def _torch_installed():
    return importlib.util.find_spec("torch") is not None


def test_ensure_torch_disabled_message(host, capsys):
    if _torch_installed():
        pytest.skip("torch is installed, so the missing-torch path cannot be hit")
    host.set_autoinstall(False)
    with pytest.raises(ImportError) as exc:
        host.ensure_torch()
    assert 'pip install "snoozy-host[gpu]"' in str(exc.value)
    assert "automatic installation is off" in str(exc.value)
    with pytest.raises(ImportError, match=r"torch is not installed \(needed for x\)"):
        host.ensure_torch(purpose="x")
    _nothing_printed(capsys)


def test_require_torch_goes_through_ensure_torch(host):
    if _torch_installed():
        import torch

        assert host.require("torch") is torch
        assert host.require("torch.nn") is torch.nn
        return
    host.set_autoinstall(False)
    with pytest.raises(ImportError) as exc:
        host.require("torch", extra="web")
    # ensure_torch's message, not the web extra's and not a bare torch spec
    assert 'pip install "snoozy-host[gpu]"' in str(exc.value)


def test_torch_extra_and_requirement_can_be_set(host):
    if _torch_installed():
        pytest.skip("torch is installed, so the missing-torch path cannot be hit")
    # the default: the extra the map names, the requirement the host declares
    assert host._lazy._torch_spec() == "torch>=2.2"
    assert host._lazy._torch_manual() == 'pip install "snoozy-host[gpu]"'
    chosen = LazyImporter(
        "snoozy-host", torch_extra="web", torch_requirement="torch>=2.5,<3"
    )
    assert chosen._torch_spec() == "torch>=2.5,<3"
    chosen.set_autoinstall(False)
    with pytest.raises(ImportError, match=r'pip install "snoozy-host\[web\]"'):
        chosen.ensure_torch()
    # no torch extra at all: the manual command installs the requirement
    bare = LazyImporter("snoozy-host")
    bare.set_autoinstall(False)
    with pytest.raises(ImportError, match=r'`pip install "torch>=2.2"`'):
        bare.ensure_torch()
    # a host that declares no torch: plain "torch"
    other = LazyImporter("snoozy", env_var="OTHER_HOST_AUTO_INSTALL")
    other.set_autoinstall(False)
    with pytest.raises(ImportError, match=r'`pip install "torch"`'):
        other.ensure_torch()


# --- a host-specific step built on the public API ------------------------------


def test_a_host_can_build_its_own_provisioning_step(host, capsys):
    """A provisioning step particular to one host stays in the host;
    it needs only public methods: lazy_import, autoinstall_enabled, notice and
    install_command."""
    assert host.ensure_toolbox() is json
    captured = capsys.readouterr()
    assert captured.err == "snoozy-host: provisioning the toolbox ...\n"
    assert captured.out == ""
    with host.set_autoinstall(False), pytest.raises(RuntimeError) as exc:
        host.ensure_toolbox()
    assert 'pip install "snoozy-host[toml]"' in str(exc.value)
    _nothing_printed(capsys)


def test_the_setting_reaches_a_child_process_that_would_install(host, child_env):
    """The parent has installation off; a child started with subprocess_env()
    refuses to install as well, where a child with the inherited environment
    would have tried."""
    code = (
        "import snoozy_host, sys\n"
        "try:\n"
        f"    snoozy_host.lazy_import({MISSING!r}, extra='toml')\n"
        "except ImportError as err:\n"
        "    print(err)\n"
        "print(snoozy_host.autoinstall_enabled())\n"
    )
    with host.set_autoinstall(False):
        env = host.subprocess_env(child_env)
    out = subprocess.run(
        [sys.executable, "-c", code], env=env, capture_output=True, text=True
    )
    assert out.returncode == 0, out.stderr
    assert "automatic installation is off" in out.stdout
    assert out.stdout.strip().endswith("False")
    assert "installing" not in out.stderr


def test_installation_off_names_the_command_even_without_metadata(capsys):
    # with installation off, nothing would be read from the metadata anyway
    lazy = LazyImporter("snoozy-no-such-distribution-xyz")
    with lazy.set_autoinstall(False), pytest.raises(ImportError) as exc:
        lazy.lazy_import(MISSING, extra="images", purpose="a test")
    assert str(exc.value) == (
        f"{MISSING} is not installed (needed for a test). Install it with "
        '`pip install "snoozy-no-such-distribution-xyz[images]"` '
        "(automatic installation is off)."
    )
    _nothing_printed(capsys)


def test_a_module_that_lazy_imports_from_another_thread_while_imported(
    host, tmp_path, monkeypatch
):
    """The install lock is never held across an import. Here the module being
    imported starts a thread that calls ``lazy_import`` and waits for it; were
    the lock held by the importing thread, that thread would never finish."""
    (tmp_path / "snoozy_reentrant.py").write_text(
        "import threading\n"
        "import snoozy_host\n"
        "got = []\n"
        "thread = threading.Thread(\n"
        "    target=lambda: got.append(snoozy_host.lazy_import('json', extra='toml'))\n"
        ")\n"
        "thread.start()\n"
        "thread.join(20)\n"
        "finished = not thread.is_alive()\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    host._lazy._verified.clear()
    module = host.lazy_import("snoozy_reentrant", requirements=["snoozy"])
    assert module.finished is True
    assert module.got == [json]
    sys.modules.pop("snoozy_reentrant", None)
