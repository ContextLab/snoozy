"""The on/off switch: environment variables, set_autoinstall, child processes."""

from __future__ import annotations

import gc
import os
import subprocess
import sys
import threading
import weakref

import pytest

from snoozy_snake import GLOBAL_ENV_VAR, AutoinstallSetting, LazyImporter
from snoozy_snake._importer import default_env_var

HOST_VAR = "SNOOZY_HOST_AUTO_INSTALL"


# --- names ------------------------------------------------------------------


@pytest.mark.parametrize(
    "distribution, expected",
    [
        ("htfa", "HTFA_AUTO_INSTALL"),
        ("hypertools", "HYPERTOOLS_AUTO_INSTALL"),
        ("pydata-wrangler", "PYDATA_WRANGLER_AUTO_INSTALL"),
        ("scikit_learn", "SCIKIT_LEARN_AUTO_INSTALL"),
        ("Zope.Interface", "ZOPE_INTERFACE_AUTO_INSTALL"),
        ("a-b.c_d2", "A_B_C_D2_AUTO_INSTALL"),
    ],
)
def test_default_env_var(distribution, expected):
    assert default_env_var(distribution) == expected
    assert LazyImporter(distribution).env_var == expected


def test_env_var_and_prefix_can_be_set(monkeypatch):
    lazy = LazyImporter("snoozy-host", env_var="MY_SWITCH", prefix="MyHost")
    assert lazy.env_var == "MY_SWITCH" and lazy.prefix == "MyHost"
    assert lazy.autoinstall_enabled() is True
    monkeypatch.setenv("MY_SWITCH", "0")
    assert lazy.autoinstall_enabled() is False
    # the default variable name is not consulted once another is chosen
    monkeypatch.delenv("MY_SWITCH")
    monkeypatch.setenv(HOST_VAR, "0")
    assert lazy.autoinstall_enabled() is True


def test_global_variable_name():
    assert GLOBAL_ENV_VAR == "SNOOZY_SNAKE_AUTO_INSTALL"


@pytest.mark.parametrize("bad", ["", "   ", None, 3])
def test_distribution_name_is_required(bad):
    with pytest.raises(ValueError, match="distribution name"):
        LazyImporter(bad)


# --- the host's environment variable -----------------------------------------


@pytest.mark.parametrize("value", ["0", "false", "no", "off", "FALSE", "No", " 0 "])
def test_host_env_var_disables(host, monkeypatch, value):
    monkeypatch.setenv(HOST_VAR, value)
    assert host.autoinstall_enabled() is False


@pytest.mark.parametrize("value", ["1", "true", "yes", "on", "", "2"])
def test_host_env_var_enabled(host, monkeypatch, value):
    monkeypatch.setenv(HOST_VAR, value)
    assert host.autoinstall_enabled() is True


def test_autoinstall_default_on(host):
    assert host.autoinstall_enabled() is True


def test_env_var_is_read_each_time(host, monkeypatch):
    assert host.autoinstall_enabled() is True
    monkeypatch.setenv(HOST_VAR, "0")
    assert host.autoinstall_enabled() is False
    monkeypatch.setenv(HOST_VAR, "1")
    assert host.autoinstall_enabled() is True


def test_set_autoinstall_overrides_host_env_var(host, monkeypatch):
    monkeypatch.setenv(HOST_VAR, "0")
    host.set_autoinstall(True)
    assert host.autoinstall_enabled() is True
    host.set_autoinstall(False)
    assert host.autoinstall_enabled() is False
    monkeypatch.setenv(HOST_VAR, "1")
    assert host.autoinstall_enabled() is False


# --- the switch for every host: SNOOZY_SNAKE_AUTO_INSTALL ----------------------

OFF = ["0", "false", "no", "off", "False", "NO"]


