# snoozy
Lazy importer for Python! 🐍💤

snoozy lets a Python package import its optional dependencies at the
moment they are needed, and install them first if they are missing. The package
that uses it (the *host*) declares its optional dependencies as extras in its
own `pyproject.toml`, as usual; snoozy reads them back from the host's
installed metadata, so there is no second list of requirements to keep in step.

It works in any Python process (scripts, tests, notebooks). Its only runtime
dependency is [`packaging`](https://pypi.org/project/packaging/). It needs
Python 3.10 or later.

## Installing

```bash
pip install snoozy
```

## Quickstart for a host package

Say the host is distributed as `mypackage` and declares these extras:

```toml
[project]
name = "mypackage"
dependencies = ["snoozy"]

[project.optional-dependencies]
images = ["pillow>=10", "tifffile>=2023.1"]
plot = ["matplotlib>=3.7"]
```

Create one `LazyImporter` for the host, in a module of its own:

```python
# mypackage/_lazy.py
from snoozy import LazyImporter

_lazy = LazyImporter("mypackage", set_autoinstall_name="mypackage.set_autoinstall")
lazy_import = _lazy.lazy_import
require = _lazy.require
set_autoinstall = _lazy.set_autoinstall
```

and call it inside the functions that need an optional library:

```python
# mypackage/io.py
from ._lazy import lazy_import


def read_image(path):
    Image = lazy_import("PIL.Image", extra="images", purpose="reading images")
    return Image.open(path)
```

If pillow is installed, `lazy_import` returns `PIL.Image`. If it is not, it
prints one line to standard error,

```
mypackage: installing pillow>=10, tifffile>=2023.1 (needed for reading images) ...
```

installs the requirements of the `images` extra into the environment of the
running interpreter, and then returns the module. If installation is switched
off, it raises `ImportError` with the command to run:

```
PIL.Image is not installed (needed for reading images). Install it with `pip install "mypackage[images]"` (automatic installation is off; mypackage.set_autoinstall(True) turns it on).
```

## The `LazyImporter` object

```python
LazyImporter(
    distribution,                  # the host's distribution name, e.g. "mypackage"
    *,
    env_var=None,                  # default: "<DISTRIBUTION>_AUTO_INSTALL"
    extra_for_module=None,         # {"plotly": "interactive", ...}
    distribution_for_module=None,  # {"PIL": "pillow", ...}, added to the defaults
    prefix=None,                   # name in notices and errors; default: distribution
    torch_extra=None,              # extra named when torch is missing
    torch_requirement=None,        # default: what the host declares, else "torch"
    set_autoinstall_name=None,     # e.g. "mypackage.set_autoinstall", for error messages
)
```

The default environment variable is the distribution name in upper case, with
every character that is not a letter or a digit replaced by `_`, followed by
`_AUTO_INSTALL` (`pydata-wrangler` gives `PYDATA_WRANGLER_AUTO_INSTALL`).

`distribution_for_module` maps an import name to a distribution name where the
two differ. The defaults (`snoozy.DEFAULT_DISTRIBUTIONS`) include `PIL` →
`pillow`, `sklearn` → `scikit-learn`, `skimage` → `scikit-image`, `cv2` →
`opencv-python` and `yaml` → `pyyaml`. A name that is not in the map is looked
up as itself; case, `-`, `_` and `.` do not matter, so `sentence_transformers`
finds `sentence-transformers`.

| Method | What it does |
|-|-|
| `lazy_import(module, extra=None, purpose=None, requirements=None)` | Import `module`; if it is missing, install the requirements of `extra` (default: the `extra_for_module` entry for the top-level name), or the explicit `requirements`. Before importing, check the installed distributions of the extra against their declared floors and upgrade one that is too old, unless it is already imported. |
| `require(module, extra=None)` | The same for a host's users. With `extra`, as `lazy_import`. Without, only the library itself is installed, with the constraints the host declares for it. A library the host does not declare is never installed. |
| `set_autoinstall(enabled=True)` | Turn installation on or off, as a plain call or as a context manager. |
| `autoinstall_enabled()` | Whether an install may happen now. |
| `reset_autoinstall()` | Forget every `set_autoinstall` call (for test fixtures). |
| `subprocess_env(env=None)` | A copy of the environment with the host's variable set to the effective setting, for a child Python process. |
| `extra_requirements(extra)` | The requirement strings the host's metadata declares for `extra`. |
| `declared_requirement(module)` | The requirement the host declares for one library, combining every extra that lists it. |
| `install_command(extra)` | `pip install "host[extra]"`, for messages. |
| `outdated_requirements(requirements=None, *, extra=None)` | `(requirement, distribution, installed version)` for each requirement whose installed distribution is below its floor. |
| `ensure_torch(purpose=None)` | Return `torch`, installing a build that matches the NVIDIA driver first if needed. |
| `notice(text)` | Print `host: text` to standard error. |

The module also exports the pieces that do not depend on a host:
`outdated_requirements`, `meets_floor`, `imported_distributions`,
`imported_modules_of`, `find_executable`, `find_nvidia_smi`, `torch_index_url`,
`default_env_var`, and the exception `RestartRequiredError` (a subclass of
`ImportError`).

## Turning installation off

There are three switches. `autoinstall_enabled()` applies them in this order,
and the first rule that applies wins:

1. The environment variable `SNOOZY_AUTO_INSTALL` set to `0`, `false`,
   `no` or `off` (in any letter case): installation is off for every host
   package. Neither the host's variable nor `set_autoinstall(True)` turns it
   back on.
2. The newest `set_autoinstall(...)` call still in force for the host: its
   value. It overrides the host's variable in both directions.
3. The host's environment variable (for example `MYPACKAGE_AUTO_INSTALL`) set to
   `0`, `false`, `no` or `off`: off for that host.
4. Otherwise installation is on.

Any other value of either variable (`1`, `true`, empty, unset) means "not off".
It never forces installation on: `SNOOZY_AUTO_INSTALL=1` does not override
a host variable or a `set_autoinstall(False)` call. The variables are read each
time, not once at import.

`set_autoinstall` can be used in two ways:

```python
import mypackage

mypackage.set_autoinstall(False)  # until the next call

with mypackage.set_autoinstall(False):  # for this block only
    ...
```

The setting belongs to the process and is shared by its threads. The newest call
still in force decides; a `with` block removes only its own setting when it
exits, so two threads that are each inside `with set_autoinstall(False)` keep
installation off until the last of them leaves. `set_autoinstall` raises
`TypeError` for anything but `True` or `False`.

A child process does not see a `set_autoinstall` call. Start it with
`subprocess_env()` to carry the effective setting over:

```python
subprocess.run([sys.executable, "worker.py"], env=_lazy.subprocess_env())
```

## Safety properties

- **Only what the host declares is installed.** Requirements come from the
  host's installed metadata. `require("somelib")` raises `ImportError` for a
  library the host declares nowhere. (`lazy_import(..., requirements=[...])`
  installs the requirements the host's code passes.)
- **A package that is installed but does not import is left alone.** Only a
  module that cannot be found (`ModuleNotFoundError`) leads to an install. Any
  other `ImportError`, such as a binary built against another version of a
  library, is raised unchanged.
- **The host itself is never installed.** The installer is given the extra's
  requirement strings, not `host[extra]`, so a development or branch install of
  the host is not replaced by a release. An extra that refers to the host
  (`all = ["host[a,b]"]`) is expanded to the requirements of those extras.
- **A loaded package is never replaced.** Every installed distribution that has
  a module imported in the running process is pinned to its current version in
  a [constraints file](https://pip.pypa.io/en/stable/user_guide/#constraints-files)
  passed to the installer. The installer then either finds versions of the new
  packages that work with the loaded ones, or fails before changing anything.
  In the second case `lazy_import` raises `RestartRequiredError`, which names
  the loaded package in the way and the command to run after restarting the
  process (or the notebook kernel).
- **An outdated extra is upgraded only while that is safe.** If an installed
  distribution of the extra is below the floor the host declares, it is upgraded
  when none of its modules is imported yet. If one is, nothing is installed and
  the `ImportError` gives the installed version, the requirement, the command,
  and asks for a restart.
- **Installer selection.** `python -m pip` if pip works; otherwise
  [`uv`](https://docs.astral.sh/uv/) `pip install --python <interpreter>` if
  `uv` is on `PATH` (a bare `uv venv` has no pip); otherwise pip bootstrapped
  with [`ensurepip`](https://docs.python.org/3/library/ensurepip.html). If none
  works, the `ImportError` says so.
- **Nothing is read from the current directory.** The installer runs in a fresh
  private temporary directory that is removed afterwards. pip runs as
  `python -I -m pip`, so a `pip.py` in the caller's directory is not imported;
  pip still reads the user's and the global `pip.conf`. uv runs with
  `--no-config`, because it would otherwise read `uv.toml` and `pyproject.toml`
  from its working directory and every parent. This also skips the user's own
  `uv.toml`; `UV_*` environment variables such as `UV_INDEX_URL` still apply.
- **Executables are never resolved from the current directory.** `uv` and
  `nvidia-smi` are looked up on `PATH` with relative entries, empty entries and
  entries inside the current directory skipped, and a file that resolves into
  the current directory is not used.
- **One install at a time.** Installs are serialized within a process.

## torch

`ensure_torch()` returns `torch`, and installs it when it is missing. On hosts
other than macOS where `nvidia-smi` is found and reports a CUDA driver, it
installs from the PyTorch wheel index for the newest supported CUDA version the
driver can run (`cu132`, `cu130` or `cu126` under
`https://download.pytorch.org/whl/`), or from the CPU-only index when the driver
is older than 12.6. Without an NVIDIA driver, and on macOS, the installer's
default index is used. `require("torch")` and `lazy_import("torch")` install
torch the same way.

## Host-specific steps

Provisioning that is particular to one host stays in the host and can be built
from the public methods. For example, a step that downloads a browser for static
image export could look like this (`can_render` and `download_browser` are the
host's own functions):

```python
def ensure_browser():
    lazy_import("kaleido", purpose="static image export")
    if can_render():
        return
    if not _lazy.autoinstall_enabled():
        raise RuntimeError(
            f"no browser found; run `{_lazy.install_command('interactive')}` "
            "and download one yourself"
        )
    _lazy.notice("downloading a browser for static image export ...")
    download_browser()
```

## Development

```bash
pip install -e ".[dev]"
pytest                   # fast tests and doctests; no network
pytest -m "not slow"     # adds the tests that install real packages into fresh venvs
pytest -m "slow or not slow"   # everything, including a real torch install
```

The tests use no mocks. Those that need a host package write a small real one
to disk (`tests/helpers.py`), build it, and install it; the `network` tests do
that in fresh virtual environments and run real pip and uv installs there.

## License

MIT; see [LICENSE](LICENSE).
