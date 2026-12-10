"""Existing frames keep their render path with a custom staging dir (#457).

With a custom staging dir, the render path of a Write node follows the
workfile version in three places: the collector, the review baking and the
post version-up. "Use existing frames" (local and farm) publishes the frames
where they were rendered, so none of the three may move it: the review and
slate would read from, or bake into, a new and empty folder (a black review,
or "unable to open file" in Extract Review Intermediates; YN-1349).

As in the ticket, the workfile is saved at v011 and the Write node renders
into v001. Nuke renders the frames into a temp folder.
"""

import logging
import os
import types

import nuke
import pyblish.api
import pytest

from ayon_nuke.api import lib, plugin
from ayon_nuke.plugins.publish import increment_write_node
from ayon_nuke.plugins.publish.collect_writes import CollectNukeWrites
from ayon_nuke.plugins.publish.extract_slate_frame import ExtractSlateFrame
from ayon_nuke.plugins.publish.increment_write_node import (
    IncrementWriteNodePath,
)

FIRST, LAST = 1001, 1003
EXISTING_FRAMES = ["frames", "frames_farm"]
RENDERED_HERE = ["local", "farm"]


def _posix(path):
    """Nuke stores and evaluates file paths with forward slashes."""
    return str(path).replace("\\", "/")


def _norm(path):
    return os.path.normpath(path)


@pytest.fixture
def shot(tmp_path):
    """Workfile at v011, a render group whose Write renders into v001.

    The frames are rendered, so "Use existing frames" finds them.
    """
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    workfile = _posix(work_dir / "sh010_compositing_v011.nk")
    root = nuke.root()
    root["first_frame"].setValue(FIRST)
    root["last_frame"].setValue(LAST)
    nuke.scriptSaveAs(workfile, overwrite=1)

    renders = tmp_path / "renders" / "renderMain"
    render_dir = renders / "v001"
    render_dir.mkdir(parents=True)
    write_path = _posix(render_dir / "renderMain_v001.####.exr")

    nuke.endGroup()
    source = nuke.nodes.CheckerBoard2()
    # The slate node of the instance, upstream of the render group.
    slate = nuke.nodes.NoOp(name="Slate_1", inputs=[source])
    for knob_name in (
        "f_submission_note", "f_submitting_for", "f_vfx_scope_of_work"
    ):
        slate.addKnob(nuke.String_Knob(knob_name, knob_name, ""))
    group = nuke.nodes.Group(name="renderMain", inputs=[slate])
    group.begin()
    write = nuke.nodes.Write(inputs=[nuke.nodes.Input()])
    write["file"].setValue(write_path)
    write["file_type"].setValue("exr")
    nuke.nodes.Output(inputs=[write])
    group.end()
    nuke.execute(write, FIRST, LAST)
    # Nuke keeps `####` as `%04d`, compare with what the knob holds.
    write_path = write["file"].value()

    return types.SimpleNamespace(
        workfile=workfile,
        group=group,
        slate=slate,
        write=write,
        write_path=write_path,
        render_dir=_posix(render_dir),
        # where a sync to the workfile version points the render path
        synced_dir=_posix(renders / "v011"),
        frames=[f"renderMain_v001.{frame}.exr"
                for frame in range(FIRST, LAST + 1)],
    )


def make_instance(shot, render_target, custom=True, slate=False):
    """A render instance as the collectors before CollectNukeWrites leave it.

    The custom staging dir is the folder the Write node renders into.
    """
    context = pyblish.api.Context()
    context.data.update({
        "currentFile": shot.workfile,
        "handleStart": 0,
        "handleEnd": 0,
        "frameStart": FIRST,
        "frameEnd": LAST,
        "fps": 24.0,
        "project_settings": {},
    })
    instance = context.create_instance("renderMain")
    instance.data.update({
        "name": "renderMain",
        "productName": "renderMain",
        "productBaseType": "render",
        "families": ["render"],
        "render_target": render_target,
        "stagingDir": shot.render_dir,
        "stagingDir_is_custom": custom,
        "representations": [],
        "transientData": {"node": shot.group},
        "comment": "",
        "anatomyData": {},
    })
    if slate:
        instance.data.update({
            "families": ["render", "slate"],
            "slate_gen": True,
            "slate": True,
            "slateNode": shot.slate,
        })
    return instance


