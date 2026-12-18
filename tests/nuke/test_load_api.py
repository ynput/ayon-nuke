"""Load plugins through the load API, as the loader and scene inventory do.

Each plugin loads, lists, updates, switches and removes its containers
through `LoadContext`. Entities are faked and the files are written to a
temporary folder, the server is not used.
"""

import contextlib
import copy
import json
import uuid

import nuke
import pytest

import ayon_api
from ayon_core.pipeline.load import LoadItem, RepresentationContext
from ayon_core.pipeline.load.plugins import LegacyLoadPlugin
from ayon_nuke.api import lib
from ayon_nuke.api import plugin as nuke_plugin

PRODUCT_ID = uuid.UUID(int=100).hex


def repre_id(version):
    return uuid.UUID(int=version).hex

USD_CAMERA = """#usda 1.0
def Xform "root"
{
    def Camera "cam"
    {
    }
}
"""

# identifier, product base type, representation, extension, file kind
CASES = [
    ("LoadClip", "render", "exr", "exr", "image"),
    ("LoadImage", "render", "exr", "exr", "image"),
    ("AlembicCameraLoader", "camera", "abc", "abc", "usd_camera"),
    ("UsdCameraLoader", "usd", "usd", "usda", "usd_camera"),
    ("AlembicModelLoader", "model", "abc", "abc", "usd_camera"),
    ("GeoImportLoader", "usd", "usd", "usda", "usd_camera"),
    ("GeoReferenceLoader", "usd", "usd", "usda", "usd_camera"),
    ("LoadGizmo", "gizmo", "gizmo", "nk", "gizmo"),
    ("LoadGizmoInputProcess", "gizmo", "gizmo", "nk", "gizmo"),
    ("LoadBackdropNodes", "nukenodes", "nk", "nk", "nodes"),
    ("LinkAsGroup", "workfile", "nk", "nk", "nodes"),
    ("LoadOcioLookNodes", "ociolook", "json", "json", "ocio_look"),
    ("LoadEffects", "effect", "json", "json", "effect"),
    ("LoadEffectsInputProcess", "effect", "json", "json", "effect"),
]
# The viewer has one input process
INPUT_PROCESS = {"LoadGizmoInputProcess", "LoadEffectsInputProcess"}
# An update pastes the nodes where the file has them, not where the backdrop
#   was, so backdrops of one product end up on top of each other and the
#   next update deletes the other's nodes (also on develop)
SINGLE = INPUT_PROCESS | {"LoadBackdropNodes"}
# Node classes a removed container leaves in the script on purpose
LEFT_ON_REMOVE = {
    # The nodes stay, unless 'remove_nodes_from_backdrop' is set
    "LoadBackdropNodes": {"Blur"},
    # The 'Input Process' backdrop around the viewer
    "LoadGizmoInputProcess": {"BackdropNode"},
    "LoadEffectsInputProcess": {"BackdropNode"},
}
NODE_CLASSES = {
    "GeoImportLoader": "GeoImport",
    "GeoReferenceLoader": "GeoReference",
    "UsdCameraLoader": "Camera4",
}


def make_context(product_base_type, repre_name, ext, version, path):
    return RepresentationContext(
        project_entity={"name": "test"},
        folder_entity={"id": "folder-id", "name": "sh010", "path": "/sh010"},
        product_entity={
            "id": PRODUCT_ID,
            "name": "productMain",
            "productType": product_base_type,
            "productBaseType": product_base_type,
        },
        version_entity={
            "id": f"version-{version}",
            "version": version,
            "productId": PRODUCT_ID,
            "attrib": {
                "frameStart": 1001,
                "frameEnd": 1010,
                "handleStart": 0,
                "handleEnd": 0,
                "fps": 25.0,
                "source": "",
            },
            "data": {},
        },
        representation_entity={
            "id": repre_id(version),
            "name": repre_name,
            "context": {"ext": ext, "representation": repre_name},
            "files": [{"path": path}],
            "data": {},
            "attrib": {"path": path},
        },
    )


