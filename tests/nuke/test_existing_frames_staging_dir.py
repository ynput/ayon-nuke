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
    group = nuke.nodes.Group(name="renderMain")
    group.begin()
    source = nuke.nodes.CheckerBoard2()
    write = nuke.nodes.Write(inputs=[source])
    write["file"].setValue(write_path)
    write["file_type"].setValue("exr")
    group.end()
    nuke.execute(write, FIRST, LAST)
    # Nuke keeps `####` as `%04d`, compare with what the knob holds.
    write_path = write["file"].value()

    return types.SimpleNamespace(
        workfile=workfile,
        group=group,
        write=write,
        write_path=write_path,
        render_dir=_posix(render_dir),
        # where a sync to the workfile version points the render path
        synced_dir=_posix(renders / "v011"),
        frames=[f"renderMain_v001.{frame}.exr"
                for frame in range(FIRST, LAST + 1)],
    )


def make_instance(shot, render_target, custom=True):
    """A render instance as the collectors before CollectNukeWrites leave it.

    The custom staging dir is the folder the Write node renders into.
    """
    context = pyblish.api.Context()
    context.data.update({
        "currentFile": shot.workfile,
        "handleStart": 0,
        "handleEnd": 0,
    })
    instance = context.create_instance("renderMain")
    instance.data.update({
        "name": "renderMain",
        "productBaseType": "render",
        "families": ["render"],
        "render_target": render_target,
        "stagingDir": shot.render_dir,
        "stagingDir_is_custom": custom,
        "representations": [],
        "transientData": {"node": shot.group},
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
