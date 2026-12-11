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


RANGE_KEYS = (
    "frameStart",
    "frameEnd",
    "handleStart",
    "handleEnd",
    "frameStartHandle",
    "frameEndHandle",
)
TASK_ENTITY = {
    "name": "comp",
    "attrib": {
        "frameStart": FRAME_START,
        "frameEnd": FRAME_END,
        "handleStart": HANDLE_START,
        "handleEnd": HANDLE_END,
    },
}


def _range(instance):
    return tuple(instance.data[key] for key in RANGE_KEYS)


def _files(first, last):
    return [f"renderMain.{frame:04d}.exr" for frame in range(first, last + 1)]


def _rendered_slate_shot(tmp_path):
    """Group with a slate whose cut frames 1001-1004 are rendered by Nuke."""
    render_dir = tmp_path / "renders"
    render_dir.mkdir()
    group, _, slate_node = _make_render_group(
        render_dir / "renderMain.####.exr", with_slate=True
    )
    nuke.execute(group.name(), FRAME_START, FRAME_END)
    return render_dir, group, slate_node


class _DummyPlugin:
    log = _Log()
    viewer_lut_raw = True


def _review_exporter(instance):
    return ExporterReviewMov(
        _DummyPlugin(),
        instance,
        name="baked",
        write_knobs={"file_type": "mov", "custom": []},
        multiple_presets=False,
    )


def _extract_slate(monkeypatch, instance):
    monkeypatch.setattr(ExtractSlateFrame, "log", _Log(), raising=False)
    instance.data["bakePresets"] = {
        "baked": {
            "bake_viewer_process": False,
            "bake_viewer_input_process": False,
        }
    }
    ExtractSlateFrame().process(instance)


# -- Collected frame range and version data ----------------------------------


