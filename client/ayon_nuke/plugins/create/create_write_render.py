import nuke

from ayon_core.lib import MaterialSymbolsIcon
from ayon_nuke import api as napi


class CreateWriteRender(napi.NukeWriteCreator):

    settings_category = "nuke"

    identifier = "create_write_render"
    label = "Render (write)"
    product_base_type = "render"
    product_type = product_base_type
    icon = MaterialSymbolsIcon("photo_library")
    node_class = "Write"

    instance_attributes = [
        "reviewable"
    ]
    default_variants = [
        "Main",
        "Mask"
    ]

    def create_instance_node(
        self,
        product_name,
        instance_data,
        staging_dir=None,
        node_selection=None,
    ):
        creator = self.__class__.__name__
        settings = self.project_settings["nuke"]["create"][creator]

        # add fpath_template
        write_data = {
            "creator": creator,
            "productName": product_name,
            "fpath_template": self.temp_rendering_path_template,
            "staging_dir": staging_dir,
            "render_on_farm": (
                "render_on_farm" in settings["instance_attributes"]
            )
        }

        write_data.update(instance_data)

        # get width and height
        if node_selection:  # contains 1 Write node or nothing
            selected_node = node_selection[0]
            width, height = (
                selected_node.width(), selected_node.height())
        else:
            actual_format = nuke.root().knob('format').value()
            width, height = (actual_format.width(), actual_format.height())
            selected_node = None

        self.log.debug(">>>>>>> : {}".format(self.instance_attributes))
        self.log.debug(">>>>>>> : {}".format(self.get_linked_knobs()))

        created_node = napi.create_write_node(
            product_name,
            write_data,
            input=selected_node,
            prenodes=self.prenodes,
            linked_knobs=self.get_linked_knobs(),
            project_settings=self.project_settings,
            node_class=self.node_class,
            **{
                "width": width,
                "height": height
            }
        )

        self._add_frame_range_limit(created_node)

        self.integrate_links(node_selection, created_node, outputs=False)

        return created_node

    def _add_frame_range_limit(self, write_node):
        if "use_range_limit" not in self.instance_attributes:
            return

        w_node = nuke.allNodes(filter=self.node_class, group=write_node)[-1]

        w_node["use_limit"].setValue(True)
        w_node["first"].setValue(nuke.root()["first_frame"].value())
        w_node["last"].setValue(nuke.root()["last_frame"].value())

        return write_node


class CreateDeepWriteRender(CreateWriteRender):
    identifier = "create_deepwrite_render"
    label = "Render (deep write)"
    node_class = "DeepWrite"
    default_variants = ["DeepMain"]
