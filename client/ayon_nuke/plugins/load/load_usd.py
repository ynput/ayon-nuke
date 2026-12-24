import nuke

from ayon_nuke.api.lib import (
    color_to_int,
    maintained_selection,
    sanitize_node_name,
)
from ayon_nuke.api import plugin


class GeoImportLoader(plugin.NukeLoadPlugin):
    """This will load files to GeoImport node."""

    product_base_types = {"*"}
    representations = {"*"}
    extensions = {"abc", "usd", "usda", "usdc"}
    order = 2

    label = "Load GeoImport"
    icon = {"type": "awesome-font", "name": "fa.cube", "color": "orange"}
    node_color_latest = color_to_int(78, 205, 145)  # 0x4ecd91ff
    node_color_outdated = color_to_int(216, 132, 103)  # 0xd88467ff

    node_class = "GeoImport"
    node_file_knob = "file"

    def _load_representation(self, item):
        context = item.context
        namespace = context.folder_entity["name"]
        object_name = sanitize_node_name(
            f"{context.product_name}_{namespace}"
        )

        filepath = self.filepath_from_context(context).replace("\\", "/")

        with maintained_selection():
            file_knob: str = self.node_file_knob
            node = nuke.createNode(
                self.node_class,
                f"name {object_name} {file_knob} {filepath}",
                inpanel=False,
            )
            node.forceValidate()

        return [self.containerise(node, context)]

    def _update_container(self, container, context):
        node = self.get_node(container)
        file = self.filepath_from_context(context).replace("\\", "/")
        node[self.node_file_knob].setValue(file)

        # update representation id
        self.update_container(node, context)
        return self.get_replaced_containers(container, node)


class GeoReferenceLoader(GeoImportLoader):
    """This will load files to GeoReference node."""
    label = "Load GeoReference"
    order = 3

    node_class = "GeoReference"
    node_file_knob = "file_path"