def _write_nk(path, node_class):
    nuke.scriptClear()
    nuke.createNode(node_class, inpanel=False)
    nuke.selectAll()
    nuke.nodeCopy(path)
    nuke.scriptClear()


def write_file(kind, directory):
    directory.mkdir(parents=True, exist_ok=True)
    if kind == "image":
        return (directory / "plate.exr").as_posix()
    if kind == "usd_camera":
        path = directory / "camera.usda"
        path.write_text(USD_CAMERA)
    elif kind == "gizmo":
        path = directory / "gizmo.nk"
        _write_nk(path.as_posix(), "Group")
    elif kind == "nodes":
        path = directory / "nodes.nk"
        _write_nk(path.as_posix(), "Blur")
    elif kind == "ocio_look":
        path = directory / "look.json"
        path.write_text(json.dumps({
            "version": 1,
            "data": {
                "ocioLookWorkingSpace": {
                    "name": nuke.root()["workingSpaceLUT"].value(),
                    "type": "colorspaces",
                },
                "ocioLookItems": [],
            },
        }))
    elif kind == "effect":
        path = directory / "effect.json"
        path.write_text(json.dumps({
            "assignTo": "plateMain",
            "Grade0": {
                "class": "Grade",
                "trackIndex": 0,
                "subTrackIndex": 0,
                "node": {},
            },
        }))
    return path.as_posix()


def get_plugin(load_context, identifier, paths):
    plugin = load_context.get_plugin(identifier)
    assert plugin is not None, f"{identifier} was not discovered"
    assert not isinstance(plugin, LegacyLoadPlugin), identifier
    plugin.filepath_from_context = (
        lambda context: paths[context.representation_id]
    )
    if identifier == "AlembicModelLoader":
        # Copies the node through the clipboard, terminal mode has none
        plugin._fix_scene_view_contents = lambda node: node
    return plugin


def own_containers(load_context, identifier):
    load_context.reset_containers()
    return sorted(
        (
            container
            for container in load_context.get_containers().values()
            if container.load_plugin_identifier == identifier
        ),
        key=lambda container: container.scene_identifier,
    )


def imprinted_representation(container):
    node = nuke.toNode(container.scene_identifier)
    return node["avalon:representation"].value()


def node_names():
    return {
        node.fullName() for node in nuke.allNodes(recurseGroups=True)
    }


def assert_success(result):
    assert result.success, [error.traceback for error in result.errors]


@pytest.mark.parametrize(
    "identifier, product_base_type, repre_name, ext, kind",
    CASES,
    ids=[case[0] for case in CASES],
)
def test_load_update_switch_remove(
    load_context, tmp_path, identifier, product_base_type, repre_name, ext,
    kind,
):
    node_class = NODE_CLASSES.get(identifier)
    if node_class:
        try:
            nuke.delete(nuke.createNode(node_class, inpanel=False))
        except RuntimeError:
            pytest.skip(f"No {node_class} node in this Nuke")

    contexts = {}
    paths = {}
    for version in (1, 2):
        path = write_file(kind, tmp_path / f"v{version}")
        context = make_context(
            product_base_type, repre_name, ext, version, path
        )
        contexts[version] = context
        paths[context.representation_id] = path
    if identifier in INPUT_PROCESS:
        nuke.createNode("Viewer", inpanel=False)
    before = node_names()
    get_plugin(load_context, identifier, paths)
    count = 1 if identifier in SINGLE else 2

    result = load_context.load_representations(
        identifier, [LoadItem(contexts[1]) for _ in range(count)]
    )

    assert_success(result)
    assert len(result.containers) == count
    containers = own_containers(load_context, identifier)
    assert len(containers) == count
    assert all(
        imprinted_representation(container) == repre_id(1)
        for container in containers
    )

    result = load_context.change_representations(
        [(container, contexts[2]) for container in containers]
    )

    assert_success(result)
    containers = own_containers(load_context, identifier)
    assert len(containers) == count
    assert all(
        container.representation_id == repre_id(2)
        and imprinted_representation(container) == repre_id(2)
        for container in containers
    )

    result = load_context.switch_containers(
        identifier, [(containers[0], contexts[1])]
    )

    assert_success(result)
    containers = own_containers(load_context, identifier)
    assert len(containers) == count
    assert imprinted_representation(containers[0]) == repre_id(1)

    result = load_context.remove_containers(containers)

    assert_success(result)
    assert not own_containers(load_context, identifier)
    left = {
        nuke.toNode(name).Class() for name in node_names() - before
    }
    assert left <= LEFT_ON_REMOVE.get(identifier, set())