@pytest.mark.parametrize(
    "rendered, expected",
    [
        pytest.param(
            range(1001, 1005),
            (1001, 1004, 0, 0, 1001, 1004),
            id="no-handles",
        ),
        pytest.param(
            range(993, 1013),
            (1001, 1004, 8, 8, 993, 1012),
            id="all-handles",
        ),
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
def test_existing_frames_set_range_from_rendered_frames(
    handled_shot, tmp_path, monkeypatch, rendered, expected
):
    render_dir = tmp_path / "renders"
    _write_dummy_frames(render_dir, rendered)
    group, _, _ = _make_render_group(render_dir / "renderMain.####.exr")
    instance = _make_instance(group, render_target="frames")

    _run_collect_writes(monkeypatch, instance)

    assert _range(instance) == expected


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

    assert _range(instance) == (1001, 1004, 0, 0, 1001, 1004)
    assert [
        os.path.basename(p) for p in instance.data["expectedFiles"]
    ] == _files(FRAME_START - 1, FRAME_END)

    monkeypatch.setattr(ValidateRenderedFrames, "log", _Log(), raising=False)
    ValidateRenderedFrames().process(instance)


@pytest.mark.parametrize("target", ["local", "farm"])
def test_non_existing_targets_keep_write_node_range(
    handled_shot, tmp_path, monkeypatch, target
):
    group, _, _ = _make_render_group(tmp_path / "renderMain.####.exr")
    instance = _make_instance(group, render_target=target)

    _run_collect_writes(monkeypatch, instance)

    assert _range(instance) == (1001, 1004, 8, 8, ROOT_FIRST, ROOT_LAST)


def test_existing_movie_file_keeps_write_range_and_single_file_repre(
    handled_shot, tmp_path, monkeypatch
):
    """A single-file movie has no per-frame filenames, so it keeps one file."""
    group, _, _ = _make_render_group(
        tmp_path / "renderMain.mov", file_type="mov"
    )
    nuke.execute(group.name(), ROOT_FIRST, ROOT_LAST)
    instance = _make_instance(group, render_target="frames")

    _run_collect_writes(monkeypatch, instance)

    assert instance.data["representations"][0]["files"] == "renderMain.mov"
    assert _range(instance) == (1001, 1004, 8, 8, ROOT_FIRST, ROOT_LAST)


# -- Validation and review ---------------------------------------------------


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


@pytest.mark.parametrize("render_target", ["frames", "frames_farm"])
@pytest.mark.parametrize("folder_exists", [False, True])
def test_nothing_rendered_fails_cleanly_in_validation(
    handled_shot, tmp_path, monkeypatch, render_target, folder_exists
):
    render_dir = tmp_path / "not_rendered_yet"
    if folder_exists:
        render_dir.mkdir()
    group, _, _ = _make_render_group(render_dir / "renderMain.####.exr")
    instance = _make_instance(group, render_target=render_target)
    _run_collect_writes(monkeypatch, instance)

    monkeypatch.setattr(ValidateRenderedFrames, "log", _Log(), raising=False)
    with pytest.raises(
        PublishXmlValidationError, match="no frames were collected"
    ):
        ValidateRenderedFrames().process(instance)


@pytest.mark.parametrize("limit_to_cut", [False, True])
def test_validate_frame_range_checks_write_node_range(
    handled_shot, tmp_path, monkeypatch, limit_to_cut
):
    """Unrendered handles pass; a Write node limited to the cut does not."""
    render_dir = tmp_path / "renders"
    _write_dummy_frames(render_dir, range(FRAME_START, FRAME_END + 1))
    group, write_node, _ = _make_render_group(
        render_dir / "renderMain.####.exr"
    )
    if limit_to_cut:
        write_node["use_limit"].setValue(True)
        write_node["first"].setValue(FRAME_START)
        write_node["last"].setValue(FRAME_END)
    instance = _make_instance(group, render_target="frames")
    instance.data["folderPath"] = "/shots/sh010"
    instance.data["taskEntity"] = TASK_ENTITY
    _run_collect_writes(monkeypatch, instance)

    if limit_to_cut:
        with pytest.raises(PublishValidationError):
            ValidateFrameRange().process(instance)
    else:
        ValidateFrameRange().process(instance)


def test_validate_frame_range_skips_instance_without_write_node(
    handled_shot, tmp_path
):
    group, _, _ = _make_render_group(tmp_path / "renderMain.####.exr")
    instance = _make_instance(group, render_target="frames")

    ValidateFrameRange().process(instance)


def test_review_renders_mov_without_reading_missing_handles(
    handled_shot, tmp_path, monkeypatch
):
    """Generating a review mov (`on_error=error`) skips missing handles."""
    render_dir = tmp_path / "renders"
    render_dir.mkdir()
    workfile = tmp_path / "sh010_v001.nk"
    group, _, _ = _make_render_group(render_dir / "renderMain.####.exr")
    nuke.scriptSaveAs(_posix(workfile), overwrite=1)
    # Render only cut frames 1001-1004, without ValidateRenderedFrames
    # setting a collection for the review.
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

    data = _review_exporter(instance).generate_mov(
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


# -- Slate extraction and republishing ---------------------------------------


def test_republishing_with_leftover_slate_keeps_range_and_slate_frame(
    handled_shot, tmp_path, monkeypatch
):
    """The slate goes to 1000 (not 992) and a republish does not shift it.

    Validate Rendered Frames runs as in production, so the review reads
    the collection, which includes the leftover slate on the republish.
    """
    render_dir, group, slate_node = _rendered_slate_shot(tmp_path)
    slate_exr = render_dir / f"renderMain.{FRAME_START - 1:04d}.exr"
    monkeypatch.setattr(ValidateRenderedFrames, "log", _Log(), raising=False)

    publishes = []
    for _ in range(2):
        instance = _make_instance(
            group,
            render_target="frames",
            slate_node=slate_node,
            slate_gen=True,
        )
        _run_collect_writes(monkeypatch, instance)
        ValidateRenderedFrames().process(instance)
        assert instance.data["collection"]
        instance.data["stagingDir"] = _posix(render_dir)
        exporter = _review_exporter(instance)
        assert (exporter.first_frame, exporter.last_frame) == (
            FRAME_START,
            FRAME_END,
        )
        _extract_slate(monkeypatch, instance)
        publishes.append(instance)

    first, second = publishes
    assert _range(first) == _range(second) == (1001, 1004, 0, 0, 1001, 1004)
    assert slate_exr.is_file()
    assert not (render_dir / f"renderMain.{ROOT_FIRST - 1:04d}.exr").exists()
    assert not (render_dir / f"renderMain.{FRAME_START - 2:04d}.exr").exists()
    assert (render_dir / "renderMain_baked_slate.png").is_file()
    assert str(slate_exr) in map(
        os.path.normpath, first.context.data["cleanupFullPaths"]
    )
    for instance in publishes:
        repre = instance.data["representations"][0]
        assert repre["files"] == _files(FRAME_START - 1, FRAME_END)
        assert int(repre["frameStart"]) == FRAME_START - 1
        assert repre["data"]["slateFrames"] == 1


def test_republishing_without_slate_skips_leftover_extracted_slate(
    handled_shot, tmp_path, monkeypatch
):
    render_dir, group, slate_node = _rendered_slate_shot(tmp_path)
    instance = _make_instance(
        group, render_target="frames", slate_node=slate_node, slate_gen=True
    )
    _run_collect_writes(monkeypatch, instance)
    _extract_slate(monkeypatch, instance)

    instance = _make_instance(group, render_target="frames")
    _run_collect_writes(monkeypatch, instance)

    assert _range(instance) == (1001, 1004, 0, 0, 1001, 1004)
    assert instance.data["representations"][0]["files"] == _files(
        FRAME_START, FRAME_END
    )


def test_rerendering_handle_over_leftover_slate_restores_handle(
    handled_shot, tmp_path, monkeypatch
):
    render_dir, group, slate_node = _rendered_slate_shot(tmp_path)
    instance = _make_instance(
        group, render_target="frames", slate_node=slate_node, slate_gen=True
    )
    _run_collect_writes(monkeypatch, instance)
    _extract_slate(monkeypatch, instance)

    # Artist re-renders frame 1000 as a real head handle over the old slate.
    nuke.execute(group.name(), FRAME_START - 1, FRAME_START - 1)

    instance = _make_instance(group, render_target="frames")
    _run_collect_writes(monkeypatch, instance)

    assert _range(instance) == (1001, 1004, 1, 0, 1000, 1004)
