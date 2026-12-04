"""Tests for existing-frames publish when handles are not rendered (#456).

With `Use existing frames` (`frames` and `frames_farm`), the collected frame
range must follow the rendered files on disk rather than the Write node's
handled range, so the published version data, review and slate do not include
missing handle frames (YN-1350).
"""

import os

import nuke
import pyblish.api
import pytest

from ayon_core.pipeline import (
    PublishValidationError,
    PublishXmlValidationError,
)
from ayon_nuke.api.plugin import ExporterReviewMov
from ayon_nuke.plugins.publish.collect_slate_node import CollectSlate
from ayon_nuke.plugins.publish.collect_writes import CollectNukeWrites
from ayon_nuke.plugins.publish.extract_slate_frame import ExtractSlateFrame
from ayon_nuke.plugins.publish.validate_frame_range import ValidateFrameRange
from ayon_nuke.plugins.publish.validate_rendered_frames import (
    ValidateRenderedFrames,
)

FRAME_START = 1001
FRAME_END = 1004
HANDLE_START = 8
HANDLE_END = 8
ROOT_FIRST = FRAME_START - HANDLE_START  # 993
ROOT_LAST = FRAME_END + HANDLE_END       # 1012


class _Log:
    def debug(self, *args, **kwargs):
        pass

    info = warning = error = debug


def _posix(path):
    return str(path).replace("\\", "/")


@pytest.fixture
def handled_shot():
    """Configure Nuke root for a shot with 8-frame handles (993-1012)."""
    root = nuke.root()
    root["first_frame"].setValue(ROOT_FIRST)
    root["last_frame"].setValue(ROOT_LAST)
    root["fps"].setValue(24)
    return ROOT_FIRST, ROOT_LAST


def _make_render_group(
    pattern,
    name="renderMain",
    file_type="exr",
    with_slate=False,
):
    """Build a render Group (and optional upstream Slate node) in Nuke."""
    nuke.endGroup()
    source = nuke.createNode(
        "CheckerBoard2", "format square_256", inpanel=False
    )
    upstream = source
    slate_node = None
    if with_slate:
        slate_node = nuke.createNode(
            "NoOp", "name Slate_1", inpanel=False
        )
        slate_node.setInput(0, source)
        for knob_name in (
            "f_submission_note",
            "f_submitting_for",
            "f_vfx_scope_of_work",
        ):
            slate_node.addKnob(nuke.String_Knob(knob_name, knob_name, ""))
        upstream = slate_node

    group = nuke.createNode("Group", f"name {name}", inpanel=False)
    group.setInput(0, upstream)
    nuke.endGroup()
    with group:
        inp = nuke.createNode("Input", inpanel=False)
        write_node = nuke.createNode("Write", inpanel=False)
        write_node.setInput(0, inp)
        write_node["file"].setValue(_posix(pattern))
        write_node["file_type"].setValue(file_type)
        out = nuke.createNode("Output", inpanel=False)
        out.setInput(0, write_node)

    # Expose Write's Render knob on the Group so `nuke.execute(group.name())`
    # executes the inner Write node just like AYON's render group.
    link = nuke.Link_Knob("Render", "Render")
    link.makeLink(write_node.name(), "Render")
    group.addKnob(link)
    return group, write_node, slate_node


def _make_instance(
    group,
    render_target="frames",
    product_base_type="render",
    slate_node=None,
    slate_gen=False,
    workfile_path=None,
):
    context = pyblish.api.Context()
    context.data.update(
        {
            "handleStart": HANDLE_START,
            "handleEnd": HANDLE_END,
            "frameStart": FRAME_START,
            "frameEnd": FRAME_END,
            "fps": 24.0,
            "currentFile": _posix(workfile_path or "/tmp/sh010_v001.nk"),
            "project_settings": {},
        }
    )
    families = [product_base_type]
    if slate_node is not None:
        families.append("slate")

    instance = context.create_instance(group.name())
    instance.data.update(
        {
            "name": group.name(),
            "productName": group.name(),
            "productBaseType": product_base_type,
            "families": families,
            "render_target": render_target,
            "slate_gen": slate_gen,
            "representations": [],
            "comment": "test publish",
            "anatomyData": {},
            "transientData": {"node": group},
        }
    )
    if slate_node is not None:
        instance.data["slateNode"] = slate_node
        instance.data["slate"] = True
    return instance


