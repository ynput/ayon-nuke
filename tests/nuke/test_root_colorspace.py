"""The root's colour knobs follow the workfile ImageIO settings.

The "Thumbnails" setting (`monitor_lut`) sets the root's Thumbnails knob
(`monitorLut`) and "Monitor Out" (`monitor_out_lut`) its Monitor Out knob
(`monitorOutLUT`).
"""

import nuke
import pytest

from ayon_nuke.api import lib


@pytest.fixture
def workfile_settings(monkeypatch):
    """A `WorkfileSettings` for the current root, without server queries.

    There is no AYON OCIO config, so the native config from the settings
    is used.
    """
    monkeypatch.setattr(
        lib, "get_current_context_imageio_config_preset", lambda **_: {}
    )
    settings = lib.WorkfileSettings.__new__(lib.WorkfileSettings)
    settings._root_node = nuke.root()
    settings._project_setting = {"nuke": {}}
    return settings


def _imageio(**workfile):
    values = {
        "color_management": "OCIO",
        "native_ocio_config": "nuke-default",
        "working_space": "",
        "monitor_lut": "",
        "monitor_out_lut": "",
        "int_8_lut": "",
        "int_16_lut": "",
        "log_lut": "",
        "float_lut": "",
    }
    values.update(workfile)
    return {"workfile": values}


def test_thumbnails_and_monitor_out_set_their_own_knobs(workfile_settings):
    workfile_settings.set_root_colorspace(_imageio(
        monitor_lut="default/rec1886",
        monitor_out_lut="default/sRGBf",
    ))

    root = nuke.root()
    assert root["monitorLut"].value() == "rec1886 (default)"
    assert root["monitorOutLUT"].value() == "sRGBf (default)"
