"""The on/off switch for automatic installation.

One `Switch` belongs to each `LazyImporter`. It records the `set_autoinstall`
calls that are in force and answers "may this host install right now?".
"""

from __future__ import annotations

import bisect
import functools
import os
import threading
import weakref
from collections.abc import Mapping
from types import TracebackType

#: Environment variable that turns installation off for every host package.
GLOBAL_ENV_VAR = "SNOOZY_SNAKE_AUTO_INSTALL"

#: Values (case-insensitive, surrounding space ignored) that mean "off".
OFF_VALUES = ("0", "false", "no", "off")


def env_is_off(name: str, env: Mapping[str, str] | None = None) -> bool:
    """Whether the environment variable ``name`` is set to an "off" value.

    Parameters
    ----------
    name : str
        The variable to read.
    env : mapping, optional
        The environment to read it from; defaults to ``os.environ``.

    Returns
    -------
    bool
        ``True`` for ``0``, ``false``, ``no`` or ``off`` in any letter case;
        ``False`` for anything else, including an unset or empty variable.

    Examples
    --------
    >>> env_is_off("X_AUTO_INSTALL", {"X_AUTO_INSTALL": " No "})
    True
    >>> env_is_off("X_AUTO_INSTALL", {"X_AUTO_INSTALL": "1"})
    False
    >>> env_is_off("X_AUTO_INSTALL", {})
    False
    """
    source = os.environ if env is None else env
    return source.get(name, "1").strip().lower() in OFF_VALUES


class _Scope:
    """One live handle: its value, call order, and whether a block holds it."""

    __slots__ = ("enabled", "seq", "entered", "finished", "ref")

    def __init__(self, enabled: bool, seq: int) -> None:
        self.enabled = enabled
        self.seq = seq
        self.entered = False
        self.finished = False  # its block has exited: it was never a direct call
        self.ref: weakref.ref[AutoinstallSetting] | None = None


class Switch:
    """The `set_autoinstall` calls in force for one host, and the env variables.

    The newest call still in force decides. A call used as a statement stays in
    force until the next call (its value becomes the *baseline* when its handle
    is garbage-collected); a call used in a ``with`` statement is in force until
    its block exits, and removes only itself. Calls are ordered by when
    ``set_autoinstall(...)`` was called, not by when a handle enters its block.
    All state is guarded by one re-entrant lock.
    """

    def __init__(self, env_var: str) -> None:
        self.env_var = env_var
        self._lock = threading.RLock()
        # live handles, oldest call first
        self._scopes: list[_Scope] = []
        # [value of the newest direct call or None, its sequence number]
        self._base_enabled: bool | None = None
        self._base_seq = -1
        self._seq = 0

    # -- reading ---------------------------------------------------------
    def override(self) -> bool | None:
        """The value the newest `set_autoinstall` call in force set, or None."""
        with self._lock:
            top = self._scopes[-1] if self._scopes else None

            if top is not None and top.seq > self._base_seq:
                return top.enabled
            return self._base_enabled

    def global_off(self) -> bool:
        """Whether ``SNOOZY_SNAKE_AUTO_INSTALL`` turns every host off."""
        return env_is_off(GLOBAL_ENV_VAR)

    def enabled(self) -> bool:
        """Whether installation is allowed (see `LazyImporter.autoinstall_enabled`)."""
        if self.global_off():
            return False
        override = self.override()
        if override is not None:
            return override
        return not env_is_off(self.env_var)

    # -- writing ---------------------------------------------------------
    def reset(self) -> None:
        """Forget every call; the environment variables decide again."""
        with self._lock:
            for scope in self._scopes:
                scope.finished = True  # a dying handle must not become baseline
                scope.entered = False
            del self._scopes[:]
            self._base_enabled, self._base_seq = None, self._seq

    def _register(self, handle: AutoinstallSetting, enabled: bool) -> _Scope:
        with self._lock:
            self._seq += 1
            scope = _Scope(enabled, self._seq)
            # The callback is a bound method of this object, so it needs no
            # module global when a surviving handle dies at interpreter exit.
            scope.ref = weakref.ref(handle, functools.partial(self._died, scope))
            self._scopes.append(scope)
            return scope

    def _remove(self, scope: _Scope) -> None:
        for i in range(len(self._scopes) - 1, -1, -1):
            if self._scopes[i] is scope:
                del self._scopes[i]
                return

    def _died(self, scope: _Scope, _ref: object = None) -> None:
        """Weakref callback: the handle of ``scope`` was garbage-collected.

        A block holds its handle, so a handle that dies outside a block was a
        direct call: the newest direct call's value becomes the baseline.
        """
        try:
            with self._lock:
                if scope.finished or scope.entered:
                    return
                if scope.seq > self._base_seq:
                    self._base_enabled, self._base_seq = scope.enabled, scope.seq
                self._remove(scope)
        except Exception:  # interpreter shutdown: there is no setting to keep
            return

    def _enter(self, scope: _Scope) -> None:
        with self._lock:
            if scope.finished:  # re-entered after an exit
                scope.finished = False
                if scope not in self._scopes:
                    # back in call order: entering is not a new call
                    bisect.insort(self._scopes, scope, key=lambda s: s.seq)
            scope.entered = True

    def _exit(self, scope: _Scope) -> None:
        with self._lock:
            scope.entered = False
            scope.finished = True
            self._remove(scope)


class AutoinstallSetting:
    """What ``set_autoinstall`` returns: the setting, usable as a context manager.

    Created by `LazyImporter.set_autoinstall`; not meant to be constructed
    directly.

    Attributes
    ----------
    enabled : bool
        The value that was set.
    """

    def __init__(self, switch: Switch, enabled: bool = True) -> None:
        if not isinstance(enabled, bool):
            raise TypeError(f"set_autoinstall expects True or False, got {enabled!r}")
        self.enabled = enabled
        self._switch = switch
        self._scope = switch._register(self, enabled)

    def __enter__(self) -> AutoinstallSetting:
        self._switch._enter(self._scope)
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._switch._exit(self._scope)

    def __repr__(self) -> str:
        return f"set_autoinstall({self.enabled})"
