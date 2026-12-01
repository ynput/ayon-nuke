import nuke
import ayon_api

from ayon_core.pipeline import (
    load,
)
from ayon_nuke.api import (
    containerise,
    update_container,
)
from ayon_nuke.api.command import knob_values, undo_chunk
from ayon_nuke.api.lib import (
    maintained_selection,
    sanitize_node_name,
)
from ayon_nuke.api.load_traits import LoadRepresentation

class AlembicCameraLoader(load.LoaderPlugin):
    """
    This will load a camera into script.
    """

    product_base_types = {"camera"}
    product_types = product_base_types
    representations = {"*"}
    extensions = {"abc"}
    label = "Load Alembic Camera"
    enabled = True

    settings_category = "nuke"

    icon = "camera"
    color = "orange"
    node_color = "0x3469ffff"

    @undo_chunk("Load Alembic Camera")
    def load(self, context, name, namespace, data):
        # get main variables
        version_entity = context["version"]

        # representation traits - legacy representation is converted
        load_repre = LoadRepresentation.from_context(context)
        version_attributes = load_repre.version_attributes
        first = version_attributes.get("frameStart")
        last = version_attributes.get("frameEnd")
        fps = version_attributes.get("fps") or nuke.root()["fps"].getValue()

        namespace = namespace or context["folder"]["name"]
        object_name = sanitize_node_name(f"{name}_{namespace}")

        # prepare data for imprinting
        # add additional metadata from the version to imprint to metadata knob
        data_imprint = {
            "frameStart": first,
            "frameEnd": last,
            "version": version_entity["version"],
            "source": version_attributes["source"],
            "fps": version_attributes["fps"]
        }

        # getting file path
        file = load_repre.get_first_file_path()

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

        # color node by correct color by actual version
        self.node_version_color(
            context["project"]["name"], version_entity, camera_node
        )

        return containerise(
            node=camera_node,
            name=name,
            namespace=namespace,
            context=context,
            loader=self.__class__.__name__,
            data=data_imprint)

    @undo_chunk("Update Alembic Camera")
    def update(self, container, context):
        """
            Called by Scene Inventory when look should be updated to current
            version.
            If any reference edits cannot be applied, eg. shader renamed and
            material not present, reference is unloaded and cleaned.
            All failed edits are highlighted to the user via message box.

        Args:
            container: object that has look to be updated
            representation: (dict): relationship data to get proper
                                    representation from DB and persisted
                                    data in .json
        Returns:
            None
        """
        # Get version from io
        version_entity = context["version"]
        repre_entity = context["representation"]

        # get main variables
        # representation traits - legacy representation is converted
        load_repre = LoadRepresentation.from_context(context)
        version_attributes = load_repre.version_attributes
        first = version_attributes.get("frameStart")
        last = version_attributes.get("frameEnd")
        fps = version_attributes.get("fps") or nuke.root()["fps"].getValue()

        # prepare data for imprinting
        data_imprint = {
            "representation": repre_entity["id"],
            "frameStart": first,
            "frameEnd": last,
            "version": version_entity["version"],
            "source": version_attributes["source"],
            "fps": version_attributes["fps"],
            "project_name": context["project"]["name"],
        }

        # getting file path
        file = load_repre.get_first_file_path()

        camera_node = container["node"]
        with knob_values({
            camera_node["suppress_dialog"]: True,
        }):
            camera_node["read_from_file"].setValue(True)
            camera_node["file"].setValue(file)
            camera_node["frame_rate"].setValue(float(fps))

        # color node by correct color by actual version
        self.node_version_color(
            context["project"]["name"], version_entity, camera_node
        )

        self.log.info(
            "updated to version: {}".format(version_entity["version"])
        )

        return update_container(camera_node, data_imprint)

    def node_version_color(self, project_name, version_entity, node):
        """Coloring a node by correct color by actual version
        """
        # get all versions in list
        last_version_entity = ayon_api.get_last_version_by_product_id(
            project_name, version_entity["productId"], fields={"id"}
        )

        # change color of node
        if version_entity["id"] == last_version_entity["id"]:
            color_value = self.node_color
        else:
            color_value = "0xd88467ff"
        node["tile_color"].setValue(int(color_value, 16))

    def switch(self, container, context):
        self.update(container, context)

    @undo_chunk("Remove Alembic Camera")
    def remove(self, container):
        node = container["node"]
        nuke.delete(node)


class FbxCameraLoader(AlembicCameraLoader):
    """
    This will load fbx camera into script.
    """
    extensions = {"fbx"}
    label = "Load FBX Camera"

    def load(self, context, name, namespace, data):
        fbx_camera_node = super().load(context, name, namespace,data)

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

        return fbx_camera_node