@pytest.fixture
def collect(monkeypatch):
    """Run CollectNukeWrites on an instance and return it."""
    # The collector caches nodes and ranges per instance name on the class.
    monkeypatch.setattr(CollectNukeWrites, "_write_nodes", {})
    monkeypatch.setattr(CollectNukeWrites, "_frame_ranges", {})
    # Colorspace data needs the project's imageio settings: not tested here.
    monkeypatch.setattr(
        CollectNukeWrites,
        "set_representation_colorspace",
        lambda self, *args, **kwargs: None,
    )

    def _collect(instance):
        # Every collect is a new publish (#461 drops the cache itself).
        CollectNukeWrites._write_nodes.clear()
        CollectNukeWrites._frame_ranges.clear()
        CollectNukeWrites().process(instance)
        return instance

    return _collect


# -- When a render path follows the workfile version ------------------------


@pytest.mark.parametrize("custom, render_target, expected", [
    (True, "local", True),
    (True, "farm", True),
    (True, "frames", False),
    (True, "frames_farm", False),
    (False, "local", False),
    (False, "frames", False),
])
def test_is_write_version_synced(custom, render_target, expected):
    data = {"stagingDir_is_custom": custom, "render_target": render_target}
    assert lib.is_write_version_synced(data) is expected


# -- CollectNukeWrites --------------------------------------------------------


@pytest.mark.parametrize("render_target", EXISTING_FRAMES)
def test_existing_frames_keep_the_write_path(shot, collect, render_target):
    instance = collect(make_instance(shot, render_target))

    assert shot.write["file"].value() == shot.write_path
    # The review and slate read from here.
    assert _norm(instance.data["outputDir"]) == _norm(shot.render_dir)
    assert _norm(os.path.dirname(instance.data["path"])) == _norm(
        shot.render_dir
    )
    # No empty folder for the workfile version.
    assert not os.path.exists(shot.synced_dir)


def test_existing_frames_are_the_rendered_ones(shot, collect):
    instance = collect(make_instance(shot, "frames"))

    representation, = instance.data["representations"]
    assert _norm(representation["stagingDir"]) == _norm(shot.render_dir)
    assert sorted(representation["files"]) == shot.frames


def test_existing_frames_on_farm_expect_the_rendered_ones(shot, collect):
    instance = collect(make_instance(shot, "frames_farm"))

    expected = sorted(instance.data["expectedFiles"])
    assert expected == [
        os.path.join(os.path.dirname(nuke.filename(shot.write)), frame)
        for frame in shot.frames
    ]
    assert all(os.path.isfile(path) for path in expected)


@pytest.mark.parametrize("render_target", RENDERED_HERE)
def test_rendered_instance_follows_the_workfile_version(
    shot, collect, render_target
):
    instance = collect(make_instance(shot, render_target))

    assert shot.write["file"].value() == shot.write_path.replace(
        "v001", "v011"
    )
    assert _norm(instance.data["outputDir"]) == _norm(shot.synced_dir)
    assert os.path.isdir(shot.synced_dir)


def test_without_custom_staging_dir_the_path_is_kept(shot, collect):
    collect(make_instance(shot, "local", custom=False))

    assert shot.write["file"].value() == shot.write_path
    assert not os.path.exists(shot.synced_dir)


# -- ExporterReview (Extract Review Intermediates, its baking) ---------------


