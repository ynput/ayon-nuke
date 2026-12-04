"""`WorkfileSettings` queries the context entities once, on first use.

It queried the folder and task on construction, again for its template
data and a third time for the OCIO config preset, also when it only set
the favorites on script open.
"""

import ayon_api
import pytest

from ayon_nuke.api import lib

PROJECT_NAME = "test_workfile_settings"
FOLDER_PATH = "/sq010/sh010"
TASK_NAME = "comp"
PROJECT = {"name": PROJECT_NAME, "code": "tws", "taskTypes": []}
FOLDER = {"id": "folder-id", "path": FOLDER_PATH, "folderType": "Shot"}
PROJECT_SETTINGS = {"nuke": {}}
TASK = {
    "name": TASK_NAME,
    "taskType": "Compositing",
    "attrib": {
        "fps": 25.0,
        "frameStart": 1001,
        "frameEnd": 1024,
        "handleStart": 0,
        "handleEnd": 0,
        "resolutionWidth": 1920,
        "resolutionHeight": 1080,
        "pixelAspect": 1.0,
    },
}


class _Stop(Exception):
    pass


@pytest.fixture
def queries(monkeypatch):
    """Record the entity queries, served from the constants above."""
    calls = []

    def get_project_entity_from_cache(cls, project_name):
        calls.append("project")
        return PROJECT

    def get_folder_by_path(project_name, folder_path, *args, **kwargs):
        calls.append("folder")
        return FOLDER

    def get_task_by_name(project_name, folder_id, task_name, *args, **kw):
        assert folder_id == FOLDER["id"]
        calls.append("task")
        return TASK

    monkeypatch.setattr(
        lib.Anatomy,
        "get_project_entity_from_cache",
        classmethod(get_project_entity_from_cache),
    )
    monkeypatch.setattr(ayon_api, "get_folder_by_path", get_folder_by_path)
    monkeypatch.setattr(ayon_api, "get_task_by_name", get_task_by_name)
    monkeypatch.setattr(
        lib,
        "get_template_data",
        lambda *args, settings=None: (*args, settings),
    )
    monkeypatch.setattr(lib, "get_current_project_name", lambda: PROJECT_NAME)
    monkeypatch.setattr(lib, "get_current_folder_path", lambda: FOLDER_PATH)
    monkeypatch.setattr(lib, "get_current_task_name", lambda: TASK_NAME)
    return calls


def test_nothing_is_queried_on_construction(queries):
    lib.WorkfileSettings(project_settings=PROJECT_SETTINGS)

    assert queries == []


def test_entities_are_queried_once(queries):
    settings = lib.WorkfileSettings(project_settings=PROJECT_SETTINGS)

    settings.reset_resolution()
    settings.reset_frame_range_handles()
    formatting_data = settings.formatting_data

    assert sorted(queries) == ["folder", "project", "task"]
    assert formatting_data == (PROJECT, FOLDER, TASK, "nuke", PROJECT_SETTINGS)
    assert settings.formatting_data is formatting_data


def test_config_preset_gets_the_template_data(monkeypatch, queries):
    received = {}

    def get_preset(**kwargs):
        received.update(kwargs)
        raise _Stop

    monkeypatch.setattr(
        lib, "get_current_context_imageio_config_preset", get_preset
    )
    settings = lib.WorkfileSettings(project_settings=PROJECT_SETTINGS)

    with pytest.raises(_Stop):
        settings.set_root_colorspace({})

    assert received["template_data"] is settings.formatting_data
    assert sorted(queries) == ["folder", "project", "task"]
