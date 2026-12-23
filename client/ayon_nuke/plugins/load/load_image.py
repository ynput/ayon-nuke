import nuke

from ayon_nuke.api.lib import (
    get_imageio_file_rules_colorspace,
    get_imageio_input_colorspace,
    sanitize_node_name,
)

from ayon_core.lib import NumberDef
from ayon_nuke.api import (
    plugin,
    colorspace_exists_on_node,
)
from ayon_core.lib.transcoding import (
    IMAGE_EXTENSIONS
)


class LoadImage(plugin.NukeLoadPlugin):
    """Load still image into Nuke"""

    product_base_types = {
        "render2d",
        "source",
        "plate",
        "render",
        "prerender",
        "review",
        "image",
        "workfile"
    }
    representations = {"*"}
    extensions = set(ext.lstrip(".") for ext in IMAGE_EXTENSIONS)

    label = "Load Image"
    order = -10
    icon = {"type": "awesome-font", "name": "fa.image", "color": "white"}

    # Loaded from settings
    representations_include = []

    node_name_template = "{class_name}_{ext}"

    def apply_settings(self, project_settings):
        super().apply_settings(project_settings)
        if self.representations_include:
            self.representations = set(self.representations_include)

    def get_options(self, contexts):
        return [
            NumberDef(
                "frame_number",
                label="Frame Number",
                default=int(nuke.root()["first_frame"].getValue()),
                minimum=1,
                maximum=999999,
                tooltip="What frame is reading from?"
            )
        ]

    def _load_representation(self, item):
        context = item.context
        options = item.options
        project_name = context.project_name

        self.log.info("__ options: `{}`".format(options))
        frame_number = options.get(
            "frame_number", int(nuke.root()["first_frame"].getValue())
        )

        version_entity = context.version_entity
        version_attributes = version_entity["attrib"]
        repre_entity = context.representation_entity
        repre_id = repre_entity["id"]

        self.log.debug(
            "Representation id `{}` ".format(repre_id))

        last = first = int(frame_number)

        filepath = self.filepath_from_context(context)

        if not filepath:
            self.log.warning(
                "Representation id `{}` is failing to load".format(repre_id))
            return []

        filepath = filepath.replace("\\", "/")

        frame = repre_entity["context"].get("frame")
        if frame:
            padding = len(frame)
            filepath = filepath.replace(
                frame, format(frame_number, "0{}".format(padding))
            )

        read_name = self._get_node_name(context)

        # Create the Loader with the filename path set
        read_node = nuke.createNode(
            "Read", "name {}".format(read_name), inpanel=False
        )

        self.set_colorspace_to_node(
            read_node,
            filepath,
            project_name,
            version_entity,
            repre_entity
        )

        read_node["file"].setValue(filepath)
        read_node["origfirst"].setValue(first)
        read_node["first"].setValue(first)
        read_node["origlast"].setValue(last)
        read_node["last"].setValue(last)

        # add attributes from the version to imprint metadata knob
        data_imprint = {
            "frameStart": first,
            "frameEnd": last,
            "version": version_entity["version"]
        }
        for k in ["source", "fps"]:
            data_imprint[k] = version_attributes.get(k, str(None))

        return [self.containerise(read_node, context, data=data_imprint)]

    def _update_container(self, container, context):
        """Update the Loader's path

        Nuke automatically tries to reset some variables when changing
        the loader's path to a new file. These automatic changes are to its
        inputs:

        """
        read_node = self.get_node(container)
        frame_number = read_node["first"].value()

        assert read_node.Class() == "Read", "Must be Read"

        project_name = context.project_name
        version_entity = context.version_entity
        repre_entity = context.representation_entity

        repr_cont = repre_entity["context"]

        filepath = self.filepath_from_context(context)

        if not filepath:
            repre_id = repre_entity["id"]
            self.log.warning(
                "Representation id `{}` is failing to load".format(repre_id))
            return

        filepath = filepath.replace("\\", "/")

        frame = repr_cont.get("frame")
        if frame:
            padding = len(frame)
            filepath = filepath.replace(
                frame, format(frame_number, "0{}".format(padding))
            )

        last = first = int(frame_number)

        self.set_colorspace_to_node(
            read_node, filepath, project_name, version_entity, repre_entity
        )
        # Set the global in to the start frame of the sequence
        read_node["file"].setValue(filepath)
        read_node["origfirst"].setValue(first)
        read_node["first"].setValue(first)
        read_node["origlast"].setValue(last)
        read_node["last"].setValue(last)

        version_attributes = version_entity["attrib"]
        updated_dict = {
            "frameStart": str(first),
            "frameEnd": str(last),
            "version": str(version_entity["version"]),
            "source": version_attributes.get("source"),
            "fps": str(version_attributes.get("fps")),
        }

        # Update the imprinted representation
        self.update_container(read_node, context, updated_dict)
        self.log.info("updated to version: {}".format(
            version_entity["version"]
        ))
        return self.get_replaced_containers(container, read_node)

    def _remove_container(self, container):
        node = self.get_node(container)
        assert node.Class() == "Read", "Must be Read"
        nuke.delete(node)

    def _get_node_name(self, context):
        folder_name = context.folder_entity["name"]
        product_name = context.product_name
        repre_entity = context.representation_entity

        repre_cont = repre_entity["context"]
        name_data = {
            "folder": {
                "name": folder_name,
            },
            "product": {
                "name": product_name,
            },
            "asset": folder_name,
            "subset": product_name,
            "representation": repre_entity["name"],
            "ext": repre_cont["representation"],
            "id": repre_entity["id"],
            "class_name": self.identifier
        }

        return sanitize_node_name(self.node_name_template.format(**name_data))

    def set_colorspace_to_node(
        self,
        read_node,
        filepath,
        project_name,
        version_entity,
        repre_entity,
    ):
        """Set colorspace to read node.

        Sets colorspace with available names validation.

        Args:
            read_node (nuke.Node): The nuke's read node
            filepath (str): File path.
            project_name (str): Project name.
            version_entity (dict): Version entity.
            repre_entity (dict): Representation entity.

        """
        used_colorspace = self._get_colorspace_data(
            project_name, version_entity, repre_entity, filepath
        )
        if (
            used_colorspace
            and colorspace_exists_on_node(read_node, used_colorspace)
        ):
            self.log.info(f"Used colorspace: {used_colorspace}")
            read_node["colorspace"].setValue(used_colorspace)
        else:
            self.log.info("Colorspace not set...")

    def _get_colorspace_data(
        self, project_name, version_entity, repre_entity, filepath
    ):
        """Get colorspace data from version and representation documents

        Args:
            project_name (str): Project name.
            version_entity (dict): Version entity.
            repre_entity (dict): Representation entity.
            filepath (str): File path.

        Returns:
            Any[str,None]: colorspace name or None
        """
        # Get colorspace from representation colorspaceData if colorspace is
        # not found.
        colorspace_data = repre_entity["data"].get("colorspaceData", {})
        colorspace = colorspace_data.get("colorspace")
        self.log.debug(
            f"Colorspace from representation colorspaceData: {colorspace}")

        if not colorspace:
            # Get backward compatible colorspace key.
            colorspace = repre_entity["data"].get("colorspace")
            self.log.debug(
                f"Colorspace from representation colorspace: {colorspace}")

        # Get backward compatible version data key if colorspace is not found.
        if not colorspace:
            colorspace = version_entity["attrib"].get("colorSpace")
            self.log.debug(
                f"Colorspace from version colorspace: {colorspace}")

        new_parsed_colorspace = get_imageio_file_rules_colorspace(
            filepath, project_name, self.project_settings
        )
        self.log.debug(f"Colorspace new filerules: {new_parsed_colorspace}")

        # colorspace from `project_settings/nuke/imageio/regexInputs`
        old_parsed_colorspace = get_imageio_input_colorspace(
            filepath, self.project_settings
        )
        self.log.debug(f"Colorspace old filerules: {old_parsed_colorspace}")

        return new_parsed_colorspace or old_parsed_colorspace or colorspace
