"""Task in-use notices in the Nuke integration.

`ayon_core` with task in-use notification (ynput/ayon-core#2160) is
optional: the pipeline imports the notifier and the tracker when they
exist and installs them in `setup_ui_callbacks_and_menu`, which only runs
in Nuke with UI. Older `ayon_core` versions must keep working, and
background or terminal Nuke must never register a session.

The import guard runs when `pipeline` is imported, so the tests reload it
with the two modules present (stand-ins) or absent, on any `ayon_core`.
The module is reloaded back to its real state afterwards.
"""

import importlib
import inspect
import sys
import types

import nuke
import pytest

from ayon_nuke.api import pipeline

TRACKER_MODULE = "ayon_core.pipeline.workfile.task_usage"
NOTIFIER_MODULE = "ayon_core.tools.task_in_use"


def _reload_pipeline(monkeypatch, available):
    """Reload `pipeline` as if the in-use modules were (not) available.

    Returns the list the stand-ins record their calls in.
    """
    calls = []
    if available:
        tracker = types.ModuleType(TRACKER_MODULE)
        tracker.install_task_usage_tracker = (
            lambda host: calls.append(("tracker", host))
        )
        notifier = types.ModuleType(NOTIFIER_MODULE)
        notifier.install_task_in_use_notifier = (
            lambda: calls.append(("notifier",))
        )
        monkeypatch.setitem(sys.modules, TRACKER_MODULE, tracker)
        monkeypatch.setitem(sys.modules, NOTIFIER_MODULE, notifier)
    else:
        # `None` in `sys.modules` makes the import raise ImportError.
        monkeypatch.setitem(sys.modules, TRACKER_MODULE, None)
        monkeypatch.setitem(sys.modules, NOTIFIER_MODULE, None)
    importlib.reload(pipeline)
    return calls


@pytest.fixture
def reload_pipeline(monkeypatch):
    """Reload `pipeline` with the in-use modules; undone after the test."""
    yield lambda available: _reload_pipeline(monkeypatch, available)
    monkeypatch.undo()
    importlib.reload(pipeline)


def _without_ui(monkeypatch):
    """Let `setup_ui_callbacks_and_menu` run in terminal mode.

    Returns the list that records `launch_workfiles_app`. Call after
    `reload_pipeline`: a reload restores the patched names.
    """
    steps = []
    monkeypatch.setattr(nuke, "GUI", True)
    for name in (
        "add_nuke_callbacks",
        "_install_menu",
        "add_scripts_menu",
        "add_scripts_gizmo",
    ):
        monkeypatch.setattr(pipeline, name, lambda *a, **k: None)
    monkeypatch.setattr(
        pipeline, "get_current_project_settings", lambda *a, **k: {}
    )
    monkeypatch.setattr(
        pipeline, "launch_workfiles_app", lambda: steps.append("workfiles")
    )
    return steps


def test_without_in_use_modules_nothing_is_installed(
    reload_pipeline, monkeypatch
):
    calls = reload_pipeline(available=False)
    steps = _without_ui(monkeypatch)
    assert pipeline.HAS_TASK_IN_USE is False

    pipeline.NukeHost().setup_ui_callbacks_and_menu()

    assert steps == ["workfiles"]
    assert calls == []


def test_with_in_use_modules_each_is_installed_once_before_workfiles(
    reload_pipeline, monkeypatch
):
    calls = reload_pipeline(available=True)
    steps = _without_ui(monkeypatch)
    monkeypatch.setattr(
        pipeline,
        "launch_workfiles_app",
        lambda: steps.append(("workfiles", len(calls))),
    )
    assert pipeline.HAS_TASK_IN_USE is True

    host = pipeline.NukeHost()
    host.setup_ui_callbacks_and_menu()

    assert calls == [("notifier",), ("tracker", host)]
    # Both were installed before the workfiles tool opened.
    assert steps == [("workfiles", 2)]


@pytest.mark.parametrize("available", [False, True])
def test_headless_install_does_not_register_a_session(
    reload_pipeline, monkeypatch, available
):
    calls = reload_pipeline(available)
    monkeypatch.setattr(pipeline.pyblish.api, "register_host", lambda *a: None)
    for name in (
        "register_loader_plugin_path",
        "register_creator_plugin_path",
        "register_inventory_action_path",
        "register_workfile_build_plugin_path",
    ):
        monkeypatch.setattr(pipeline, name, lambda *a, **k: None)
    monkeypatch.setattr(
        pipeline.pyblish.api, "register_plugin_path", lambda *a: None
    )
    monkeypatch.setattr(nuke, "GUI", False)

    host = pipeline.NukeHost()
    host.install()
    with pytest.raises(RuntimeError):
        host.setup_ui_callbacks_and_menu()

    assert calls == []


def test_real_tracker_accepts_the_nuke_host():
    pytest.importorskip(TRACKER_MODULE)
    from ayon_core.pipeline.workfile.task_usage import (
        install_task_usage_tracker,
    )

    inspect.signature(install_task_usage_tracker).bind(pipeline.NukeHost())
