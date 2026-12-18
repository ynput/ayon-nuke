"""Tests for the review intermediates baked by `ExporterReviewMov`.

An output with an image extension, like `png`, renders one file per frame and
its representation lists those files, whether the Write node path has a `####`
or a `%04d` frame token (#66). A movie output stays one file.

A movie render is baked too: Nuke numbers the frames of a movie from 1, so
the Read node shifts them to the frame range of the instance.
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
# Older Write nodes keep the frame token in a movie path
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
        # A movie is one file, its representation has no collection
        if file_type == "exr":
            collection = clique.assemble(os.listdir(render_dir))[0][0]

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


def _movie_frame_count(path):
    read = nuke.createNode("Read", inpanel=False)
    read["file"].fromUserText(_posix(path))
    return read["last"].value() - read["first"].value() + 1


@pytest.mark.parametrize("source", MOVIE_SOURCES)
def test_movie_render_bakes_locally(tmp_path, source):
    instance = _make_instance(tmp_path, source, farm=False, file_type="mov")

    data = _bake(instance, "mov", farm=False)

    baked = tmp_path / "renders" / data["representations"][0]["files"]
    assert os.path.isfile(baked)
    assert _movie_frame_count(baked) == LAST_FRAME - FIRST_FRAME + 1


@pytest.mark.parametrize("source", MOVIE_SOURCES)
def test_movie_render_bakes_on_farm(tmp_path, source):
    """The baking script is saved before the movie is rendered on the farm."""
    instance = _make_instance(tmp_path, source, farm=True, file_type="mov")
    render_write = instance.data["path"]

    data = _bake(instance, "mov", farm=True)

    # Render the movie like the render job, then the baking job
    write = next(
        node for node in nuke.allNodes("Write")
        if nuke.filename(node) == render_write
    )
    nuke.execute(write.name(), FIRST_FRAME, LAST_FRAME)
    nuke.scriptClear()
    nuke.scriptOpen(data["bakeScriptPath"])
    read = nuke.allNodes("Read")[0]
    assert "#" not in read["file"].value()
    nuke.execute(data["bakeWriteNodeName"], FIRST_FRAME, LAST_FRAME)

    baked = data["bakeRenderPath"]
    assert os.path.isfile(baked)
    assert _movie_frame_count(baked) == LAST_FRAME - FIRST_FRAME + 1


def test_image_intermediate_of_tokenized_movie_keeps_frame_token(tmp_path):
    """An image bake of `render.####.mov` writes one file per frame."""
    instance = _make_instance(
        tmp_path, "renderMain.####.mov", farm=True, file_type="mov"
    )

    data = _bake(instance, "png", farm=True)

    assert data["bakeRenderPath"].endswith("renderMain.baked.####.png")
    assert data["representations"][0]["files"] == [
        f"renderMain.baked.{frame}.png"
        for frame in range(FIRST_FRAME, LAST_FRAME + 1)
    ]