def _write_dummy_frames(directory, frames, name="renderMain", ext="exr"):
    directory.mkdir(parents=True, exist_ok=True)
    for frame in frames:
        (directory / f"{name}.{frame:04d}.{ext}").write_text("")


def _run_collect_writes(monkeypatch, instance):
    monkeypatch.setattr(CollectNukeWrites, "log", _Log(), raising=False)
    monkeypatch.setattr(
        CollectNukeWrites,
        "set_representation_colorspace",
        lambda self, *args, **kwargs: None,
    )
    CollectNukeWrites().process(instance)


# -- Collected frame range and version data ----------------------------------


def test_unrendered_handles_are_excluded_from_version_range(
    handled_shot, tmp_path, monkeypatch
):
    """Rendering only 1001-1004 on a 993-1012 shot drops unrendered handles."""
    render_dir = tmp_path / "renders"
    _write_dummy_frames(render_dir, range(FRAME_START, FRAME_END + 1))
    group, _, _ = _make_render_group(render_dir / "renderMain.####.exr")
    instance = _make_instance(group, render_target="frames")

    _run_collect_writes(monkeypatch, instance)

    assert instance.data["frameStart"] == FRAME_START
    assert instance.data["frameEnd"] == FRAME_END
    assert instance.data["handleStart"] == 0
    assert instance.data["handleEnd"] == 0
    assert instance.data["frameStartHandle"] == FRAME_START
    assert instance.data["frameEndHandle"] == FRAME_END
    assert set(instance.data["collection"].indexes) == set(
        range(FRAME_START, FRAME_END + 1)
    )


def test_rendered_handles_are_kept_in_version_range(
    handled_shot, tmp_path, monkeypatch
):
    """When handles are rendered on disk, full handle metadata is preserved."""
    render_dir = tmp_path / "renders"
    _write_dummy_frames(render_dir, range(ROOT_FIRST, ROOT_LAST + 1))
    group, _, _ = _make_render_group(render_dir / "renderMain.####.exr")
    instance = _make_instance(group, render_target="frames")

    _run_collect_writes(monkeypatch, instance)

    assert instance.data["frameStart"] == FRAME_START
    assert instance.data["frameEnd"] == FRAME_END
    assert instance.data["handleStart"] == HANDLE_START
    assert instance.data["handleEnd"] == HANDLE_END
    assert instance.data["frameStartHandle"] == ROOT_FIRST
    assert instance.data["frameEndHandle"] == ROOT_LAST


@pytest.mark.parametrize(
    "rendered, expected",
    [
        pytest.param(
            range(997, 1009),
            (1001, 1004, 4, 4, 997, 1008),
            id="partial-handles",
        ),
        pytest.param(
            range(993, 1005),
            (1001, 1004, 8, 0, 993, 1004),
            id="head-handle-only",
        ),
        pytest.param(
            range(1002, 1004),
            (1002, 1003, 0, 0, 1002, 1003),
            id="subset-inside-cut",
        ),
        pytest.param(
            [1001],
            (1001, 1001, 0, 0, 1001, 1001),
            id="single-frame",
        ),
    ],
)
def test_partial_and_subset_existing_frame_ranges(
    handled_shot, tmp_path, monkeypatch, rendered, expected
):
    render_dir = tmp_path / "renders"
    _write_dummy_frames(render_dir, rendered)
    group, _, _ = _make_render_group(render_dir / "renderMain.####.exr")
    instance = _make_instance(group, render_target="frames")

    _run_collect_writes(monkeypatch, instance)

    actual = (
        instance.data["frameStart"],
        instance.data["frameEnd"],
        instance.data["handleStart"],
        instance.data["handleEnd"],
        instance.data["frameStartHandle"],
        instance.data["frameEndHandle"],
    )
    assert actual == expected
    assert (
        instance.data["frameStart"] - instance.data["handleStart"]
        == instance.data["frameStartHandle"]
    )
    assert (
        instance.data["frameEnd"] + instance.data["handleEnd"]
        == instance.data["frameEndHandle"]
    )