@pytest.mark.parametrize("render_target, folder", [
    ("frames", "render_dir"),
    ("frames_farm", "render_dir"),
    ("local", "synced_dir"),
    ("farm", "synced_dir"),
])
def test_review_bakes_next_to_the_render(shot, collect, render_target, folder):
    """The review is baked into the folder the render path points at.

    For existing frames that is the folder that holds them. The workfile
    version folder does not exist there, and the baking Write could not
    open its file in it.
    """
    instance = collect(make_instance(shot, render_target))
    klass = types.SimpleNamespace(log=logging.getLogger(__name__))

    exporter = plugin.ExporterReview(klass, instance)

    assert _norm(exporter.staging_dir) == _norm(getattr(shot, folder))
    assert _norm(exporter.staging_dir) == _norm(instance.data["outputDir"])
    assert os.path.isdir(exporter.staging_dir)


# -- IncrementWriteNodePath (after the workfile version-up) ------------------


@pytest.mark.parametrize("render_target, synced", [
    ("frames", False),
    ("frames_farm", False),
    ("local", True),
    ("farm", True),
])
def test_post_version_up(shot, monkeypatch, render_target, synced):
    # The publish has saved the workfile at the next version.
    nuke.scriptSaveAs(shot.workfile.replace("v011", "v012"), overwrite=1)
    saves = []
    monkeypatch.setattr(
        increment_write_node.nuke, "scriptSave",
        lambda *args: saves.append(args),
    )
    instance = make_instance(shot, render_target)
    instance.data["transientData"]["writeNode"] = shot.write

    IncrementWriteNodePath().process(instance)

    expected = shot.write_path
    if synced:
        expected = expected.replace("v001", "v012")
    assert shot.write["file"].value() == expected
    assert bool(saves) is synced


# -- In Nuke: the review mov and the slate frame -----------------------------


class _ReviewPlugin:
    log = logging.getLogger(__name__)
    viewer_lut_raw = True


def _bake_review_mov(instance, monkeypatch):
    """Bake the review mov as Extract Review Intermediates does locally.

    Returns its representation.
    """
    monkeypatch.setattr(
        plugin, "get_colorspace_settings_from_publish_context",
        lambda *args, **kwargs: (None, None),
    )
    monkeypatch.setattr(
        plugin, "set_colorspace_data_to_representation",
        lambda *args, **kwargs: None,
    )
    instance.context.data["project_settings"] = {
        "nuke": {"imageio": {
            "baking_target": {"enabled": False},
            "viewer": {"display": "", "view": ""},
        }}
    }
    exporter = plugin.ExporterReviewMov(
        _ReviewPlugin(),
        instance,
        name="baked",
        write_knobs={"file_type": "mov", "custom": []},
        multiple_presets=False,
    )

    data = exporter.generate_mov(
        delete=False,
        read_raw=False,
        bake_viewer_process=False,
        bake_viewer_input_process=False,
        colorspace_override={"enabled": False},
        reformat_nodes_config={"enabled": False},
        fill_missing_frames="0",  # fails if a frame cannot be read
    )
    return data["representations"][0]


def test_review_mov_is_baked_next_to_the_existing_frames(
    shot, collect, monkeypatch
):
    """Nuke bakes the review from the existing frames, into their folder.

    The baking Write pointed at the workfile version folder before, which
    does not exist: "Write1: unable to open file".
    """
    instance = collect(make_instance(shot, "frames"))

    repre = _bake_review_mov(instance, monkeypatch)

    assert _norm(repre["stagingDir"]) == _norm(shot.render_dir)
    assert os.path.isfile(os.path.join(shot.render_dir, repre["files"]))
    assert not os.path.exists(shot.synced_dir)


def test_review_mov_is_baked_into_its_own_custom_staging_dir(
    shot, collect, monkeypatch, tmp_path
):
    """The review is baked into the custom staging dir at the workfile version.

    The Write node renders outside the custom staging dir, as one made
    before the staging dir profile was set (#137). The staging dir has the
    next product version, v004, and the review moves to the workfile
    version, v011: a folder nothing renders into, so the baking Write
    failed with "unable to open file".
    """
    staging_dir = tmp_path / "staging" / "renderMain" / "v004"
    staging_dir.mkdir(parents=True)
    instance = make_instance(shot, "local")
    instance.data["stagingDir"] = _posix(staging_dir)
    collect(instance)
    # Extract Render Local renders into the synced render path.
    nuke.execute(shot.write, FIRST, LAST)

    repre = _bake_review_mov(instance, monkeypatch)

    baked_dir = staging_dir.parent / "v011"
    assert _norm(repre["stagingDir"]) == _norm(baked_dir)
    assert os.path.isfile(os.path.join(baked_dir, repre["files"]))


