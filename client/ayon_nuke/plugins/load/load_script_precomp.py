import nuke
import ayon_api

from ayon_core.pipeline import (
    load,
    get_representation_path,
    AYON_INSTANCE_ID,
    AVALON_INSTANCE_ID,
)
from ayon_nuke.api.lib import get_avalon_knob_data, sanitize_node_name
from ayon_nuke.api import (
    INSTANCE_DATA_KNOB,
    containerise,
    get_node_data,
    update_container,
)
from ayon_nuke.api.command import undo_chunk


class LinkAsGroup(load.LoaderPlugin):
    """Copy the published file to be pasted at the desired location"""

    product_base_types = {"workfile", "nukenodes"}
    product_types = product_base_types
    representations = {"*"}
    extensions = {"nk"}

    settings_category = "nuke"

    label = "Load Precomp"
    order = 0
    icon = "file"
    color = "#cc0000"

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

    @undo_chunk("Load Precomp")
    def load(self, context, name, namespace, data):
        # for k, v in context.items():
        #     log.info("key: `{}`, value: {}\n".format(k, v))
        version_entity = context["version"]

        version_attributes = version_entity["attrib"]
        first = version_attributes.get("frameStart")
        last = version_attributes.get("frameEnd")
        colorspace = version_attributes.get("colorSpace")

        # Fallback to folder name when namespace is None
        if namespace is None:
            namespace = context["folder"]["name"]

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

        P.setName(sanitize_node_name(f"{name}_{namespace}"))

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

        P["tile_color"].setValue(0xff0ff0ff)

        return containerise(
                     node=P,
                     name=name,
                     namespace=namespace,
                     context=context,
                     loader=self.__class__.__name__,
                     data=data_imprint)

    def switch(self, container, context):
        self.update(container, context)

    @undo_chunk("Update Precomp")
    def update(self, container, context):
        """Update the Loader's path

        Nuke automatically tries to reset some variables when changing
        the loader's path to a new file. These automatic changes are to its
        inputs:

        """
        node = container["node"]

        project_name = context["project"]["name"]
        version_entity = context["version"]
        repre_entity = context["representation"]

        root = get_representation_path(repre_entity).replace("\\", "/")

        # Get start frame from version data

        version_attributes = version_entity["attrib"]
        updated_dict = {
            "representation": repre_entity["id"],
            "frameEnd": version_attributes.get("frameEnd"),
            "version": version_entity["version"],
            "colorspace": version_attributes.get("colorSpace"),
            "source": version_attributes.get("source"),
            "fps": version_attributes.get("fps"),
            "project_name": project_name,
        }

        # Update the imprinted representation
        update_container(
            node,
            updated_dict
        )

        node["file"].setValue(root)

        last_version_entity = ayon_api.get_last_version_by_product_id(
            project_name, version_entity["productId"], fields={"id"}
        )
        # change color of node
        if version_entity["id"] == last_version_entity["id"]:
            color_value = "0xff0ff0ff"
        else:
            color_value = "0xd84f20ff"
        node["tile_color"].setValue(int(color_value, 16))

        self.log.info(
            "updated to version: {}".format(version_entity["version"])
        )

    @undo_chunk("Remove Precomp")
    def remove(self, container):
        node = container["node"]
        nuke.delete(node)