def test_frames_farm_uses_collected_range_and_slate_before_first_collected(
    handled_shot, tmp_path, monkeypatch
):
    """`frames_farm` places the expected slate at 1000, not 992."""
    render_dir = tmp_path / "renders"
    _write_dummy_frames(render_dir, range(FRAME_START, FRAME_END + 1))
    group, _, _ = _make_render_group(render_dir / "renderMain.####.exr")
    instance = _make_instance(
        group, render_target="frames_farm", slate_gen=True
    )

    _run_collect_writes(monkeypatch, instance)

    assert instance.data["frameStartHandle"] == FRAME_START
    assert instance.data["frameEndHandle"] == FRAME_END
    assert instance.data["handleStart"] == 0
    assert instance.data["handleEnd"] == 0
    basenames = [
        os.path.basename(p) for p in instance.data["expectedFiles"]
    ]
    assert basenames == [
        f"renderMain.{frame:04d}.exr"
        for frame in range(FRAME_START - 1, FRAME_END + 1)
    ]


@pytest.mark.parametrize("target", ["local", "farm"])
def test_non_existing_targets_keep_write_node_range(
    handled_shot, tmp_path, monkeypatch, target
):
    group, _, _ = _make_render_group(tmp_path / "renderMain.####.exr")
    instance = _make_instance(group, render_target=target)

    _run_collect_writes(monkeypatch, instance)

    assert instance.data["frameStartHandle"] == ROOT_FIRST
    assert instance.data["frameEndHandle"] == ROOT_LAST
    assert instance.data["handleStart"] == HANDLE_START
    assert instance.data["handleEnd"] == HANDLE_END


# -- Validation, review and slate extraction ---------------------------------


def test_validate_rendered_frames_passes_without_handles_and_catches_gaps(
    handled_shot, tmp_path, monkeypatch
):
    render_dir = tmp_path / "renders"
    _write_dummy_frames(render_dir, range(FRAME_START, FRAME_END + 1))
    group, _, _ = _make_render_group(render_dir / "renderMain.####.exr")
    instance = _make_instance(group, render_target="frames", slate_gen=True)
    _run_collect_writes(monkeypatch, instance)

    monkeypatch.setattr(ValidateRenderedFrames, "log", _Log(), raising=False)
    ValidateRenderedFrames().process(instance)

    # Removing an interior frame must still fail validation.
    (render_dir / f"renderMain.{FRAME_START + 1:04d}.exr").unlink()
    gapped = _make_instance(group, render_target="frames", slate_gen=True)
    _run_collect_writes(monkeypatch, gapped)
    with pytest.raises(PublishXmlValidationError):
        ValidateRenderedFrames().process(gapped)


def test_missing_render_directory_fails_cleanly_in_validation(
    handled_shot, tmp_path, monkeypatch
):
    group, _, _ = _make_render_group(
        tmp_path / "not_created_yet" / "renderMain.####.exr"
    )
    instance = _make_instance(group, render_target="frames")
    _run_collect_writes(monkeypatch, instance)

    monkeypatch.setattr(ValidateRenderedFrames, "log", _Log(), raising=False)
    with pytest.raises(PublishXmlValidationError):
        ValidateRenderedFrames().process(instance)


