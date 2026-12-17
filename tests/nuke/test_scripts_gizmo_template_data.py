"""The gizmo menu only queries context template data for templated paths."""

import platform

import pytest

from ayon_nuke.api import lib

PLATFORM = platform.system().lower()


class _GizmoMenu:
    def __init__(self, title, icon=None):
        self.icon = icon
        self.paths = []

    def add_gizmo_path(self, gizmo_paths):
        self.paths.extend(gizmo_paths)

    def build_from_configuration(self, configuration):
        pass


@pytest.fixture
def template_data_calls(monkeypatch):
    calls = []

    def get_template_data():
        calls.append(True)
        return {"root": {"work": "C:/projects"}}

    monkeypatch.setattr(
        lib, "get_current_context_template_data_and_environ",
        get_template_data,
    )
    monkeypatch.setattr(lib, "GizmoMenu", _GizmoMenu)
    return calls


def _set_gizmo_paths(monkeypatch, paths):
    item = {
        "toolbar_menu_name": "Test Gizmo",
        "toolbar_icon_path": {PLATFORM: ""},
        "options": "gizmo_source_dir",
        "gizmo_source_dir": {PLATFORM: paths},
        "gizmo_definition": [],
    }
    monkeypatch.setattr(
        lib,
        "get_current_project_settings",
        lambda: {"nuke": {"gizmo": [item]}},
    )


def test_plain_paths_skip_the_query(monkeypatch, template_data_calls):
    _set_gizmo_paths(monkeypatch, ["C:/gizmos/a", "C:/gizmos/b"])

    lib.add_scripts_gizmo()

    assert template_data_calls == []


def test_templated_paths_query_once(monkeypatch, template_data_calls):
    _set_gizmo_paths(
        monkeypatch, ["{root[work]}/gizmos/a", "{root[work]}/gizmos/b"]
    )

    lib.add_scripts_gizmo()

    assert template_data_calls == [True]