def _clip_contexts(tmp_path, versions=(1, 2), data=None):
    contexts = {}
    paths = {}
    for version in versions:
        path = write_file("image", tmp_path / f"v{version}")
        context = make_context("render", "exr", "exr", version, path)
        if data:
            context.version_entity["data"] = copy.deepcopy(data)
        contexts[version] = context
        paths[context.representation_id] = path
    return contexts, paths


def test_listing_containers_keeps_the_script_as_is(load_context, tmp_path):
    """Listing keeps the node in the host record without copying it.

    Copying a Nuke node adds a copy of it to the script. Inventory actions
    and legacy loaders read the node from the record.
    """
    contexts, paths = _clip_contexts(tmp_path)
    get_plugin(load_context, "LoadClip", paths)
    assert_success(load_context.load_representations(
        "LoadClip", [contexts[1], contexts[2]]
    ))
    before = node_names()

    for _ in range(3):
        containers = own_containers(load_context, "LoadClip")
        assert len(containers) == 2

    assert node_names() == before
    assert all(
        container.transient_data["host_record"]["node"].fullName()
        == container.scene_identifier
        for container in containers
    )


def test_each_operation_is_one_named_undo_step(
    load_context, tmp_path, monkeypatch
):
    names = []

    @contextlib.contextmanager
    def undo_chunk(name=""):
        names.append(name)
        yield

    monkeypatch.setattr(nuke_plugin, "undo_chunk", undo_chunk)
    contexts, paths = _clip_contexts(tmp_path)
    get_plugin(load_context, "LoadClip", paths)
    get_plugin(load_context, "LoadImage", paths)

    assert_success(load_context.load_representations(
        "LoadClip", [contexts[1], contexts[1]]
    ))
    clips = own_containers(load_context, "LoadClip")
    assert_success(load_context.change_representations(
        [(clip, contexts[2]) for clip in clips]
    ))
    # Loads with one plugin and removes with another, in one operation
    assert_success(load_context.switch_containers(
        "LoadImage", [(clips[0], contexts[2])]
    ))
    assert_success(load_context.remove_containers(
        own_containers(load_context, "LoadImage")
    ))

    assert names == ["AYON Load", "AYON Update", "AYON Switch", "AYON Remove"]


def test_nodes_are_colored_by_latest_version(
    load_context, tmp_path, monkeypatch
):
    contexts, paths = _clip_contexts(tmp_path)
    plugin = get_plugin(load_context, "LoadClip", paths)
    requests = []
    monkeypatch.setattr(
        ayon_api,
        "get_last_versions",
        lambda project_name, product_ids, fields=None: requests.append(
            set(product_ids)
        ) or {PRODUCT_ID: {"id": "version-2"}},
    )

    result = load_context.load_representations(
        "LoadClip", [contexts[1], contexts[2], contexts[2]]
    )

    assert_success(result)
    colors = [
        int(nuke.toNode(container.scene_identifier)["tile_color"].value())
        for container in result.containers
    ]
    assert colors == [
        plugin.node_color_outdated,
        plugin.node_color_latest,
        plugin.node_color_latest,
    ]
    # One request for the whole batch
    assert requests == [{PRODUCT_ID}]


