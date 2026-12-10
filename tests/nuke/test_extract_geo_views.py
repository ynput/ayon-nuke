"""Tests for the model and camera extract in a script with several views.

A WriteGeo node writes one view: executing it for all views of a stereo
script fails with "cannot be executed for multiple views" (#51).
"""

import nuke
import pyblish.api
import pytest

from ayon_nuke.plugins.publish import extract_camera
from ayon_nuke.plugins.publish.extract_camera import ExtractCamera
from ayon_nuke.plugins.publish.extract_model import ExtractModel

FIRST_FRAME = 1001
LAST_FRAME = 1003


@pytest.fixture(params=["single view", "two views"])
def views(request):
    """Set the frame range and the views of the script, return the views."""
    root = nuke.root()
    root["first_frame"].setValue(FIRST_FRAME)
    root["last_frame"].setValue(LAST_FRAME)
    if request.param == "two views":
        nuke.addView("right")
    else:
        assert len(nuke.views()) == 1
    return nuke.views()


def _instance(node, product_name, staging_dir):
    context = pyblish.api.Context()
    context.data.update({"handleStart": 0, "handleEnd": 0})
    instance = context.create_instance(product_name)
    instance.data.update({
        "productName": product_name,
        "stagingDir": str(staging_dir).replace("\\", "/"),
        "transientData": {"node": node},
    })
    return instance


def test_extract_model(views, tmp_path):
    nuke.endGroup()
    card = nuke.createNode("Card2", inpanel=False)
    scene = nuke.createNode("Scene", inpanel=False)
    scene.setInput(0, card)
    instance = _instance(scene, "modelMain", tmp_path)

    ExtractModel().process(instance)

    assert (tmp_path / "modelMain.abc").is_file()
    assert not nuke.allNodes("WriteGeo")


def _read_camera(path, frame):
    """Return the translate and focal of the camera in a file at `frame`."""
    camera = nuke.createNode("Camera2", inpanel=False)
    camera.setInput(0, None)
    camera["file"].setValue(str(path).replace("\\", "/"))
    camera["read_from_file"].setValue(True)
    camera.forceValidate()
    translate = [
        camera["translate"].getValueAt(frame, index) for index in range(3)
    ]
    return translate, camera["focal"].getValueAt(frame)


def _camera(node_class, views):
    """Create a camera, split per view when the script has several views."""
    nuke.endGroup()
    camera = nuke.createNode(node_class, inpanel=False)
    camera["translate"].setValue([1, 2, 3])
    camera["focal"].setValue(35)
    if len(views) > 1:
        for knob_name, value in (("translate", [10, 20, 30]), ("focal", 85)):
            camera[knob_name].splitView(views[1])
            camera[knob_name].setValue(value, view=views[1])
    return camera


@pytest.mark.parametrize("node_class", ["Camera2", "Camera4"])
@pytest.mark.parametrize("file_type", ["abc", "fbx"])
def test_extract_camera(views, file_type, node_class, tmp_path, monkeypatch):
    """The camera of the first view is exported, also when split per view."""
    monkeypatch.setattr(
        extract_camera,
        "get_publish_config",
        lambda: {"ExtractCameraFormat": {"export_camera_format": file_type}},
    )
    camera = _camera(node_class, views)
    instance = _instance(camera, "cameraMain", tmp_path)

    ExtractCamera().process(instance)

    path = tmp_path / f"cameraMain.{file_type}"
    assert path.is_file()
    assert not nuke.allNodes("WriteGeo")
    if file_type == "abc":
        assert _read_camera(path, FIRST_FRAME) == ([1, 2, 3], 35)


@pytest.mark.parametrize("node_class", ["Camera2", "Camera4"])
def test_bake_camera_view(node_class):
    """The camera bake reads the knob values of the given view."""
    nuke.addView("right")
    camera = _camera(node_class, nuke.views())
    focal = camera["focal"]
    focal.setAnimated(view="right")
    focal.setValueAt(85, FIRST_FRAME, view="right")
    focal.setValueAt(100, LAST_FRAME, view="right")

    baked = extract_camera.bakeCameraWithAxeses(
        camera, f"{FIRST_FRAME}-{LAST_FRAME}", "right"
    )

    translate = baked["translate"]
    assert [translate.getValueAt(FIRST_FRAME, i) for i in range(3)] == [
        10, 20, 30
    ]
    focal = baked["focal"]
    assert [focal.getValueAt(FIRST_FRAME), focal.getValueAt(LAST_FRAME)] == [
        85, 100
    ]
