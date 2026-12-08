"""Lazy importer for Python: import optional dependencies, installing on demand.

A host package creates one `LazyImporter` and calls it from inside the functions
that need an optional library::

    from snoozy_snake import LazyImporter

    lazy = LazyImporter("mypackage")

    def read_image(path):
        Image = lazy.lazy_import("PIL.Image", extra="images", purpose="reading images")
        return Image.open(path)

The requirements installed are the ones the host declares for the extra in its
own ``pyproject.toml``, read back from the installed package metadata.
"""

from ._importer import DEFAULT_DISTRIBUTIONS, LazyImporter, default_env_var
from ._install import (
    CUDA_WHEEL_TAGS,
    TORCH_INDEX,
    RestartRequiredError,
    find_executable,
    find_nvidia_smi,
    torch_index_url,
)
from ._switch import GLOBAL_ENV_VAR, AutoinstallSetting
from ._versions import (
    imported_distributions,
    imported_modules_of,
    meets_floor,
    outdated_requirements,
)

__version__ = "0.1.0"

__all__ = [
    "CUDA_WHEEL_TAGS",
    "DEFAULT_DISTRIBUTIONS",
    "GLOBAL_ENV_VAR",
    "TORCH_INDEX",
    "AutoinstallSetting",
    "LazyImporter",
    "RestartRequiredError",
    "default_env_var",
    "find_executable",
    "find_nvidia_smi",
    "imported_distributions",
    "imported_modules_of",
    "meets_floor",
    "outdated_requirements",
    "torch_index_url",
]