def test_review_uses_collected_range_without_validate_rendered_frames(
    handled_shot, tmp_path, monkeypatch
):
    """Even when ValidateRenderedFrames is off, review uses 1001-1004."""
    render_dir = tmp_path / "renders"
    _write_dummy_frames(render_dir, range(FRAME_START, FRAME_END + 1))
    group, _, _ = _make_render_group(render_dir / "renderMain.####.exr")
    instance = _make_instance(group, render_target="frames")
    _run_collect_writes(monkeypatch, instance)
    instance.data["stagingDir"] = str(render_dir)

    class _DummyPlugin:
        log = _Log()
        viewer_lut_raw = True

    exporter = ExporterReviewMov(
        _DummyPlugin(),
        instance,
        name="baked",
        write_knobs={"file_type": "mov", "custom": []},
        multiple_presets=False,
    )

    assert (exporter.first_frame, exporter.last_frame) == (
        FRAME_START,
        FRAME_END,
    )
    assert exporter.file == "renderMain.baked.mov"


def test_review_renders_mov_without_reading_missing_handles(
    handled_shot, tmp_path, monkeypatch
):
    """Generating a review mov (`on_error=error`) skips missing handles."""
    render_dir = tmp_path / "renders"
    render_dir.mkdir()
    workfile = tmp_path / "sh010_v001.nk"
    group, _, _ = _make_render_group(render_dir / "renderMain.####.exr")
    nuke.scriptSaveAs(_posix(workfile), overwrite=1)

    # Render only cut frames 1001-1004; handle frames 993-1000 & 1005-1012
    # do not exist on disk.
    nuke.execute(group.name(), FRAME_START, FRAME_END)

    instance = _make_instance(
        group, render_target="frames", workfile_path=workfile
    )
    _run_collect_writes(monkeypatch, instance)
    instance.data["stagingDir"] = _posix(render_dir)

    monkeypatch.setattr(
        "ayon_nuke.api.plugin.get_colorspace_settings_from_publish_context",
        lambda *args, **kwargs: (None, None),
    )
    monkeypatch.setattr(
        "ayon_nuke.api.plugin.set_colorspace_data_to_representation",
        lambda *args, **kwargs: None,
    )
    instance.context.data["project_settings"] = {
        "nuke": {
            "imageio": {
                "baking_target": {"enabled": False},
                "viewer": {"display": "", "view": ""},
            }
        }
    }

    class _DummyPlugin:
        log = _Log()
        viewer_lut_raw = True

    exporter = ExporterReviewMov(
        _DummyPlugin(),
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
        fill_missing_frames="0",  # error if any missing handle frame is read
    )

    assert (render_dir / "renderMain.baked.mov").is_file()
    repre = data["representations"][0]
    assert (repre["frameStart"], repre["frameEnd"]) == (
        FRAME_START,
        FRAME_END,
    )


def test_existing_movie_file_keeps_write_range_and_single_file_repre(
    handled_shot, tmp_path, monkeypatch
):
    """A single-file movie has no per-frame filenames, so it keeps one file."""
    movie_path = tmp_path / "renderMain.mov"
    group, _, _ = _make_render_group(movie_path, file_type="mov")
    nuke.execute(group.name(), ROOT_FIRST, ROOT_LAST)

    instance = _make_instance(group, render_target="frames")
    _run_collect_writes(monkeypatch, instance)

    assert instance.data["representations"][0]["files"] == "renderMain.mov"
    assert instance.data["frameStartHandle"] == ROOT_FIRST
    assert instance.data["frameEndHandle"] == ROOT_LAST
    assert instance.data["handleStart"] == HANDLE_START
    assert instance.data["handleEnd"] == HANDLE_END


