import nuke

from ayon_core.pipeline import (
    AYON_INSTANCE_ID,
    AVALON_INSTANCE_ID,
)
from ayon_nuke.api.lib import (
    color_to_int,
    get_avalon_knob_data,
    sanitize_node_name,
)
from ayon_nuke.api import (
    INSTANCE_DATA_KNOB,
    get_node_data,
    plugin,
)


class LinkAsGroup(plugin.NukeLoadPlugin):
    """Copy the published file to be pasted at the desired location"""

    product_base_types = {"workfile", "nukenodes"}
    representations = {"*"}
    extensions = {"nk"}

    label = "Load Precomp"
    order = 0
    icon = {"type": "awesome-font", "name": "fa.file", "color": "#cc0000"}

    node_color_latest = color_to_int(255, 15, 240)  # 0xff0ff0ff

    @staticmethod
    def _get_writes():
        """Return AYON writes (new and legacy), else native writes."""
        writes = [n.name() for n in nuke.allNodes(filter="Group")
                  if "write" in get_node_data(n, INSTANCE_DATA_KNOB).get(
                      "creator_identifier", "")
                  or get_avalon_knob_data(n, create=False).get("id") in {
                      AYON_INSTANCE_ID, AVALON_INSTANCE_ID}]
        if not writes:
            writes = [n.name() for n in nuke.allNodes(filter="Write")]
        return writes

    def _load_representation(self, item):
        context = item.context
        # for k, v in context.items():
        #     log.info("key: `{}`, value: {}\n".format(k, v))
        version_entity = context.version_entity

        version_attributes = version_entity["attrib"]
        first = version_attributes.get("frameStart")
        last = version_attributes.get("frameEnd")
        colorspace = version_attributes.get("colorSpace")

        namespace = context.folder_entity["name"]

        file = self.filepath_from_context(context).replace("\\", "/")
        self.log.info("file: {}\n".format(file))

        data_imprint = {
            "startingFrame": first,
            "frameStart": first,
            "frameEnd": last,
            "version": version_entity["version"]
        }
        # add additional metadata from the version to imprint to Avalon knob
        for k in [
            "frameStart",
            "frameEnd",
            "handleStart",
            "handleEnd",
            "source",
            "fps"
        ]:
            if version_attributes.get(k) is not None:
                data_imprint[k] = version_attributes[k]

        # group context is set to precomp, so back up one level.
        nuke.endGroup()

        # P = nuke.nodes.LiveGroup("file {}".format(file))
        P = nuke.createNode(
            "Precomp",
            "file {}".format(file),
            inpanel=False
        )

        # Set colorspace defined in version data
        self.log.info("colorspace: {}\n".format(colorspace))

        P.setName(sanitize_node_name(f"{context.product_name}_{namespace}"))

        with P:
            writes = self._get_writes()
            if writes:
                if len(writes) > 1 and nuke.GUI:
                    # create panel for selecting output from writes
                    panel_choices = " ".join(writes)
                    panel_label = "Select write node for output"
                    p = nuke.Panel("Select Write Node")
                    p.addEnumerationPulldown(
                        panel_label,
                        panel_choices
                    )
                    p.show()
                    output_write = p.value(panel_label)
                else:
                    output_write = writes[0]

                P["output"].setValue(output_write)
                P["useOutput"].setValue(True)

        return [self.containerise(P, context, data=data_imprint)]

    def _update_container(self, container, context):
        """Update the Loader's path

        Nuke automatically tries to reset some variables when changing
        the loader's path to a new file. These automatic changes are to its
        inputs:

        """
        node = self.get_node(container)

        version_entity = context.version_entity

        root = self.filepath_from_context(context).replace("\\", "/")

        # Get start frame from version data

        version_attributes = version_entity["attrib"]
        updated_dict = {
            "frameEnd": version_attributes.get("frameEnd"),
            "version": version_entity["version"],
            "colorspace": version_attributes.get("colorSpace"),
            "source": version_attributes.get("source"),
            "fps": version_attributes.get("fps"),
        }

        # Update the imprinted representation
        self.update_container(node, context, updated_dict)

        node["file"].setValue(root)

        self.log.info(
            "updated to version: {}".format(version_entity["version"])
        )
        return self.get_replaced_containers(container, node)