@pytest.mark.parametrize("value", OFF)
def test_global_off_turns_every_host_off(host, monkeypatch, value):
    other = LazyImporter("snoozy-snake", env_var="OTHER_HOST_AUTO_INSTALL")
    assert host.autoinstall_enabled() and other.autoinstall_enabled()
    monkeypatch.setenv(GLOBAL_ENV_VAR, value)
    assert host.autoinstall_enabled() is False
    assert other.autoinstall_enabled() is False


@pytest.mark.parametrize("value", OFF)
def test_global_off_cannot_be_overridden_by_the_host_variable(host, monkeypatch, value):
    monkeypatch.setenv(GLOBAL_ENV_VAR, value)
    for on in ("1", "true", "yes", "on"):
        monkeypatch.setenv(HOST_VAR, on)
        assert host.autoinstall_enabled() is False


@pytest.mark.parametrize("value", OFF)
def test_global_off_cannot_be_overridden_by_set_autoinstall(host, monkeypatch, value):
    monkeypatch.setenv(GLOBAL_ENV_VAR, value)
    host.set_autoinstall(True)
    assert host.autoinstall_enabled() is False
    with host.set_autoinstall(True):
        assert host.autoinstall_enabled() is False
    # the call is remembered: it applies once the variable no longer says off
    monkeypatch.delenv(GLOBAL_ENV_VAR)
    assert host.autoinstall_enabled() is True


@pytest.mark.parametrize("value", ["1", "true", "yes", "on", ""])
def test_global_on_never_forces_installation_on(host, monkeypatch, value):
    monkeypatch.setenv(GLOBAL_ENV_VAR, value)
    assert host.autoinstall_enabled() is True
    monkeypatch.setenv(HOST_VAR, "0")
    assert host.autoinstall_enabled() is False  # the host variable turns it off
    monkeypatch.delenv(HOST_VAR)
    host.set_autoinstall(False)
    assert host.autoinstall_enabled() is False  # and so does the call


@pytest.mark.parametrize(
    "global_value, call, host_value, expected",
    [
        # rule 1: the global variable says off -> off, whatever else is set
        ("0", None, None, False),
        ("0", True, None, False),
        ("0", None, "1", False),
        ("0", True, "1", False),
        ("0", False, "1", False),
        # rule 2: the newest set_autoinstall call
        (None, True, "0", True),
        (None, False, "1", False),
        (None, True, None, True),
        (None, False, None, False),
        ("1", True, "0", True),
        ("1", False, "1", False),
        # rule 3: the host variable
        (None, None, "0", False),
        ("1", None, "0", False),
        (None, None, "1", True),
        # rule 4: on
        (None, None, None, True),
        ("1", None, None, True),
    ],
)
def test_precedence_table(host, monkeypatch, global_value, call, host_value, expected):
    if global_value is not None:
        monkeypatch.setenv(GLOBAL_ENV_VAR, global_value)
    if host_value is not None:
        monkeypatch.setenv(HOST_VAR, host_value)
    if call is not None:
        host.set_autoinstall(call)
    assert host.autoinstall_enabled() is expected
    # a child process started with subprocess_env() stands where this one does
    assert host.subprocess_env()[HOST_VAR] == ("1" if expected else "0")


def test_two_hosts_have_independent_switches(host, monkeypatch):
    other = LazyImporter("snoozy-snake", env_var="OTHER_HOST_AUTO_INSTALL")
    host.set_autoinstall(False)
    assert host.autoinstall_enabled() is False
    assert other.autoinstall_enabled() is True
    monkeypatch.setenv("OTHER_HOST_AUTO_INSTALL", "0")
    host.set_autoinstall(True)
    assert host.autoinstall_enabled() is True
    assert other.autoinstall_enabled() is False


# --- set_autoinstall: plain call and context manager ---------------------------


def test_set_autoinstall_plain_call_and_context_manager(host):
    assert host.autoinstall_enabled() is True  # the default
    handle = host.set_autoinstall(False)  # called directly
    assert isinstance(handle, AutoinstallSetting)
    assert handle.enabled is False and repr(handle) == "set_autoinstall(False)"
    assert host.autoinstall_enabled() is False
    with host.set_autoinstall(True) as inner:  # context manager
        assert inner.enabled is True
        assert host.autoinstall_enabled() is True
    assert host.autoinstall_enabled() is False  # restored
    host.set_autoinstall()  # default: on
    assert host.autoinstall_enabled() is True


