"""AYON's work when Nuke creates a Root node.

A new script gets the context settings once, and only the ones the
`workfile_callbacks/on_script_create` toggles enable. Building the workfile
template afterwards doesn't apply them again. Opening a script also creates
a Root: that only sets the file browser favorites, without server queries.
Nuke creates Roots while quitting too: those are ignored.

Only the script a Nuke process starts with gets the workfile template.
File > New Comp starts a new Nuke process, which inherits
`AYON_NUKE_INITIALIZED` and so builds the template as a new file.
File > Close Comp creates a new Root in the same process: that script gets
the settings, and the template as a new file only with
`build_template_on_close_comp`.
"""

import os

import nuke
import pytest

from ayon_nuke.api import pipeline, workfile_template_builder

SETTING_BY_TOGGLE = {
    "set_resolution": "reset_resolution",
    "set_frame_range": "reset_frame_range_handles",
    "set_colorspace": "set_colorspace",
}


@pytest.fixture
def recorded(monkeypatch):
    """Record what `_on_root_create` does instead of querying the server.

    Returns `(calls, toggles)`: the recorded calls and the
    `on_script_create` toggles, the context ones enabled by default.
    """
    calls = []
    toggles = dict.fromkeys(SETTING_BY_TOGGLE, True)
    toggles["build_template_on_close_comp"] = False

    class RecordingWorkfileSettings:
        def __init__(self, *args, **kwargs):
            calls.append("WorkfileSettings()")
            self.project_settings = {
                "nuke": {"workfile_callbacks": {"on_script_create": toggles}}
            }

        @staticmethod
        def set_favorites():
            calls.append("set_favorites")

        def reset_resolution(self):
            calls.append("reset_resolution")

        def reset_frame_range_handles(self):
            calls.append("reset_frame_range_handles")

        def set_colorspace(self):
            calls.append("set_colorspace")

        def set_context_settings(self):
            self.reset_resolution()
            self.reset_frame_range_handles()
            self.set_colorspace()

    class RecordingTemplateBuilder:
        def __init__(self, host):
            pass

        def trigger_on_app_launch(self):
            calls.append("trigger_on_app_launch")

        def trigger_on_new_file(self):
            calls.append("trigger_on_new_file")

    for module in (pipeline, workfile_template_builder):
        monkeypatch.setattr(
            module, "WorkfileSettings", RecordingWorkfileSettings
        )
    monkeypatch.setattr(
        workfile_template_builder,
        "NukeTemplateBuilder",
        RecordingTemplateBuilder,
    )
    monkeypatch.setattr(
        workfile_template_builder, "registered_host", lambda: None
    )
    # `start_workfile_template_builder` sets it: restore it afterwards.
    monkeypatch.setenv("AYON_NUKE_INITIALIZED", "")
    monkeypatch.delenv("AYON_NUKE_INITIALIZED")
    monkeypatch.setattr(pipeline, "_quitting", False)
    monkeypatch.setattr(pipeline, "_startup_root_handled", False)
    return calls, toggles


def _without_favorites(calls):
    assert calls.count("set_favorites") == 1
    return [call for call in calls if call != "set_favorites"]


@pytest.mark.parametrize(
    "enabled",
    [
        ("set_resolution", "set_frame_range", "set_colorspace"),
        ("set_frame_range",),
        (),
    ],
)
def test_new_script_applies_enabled_settings_once(recorded, enabled):
    calls, toggles = recorded
    for toggle in toggles:
        toggles[toggle] = toggle in enabled

    pipeline._on_root_create()

    assert _without_favorites(calls) == [
        "WorkfileSettings()",
        *(SETTING_BY_TOGGLE[toggle] for toggle in enabled),
        "trigger_on_app_launch",
    ]


def test_new_comp_process_triggers_new_file_build(recorded, monkeypatch):
    calls, _toggles = recorded
    monkeypatch.setenv("AYON_NUKE_INITIALIZED", "True")

    pipeline._on_root_create()

    assert _without_favorites(calls) == [
        "WorkfileSettings()",
        "reset_resolution",
        "reset_frame_range_handles",
        "set_colorspace",
        "trigger_on_new_file",
    ]


@pytest.mark.parametrize("build_on_close", [False, True])
@pytest.mark.parametrize("startup_file", [None, "sh010_comp_v001.nk"])
def test_close_comp_template_build(
    recorded, tmp_path, startup_file, build_on_close
):
    calls, toggles = recorded
    toggles["build_template_on_close_comp"] = build_on_close
    if startup_file:
        nuke.root()["name"].setValue(str(tmp_path / startup_file))
    pipeline._on_root_create()
    nuke.scriptClear()
    calls.clear()

    pipeline._on_root_create()

    assert _without_favorites(calls) == [
        "WorkfileSettings()",
        "reset_resolution",
        "reset_frame_range_handles",
        "set_colorspace",
        *(["trigger_on_new_file"] if build_on_close else []),
    ]


def test_opened_script_only_sets_favorites(recorded, tmp_path):
    calls, _toggles = recorded
    nuke.root()["name"].setValue(str(tmp_path / "sh010_comp_v001.nk"))

    pipeline._on_root_create()

    assert calls == ["set_favorites"]
    assert os.environ.get("AYON_NUKE_INITIALIZED") == "True"


def test_root_created_while_quitting_does_nothing(recorded):
    calls, _toggles = recorded
    pipeline._on_about_to_quit()

    pipeline._on_root_create()

    assert calls == []
