"""Retime nodes `LoadClip` re-creates on update stay members of the read.

The re-created TimeWarp used to get an empty container id, so the next
update did not clear it (a second TimeWarp was added) and Load Effects
could not see that the read node has a retime.
"""

import nuke
import pytest

from ayon_nuke.plugins.load.load_clip import LoadClip

VERSION_ATTRIBUTES = {"handleStart": 0, "frameStart": 1001, "frameEnd": 1010}
VERSION_DATA = {
    "speed": 1,
    "timewarps": [{"Class": "TimeWarp", "name": "TimeWarp1", "lookup": 1.0}],
}


def _loaded_read():
    read = nuke.nodes.Read()
    knob = nuke.String_Knob(LoadClip.container_id_knob)
    read.addKnob(knob)
    knob.setValue("read-container-id")
    return read


def _timewarp_container_ids():
    return [
        node[LoadClip.container_id_knob].value()
        for node in nuke.allNodes(filter="TimeWarp")
    ]


@pytest.fixture
def make_retimes(make_plugin):
    """Re-create the retime of a read node as a `LoadClip` update does."""

    def _make_retimes(read):
        loader = make_plugin(LoadClip)
        container_id = loader.get_container_id(read)
        members = [
            node for node in nuke.allNodes()
            if node is not read
            and loader.get_container_id(node) == container_id
        ]
        loader._make_retimes(
            read, VERSION_ATTRIBUTES, VERSION_DATA, container_id, members
        )

    return _make_retimes


def test_update_retime_keeps_the_read_container_id(make_retimes):
    read = _loaded_read()

    make_retimes(read)

    assert _timewarp_container_ids() == ["read-container-id"]


def test_second_update_replaces_the_retime(make_retimes):
    read = _loaded_read()

    make_retimes(read)
    make_retimes(read)

    assert _timewarp_container_ids() == ["read-container-id"]
