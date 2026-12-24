import nuke

from ayon_nuke.api import plugin
from ayon_nuke.api.command import knob_values
from ayon_nuke.api.lib import (
    color_to_int,
    maintained_selection,
    sanitize_node_name,
)


class AlembicCameraLoader(plugin.NukeLoadPlugin):
    """
    This will load a camera into script.
    """

    product_base_types = {"camera"}
    representations = {"*"}
    extensions = {"abc"}
    label = "Load Alembic Camera"
    enabled = True

    icon = {"type": "awesome-font", "name": "fa.camera", "color": "orange"}
    node_color_latest = color_to_int(52, 105, 255)  # 0x3469ffff
    node_color_outdated = color_to_int(216, 132, 103)  # 0xd88467ff

    def _load_representation(self, item):
        context = item.context
        # get main variables
        version_entity = context.version_entity

        version_attributes = version_entity["attrib"]
        first = version_attributes.get("frameStart")
        last = version_attributes.get("frameEnd")
        fps = version_attributes.get("fps") or nuke.root()["fps"].getValue()

        namespace = context.folder_entity["name"]
        object_name = sanitize_node_name(
            f"{context.product_name}_{namespace}"
        )

        # prepare data for imprinting
        # add additional metadata from the version to imprint to metadata knob
        data_imprint = {
            "frameStart": first,
            "frameEnd": last,
            "version": version_entity["version"],
        }
        for k in ["source", "fps"]:
            if k in version_attributes:
                data_imprint[k] = version_attributes[k]

        # getting file path
        file = self.filepath_from_context(context).replace("\\", "/")

        with maintained_selection():

            try:
                camera_node = nuke.createNode(
                    "Camera3",
                    f"name {object_name}",
                    inpanel=False,
                )
            except RuntimeError: # older nuke version
                camera_node = nuke.createNode(
                    "Camera2",
                    f"name {object_name}",
                    inpanel=False,
                )

        with knob_values({
            camera_node["suppress_dialog"]: True,
        }):
            camera_node["read_from_file"].setValue(True)
            camera_node["file"].setValue(file)  # set file after making sure "read_from_file" is True  # noqa: E501
            camera_node["frame_rate"].setValue(float(fps))

        return [self.containerise(camera_node, context, data=data_imprint)]

    def _update_container(self, container, context):
        """
            Called by Scene Inventory when look should be updated to current
            version.
            If any reference edits cannot be applied, eg. shader renamed and
            material not present, reference is unloaded and cleaned.
            All failed edits are highlighted to the user via message box.

        Args:
            container (ContainerItem): Container to update.
            context (RepresentationContext): Representation to update to.
        """
        version_entity = context.version_entity

        # get main variables
        version_attributes = version_entity["attrib"]
        first = version_attributes.get("frameStart")
        last = version_attributes.get("frameEnd")
        fps = version_attributes.get("fps") or nuke.root()["fps"].getValue()

        # prepare data for imprinting
        data_imprint = {
            "frameStart": first,
            "frameEnd": last,
            "version": version_entity["version"],
        }
        for k in ["source", "fps"]:
            if k in version_attributes:
                data_imprint[k] = version_attributes[k]

        # getting file path
        file = self.filepath_from_context(context).replace("\\", "/")

        camera_node = self.get_node(container)
        with knob_values({
            camera_node["suppress_dialog"]: True,
        }):
            camera_node["read_from_file"].setValue(True)
            camera_node["file"].setValue(file)
            camera_node["frame_rate"].setValue(float(fps))

        self.log.info(
            "updated to version: {}".format(version_entity["version"])
        )

        self.update_container(camera_node, context, data_imprint)
        return self.get_replaced_containers(container, camera_node)


class FbxCameraLoader(AlembicCameraLoader):
    """
    This will load fbx camera into script.
    """
    extensions = {"fbx"}
    label = "Load FBX Camera"

    def _load_representation(self, item):
        containers = super()._load_representation(item)
        fbx_camera_node = self.get_node(containers[0])

        # Nuke forces 7 standard FBX cameras
        # Producer Perspective, Producer Top, Producer Bottom...
        # https://learn.foundry.com/nuke/11.1/content/comp_environment
        # /3d_compositing/importing_fbx_cameras.html
        # The following ensure the camera node is set to exported camera data.
        fbx_camera_node.forceValidate()

        try:
            knob = fbx_camera_node["fbx_take_name"]
            knob.setValue(0)

        except NameError:
            # WARNING - Nuke 15: Camera3 validate does not play along
            # very well when mixing abc + fbx nodes in the same script.
            # They need to reloaded manually.
            #
            # Hopefully this will be fixed by upcoming Camera4
            raise RuntimeError(
                "Could not load incoming FBX camera properly. "
                "This could be caused by a mix of abc and fbx "
                "into the script."
            )

        knob = fbx_camera_node["fbx_node_name"]
        knob.setValue(knob.values()[-1])

        return containers