def test_slate_renders_before_first_collected_frame_in_nuke(
    handled_shot, tmp_path, monkeypatch
):
    """Real Nuke slate render builds frame 1000 from 1001, not missing 993."""
    render_dir = tmp_path / "renders"
    render_dir.mkdir()
    group, write_node, slate_node = _make_render_group(
        render_dir / "renderMain.####.exr", with_slate=True
    )
    # Render only the cut frames (1001-1004), leaving handles unrendered.
    nuke.execute(group.name(), FRAME_START, FRAME_END)

    instance = _make_instance(
        group,
        render_target="frames",
        slate_node=slate_node,
        slate_gen=True,
    )
    _run_collect_writes(monkeypatch, instance)
    instance.data["bakePresets"] = {
        "baked": {
            "bake_viewer_process": False,
            "bake_viewer_input_process": False,
        }
    }

    monkeypatch.setattr(ExtractSlateFrame, "log", _Log(), raising=False)
    ExtractSlateFrame().process(instance)

    expected_slate_exr = render_dir / f"renderMain.{FRAME_START - 1:04d}.exr"
    unexpected_handle_slate = (
        render_dir / f"renderMain.{ROOT_FIRST - 1:04d}.exr"
    )
    assert expected_slate_exr.is_file()
    assert not unexpected_handle_slate.exists()
    assert (render_dir / "renderMain_baked_slate.png").is_file()

    repre = instance.data["representations"][0]
    assert repre["files"] == [
        f"renderMain.{frame:04d}.exr"
        for frame in range(FRAME_START - 1, FRAME_END + 1)
    ]
    assert int(repre["frameStart"]) == FRAME_START - 1
    assert repre["data"]["slateFrames"] == 1


def test_republishing_same_directory_with_slate_keeps_range_and_handles(
    handled_shot, tmp_path, monkeypatch
):
    """Republishing with a leftover slate keeps the same range and handles."""
    render_dir = tmp_path / "renders"
    render_dir.mkdir()
    group, _, slate_node = _make_render_group(
        render_dir / "renderMain.####.exr", with_slate=True
    )
    nuke.execute(group.name(), FRAME_START, FRAME_END)

    bake_presets = {
        "baked": {
            "bake_viewer_process": False,
            "bake_viewer_input_process": False,
        }
    }
    monkeypatch.setattr(ValidateRenderedFrames, "log", _Log(), raising=False)
    monkeypatch.setattr(ExtractSlateFrame, "log", _Log(), raising=False)

    # First publish extracts the slate frame at 1000 and marks it.
    instance1 = _make_instance(
        group,
        render_target="frames",
        slate_node=slate_node,
        slate_gen=True,
    )
    _run_collect_writes(monkeypatch, instance1)
    ValidateRenderedFrames().process(instance1)
    instance1.data["bakePresets"] = bake_presets
    ExtractSlateFrame().process(instance1)

    expected_slate_exr = render_dir / f"renderMain.{FRAME_START - 1:04d}.exr"
    assert expected_slate_exr.is_file()
    cleanup_paths = [
        os.path.normpath(p)
        for p in instance1.context.data["cleanupFullPaths"]
    ]
    assert os.path.normpath(str(expected_slate_exr)) in cleanup_paths

    repre1 = instance1.data["representations"][0]
    expected_files = [
        f"renderMain.{frame:04d}.exr"
        for frame in range(FRAME_START - 1, FRAME_END + 1)
    ]
    assert repre1["files"] == expected_files
    assert int(repre1["frameStart"]) == FRAME_START - 1
    assert repre1["data"]["slateFrames"] == 1

    # Second publish on the same directory (simulating failed cleanup or
    # persistent stagingDir) must keep identical range, handles, review and
    # slate frame rather than drifting to 999.
    instance2 = _make_instance(
        group,
        render_target="frames",
        slate_node=slate_node,
        slate_gen=True,
    )
    _run_collect_writes(monkeypatch, instance2)
    ValidateRenderedFrames().process(instance2)

    for key in (
        "frameStart",
        "frameEnd",
        "handleStart",
        "handleEnd",
        "frameStartHandle",
        "frameEndHandle",
    ):
        assert instance2.data[key] == instance1.data[key]

    instance2.data["stagingDir"] = _posix(render_dir)

    class _DummyPlugin:
        log = _Log()
        viewer_lut_raw = True

    exporter = ExporterReviewMov(
        _DummyPlugin(),
        instance2,
        name="baked",
        write_knobs={"file_type": "mov", "custom": []},
        multiple_presets=False,
    )
    assert (exporter.first_frame, exporter.last_frame) == (
        FRAME_START,
        FRAME_END,
    )

    instance2.data["bakePresets"] = bake_presets
    ExtractSlateFrame().process(instance2)

    shifted_slate = render_dir / f"renderMain.{FRAME_START - 2:04d}.exr"
    assert not shifted_slate.exists()
    assert expected_slate_exr.is_file()

    repre2 = instance2.data["representations"][0]
    assert repre2["files"] == repre1["files"]
    assert int(repre2["frameStart"]) == FRAME_START - 1
    assert repre2["data"]["slateFrames"] == 1

    # Running ExplicitCleanUp removes the extracted slate and its marker
    # while leaving the rendered sequence untouched for a third publish.
    for path in instance2.context.data["cleanupFullPaths"]:
        if os.path.isfile(path):
            os.remove(path)

    assert not expected_slate_exr.exists()
    for frame in range(FRAME_START, FRAME_END + 1):
        assert (render_dir / f"renderMain.{frame:04d}.exr").is_file()

    instance3 = _make_instance(
        group,
        render_target="frames",
        slate_node=slate_node,
        slate_gen=True,
    )
    _run_collect_writes(monkeypatch, instance3)
    assert (
        instance3.data["frameStart"],
        instance3.data["frameEnd"],
        instance3.data["handleStart"],
        instance3.data["handleEnd"],
        instance3.data["frameStartHandle"],
        instance3.data["frameEndHandle"],
    ) == (FRAME_START, FRAME_END, 0, 0, FRAME_START, FRAME_END)


