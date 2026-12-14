"""Opening a workfile that has errors in it.

Nuke reads the rest of a script and then raises for errors in it, like a
node of a plugin that isn't installed. The workfile still opens, as with
File > Open: it gets its name and the script load callbacks run. A file that
can't be read still raises.
"""

import nuke
import pytest

from ayon_nuke.api import workio

SCRIPT = """Blur {
 inputs 0
 name before
}
NotAPlugin {
 name broken
}
Grade {
 inputs 0
 name after
}
"""


@pytest.fixture
def script_load_names():
    """Root names the `onScriptLoad` callbacks saw."""
    names = []

    def callback():
        names.append(nuke.root().name())

    nuke.addOnScriptLoad(callback)
    yield names
    nuke.removeOnScriptLoad(callback)


def test_script_with_errors_opens(tmp_path, script_load_names):
    path = tmp_path / "sh010_comp_v001.nk"
    path.write_text(SCRIPT)
    path = path.as_posix()

    assert workio.open_file(path)

    assert sorted(node.name() for node in nuke.allNodes()) == [
        "after",
        "before",
    ]
    assert nuke.root().name() == path
    assert not nuke.root().modified()
    assert script_load_names == [path]


def test_missing_file_raises(tmp_path):
    with pytest.raises(RuntimeError, match="couldn't read file"):
        workio.open_file((tmp_path / "missing.nk").as_posix())
