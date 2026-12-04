"""List the AYON creators in Nuke's Tab menu.

Nuke's Tab menu searches the commands of the Nodes toolbar, so each manual
creator gets a "Create <label>" command in an AYON menu of that toolbar.
The command asks for a variant and creates the instance with the current
node selection, like the Publisher's Create tab does. The menu also has
a command to create a workfile template placeholder and a submenu with the
Custom Tools.
"""
from __future__ import annotations

import re
from pathlib import Path

import nuke
from qtpy import QtWidgets

from ayon_core.pipeline import registered_host
from ayon_core.pipeline.create import (
    CreateContext,
    CreatorError,
    PRODUCT_NAME_ALLOWED_SYMBOLS,
)
from ayon_core.resources import get_ayon_icon_filepath

from .lib import MENU_LABEL
from .workfile_template_builder import create_placeholder

_VARIANT_REGEX = re.compile(rf"^[{PRODUCT_NAME_ALLOWED_SYMBOLS}]+$")


def _get_create_context() -> CreateContext:
    """Create context with the creators only, no publish plugins."""
    create_context = CreateContext(registered_host(), reset=False)
    create_context.reset_current_context()
    create_context.reset_plugins(discover_publish_plugins=False)
    return create_context


def install(scripts_menu: QtWidgets.QMenu | None):
    """Add the AYON create commands and Custom Tools to the Nodes toolbar.

    Args:
        scripts_menu (QtWidgets.QMenu | None): The Custom Tools menu whose
            actions to list too.
    """
    create_context = _get_create_context()
    icon = Path(get_ayon_icon_filepath()).as_posix()
    menu = nuke.menu("Nodes").addMenu(MENU_LABEL, icon=icon)
    creators = sorted(
        create_context.manual_creators.values(),
        key=lambda creator: creator.label,
    )
    for creator in creators:
        menu.addCommand(
            f"Create {creator.label}",
            lambda identifier=creator.identifier: create_interactive(
                identifier
            ),
            icon=icon,
        )

    menu.addSeparator()
    menu.addCommand(
        "Create Workfile Template Placeholder...",
        create_placeholder,
        icon=icon,
    )

    if scripts_menu is None:
        return

    from scriptsmenu.action import Action

    tools_menu = menu.addMenu(scripts_menu.title(), icon=icon)
    for action in scripts_menu.actions():
        if isinstance(action, Action):
            tools_menu.addCommand(action.text(), action.trigger)


def create_interactive(creator_identifier: str):
    """Ask for a variant and create an instance with the node selection."""
    create_context = _get_create_context()
    creator = create_context.manual_creators[creator_identifier]
    variant = nuke.getInput(
        f"{creator.label} variant", creator.get_default_variant() or ""
    )
    if variant is None:
        return

    variant = variant.strip()
    if not _VARIANT_REGEX.match(variant):
        nuke.message(
            f"Invalid variant '{variant}'. Use only these characters:"
            f" {PRODUCT_NAME_ALLOWED_SYMBOLS}"
        )
        return

    try:
        create_context.create(
            creator_identifier,
            variant,
            pre_create_data={"use_selection": True},
        )
    except CreatorError as exc:
        nuke.message(str(exc))