def test_republishing_without_slate_skips_leftover_extracted_slate(
    handled_shot, tmp_path, monkeypatch
):
    """Leftover extracted slate frame is ignored when republishing unslated."""
    render_dir = tmp_path / "renders"
    render_dir.mkdir()
    group, _, slate_node = _make_render_group(
        render_dir / "renderMain.####.exr", with_slate=True
    )
    nuke.execute(group.name(), FRAME_START, FRAME_END)

    monkeypatch.setattr(ValidateRenderedFrames, "log", _Log(), raising=False)
    monkeypatch.setattr(ExtractSlateFrame, "log", _Log(), raising=False)

    instance1 = _make_instance(
        group,
        render_target="frames",
        slate_node=slate_node,
        slate_gen=True,
    )
    _run_collect_writes(monkeypatch, instance1)
    instance1.data["bakePresets"] = {
        "baked": {
            "bake_viewer_process": False,
            "bake_viewer_input_process": False,
        }
    }
    ExtractSlateFrame().process(instance1)

    instance2 = _make_instance(group, render_target="frames")
    _run_collect_writes(monkeypatch, instance2)
    ValidateRenderedFrames().process(instance2)

    assert instance2.data["handleStart"] == 0
    assert instance2.data["frameStartHandle"] == FRAME_START
    assert instance2.data["representations"][0]["files"] == [
        f"renderMain.{frame:04d}.exr"
        for frame in range(FRAME_START, FRAME_END + 1)
    ]


