"""Resetting the resolution sets the task's format on the root.

Nuke reads the decimals of a format string with the process locale, so with
a comma as decimal separator `1.00` would end up in the format's name.
"""

import locale

import nuke
import pytest

from ayon_nuke.api import lib

COMMA_LOCALES = ("es_ES.UTF-8", "es_ES.utf8", "de_DE.UTF-8", "es-ES")


@pytest.fixture
def comma_locale():
    """Use a numeric locale with a comma as decimal separator."""
    previous = locale.setlocale(locale.LC_NUMERIC)
    try:
        for name in COMMA_LOCALES:
            try:
                locale.setlocale(locale.LC_NUMERIC, name)
            except locale.Error:
                continue
            if locale.localeconv()["decimal_point"] == ",":
                break
        else:
            pytest.skip(
                "No locale with a comma as decimal separator is installed, "
                "tried: {}".format(", ".join(COMMA_LOCALES))
            )
        yield
    finally:
        locale.setlocale(locale.LC_NUMERIC, previous)


@pytest.fixture
def reset_resolution(monkeypatch):
    """Reset the resolution to a task format named `name`."""

    def _reset(name, width, height, pixel_aspect):
        monkeypatch.setattr(lib, "get_current_project_name", lambda: name)
        workfile_settings = object.__new__(lib.WorkfileSettings)
        workfile_settings._task_entity = {
            "attrib": {
                "resolutionWidth": width,
                "resolutionHeight": height,
                "pixelAspect": pixel_aspect,
            }
        }
        workfile_settings.reset_resolution()

    return _reset


def root_format():
    root_format = nuke.root().format()
    return (
        root_format.name(),
        root_format.width(),
        root_format.height(),
        root_format.pixelAspect(),
    )


@pytest.mark.usefixtures("comma_locale")
@pytest.mark.parametrize("pixel_aspect", [1.0, 2.0, 0.5, 1.33, 1.0667])
def test_new_format_with_comma_locale(reset_resolution, pixel_aspect):
    name = f"ayon_new_{str(pixel_aspect).replace('.', '_')}"

    reset_resolution(name, 3840, 2160, pixel_aspect)

    assert root_format() == (
        name, 3840, 2160, pytest.approx(pixel_aspect, abs=1e-4)
    )


@pytest.mark.parametrize("name", ["2024_show", "nan_show", "inf_show"])
def test_new_format_name_reads_like_a_number(reset_resolution, name):
    reset_resolution(name, 3840, 2160, 2.0)

    assert root_format() == (name, 3840, 2160, 2.0)


def test_existing_format_is_updated(reset_resolution):
    nuke.addFormat("1920 1080 ayon_existing")

    reset_resolution("ayon_existing", 2048, 858, 2.0)

    assert root_format() == ("ayon_existing", 2048, 858, 2.0)


def test_existing_anamorphic_format_is_reset_to_square(reset_resolution):
    """The placeholder pixel aspect and the task's one are the same here."""
    nuke.addFormat("1920 1080 2 ayon_anamorphic")

    reset_resolution("ayon_anamorphic", 1920, 1080, 1.0)

    assert root_format() == ("ayon_anamorphic", 1920, 1080, 1.0)


@pytest.mark.parametrize("pixel_aspect", [None, 0, -1.0])
def test_invalid_task_attributes_keep_the_format(
    reset_resolution, monkeypatch, pixel_aspect
):
    messages = []
    monkeypatch.setattr(nuke, "message", messages.append)
    before = root_format()

    reset_resolution("ayon_invalid", 3840, 2160, pixel_aspect)

    assert messages
    assert root_format() == before
    assert "ayon_invalid" not in [f.name() for f in nuke.formats()]