def test_set_autoinstall_context_overrides_the_environment_variable(host, monkeypatch):
    monkeypatch.setenv(HOST_VAR, "0")
    assert host.autoinstall_enabled() is False  # env sets the start
    with host.set_autoinstall(True):
        assert host.autoinstall_enabled() is True  # the call wins
    assert host.autoinstall_enabled() is False


def test_set_autoinstall_rejects_non_booleans(host):
    for bad in (1, 0, "off", None):
        with pytest.raises(TypeError, match="True or False"):
            host.set_autoinstall(bad)
    assert host.autoinstall_enabled() is True  # nothing changed


def test_context_restores_on_exception(host):
    with pytest.raises(RuntimeError), host.set_autoinstall(False):
        assert host.autoinstall_enabled() is False
        raise RuntimeError("boom")
    assert host.autoinstall_enabled() is True


def test_reset_autoinstall_forgets_every_call(host, monkeypatch):
    kept = host.set_autoinstall(False)
    host.set_autoinstall(False)
    block = host.set_autoinstall(False)
    block.__enter__()
    host._lazy.reset_autoinstall()
    assert host.autoinstall_enabled() is True
    monkeypatch.setenv(HOST_VAR, "0")
    assert host.autoinstall_enabled() is False
    monkeypatch.delenv(HOST_VAR)
    # handles from before the reset no longer count, alive, exited or collected
    block.__exit__(None, None, None)
    del kept, block
    gc.collect()
    assert host.autoinstall_enabled() is True
    assert host._lazy._switch._scopes == []


def test_exiting_an_older_context_leaves_the_newer_one_in_force(host):
    """Two ``with`` blocks open at once: closing the older one must not restore
    the value saved before either. A block only removes its own setting."""
    a = host.set_autoinstall(False)
    a.__enter__()
    b = host.set_autoinstall(False)
    b.__enter__()
    a.__exit__(None, None, None)  # older block exits first
    assert host.autoinstall_enabled() is False  # b still in force
    b.__exit__(None, None, None)
    assert host.autoinstall_enabled() is True  # back to the start
    # a direct call underneath a block is what the block restores to
    host.set_autoinstall(False)
    with host.set_autoinstall(True):
        assert host.autoinstall_enabled() is True
    assert host.autoinstall_enabled() is False


def test_overlapping_contexts_across_threads_keep_installation_off(host):
    """Thread A enters OFF, thread B enters OFF, A exits, B checks (still OFF),
    B exits, the main thread checks (back to ON). Made deterministic with
    events."""
    seen = {}
    a_in, b_in, a_out = threading.Event(), threading.Event(), threading.Event()

    def a():
        with host.set_autoinstall(False):
            a_in.set()
            seen["a_saw_b"] = b_in.wait(10)
        a_out.set()

    def b():
        seen["b_saw_a"] = a_in.wait(10)
        with host.set_autoinstall(False):
            b_in.set()
            seen["b_saw_a_exit"] = a_out.wait(10)
            seen["inside_b_after_a_exit"] = host.autoinstall_enabled()

    ta, tb = threading.Thread(target=a), threading.Thread(target=b)
    ta.start()
    tb.start()
    ta.join(10)
    tb.join(10)
    assert not ta.is_alive() and not tb.is_alive()
    assert seen == {
        "b_saw_a": True,
        "a_saw_b": True,
        "b_saw_a_exit": True,
        "inside_b_after_a_exit": False,
    }
    assert host.autoinstall_enabled() is True


