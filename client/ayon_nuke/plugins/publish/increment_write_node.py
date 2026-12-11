# -*- coding: utf-8 -*-
"""Increments render path in write node with actual workfile version"""

import nuke

import pyblish.api
from ayon_core.pipeline import OptionalPyblishPluginMixin

from ayon_nuke.api.lib import is_write_version_synced, writes_version_sync


class IncrementWriteNodePath(
    pyblish.api.InstancePlugin, OptionalPyblishPluginMixin
):
    """Increments render path in write node with actual workfile version after
    workfile has been incremented.

    This allows users to manually trigger a local render being sure
    the render output paths are updated.
    """

    order = pyblish.api.IntegratorOrder + 10
    label = "Update path in Write node - Post Version-Up"
    hosts = ["nuke", "nukeassist"]
    families = ["render", "prerender", "image"]

    settings_category = "nuke"
    optional = True
    active = True

    def process(self, instance):
        if not self.is_active(instance.data):
            return

        if not is_write_version_synced(instance.data):
            self.log.info(
                f"'{instance}' render path doesn't follow the workfile "
                "version (no custom staging dir, or existing frames)."
            )
            return

        write_node = instance.data["transientData"].get("writeNode")
        if write_node is None:
            group_node = instance.data["transientData"]["node"]
            self.log.info(
                f"Instance '{group_node.name()}' is missing write node!"
            )
            return

        writes_version_sync(write_node, self.log)
        nuke.scriptSave()
