"""Setting the frame range puts the playhead inside the shot range.

A new script starts at frame 1, outside the shot, and the Image creator
defaults its frame to the current frame.
"""

import nuke
import pytest

from ayon_nuke.api import lib


@pytest.fixture
def settings():
    """`WorkfileSettings` for a task, without querying the server."""
    workfile_settings = object.__new__(lib.WorkfileSettings)
    workfile_settings._task_entity = {
        "attrib": {
            "fps": 25.0,
            "frameStart": 1001,
            "frameEnd": 1024,
            "handleStart": 8,
            "handleEnd": 8,
        }
    }
    workfile_settings._context_label = "/sq010/sh010 > comp"
    workfile_settings._root_node = nuke.root()
    return workfile_settings


@pytest.mark.parametrize(
    "current, expected",
    [
        pytest.param(1, 1001, id="new script"),
        pytest.param(995, 1001, id="in handles"),
        pytest.param(1030, 1001, id="after range"),
        pytest.param(1001, 1001, id="first frame"),
        pytest.param(1010, 1010, id="inside range"),
        pytest.param(1024, 1024, id="last frame"),
    ],
)
def test_playhead_moves_into_frame_range(
    settings, monkeypatch, current, expected
):
    monkeypatch.setattr(nuke, "GUI", True)
    nuke.frame(current)

    settings.reset_frame_range_handles()

    assert nuke.root()["first_frame"].value() == 993
    assert nuke.root()["last_frame"].value() == 1032
    assert nuke.frame() == expected


def test_headless_keeps_playhead(settings, monkeypatch):
    monkeypatch.setattr(nuke, "GUI", False)
    nuke.frame(1)

    settings.reset_frame_range_handles()

    assert nuke.frame() == 1