def test_superseded_direct_calls_are_not_retained(host):
    """A direct call that a later call supersedes keeps only its value."""
    first = host.set_autoinstall(False)
    ref = weakref.ref(first)
    del first
    for i in range(10_000):
        host.set_autoinstall(bool(i % 2))
    gc.collect()
    assert ref() is None  # not retained
    assert len(host._lazy._switch._scopes) == 0  # nothing kept
    assert host.autoinstall_enabled() is True  # the last call
    # the value a block supersedes comes back when the block exits
    host.set_autoinstall(False)
    with host.set_autoinstall(True):
        assert host.autoinstall_enabled() is True
    assert host.autoinstall_enabled() is False
    assert len(host._lazy._switch._scopes) == 0


def test_a_constructed_but_not_yet_entered_context_survives_another_thread(host):
    """Thread A constructs ``set_autoinstall(True)`` and only then enters it;
    between the two, thread B constructs and enters ``set_autoinstall(False)``.
    A live handle is never folded away as a superseded direct call."""
    host.set_autoinstall(False)
    created, b_entered, a_exited = (threading.Event() for _ in range(3))
    seen = {}

    def a():
        handle = host.set_autoinstall(True)  # constructed ...
        created.set()
        seen["a_wait"] = b_entered.wait(10)
        with handle:  # ... entered later
            seen["a_inside_after_b_enter"] = host.autoinstall_enabled()
        a_exited.set()

    def b():
        seen["b_wait"] = created.wait(10)
        with host.set_autoinstall(False):
            b_entered.set()
            seen["b_wait_exit"] = a_exited.wait(10)
            seen["b_inside_after_a_exit"] = host.autoinstall_enabled()

    ta, tb = threading.Thread(target=a), threading.Thread(target=b)
    ta.start()
    tb.start()
    ta.join(15)
    tb.join(15)
    assert not ta.is_alive() and not tb.is_alive()
    # the newest CALL decides (B was constructed after A, so B's False is in
    # force while both blocks are open); A's exit leaves B's block in force;
    # B's exit restores the initial direct call
    assert seen == {
        "a_wait": True,
        "b_wait": True,
        "b_wait_exit": True,
        "a_inside_after_b_enter": False,
        "b_inside_after_a_exit": False,
    }
    assert host.autoinstall_enabled() is False


def test_reentering_an_older_handle_ranks_by_call_order_like_a_first_entry(host):
    """Entering a handle is not a new call, on a first entry or a later one."""
    # first entry of an older handle, newer call kept in a variable
    older = host.set_autoinstall(False)
    newer = host.set_autoinstall(True)
    with older:
        first_entry = host.autoinstall_enabled()
    del older, newer

    # re-entry of an older handle, newer call kept in a variable
    again = host.set_autoinstall(False)
    with again:
        assert host.autoinstall_enabled() is False
    kept = host.set_autoinstall(True)
    with again:
        reentry_kept = host.autoinstall_enabled()
    assert host.autoinstall_enabled() is True

    # re-entry of an older handle, newer call discarded
    del kept
    gc.collect()
    with again:
        reentry_discarded = host.autoinstall_enabled()

    assert first_entry is reentry_kept is reentry_discarded is True
    assert host.autoinstall_enabled() is True


def test_reentered_handle_record_keeps_the_list_in_call_order(host):
    a = host.set_autoinstall(False)
    with a:
        pass
    b = host.set_autoinstall(True)
    c = host.set_autoinstall(True)
    with a:
        seqs = [s.seq for s in host._lazy._switch._scopes]
        assert seqs == sorted(seqs)  # oldest first
        assert host.autoinstall_enabled() is True  # c is the newest call
    del b, c


def test_many_threads_toggling_leave_a_consistent_state(host):
    """Hammer the switch from several threads; every block sees its own value
    or a newer call's, nothing raises, and nothing is left behind."""
    errors = []
    start = threading.Barrier(8)

    def worker(n):
        try:
            start.wait(10)
            for i in range(300):
                with host.set_autoinstall(bool((n + i) % 2)):
                    assert host.autoinstall_enabled() in (True, False)
        except Exception as err:  # pragma: no cover - reported below
            errors.append(err)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert not errors and not any(t.is_alive() for t in threads)
    assert host._lazy._switch._scopes == []
    assert host.autoinstall_enabled() is True


