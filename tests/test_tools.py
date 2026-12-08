"""Locating executables and choosing the PyTorch wheel index."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from snoozy_snake import (
    CUDA_WHEEL_TAGS,
    TORCH_INDEX,
    find_executable,
    find_nvidia_smi,
    torch_index_url,
)


def smi(cuda: str) -> str:
    return (
        "| NVIDIA-SMI 580.82.07              Driver Version: 580.82.07      "
        f"CUDA Version: {cuda}     |"
    )


def test_torch_index_url_parsing():
    base = "https://download.pytorch.org/whl/"
    assert TORCH_INDEX == base
    assert torch_index_url(smi("13.2"), "Linux") == base + "cu132"
    assert torch_index_url(smi("14.1"), "Linux") == base + "cu132"
    assert torch_index_url(smi("13.0"), "Linux") == base + "cu130"
    assert torch_index_url(smi("12.8"), "Linux") == base + "cu126"
    assert torch_index_url(smi("12.6"), "Windows") == base + "cu126"
    assert torch_index_url(smi("11.8"), "Linux") == base + "cpu"
    assert torch_index_url(smi("13.2"), "Darwin") is None
    assert torch_index_url(None, "Linux") is None
    assert torch_index_url("", "Linux") is None
    assert torch_index_url("no gpu here", "Linux") is None
    assert sorted(CUDA_WHEEL_TAGS.values()) == ["cu126", "cu130", "cu132"]


def test_torch_index_url_is_silent(capsys):
    torch_index_url(smi("11.8"), "Linux")
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == ""


def _plant(directory: Path, name: str = "nvidia-smi") -> Path:
    """Put a real, runnable program called ``name`` in ``directory``."""
    directory.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        fake = directory / f"{name}.cmd"
        fake.write_text("@echo planted\r\n")
    else:
        fake = directory / name
        fake.write_text("#!/bin/sh\necho planted\n")
        fake.chmod(0o755)
    return fake


def test_find_nvidia_smi_ignores_cwd(tmp_path, monkeypatch):
    cwd = tmp_path / "cwd"
    fake = _plant(cwd)
    _plant(cwd / "subdir")
    monkeypatch.chdir(cwd)
    monkeypatch.setenv(
        "PATH", os.pathsep.join(["", ".", "subdir", str(cwd), str(cwd / "subdir")])
    )
    found = find_nvidia_smi()
    assert found is None or Path(found).resolve() != fake.resolve()
    assert found is None or "cwd" not in Path(found).parts


def test_find_nvidia_smi_finds_absolute_path_entry(tmp_path, monkeypatch):
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    good = _plant(tmp_path / "bin")
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("PATH", os.pathsep.join(["", ".", str(good.parent)]))
    found = find_nvidia_smi()
    assert found is not None
    assert Path(found).resolve() == good.resolve()
    assert os.path.isabs(found)


def test_find_executable_ignores_cwd_and_relative_entries(tmp_path, monkeypatch):
    cwd = tmp_path / "cwd"
    _plant(cwd, "snoozytool")
    _plant(cwd / "bin", "snoozytool")
    monkeypatch.chdir(cwd)
    monkeypatch.setenv(
        "PATH", os.pathsep.join(["", ".", "bin", str(cwd), str(cwd / "bin")])
    )
    assert find_executable("snoozytool") is None
    # a fallback candidate is used only when PATH has no match
    elsewhere = _plant(tmp_path / "elsewhere", "snoozytool")
    assert find_executable("snoozytool", [str(elsewhere)]) == str(elsewhere)
    assert find_executable("snoozytool", [str(tmp_path / "missing")]) is None
    good = _plant(tmp_path / "good", "snoozytool")
    monkeypatch.setenv("PATH", os.pathsep.join([".", str(good.parent)]))
    found = find_executable("snoozytool", [str(elsewhere)])
    assert found is not None and Path(found).resolve() == good.resolve()


def test_find_executable_ignores_a_link_into_the_cwd(tmp_path, monkeypatch):
    """A PATH entry outside the cwd whose file resolves into the cwd."""
    cwd = tmp_path / "cwd"
    target = _plant(cwd, "snoozytool")
    outside = tmp_path / "outside"
    outside.mkdir()
    link = outside / target.name
    try:
        link.symlink_to(target)
    except OSError:  # Windows without the privilege to create symlinks
        import pytest

        pytest.skip("cannot create a symlink here")
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("PATH", str(outside))
    assert find_executable("snoozytool") is None
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    found = find_executable("snoozytool")
    assert found is not None and Path(found) == outside / target.name


def test_find_executable_skips_files_that_are_not_executable(tmp_path, monkeypatch):
    if sys.platform == "win32":
        import pytest

        pytest.skip("Windows has no executable permission bit")
    plain = tmp_path / "bin" / "snoozytool"
    plain.parent.mkdir()
    plain.write_text("#!/bin/sh\necho hi\n")
    plain.chmod(0o644)
    monkeypatch.chdir(tmp_path / "bin")
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    assert find_executable("snoozytool") is None
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    assert find_executable("snoozytool") is None  # still not executable
    plain.chmod(0o755)
    assert find_executable("snoozytool") == str(plain)
