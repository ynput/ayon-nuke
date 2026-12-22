"""Starting a new workfile from the Workfiles tool.

The current script is cleared in place without saving it. Its new Root
gets the same setup as a new script at launch, once Nuke finished creating
it: the context settings and the workfile template build.
"""

import nuke
import pytest
from qtpy import QtCore

from ayon_nuke.api import pipeline
from ayon_nuke.api.pipeline import NukeHost


@pytest.fixture
def new_script_setups(monkeypatch):
    """Record the new script setup of `on_root_create`.

    Returns the current workfile seen by each setup.
    """
    setups = []
    monkeypatch.setattr(
        pipeline,
        "_on_root_create",
        lambda: setups.append(pipeline.current_file()),
    )
    nuke.addOnCreate(pipeline.on_root_create, nodeClass="Root")
    yield setups
    nuke.removeOnCreate(pipeline.on_root_create, nodeClass="Root")


def test_create_new_workfile(new_script_setups, tmp_path):
    path = (tmp_path / "sh010_comp_v001.nk").as_posix()
    nuke.nodes.Blur(name="Saved")
    nuke.scriptSaveAs(path)
    nuke.nodes.Grade(name="Unsaved")
    with open(path) as stream:
        saved = stream.read()

    host = NukeHost()
    assert host.supports_new_workfile
    host.create_new_workfile(None)
    assert new_script_setups == []
    QtCore.QCoreApplication.processEvents()

    assert nuke.allNodes() == []
    assert host.get_current_workfile() is None
    assert new_script_setups == [None]
    with open(path) as stream:
        assert stream.read() == saved