def _outside_staging_dir(shot, tmp_path):
    """A custom staging dir (v004) that the Write node does not render into."""
    staging_dir = tmp_path / "staging" / "renderMain" / "v004"
    staging_dir.mkdir(parents=True)
    return staging_dir


@pytest.mark.parametrize("render_target", RENDERED_HERE)
def test_review_staging_dir_is_made_when_the_write_renders_elsewhere(
    shot, collect, tmp_path, render_target
):
    """The workfile version folder of the review exists, local and farm.

    Nothing else makes it when the Write renders outside the staging dir.
    """
    staging_dir = _outside_staging_dir(shot, tmp_path)
    instance = make_instance(shot, render_target)
    instance.data["stagingDir"] = _posix(staging_dir)
    collect(instance)
    baked_dir = staging_dir.parent / "v011"
    assert not baked_dir.exists()
    klass = types.SimpleNamespace(log=logging.getLogger(__name__))

    exporter = plugin.ExporterReview(klass, instance)

    assert _norm(exporter.staging_dir) == _norm(baked_dir)
    assert baked_dir.is_dir()
    # The staging dir of the collected instance is left alone.
    assert _norm(instance.data["stagingDir"]) == _norm(staging_dir)


def test_review_staging_dir_may_exist_already(shot, collect, tmp_path):
    """A second publish, or a folder the render made, is not an error."""
    staging_dir = _outside_staging_dir(shot, tmp_path)
    baked_dir = staging_dir.parent / "v011"
    baked_dir.mkdir()
    (baked_dir / "kept.txt").write_text("kept")
    instance = make_instance(shot, "local")
    instance.data["stagingDir"] = _posix(staging_dir)
    collect(instance)
    klass = types.SimpleNamespace(log=logging.getLogger(__name__))

    plugin.ExporterReview(klass, instance)
    plugin.ExporterReview(klass, instance)

    assert (baked_dir / "kept.txt").read_text() == "kept"


def test_review_staging_dir_is_not_moved_without_version_sync(
    shot, collect, tmp_path
):
    """Without a custom staging dir nothing moves and no folder is made."""
    staging_dir = _outside_staging_dir(shot, tmp_path)
    instance = make_instance(shot, "local", custom=False)
    instance.data["stagingDir"] = _posix(staging_dir)
    collect(instance)
    klass = types.SimpleNamespace(log=logging.getLogger(__name__))

    exporter = plugin.ExporterReview(klass, instance)

    assert _norm(exporter.staging_dir) == _norm(staging_dir)
    assert not (staging_dir.parent / "v011").exists()


def test_slate_is_extracted_next_to_the_existing_frames(
    shot, collect, monkeypatch
):
    """The slate frame is rendered into the folder of the existing frames.

    A republish collects the frames and that slate from the same folder.
    """
    monkeypatch.setattr(
        ExtractSlateFrame, "log", logging.getLogger(__name__), raising=False
    )
    slate_frame = f"renderMain_v001.{FIRST - 1}.exr"

    for _ in range(2):
        instance = collect(make_instance(shot, "frames", slate=True))
        instance.data["bakePresets"] = {
            "baked": {
                "bake_viewer_process": False,
                "bake_viewer_input_process": False,
            }
        }
        ExtractSlateFrame().process(instance)

        repre = instance.data["representations"][0]
        assert _norm(repre["stagingDir"]) == _norm(shot.render_dir)
        assert sorted(repre["files"]) == [slate_frame] + shot.frames

    assert os.path.isfile(os.path.join(shot.render_dir, slate_frame))
    assert not os.path.exists(shot.synced_dir)
