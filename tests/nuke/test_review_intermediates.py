"""Tests for the review intermediates baked by `ExporterReviewMov`.

An output with an image extension, like `png`, renders one file per frame and
its representation lists those files, whether the Write node path has a `####`
or a `%04d` frame token (#66). A movie output stays one file.
"""

import logging
import os

import clique
import nuke
import pyblish.api
import pytest

from ayon_nuke.api import plugin

FIRST_FRAME = 1001
LAST_FRAME = 1003

SOURCES = ["renderMain.####.exr", "renderMain.%04d.exr"]
MOVIE_SOURCES = [
    "renderMain.mov",
    "renderMain.####.mov",
    "renderMain.%04d.mov",
]


class _Extractor:
    log = logging.getLogger(__name__)
    viewer_lut_raw = True


def _posix(path):
    return str(path).replace("\\", "/")


def _make_instance(tmp_path, source, farm, file_type="exr"):
    """Collect a render instance like `CollectNukeWrites` does.

    Locally the source frames are rendered and collected, like
    `ExtractRenderLocal` does. On the farm nothing is rendered yet.
    """
    nuke.scriptClear()
    render_dir = tmp_path / "renders"
    render_dir.mkdir()
    nuke.endGroup()
    checker = nuke.createNode(
        "CheckerBoard2", "format square_256", inpanel=False
    )
    write = nuke.createNode("Write", inpanel=False)
    write.setInput(0, checker)
    write["file"].setValue(_posix(render_dir / source))
    write["file_type"].setValue(file_type)

    collection = None
    if not farm:
        nuke.execute(write.name(), FIRST_FRAME, LAST_FRAME)
        collections, _ = clique.assemble(os.listdir(render_dir))
        if collections:
            collection = collections[0]

    context = pyblish.api.Context()
    context.data.update({
        "currentFile": _posix(tmp_path / "workfile_v001.nk"),
        "fps": 25.0,
        "projectName": "test",
        "hostName": "nuke",
        # Colorspace data is set on the representation from its first file
        "imageioSettings": ({"path": "config.ocio", "template": ""}, {}),
        "project_settings": {"nuke": {"imageio": {
            "baking_target": {"enabled": False},
            "viewer": {"display": "", "view": ""},
        }}},
    })
    instance = context.create_instance("renderMain")
    instance.data.update({
        "productName": "renderMain",
        "path": nuke.filename(write),
        "stagingDir": _posix(render_dir),
        "collection": collection,
        "colorspace": plugin.get_colorspace_from_node(write),
        "color_channels": "rgb",
        "anatomyData": {},
        "frameStartHandle": FIRST_FRAME,
        "frameEndHandle": LAST_FRAME,
    })
    return instance


def _bake(instance, file_type, farm):
    exporter = plugin.ExporterReviewMov(
        _Extractor(),
        instance,
        name="baked",
        write_knobs={"file_type": file_type, "custom": []},
        multiple_presets=False,
    )
    return exporter.generate_mov(
        farm=farm,
        read_raw=False,
        bake_viewer_process=False,
        bake_viewer_input_process=False,
        colorspace_override={"enabled": False},
        reformat_nodes_config={"enabled": False},
    )


@pytest.mark.parametrize("farm", [False, True], ids=["local", "farm"])
@pytest.mark.parametrize("source", SOURCES)
def test_image_intermediate_lists_one_file_per_frame(tmp_path, source, farm):
    instance = _make_instance(tmp_path, source, farm)

    data = _bake(instance, "png", farm)

    expected = [
        f"renderMain.baked.{frame}.png"
        for frame in range(FIRST_FRAME, LAST_FRAME + 1)
    ]
    repre = data["representations"][0]
    assert repre["files"] == expected
    assert repre["colorspaceData"]["colorspace"]
    render_dir = tmp_path / "renders"
    if farm:
        assert data["bakeRenderPath"] == _posix(
            render_dir / "renderMain.baked.####.png"
        )
    else:
        assert sorted(
            name for name in os.listdir(render_dir) if name.endswith(".png")
        ) == expected


@pytest.mark.parametrize("farm", [False, True], ids=["local", "farm"])
@pytest.mark.parametrize("source", SOURCES)
def test_movie_intermediate_is_one_file(tmp_path, source, farm):
    instance = _make_instance(tmp_path, source, farm)

    data = _bake(instance, "mov", farm)

    repre = data["representations"][0]
    assert repre["files"] == "renderMain.baked.mov"
    if not farm:
        assert os.path.isfile(tmp_path / "renders" / repre["files"])


@pytest.mark.parametrize("farm", [False, True], ids=["local", "farm"])
@pytest.mark.parametrize("source", MOVIE_SOURCES)
def test_bake_from_movie_render(tmp_path, source, farm):
    instance = _make_instance(tmp_path, source, farm, file_type="mov")

    data = _bake(instance, "mov", farm)

    repre = data["representations"][0]
    assert repre["files"] == "renderMain.baked.mov"
    baked_path = tmp_path / "renders" / repre["files"]
    if not farm:
        assert baked_path.is_file()
        return

    # Simulate farm execution: job 1 renders the source movie, then job 2
    # executes the saved baking script.
    nuke.execute(nuke.allNodes("Write")[0].name(), FIRST_FRAME, LAST_FRAME)
    nuke.scriptClear()
    nuke.scriptOpen(data["bakeScriptPath"])
    nuke.execute(data["bakeWriteNodeName"], FIRST_FRAME, LAST_FRAME)
    assert baked_path.is_file()


def test_image_intermediate_from_movie_render(tmp_path):
    instance = _make_instance(
        tmp_path, "renderMain.mov", farm=False, file_type="mov"
    )

    data = _bake(instance, "png", farm=False)

    expected = [
        f"renderMain.baked.{frame}.png"
        for frame in range(FIRST_FRAME, LAST_FRAME + 1)
    ]
    repre = data["representations"][0]
    assert repre["files"] == expected
    render_dir = tmp_path / "renders"
    assert sorted(
        name for name in os.listdir(render_dir) if name.endswith(".png")
    ) == expected
