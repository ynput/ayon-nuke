"""Placeholder layout after the siblings branch was removed (ayon-nuke#399).

`post_placeholder_process` of the load and create placeholder plugins, with
"keep placeholder" and no earlier children: the nodes around the placeholder
make room for what was built, the built nodes take over the placeholder's
connections, and no `*_init` knob is written any more.
"""

import nuke
import pytest

from ayon_nuke.api.lib import get_extreme_positions
from ayon_nuke.plugins.workfile_build.create_placeholder import (
    NukePlaceholderCreatePlugin,
)
from ayon_nuke.plugins.workfile_build.load_placeholder import (
    NukePlaceholderLoadPlugin,
)

INIT_KNOBS = ("x_init", "y_init", "w_init", "h_init")


class Item:
    """The part of a placeholder item the plugins use."""

    def __init__(self, node, **data):
        self.scene_identifier = node.fullName()
        self.data = {
            "nb_children": 0,
            "keep_placeholder": True,
            "group_name": "",
            "siblings": [],
            "last_repre_id": "repre",
            "nodes_init": nuke.allNodes(),
            **data,
        }


class Builder:
    """Stands in for the template builder, which needs a server."""

    def get_shared_populate_data(self, key):
        return None

    def set_shared_populate_data(self, key, value):
        pass


@pytest.fixture(
    params=[NukePlaceholderLoadPlugin, NukePlaceholderCreatePlugin]
)
def plugin(request):
    return request.param(Builder())


def build_nodes():
    """Two connected nodes, spread over more than a placeholder's size."""
    first = nuke.nodes.Grade()
    second = nuke.nodes.Blur(inputs=[first])
    first.setXYpos(0, 0)
    second.setXYpos(300, 300)
    return first, second


def scene(plugin, **data):
    """Placeholder with a source above it and a node below it, plus the
    nodes around it, then the nodes the placeholder builds.
    """
    source = nuke.nodes.Constant()
    placeholder = nuke.nodes.NoOp(inputs=[source])
    placeholder.setName("PLACEHOLDER")
    placeholder.setXYpos(100, 100)
    consumer = nuke.nodes.Grade(inputs=[placeholder])
    right = nuke.nodes.Dot(xpos=500, ypos=100)
    below = nuke.nodes.Dot(xpos=100, ypos=500)
    left = nuke.nodes.Dot(xpos=-200, ypos=-200)
    backdrop = nuke.nodes.BackdropNode(
        xpos=50, ypos=50, bdwidth=200, bdheight=200
    )
    item = Item(placeholder, **data)
    first, second = build_nodes()
    return item, {
        "source": source,
        "placeholder": placeholder,
        "consumer": consumer,
        "right": right,
        "below": below,
        "left": left,
        "backdrop": backdrop,
        "first": first,
        "second": second,
    }


def test_layout_makes_room_for_built_nodes(plugin):
    item, n = scene(plugin)
    before = {
        k: (n[k].xpos(), n[k].ypos())
        for k in ("right", "below", "left")
    }
    width, height = n["backdrop"].screenWidth(), n["backdrop"].screenHeight()
    ph = n["placeholder"]
    ph_w, ph_h = ph.screenWidth(), ph.screenHeight()

    plugin.post_placeholder_process(item, False)

    min_x, min_y, max_x, max_y = get_extreme_positions(
        [n["first"], n["second"]]
    )
    diff_x = max_x - min_x - ph_w
    diff_y = max_y - min_y - ph_h
    assert diff_x > 0 and diff_y > 0
    # Built nodes start at the placeholder.
    assert (n["first"].xpos(), n["first"].ypos()) == (ph.xpos(), ph.ypos())
    # Right of and below the placeholder: moved by the size difference.
    assert n["right"].xpos() == before["right"][0] + diff_x
    assert n["below"].ypos() == before["below"][1] + diff_y
    # Left of and above the placeholder: not moved.
    assert (n["left"].xpos(), n["left"].ypos()) == before["left"]
    # The backdrop around the placeholder grows instead of moving.
    assert n["backdrop"].xpos() == 50 and n["backdrop"].ypos() == 50
    assert n["backdrop"].knob("bdwidth").value() == width + diff_x
    assert n["backdrop"].knob("bdheight").value() == height + diff_y


def test_built_nodes_take_over_placeholder_connections(plugin):
    item, n = scene(plugin)

    plugin.post_placeholder_process(item, False)

    assert n["first"].input(0) == n["source"]
    assert n["consumer"].input(0) == n["second"]


def test_no_init_knobs_are_written(plugin):
    item, n = scene(plugin)

    plugin.post_placeholder_process(item, False)

    for node in nuke.allNodes():
        for name in INIT_KNOBS:
            assert name not in node.knobs(), (node.name(), name)


def test_nodes_stay_when_they_fit_the_placeholder(plugin):
    source = nuke.nodes.Constant()
    placeholder = nuke.nodes.NoOp(inputs=[source], xpos=100, ypos=100)
    right = nuke.nodes.Dot(xpos=500, ypos=100)
    below = nuke.nodes.Dot(xpos=100, ypos=500)
    item = Item(placeholder)
    nuke.nodes.Grade()  # one node: no larger than the placeholder

    plugin.post_placeholder_process(item, False)

    assert (right.xpos(), right.ypos()) == (500, 100)
    assert (below.xpos(), below.ypos()) == (100, 500)


def test_update_nodes_returns_without_moving_when_nodes_fit():
    plugin = NukePlaceholderLoadPlugin(Builder())
    placeholder = nuke.nodes.NoOp(xpos=100, ypos=100)
    other = nuke.nodes.Dot(xpos=500, ypos=500)
    created = nuke.nodes.Grade(xpos=100, ypos=100)

    plugin._update_nodes(Item(placeholder), nuke.allNodes(), [created])

    assert (other.xpos(), other.ypos()) == (500, 500)


def test_move_to_group_pastes_nodes_into_the_group(plugin):
    group = nuke.nodes.Group(name="Inner")
    group.begin()
    inner_placeholder = nuke.nodes.NoOp(name="PLACEHOLDER")
    nuke.endGroup()
    item = Item(inner_placeholder, group_name="Inner")
    node = nuke.nodes.Grade(name="Moved")

    pasted = plugin._move_to_placeholder_group(item, [node])

    nuke.root().begin()
    assert [p.fullName() for p in pasted] == ["Inner.Moved"]
    assert nuke.toNode("Moved") is None
    assert nuke.toNode("Inner.Moved") is not None


def test_move_to_group_without_group_name_keeps_nodes(plugin):
    placeholder = nuke.nodes.NoOp()
    node = nuke.nodes.Grade(name="Stay")
    item = Item(placeholder)

    result = plugin._move_to_placeholder_group(item, [node])

    assert result == [node]
    assert nuke.toNode("Stay") is node
