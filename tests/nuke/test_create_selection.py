"""Creating with "Use selection" on.

"Use selection" is on by default, so the first create in a new script has
nothing selected. With nothing selected a creator acts as if nothing was
selected: a write is not connected, a camera or shapes creator makes a new
node. A selection that doesn't fit the creator still raises.
"""

import nuke
import pytest

from ayon_nuke.api import NukeCreatorError
from ayon_nuke.plugins.create.create_camera import CreateCamera
from ayon_nuke.plugins.create.create_silhouette_shapes import (
    CreateSilhouetteShapes,
)
from ayon_nuke.plugins.create.create_source import CreateSource
from ayon_nuke.plugins.create.create_write_image import CreateWriteImage
from ayon_nuke.plugins.create.create_write_prerender import (
    CreateWritePrerender,
)
from ayon_nuke.plugins.create.create_write_render import CreateWriteRender

USE_SELECTION = {"use_selection": True}
WRITE_CREATORS = [CreateWriteRender, CreateWritePrerender, CreateWriteImage]


def _creator(cls):
    """Creator instance without the create context, enough to select."""
    return cls.__new__(cls)


def _nodes(*node_classes):
    nuke.endGroup()
    return [
        nuke.createNode(node_class, inpanel=False)
        for node_class in node_classes
    ]


def _select(*nodes):
    for node in nuke.allNodes():
        node.setSelected(node in nodes)


@pytest.mark.parametrize("creator_cls", WRITE_CREATORS)
def test_write_with_nothing_selected(creator_cls):
    _nodes("CheckerBoard2")
    _select()

    creator = _creator(creator_cls)

    assert creator._get_current_selected_nodes(USE_SELECTION) == []


@pytest.mark.parametrize("creator_cls", WRITE_CREATORS)
def test_write_with_one_node_selected(creator_cls):
    source, _ = _nodes("CheckerBoard2", "Blur")
    _select(source)

    creator = _creator(creator_cls)

    assert creator._get_current_selected_nodes(USE_SELECTION) == [source]


@pytest.mark.parametrize("creator_cls", WRITE_CREATORS)
def test_write_with_several_nodes_selected(creator_cls):
    nodes = _nodes("CheckerBoard2", "Blur")
    _select(*nodes)

    creator = _creator(creator_cls)

    with pytest.raises(NukeCreatorError, match="Select only one node"):
        creator._get_current_selected_nodes(USE_SELECTION)


@pytest.mark.parametrize(
    "creator_cls", [CreateCamera, CreateSilhouetteShapes]
)
def test_node_creator_with_nothing_selected(creator_cls):
    _nodes("Roto", "Blur")
    _select()

    creator = _creator(creator_cls)

    assert creator._get_current_selected_nodes(USE_SELECTION) == []


def test_node_creator_with_other_class_selected():
    _select(*_nodes("Blur"))

    creator = _creator(CreateCamera)

    with pytest.raises(NukeCreatorError, match="Select a Camera node."):
        creator._get_current_selected_nodes(USE_SELECTION)


def test_node_creator_filters_on_several_classes():
    roto, roto_paint, blur = _nodes("Roto", "RotoPaint", "Blur")
    _select(roto, roto_paint, blur)

    creator = _creator(CreateSilhouetteShapes)

    selected = creator._get_current_selected_nodes(USE_SELECTION)
    assert set(selected) == {roto, roto_paint}


def test_source_with_nothing_selected():
    _nodes("Read")
    _select()

    creator = _creator(CreateSource)

    with pytest.raises(NukeCreatorError, match="Select a Read node."):
        creator.create("sourceMain", {}, USE_SELECTION)
