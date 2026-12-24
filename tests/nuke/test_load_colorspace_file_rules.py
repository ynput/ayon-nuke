"""Loaders resolve the OCIO config only when imageio file rules are set.

The config preset of the current context is only needed to match the file
rules, and resolving it queries the project, folder and task.
"""

import pytest

from ayon_nuke.api import lib
from ayon_nuke.plugins.load import load_clip, load_image

FILEPATH = "/projects/test/publish/render/renderMain_v001.1001.exr"
VERSION = {"attrib": {"colorSpace": "version_space"}}
REPRESENTATION = {"data": {}}

LOADERS = [
    (load_clip, load_clip.LoadClip),
    (load_image, load_image.LoadImage),
]


@pytest.fixture(params=LOADERS, ids=lambda item: item[1].__name__)
def loader(request, monkeypatch, make_plugin):
    """Return `(module, loader)` without settings or server access."""
    module, loader_cls = request.param
    monkeypatch.setattr(
        module,
        "get_imageio_input_colorspace",
        lambda filepath, project_settings=None: None,
    )
    return module, make_plugin(loader_cls)


def test_config_is_not_resolved_without_file_rules(monkeypatch, loader):
    _, plugin = loader

    def get_preset(*args, **kwargs):
        raise AssertionError("OCIO config preset was resolved")

    monkeypatch.setattr(
        lib, "get_current_context_imageio_config_preset", get_preset
    )
    monkeypatch.setattr(
        lib,
        "get_imageio_file_rules",
        lambda project_name, host, project_settings=None: [],
    )

    colorspace = plugin._get_colorspace_data(
        "test", VERSION, REPRESENTATION, FILEPATH
    )

    assert colorspace == "version_space"


def test_file_rules_match_with_config(monkeypatch, loader):
    _, plugin = loader
    rules = [{"pattern": "renderMain", "ext": "exr", "colorspace": "ACEScg"}]
    monkeypatch.setattr(
        lib,
        "get_current_context_imageio_config_preset",
        lambda project_settings=None: {
            "path": "/config.ocio", "template": "/config.ocio"
        },
    )
    monkeypatch.setattr(
        lib,
        "get_imageio_file_rules",
        lambda project_name, host, project_settings=None: rules,
    )

    colorspace = plugin._get_colorspace_data(
        "test", VERSION, REPRESENTATION, FILEPATH
    )

    assert colorspace == "ACEScg"
