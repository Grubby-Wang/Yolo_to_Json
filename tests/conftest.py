# -*- coding: utf-8 -*-
"""Shared fixtures: isolate config.ini and keep the GUI tests off-screen."""
import itertools
import os
import pathlib
import shutil
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

# Creating and destroying several Tk roots inside one process can lose Tcl's
# cached library path, after which later roots fail with "Can't find a usable
# tk.tcl". Pinning both libraries keeps the GUI tests deterministic.
_tcl_dir = os.path.join(sys.base_prefix, "tcl")
if os.path.isdir(_tcl_dir):
    os.environ.setdefault("TCL_LIBRARY", os.path.join(_tcl_dir, "tcl8.6"))
    os.environ.setdefault("TK_LIBRARY", os.path.join(_tcl_dir, "tk8.6"))

TMP_ROOT = os.path.join(ROOT, ".pytest_work")
_counter = itertools.count(1)


@pytest.fixture
def tmp_path(request):
    """Sandbox-friendly replacement for pytest's tmp_path.

    The built-in fixture creates its directory with mode 0o700, which strict
    runners (restricted tokens, sandboxes) cannot reopen afterwards. Creating
    it ourselves keeps the suite runnable there as well.
    """
    name = "t%03d_%s" % (next(_counter), request.node.name[:40])
    path = pathlib.Path(TMP_ROOT, name)
    path.mkdir(parents=True, exist_ok=True)
    yield path
    shutil.rmtree(path, ignore_errors=True)


@pytest.fixture(autouse=True)
def _isolate_language():
    """Start every test in Chinese with no listeners left by a previous window."""
    import lang
    lang._listeners.clear()
    lang.set_language("zh")
    yield
    lang._listeners.clear()
    lang.set_language("zh")


@pytest.fixture
def app_dir(tmp_path, monkeypatch):
    """Point SettingsManager at a throwaway directory instead of the repo."""
    import settings_manager
    monkeypatch.setattr(settings_manager, "_app_dir", lambda: str(tmp_path))
    return tmp_path


@pytest.fixture
def settings(app_dir):
    import settings_manager
    return settings_manager.SettingsManager()


@pytest.fixture
def tk_app(app_dir):
    """A fully constructed, withdrawn main window.

    Old Tcl objects are collected before each root is built: if a previous
    test's PhotoImage is finalized while the next interpreter is initialising,
    Tcl loses its library path and the root fails with "Can't find tk.tcl".
    Root creation is retried a couple of times because that failure is
    occasionally transient on loaded machines.
    """
    import gc
    import time
    import tkinter

    import main

    app = None
    last_error = None
    for attempt in range(3):
        gc.collect()
        try:
            app = main.YoloToJsonApp()
            break
        except tkinter.TclError as exc:   # no display, or a transient init miss
            last_error = exc
            time.sleep(0.1 * (attempt + 1))
    if app is None:
        pytest.skip(f"tkinter unavailable: {last_error}")

    app.root.withdraw()
    app.root.update()
    yield app
    try:
        if app.root.winfo_exists():
            app.root.destroy()
    except Exception:
        pass
    gc.collect()
