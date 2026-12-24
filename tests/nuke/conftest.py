"""Fixtures shared by the in-Nuke tests."""

import copy
import json

import nuke
import pytest

# Settings the load plugins and their colorspace lookups read
LOAD_SETTINGS = {
    "core": {
        "imageio": {
            "file_rules": {"activate_global_file_rules": False, "rules": []},
        },
    },
    "nuke": {
        "imageio": {
            "file_rules": {"activate_host_rules": False, "rules": []},
            "regex_inputs": {"inputs": []},
        },
    },
}


@pytest.fixture(autouse=True)
def clean_script():
    """Every test starts and ends with an empty Nuke script."""
    nuke.scriptClear()
    yield
    nuke.scriptClear()


class RecordingLog:
    """Stands in for a loader's `log`, keeps what was logged."""

    def __init__(self):
        self.warnings = []

    def warning(self, message, *args):
        self.warnings.append(message % args if args else message)

    def info(self, *args, **kwargs):
        pass

    def error(self, *args, **kwargs):
        pass

    def debug(self, *args, **kwargs):
        pass


@pytest.fixture
def make_effect_file(tmp_path):
    """Write an effect JSON like the one the Effect publish makes.

    `nodes` is a list of `(node class, knob values)`, in track order.
    Returns the path of the file.
    """
    counter = {"n": 0}

    def _make(nodes):
        counter["n"] += 1
        data = {"assignTo": "plateMain"}
        for index, (node_class, knobs) in enumerate(nodes):
            data[f"{node_class}{index}"] = {
                "class": node_class,
                "trackIndex": index,
                "subTrackIndex": 0,
                "node": knobs,
            }
        path = tmp_path / f"effect_{counter['n']}.json"
        path.write_text(json.dumps(data))
        return str(path)

    return _make


@pytest.fixture
def make_plugin(monkeypatch):
    """Make a load plugin the way `LoadContext` does, without the server.

    Call it with the plugin class and optionally the project settings.
    """
    from ayon_core.pipeline.load import LoadContext
    from ayon_nuke.api import NukeHost

    monkeypatch.setenv("AYON_PROJECT_NAME", "test")
    load_context = LoadContext(NukeHost())

    def _make(plugin_cls, project_settings=None):
        if project_settings is None:
            project_settings = copy.deepcopy(LOAD_SETTINGS)
        return plugin_cls(load_context, project_settings)

    return _make


@pytest.fixture
def load_context(monkeypatch):
    """A `LoadContext` of the Nuke host with the add-on's load plugins.

    Project 'test' with `LOAD_SETTINGS`, without the server. The latest
    versions for the node colors are the version ids in the returned
    context's `latest_version_ids`, by product id.
    """
    import ayon_api
    from ayon_core.pipeline.load import (
        LoadContext,
        deregister_load_plugin_path,
        register_load_plugin_path,
    )
    from ayon_nuke.api import NukeHost
    from ayon_nuke.api.pipeline import LOAD_PATH

    monkeypatch.setenv("AYON_PROJECT_NAME", "test")
    monkeypatch.setattr(
        LoadContext,
        "get_project_settings",
        lambda self: copy.deepcopy(LOAD_SETTINGS),
    )
    latest_version_ids = {}
    monkeypatch.setattr(
        ayon_api,
        "get_last_versions",
        lambda project_name, product_ids, fields=None: {
            product_id: {"id": latest_version_ids[product_id]}
            for product_id in product_ids
            if product_id in latest_version_ids
        },
    )
    register_load_plugin_path(LOAD_PATH)
    context = LoadContext(NukeHost())
    context.latest_version_ids = latest_version_ids
    yield context
    deregister_load_plugin_path(LOAD_PATH)


@pytest.fixture
def loader(monkeypatch, make_plugin):
    """Build a `LoadEffects` that reads the effect file given to `load`.

    Returns `(load_effects, set_file)`: the loader instance and a function
    that sets the JSON file the next load or update reads. The loader's log
    is a `RecordingLog`.
    """
    from ayon_nuke.plugins.load import load_effects
    from ayon_nuke.plugins.load.load_effects import LoadEffects

    files = {}
    log = RecordingLog()
    # `LoadEffectsInputProcess` is a separate class of the same family.
    for cls in (LoadEffects, load_effects.LoadEffectsInputProcess):
        monkeypatch.setattr(
            cls,
            "filepath_from_context",
            lambda self, context: files["path"],
        )
        monkeypatch.setattr(cls, "log", log, raising=False)
        # Each loader has its own setting, empty by default.
        monkeypatch.setattr(cls, "skip_node_classes", [])
    # Whatever a test sets, the class attribute goes back afterwards.
    monkeypatch.setattr(LoadEffects, "exposed_knobs", [])
    load_effects_ = make_plugin(LoadEffects)
    load_effects_.log = log
    return load_effects_, lambda path: files.update(path=path)


@pytest.fixture
def new_group():
    """Create an empty group node the way the loader does."""

    def _new():
        nuke.endGroup()
        return nuke.createNode("Group", "name Effect_1", inpanel=False)

    return _new