def test_switch_of_own_containers_colors_them_once(
    load_context, tmp_path, monkeypatch
):
    contexts, paths = _clip_contexts(tmp_path)
    get_plugin(load_context, "LoadClip", paths)
    assert_success(load_context.load_representations(
        "LoadClip", [contexts[1], contexts[1]]
    ))
    clips = own_containers(load_context, "LoadClip")
    requests = []
    monkeypatch.setattr(
        ayon_api,
        "get_last_versions",
        lambda project_name, product_ids, fields=None: requests.append(
            set(product_ids)
        ) or {PRODUCT_ID: {"id": "version-2"}},
    )

    result = load_context.switch_containers(
        "LoadClip", [(clip, contexts[2]) for clip in clips]
    )

    assert_success(result)
    assert all(
        imprinted_representation(clip) == repre_id(2) for clip in clips
    )
    assert requests == [{PRODUCT_ID}]


def test_switch_from_another_plugin_colors_once(
    load_context, tmp_path, monkeypatch
):
    contexts, paths = _clip_contexts(tmp_path)
    get_plugin(load_context, "LoadClip", paths)
    get_plugin(load_context, "LoadImage", paths)
    assert_success(
        load_context.load_representations("LoadImage", [contexts[1]])
    )
    (image,) = own_containers(load_context, "LoadImage")
    requests = []
    monkeypatch.setattr(
        ayon_api,
        "get_last_versions",
        lambda project_name, product_ids, fields=None: requests.append(
            set(product_ids)
        ) or {PRODUCT_ID: {"id": "version-2"}},
    )

    result = load_context.switch_containers(
        "LoadClip", [(image, contexts[2])]
    )

    assert_success(result)
    assert requests == [{PRODUCT_ID}]


def test_switch_from_another_plugin_keeps_place_and_connections(
    load_context, tmp_path
):
    contexts, paths = _clip_contexts(tmp_path, versions=(1,))
    get_plugin(load_context, "LoadClip", paths)
    get_plugin(load_context, "LoadImage", paths)
    assert_success(
        load_context.load_representations("LoadClip", [contexts[1]])
    )
    (clip,) = own_containers(load_context, "LoadClip")
    read = nuke.toNode(clip.scene_identifier)
    read.setXYpos(500, 300)
    blur = nuke.nodes.Blur()
    blur.setInput(0, read)

    result = load_context.switch_containers(
        "LoadImage", [(clip, contexts[1])]
    )

    assert_success(result)
    assert not own_containers(load_context, "LoadClip")
    (image,) = own_containers(load_context, "LoadImage")
    node = nuke.toNode(image.scene_identifier)
    assert blur.input(0).fullName() == node.fullName()
    assert (node.xpos(), node.ypos()) == (500, 300)


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Also on develop: the imprinted option reads back as the string"
        " 'False', which is true"
    ),
)
def test_clip_update_keeps_the_frame_range_option(load_context, tmp_path):
    """The option chosen on load is read back from the node on update."""
    contexts, paths = _clip_contexts(tmp_path)
    get_plugin(load_context, "LoadClip", paths)
    assert_success(load_context.load_representations(
        "LoadClip",
        [LoadItem(contexts[1], options={"set_frame_range": False})],
    ))
    (clip,) = own_containers(load_context, "LoadClip")
    read = nuke.toNode(clip.scene_identifier)
    read["first"].setValue(5)
    read["last"].setValue(7)

    assert_success(
        load_context.change_representations([(clip, contexts[2])])
    )

    assert (read["first"].value(), read["last"].value()) == (5, 7)


def test_switch_connects_what_followed_the_members(load_context, tmp_path):
    """The removed clip's retime fed the Blur, the new node feeds it now."""
    retime = {
        "retime": True,
        "speed": 1,
        "timewarps": [
            {"Class": "TimeWarp", "name": "TimeWarp1", "lookup": 1.0}
        ],
    }
    contexts, paths = _clip_contexts(tmp_path, versions=(1,), data=retime)
    get_plugin(load_context, "LoadClip", paths)
    get_plugin(load_context, "LoadImage", paths)
    assert_success(
        load_context.load_representations("LoadClip", [contexts[1]])
    )
    (clip,) = own_containers(load_context, "LoadClip")
    (timewarp,) = nuke.allNodes(filter="TimeWarp")
    blur = nuke.nodes.Blur()
    blur.setInput(0, timewarp)

    result = load_context.switch_containers(
        "LoadImage", [(clip, contexts[1])]
    )

    assert_success(result)
    assert not nuke.allNodes(filter="TimeWarp")
    (image,) = own_containers(load_context, "LoadImage")
    assert blur.input(0).fullName() == image.scene_identifier


