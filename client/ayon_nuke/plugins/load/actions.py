"""A module containing generic loader actions that will display in the Loader.

"""

from ayon_core.lib import Logger
from ayon_nuke.api import lib, plugin

log = Logger.get_logger(__name__)


class SetFrameRangeLoader(plugin.NukeLoadPlugin):
    """Set frame range excluding pre- and post-handles"""

    product_base_types = {
        "animation",
        "camera",
        "write",
        "yeticache",
        "pointcache",
    }
    representations = {"*"}
    extensions = {"*"}

    label = "Set frame range"
    order = 11
    icon = {"type": "awesome-font", "name": "fa.clock-o", "color": "white"}

    def can_switch_container(self, container):
        return False

    def load(self, item):
        version_entity = item.context.version_entity
        version_attributes = version_entity["attrib"]

        start = version_attributes.get("frameStart")
        end = version_attributes.get("frameEnd")

        log.info("start: {}, end: {}".format(start, end))
        if start is None or end is None:
            log.info("Skipping setting frame range because start or "
                     "end frame data is missing..")
            return []

        lib.update_frame_range(start, end)
        return []


class SetFrameRangeWithHandlesLoader(plugin.NukeLoadPlugin):
    """Set frame range including pre- and post-handles"""

    product_base_types = {
        "animation",
        "camera",
        "write",
        "yeticache",
        "pointcache",
    }
    representations = {"*"}

    label = "Set frame range (with handles)"
    order = 12
    icon = {"type": "awesome-font", "name": "fa.clock-o", "color": "white"}

    def can_switch_container(self, container):
        return False

    def load(self, item):
        version_attributes = item.context.version_entity["attrib"]
        start = version_attributes.get("frameStart")
        end = version_attributes.get("frameEnd")

        if start is None or end is None:
            print("Skipping setting frame range because start or "
                  "end frame data is missing..")
            return []

        # Include handles
        start -= version_attributes.get("handleStart") or 0
        end += version_attributes.get("handleEnd") or 0

        lib.update_frame_range(start, end)
        return []
