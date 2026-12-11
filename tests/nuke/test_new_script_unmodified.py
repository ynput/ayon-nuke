"""A new untitled script is unmodified after AYON set it up.

`_on_root_create` applies the context settings and builds the workfile
template for a new script. When the user changed nothing, Nuke should not
ask to save the script on quit nor autosave it.

Nuke in terminal mode does not mark the script modified on edits, so the
edits here mark it themselves, like the GUI does.
"""

import nuke
import pytest

from ayon_nuke.api import pipeline


def edit(knob, value):
    knob.setValue(value)
    nuke.root().setModified(True)


class FakeWorkfileSettings:
    """Changes the script like the real `WorkfileSettings` does."""

    project_settings = {
        "nuke": {
            "workfile_callbacks": {
                "on_script_create": {
                    "set_resolution": True,
                    "set_frame_range": True,
                    "set_colorspace": False,
                }
            }
        }
    }

    @staticmethod
    def set_favorites():
        pass

    def reset_resolution(self):
        edit(nuke.root()["format"], "square_2K")

    def reset_frame_range_handles(self):
        edit(nuke.root()["last_frame"], 1024)


@pytest.fixture(autouse=True)
def workfile_settings(monkeypatch):
    monkeypatch.setattr(pipeline, "WorkfileSettings", FakeWorkfileSettings)
    monkeypatch.setattr(pipeline, "_quitting", False)
    monkeypatch.setattr(pipeline, "_startup_root_handled", False)


def test_new_script_is_unmodified_after_setup(monkeypatch):
    monkeypatch.setattr(
        pipeline, "start_workfile_template_builder", lambda: None
    )
    assert not nuke.root().modified()

    pipeline._on_root_create()

    assert nuke.root()["last_frame"].value() == 1024
    assert not nuke.root().modified()


def test_changes_before_setup_stay_modified(monkeypatch):
    monkeypatch.setattr(
        pipeline, "start_workfile_template_builder", lambda: None
    )
    edit(nuke.root()["first_frame"], 1001)

    pipeline._on_root_create()

    assert nuke.root().modified()


def test_changes_after_first_version_save_stay_modified(
    monkeypatch, tmp_path
):
    path = (tmp_path / "sh010_comp_v001.nk").as_posix()

    def build_and_save_first_version():
        nuke.scriptSaveAs(path)
        edit(nuke.root()["last_frame"], 1100)

    monkeypatch.setattr(
        pipeline,
        "start_workfile_template_builder",
        build_and_save_first_version,
    )

    pipeline._on_root_create()

    assert pipeline.current_file() == path
    assert nuke.root().modified()