def test_update_reports_the_container_it_replaced(load_context, tmp_path):
    """The update recreates a renamed backdrop under its original name."""
    contexts = {}
    paths = {}
    for version in (1, 2):
        path = write_file("nodes", tmp_path / f"v{version}")
        contexts[version] = make_context(
            "nukenodes", "nk", "nk", version, path
        )
        paths[repre_id(version)] = path
    get_plugin(load_context, "LoadBackdropNodes", paths)
    assert_success(
        load_context.load_representations("LoadBackdropNodes", [contexts[1]])
    )
    (container,) = own_containers(load_context, "LoadBackdropNodes")
    nuke.toNode(container.scene_identifier).setName("renamedBackdrop")
    (container,) = own_containers(load_context, "LoadBackdropNodes")

    result = load_context.change_representations([(container, contexts[2])])

    assert_success(result)
    (new_container,) = result.containers
    assert new_container.scene_identifier != "renamedBackdrop"
    assert imprinted_representation(new_container) == repre_id(2)
    # Listed again, without the replaced container
    assert [
        listed.scene_identifier
        for listed in load_context.get_containers().values()
    ] == [new_container.scene_identifier]


def test_clip_update_replaces_its_retime(load_context, tmp_path):
    retime = {
        "retime": True,
        "speed": 1,
        "timewarps": [
            {"Class": "TimeWarp", "name": "TimeWarp1", "lookup": 1.0}
        ],
    }
    contexts, paths = _clip_contexts(tmp_path, data=retime)
    get_plugin(load_context, "LoadClip", paths)
    assert_success(load_context.load_representations(
        "LoadClip", [contexts[1], contexts[1]]
    ))

    for version in (2, 1):
        containers = own_containers(load_context, "LoadClip")
        assert_success(load_context.change_representations(
            [(container, contexts[version]) for container in containers]
        ))

    # One TimeWarp per read node, with the id of its read node
    timewarps = nuke.allNodes(filter="TimeWarp")
    reads = nuke.allNodes(filter="Read")
    assert len(timewarps) == 2
    assert sorted(node["containerId"].value() for node in timewarps) == (
        sorted(node["containerId"].value() for node in reads)
    )

    assert_success(load_context.remove_containers(
        own_containers(load_context, "LoadClip")
    ))
    assert not nuke.allNodes(filter="TimeWarp")


@pytest.mark.parametrize(
    "identifier, expected",
    [
        ("SetFrameRangeLoader", (1001, 1010)),
        ("SetFrameRangeWithHandlesLoader", (991, 1020)),
    ],
)
def test_frame_range_actions_load_no_container(
    load_context, monkeypatch, identifier, expected
):
    frame_ranges = []
    # Not in `lib`, see the load API report
    monkeypatch.setattr(
        lib,
        "update_frame_range",
        lambda start, end: frame_ranges.append((start, end)),
        raising=False,
    )
    context = make_context("camera", "abc", "abc", 1, "/camera.abc")
    context.version_entity["attrib"].update(handleStart=10, handleEnd=10)

    result = load_context.load_representations(identifier, [context])

    assert_success(result)
    assert not result.containers
    assert frame_ranges == [expected]


def test_matchmove_runs_its_script(load_context, tmp_path):
    path = tmp_path / "track.py"
    path.write_text(
        "import nuke\n"
        "nuke.createNode('NoOp', 'name matchmoveTrack', inpanel=False)\n"
    )
    get_plugin(load_context, "MatchmoveLoader", {repre_id(1): path.as_posix()})
    context = make_context("matchmove", "py", "py", 1, path.as_posix())

    result = load_context.load_representations("MatchmoveLoader", [context])

    assert_success(result)
    assert not result.containers
    assert nuke.toNode("matchmoveTrack") is not None
