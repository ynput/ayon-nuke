import nuke
from ayon_nuke.api import plugin


class MatchmoveLoader(plugin.NukeLoadPlugin):
    """
    This will run matchmove script to create track in script.
    """

    product_base_types = {"matchmove"}
    representations = {"*"}
    extensions = {"py"}

    defaults = ["Camera", "Object"]

    label = "Run matchmove script"
    icon = {"type": "awesome-font", "name": "fa.empire", "color": "orange"}

    def can_switch_container(self, container):
        return False

    def _load_representation(self, item):
        path = self.filepath_from_context(item.context)
        if path.lower().endswith(".py"):
            exec(open(path).read())

        else:
            msg = "Unsupported script type"
            self.log.error(msg)
            nuke.message(msg)

        return []