def test_rerendering_handle_over_leftover_slate_restores_handle(
    handled_shot, tmp_path, monkeypatch
):
    """Overwriting a leftover slate with a real render collects it again."""
    render_dir = tmp_path / "renders"
    render_dir.mkdir()
    group, _, slate_node = _make_render_group(
        render_dir / "renderMain.####.exr", with_slate=True
    )
    nuke.execute(group.name(), FRAME_START, FRAME_END)

    monkeypatch.setattr(ExtractSlateFrame, "log", _Log(), raising=False)

    instance1 = _make_instance(
        group,
        render_target="frames",
        slate_node=slate_node,
        slate_gen=True,
    )
    _run_collect_writes(monkeypatch, instance1)
    instance1.data["bakePresets"] = {
        "baked": {
            "bake_viewer_process": False,
            "bake_viewer_input_process": False,
        }
    }
    ExtractSlateFrame().process(instance1)

    # Artist re-renders frame 1000 as a real head handle over the old slate.
    slate_path = render_dir / f"renderMain.{FRAME_START - 1:04d}.exr"
    nuke.execute(group.name(), FRAME_START - 1, FRAME_START - 1)
    stat = os.stat(slate_path)
    os.utime(slate_path, (stat.st_atime, stat.st_mtime + 2))

    instance2 = _make_instance(group, render_target="frames")
    _run_collect_writes(monkeypatch, instance2)

    assert instance2.data["frameStartHandle"] == FRAME_START - 1
    assert instance2.data["handleStart"] == 1
    assert instance2.data["frameStart"] == FRAME_START
    assert instance2.data["frameEnd"] == FRAME_END


def test_validate_frame_range_allows_existing_frames_without_handles(
    handled_shot, tmp_path, monkeypatch
):
    """ValidateFrameRange checks the Write range, not unrendered handles."""
    render_dir = tmp_path / "renders"
    _write_dummy_frames(render_dir, range(FRAME_START, FRAME_END + 1))
    group, _, _ = _make_render_group(render_dir / "renderMain.####.exr")
    instance = _make_instance(group, render_target="frames")
    instance.data["folderPath"] = "/shots/sh010"
    instance.data["taskEntity"] = {
        "name": "comp",
        "attrib": {
            "frameStart": FRAME_START,
            "frameEnd": FRAME_END,
            "handleStart": HANDLE_START,
            "handleEnd": HANDLE_END,
        },
    }
    _run_collect_writes(monkeypatch, instance)

    assert instance.data["frameStartHandle"] == FRAME_START
    assert instance.data["frameEndHandle"] == FRAME_END
    ValidateFrameRange().process(instance)


def test_validate_frame_range_rejects_mismatched_write_limit(
    handled_shot, tmp_path, monkeypatch
):
    """ValidateFrameRange still rejects a Write node limited to cut-only."""
    render_dir = tmp_path / "renders"
    _write_dummy_frames(render_dir, range(FRAME_START, FRAME_END + 1))
    group, write_node, _ = _make_render_group(
        render_dir / "renderMain.####.exr"
    )
    write_node["use_limit"].setValue(True)
    write_node["first"].setValue(FRAME_START)
    write_node["last"].setValue(FRAME_END)

    instance = _make_instance(group, render_target="frames")
    instance.data["folderPath"] = "/shots/sh010"
    instance.data["taskEntity"] = {
        "name": "comp",
        "attrib": {
            "frameStart": FRAME_START,
            "frameEnd": FRAME_END,
            "handleStart": HANDLE_START,
            "handleEnd": HANDLE_END,
        },
    }
    _run_collect_writes(monkeypatch, instance)

    with pytest.raises(PublishValidationError):
        ValidateFrameRange().process(instance)


def test_collect_slate_handles_nodes_without_disable_knob(
    handled_shot, tmp_path, monkeypatch
):
    """CollectSlate must not crash on nodes without a `disable` knob."""
    render_dir = tmp_path / "renders"
    group, _, slate_node = _make_render_group(
        render_dir / "renderMain.####.exr", with_slate=True
    )
    instance = _make_instance(group, render_target="frames")
    instance.data["families"] = ["render"]

    monkeypatch.setattr(CollectSlate, "log", _Log(), raising=False)
    CollectSlate().process(instance)

    assert instance.data["slateNode"] == slate_node
    assert "slate" in instance.data["families"]