# --- interpreter shutdown -------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        # a direct-call handle kept in a module global
        "cm = host.set_autoinstall(False)",
        # a handle whose block has exited, kept alive until shutdown
        "cm = host.set_autoinstall(False)\nwith cm:\n    pass",
        # a handle still inside a block that is never exited
        "cm = host.set_autoinstall(False)\ncm.__enter__()",
        # several live handles and a baseline
        "host.set_autoinstall(True)\na = host.set_autoinstall(False)\n"
        "b = host.set_autoinstall(True)",
    ],
)
def test_live_handles_at_interpreter_shutdown_print_no_ignored_exception(
    tmp_path, child_env, body
):
    """A handle alive at interpreter exit dies during module teardown; its
    weakref callback must not raise then. Run as a real script."""
    script = tmp_path / "shutdown.py"
    script.write_text(f'import snoozy_host as host\n{body}\nprint("done")\n')
    out = subprocess.run(
        [sys.executable, str(script)],
        capture_output=True,
        text=True,
        timeout=300,
        env=child_env,
    )
    assert out.returncode == 0, out.stderr[-2000:]
    assert out.stdout.strip().endswith("done")
    assert "Exception ignored" not in out.stderr, out.stderr[-2000:]
    assert "Traceback" not in out.stderr, out.stderr[-2000:]


# --- the setting crosses a process boundary ---------------------------------------


def test_subprocess_env_carries_the_effective_setting_to_a_child_interpreter(
    host, child_env, monkeypatch
):
    """``set_autoinstall`` lives in this interpreter; a child starts from the
    environment. Each case is checked in a real child interpreter."""
    probe = [
        sys.executable,
        "-c",
        "import snoozy_host; print(snoozy_host.autoinstall_enabled())",
    ]

    def child_sees(env):
        out = subprocess.run(
            probe, env=env, capture_output=True, text=True, timeout=300
        )
        assert out.returncode == 0, out.stderr[-800:]
        return out.stdout.strip()

    monkeypatch.setenv("PYTHONPATH", child_env["PYTHONPATH"])
    # Python True over the environment's 0: the child installs
    monkeypatch.setenv(HOST_VAR, "0")
    with host.set_autoinstall(True):
        env = host.subprocess_env()
        assert env[HOST_VAR] == "1"
        assert child_sees(env) == "True"
    # Python False with the variable unset: the child does not ...
    monkeypatch.delenv(HOST_VAR)
    with host.set_autoinstall(False):
        env = host.subprocess_env()
        assert env[HOST_VAR] == "0"
        assert child_sees(env) == "False"
        # ... whereas an inherited environment loses the setting
        assert child_sees(dict(os.environ)) == "True"
    # nothing set from Python: the environment's own value passes through
    monkeypatch.setenv(HOST_VAR, "off")
    assert host.subprocess_env()[HOST_VAR] == "0"
    # an explicit base environment is copied, not modified
    base = {"PATH": os.environ.get("PATH", "")}
    derived = host.subprocess_env(base)
    assert derived[HOST_VAR] == "0" and derived["PATH"] == base["PATH"]
    assert HOST_VAR not in base
    # the switch for every host reaches the child both ways: inherited, and as
    # the host variable when the base environment does not carry it
    monkeypatch.delenv(HOST_VAR)
    monkeypatch.setenv(GLOBAL_ENV_VAR, "0")
    host.set_autoinstall(True)
    env = host.subprocess_env()
    assert env[GLOBAL_ENV_VAR] == "0" and env[HOST_VAR] == "0"
    assert child_sees(env) == "False"
    stripped = host.subprocess_env(
        {k: v for k, v in os.environ.items() if k != GLOBAL_ENV_VAR}
    )
    assert GLOBAL_ENV_VAR not in stripped and stripped[HOST_VAR] == "0"
    assert child_sees(stripped) == "False"
