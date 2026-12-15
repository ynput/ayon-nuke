import nuke

from ayon_core.pipeline import (
    get_representation_path,
)
from ayon_nuke.api.command import undo_chunk
from ayon_nuke.api.lib import (
    color_to_int,
    maintained_selection,
    sanitize_node_name,
)
from ayon_nuke.api import (
    containerise,
    plugin,
    update_container,
)


class AlembicModelLoader(plugin.NukeLoader):
    """
    This will load alembic model or anim into script.

    Note: The class name `AlembicModelLoader` can't be changed for backward
        compatibility, even though it can read more than just alembic files.
    """

    product_base_types = {"model", "pointcache", "animation", "fbx", "usd"}
    product_types = product_base_types
    representations = {"*"}
    extensions = {"abc", "fbx", "obj", "usd", "usda"}

    settings_category = "nuke"

    label = "Load Geo"
    icon = "cube"
    color = "orange"
    node_color_latest = color_to_int(78, 205, 145)  # 0x4ecd91ff
    node_color_outdated = color_to_int(216, 132, 103)  # 0xd88467ff

    @undo_chunk("Load Alembic Geo")
    def load(self, context, name, namespace, data):
        # get main variables
        version_entity = context["version"]

        version_attributes = version_entity["attrib"]
        first = version_attributes.get("frameStart")
        last = version_attributes.get("frameEnd")
        fps = version_attributes.get("fps") or nuke.root()["fps"].getValue()

        namespace = namespace or context["folder"]["name"]
        object_name = sanitize_node_name(f"{name}_{namespace}")

        # prepare data for imprinting
        data_imprint = {
            "frameStart": first,
            "frameEnd": last,
            "version": version_entity["version"]
        }
        # add attributes from the version to imprint to metadata knob
        for k in ["source", "fps"]:
            if k in version_attributes:
                data_imprint[k] = version_attributes[k]

        # getting file path
        file = self.filepath_from_context(context).replace("\\", "/")

        with maintained_selection():
            model_node = nuke.createNode(
                "ReadGeo2",
                "name {} file {} ".format(
                    object_name, file),
                inpanel=False
            )
            model_node.forceValidate()

            # Force refresh
            self._select_all_items(model_node)
            model_node = self._fix_scene_view_contents(model_node)
            self._set_fps(model_node, fps)

        container = containerise(
            node=model_node,
            name=name,
            namespace=namespace,
            context=context,
            loader=self.__class__.__name__,
            data=data_imprint)
        self.update_node_color(model_node, context)
        return container

    @undo_chunk("Update Alembic Geo")
    def update(self, container, context):
        """
            Called by Scene Inventory when look should be updated to current
            version.
            If any reference edits cannot be applied, eg. shader renamed and
            material not present, reference is unloaded and cleaned.
            All failed edits are highlighted to the user via message box.

        Args:
            container: object that has look to be updated
            context: (dict): relationship data to get proper
                                    representation from DB and persisted
                                    data in .json
        Returns:
            None
        """
        # Get version from io
        project_name = context["project"]["name"]
        version_entity = context["version"]
        repre_entity = context["representation"]

        # get corresponding node
        model_node = nuke.toNode(container["objectName"])

        # get main variables
        version_attributes = version_entity["attrib"]
        first = version_attributes.get("frameStart")
        last = version_attributes.get("frameEnd")
        fps = version_attributes.get("fps") or nuke.root()["fps"].getValue()

        # prepare data for imprinting
        data_imprint = {
            "representation": repre_entity["id"],
            "frameStart": first,
            "frameEnd": last,
            "version": version_entity["version"],
            "project_name": project_name,
        }

        # add additional metadata from the version to imprint to Avalon knob
        for k in ["source", "fps"]:
            if k in version_attributes:
                data_imprint[k] = version_attributes[k]

        # getting file path
        file = get_representation_path(repre_entity).replace("\\", "/")

        model_node["file"].setValue(file)
        self._select_all_items(model_node)
        with maintained_selection():
            model_node = self._fix_scene_view_contents(model_node)
        self._set_fps(model_node, fps)

        self.log.info(
            "updated to version: {}".format(version_entity["version"])
        )

        container = update_container(model_node, data_imprint)
        self.update_node_color(model_node, context)
        return container

    def _select_all_items(self, node):
        # Alembic
        scene_view = node.knob("scene_view")
        if scene_view is not None:
            # Ensure all items are imported and selected.
            scene_view.setImportedItems(scene_view.getAllItems())
            scene_view.setSelectedItems(scene_view.getAllItems())
            return

        # USD
        scene_graph = node.knob("scene_graph")
        if scene_graph is not None:
            items = scene_graph.getItems()
            names = [x[0] for x in items]
            scene_graph.setSelectedItems(names)
            return

    def _fix_scene_view_contents(self, node: nuke.Node) -> nuke.Node:
        """Fix UI not displaying `scene_view` or `scene_graph` correctly."""
        node['selected'].setValue(True)

        # collect input output dependencies
        dependencies = node.dependencies()
        dependent = node.dependent()

        # workaround because nuke's bug is
        # not adding animation keys properly
        xpos = node.xpos()
        ypos = node.ypos()
        nuke.nodeCopy("%clipboard%")
        nuke.delete(node)

        # paste the node back and set the position
        nuke.nodePaste("%clipboard%")
        node = nuke.selectedNode()
        node.setXYpos(xpos, ypos)

        # link to original input nodes
        for i, input in enumerate(dependencies):
            node.setInput(i, input)

        # link to original output nodes
        for d in dependent:
            index = next(
                (
                    i
                    for i, dpcy in enumerate(d.dependencies())
                    if node is dpcy
                ),
                0,
            )
            d.setInput(index, node)

        return node

    def _set_fps(self, node, fps):
        # Loaded USD files don't expose frame rate knob so it may not exist
        # so we only set `frame_rate` if it's exposed, e.g. on loaded Alembic
        knob = node.knob("frame_rate")
        if knob is None:
            return
        knob.setValue(float(fps))

    def switch(self, container, context):
        self.update(container, context)

    @undo_chunk("Remove Alembic Geo")
    def remove(self, container):
        node = nuke.toNode(container['objectName'])
        nuke.delete(node)
