from __future__ import annotations

import nuke
import re
import os
import contextlib
import copy
import inspect
import pathlib
import random
import string
from collections import defaultdict
from typing import Any, Iterable, Optional, Union

import ayon_api
import pyblish.api

from ayon_core.settings import get_current_project_settings
from ayon_core.lib import (
    MaterialSymbolsIcon,
    BoolDef,
    EnumDef
)
from ayon_core.lib import StringTemplate
from ayon_core.pipeline import (
    LoaderPlugin,
    CreatorError,
    Creator,
    CreatedInstance,
    get_current_task_name,
    AYON_INSTANCE_ID,
    AVALON_INSTANCE_ID,
)
from ayon_core.pipeline.load import (
    ContainerItem,
    LoadError,
    LoadPlugin,
    RepresentationContext,
)
from ayon_core.pipeline.colorspace import (
    get_display_view_colorspace_name,
    get_colorspace_settings_from_publish_context,
    set_colorspace_data_to_representation
)
from ayon_core.lib.transcoding import (
    VIDEO_EXTENSIONS
)

from .lib import (
    INSTANCE_DATA_KNOB,
    Knobby,
    create_backdrop,
    maintained_selection,
    get_avalon_knob_data,
    set_node_knobs_from_settings,
    set_node_data,
    get_node_data,
    duplicate_viewer_input_process_node,
    get_filenames_without_hash,
    get_work_default_directory,
    get_render_path_template,
    MOVIE_EXTENSIONS,
    link_knobs,
    get_version_from_path,
    is_write_version_synced,
    convert_knob_value_to_correct_type,
    sanitize_node_name,
)
from .pipeline import (
    list_instances,
    remove_instance,
    containerise,
    ls,
    parse_container,
    update_container,
)
from .command import undo_chunk
from .constants import LOADER_CATEGORY_COLORS
from .colorspace import (
    get_formatted_display_and_view_as_dict,
    get_formatted_colorspace
)


def _collect_and_cache_nodes(creator):
    key = "ayon.nuke.nodes"
    if key not in creator.collection_shared_data:
        instances_by_identifier = defaultdict(list)
        for item in list_instances():
            _, instance_data = item
            identifier = instance_data["creator_identifier"]
            instances_by_identifier[identifier].append(item)
        creator.collection_shared_data[key] = instances_by_identifier
    return creator.collection_shared_data[key]


class NukeCreatorError(CreatorError):
    pass


class NukeCreator(Creator):
    node_class_name = None

    def _pass_pre_attributes_to_instance(
        self,
        instance_data,
        pre_create_data,
        keys=None
    ):
        if keys is None:
            keys = pre_create_data.keys()
        creator_attrs = instance_data["creator_attributes"] = {}

        creator_attrs.update({
            key: value
            for key, value in pre_create_data.items()
            if key in keys
        })

    def check_existing_product(self, product_name):
        """Make sure product name is unique.

        It search within all nodes recursively
        and checks if product name is found in
        any node having instance data knob.

        Arguments:
            product_name (str): Product name
        """

        for node in nuke.allNodes(recurseGroups=True):
            node_data = get_node_data(node, INSTANCE_DATA_KNOB)

            if not node_data:
                # a node has no instance data
                continue

            # QUESTION what is this logic? Why product name is compared
            #   against product type?
            # test if product name is matching
            product_base_type = node_data.get("productBaseType")
            if not product_base_type:
                product_base_type = node_data.get("productType")
            if product_base_type == product_name:
                raise NukeCreatorError(
                    f"A publish instance for '{product_name}' already exists"
                    " in nodes! Please change the variant name to ensure"
                    " unique output."
                )

    def create_instance_node(
        self,
        node_name,
        knobs=None,
        parent=None,
        node_type=None,
        node_selection=None,
    ):
        """Create node representing instance.

        Arguments:
            node_name (str): Name of the new node.
            knobs (OrderedDict): node knobs name and values
            parent (str): Name of the parent node.
            node_type (str, optional): Nuke node Class.
            node_selection (Optional[list[nuke.Node]]): The node selection.

        Returns:
            nuke.Node: Newly created instance node.

        """
        node_type = node_type or "NoOp"

        node_knobs = knobs or {}

        # set parent node
        parent_node = nuke.root()
        if parent:
            parent_node = nuke.toNode(parent)

        try:
            with parent_node:
                created_node = nuke.createNode(node_type)
                created_node.setName(node_name)

                for key, values in node_knobs.items():
                    if key in created_node.knobs():
                        created_node["key"].setValue(values)
        except Exception as _err:
            raise NukeCreatorError("Creating have failed: {}".format(_err))

        return created_node

    def _get_current_selected_nodes(
        self,
        pre_create_data,
        class_name: Optional[Union[str, Iterable[str]]] = None,
    ):
        """Get current node selection.

        Arguments:
            pre_create_data (dict): The creator initial data.
            class_name (Optional[Union[str, Iterable[str]]]): Filter on
                one or more class names.

        Returns:
            list[nuke.Node]: node selection.
        """
        class_name = class_name or self.node_class_name
        use_selection = pre_create_data.get("use_selection")

        if use_selection:
            selected_nodes = nuke.selectedNodes()
            if not selected_nodes:
                return []
        else:
            selected_nodes = nuke.allNodes()

        if class_name:
            class_names = (
                (class_name,)
                if isinstance(class_name, str)
                else tuple(class_name)
            )
            # Allow class name implicit last versions of class names like
            # `Camera` to match any of its explicit versions, e.g.
            # `Camera3` or `Camera4`.
            patterns = [
                rf"{re.escape(name)}\d*" if not name[-1].isdigit()
                else re.escape(name)
                for name in class_names
            ]
            regex = re.compile(rf"^(?:{'|'.join(patterns)})$")
            selected_nodes = [
                node
                for node in selected_nodes
                if regex.match(node.Class())
            ]

        if class_name and use_selection and not selected_nodes:
            raise NukeCreatorError(f"Select a {class_name} node.")

        return selected_nodes

    def create(self, product_name, instance_data, pre_create_data):

        # make sure selected nodes are detected early on.
        # we do not want any further Nuke operation to change the selection.
        node_selection = self._get_current_selected_nodes(pre_create_data)

        # make sure product name is unique
        self.check_existing_product(product_name)

        product_type = instance_data.get("productType")
        if not product_type:
            product_type = self.product_base_type

        try:
            instance_node = self.create_instance_node(
                sanitize_node_name(product_name),
                node_type=instance_data.pop("node_type", None),
                node_selection=node_selection,
            )
            instance = CreatedInstance(
                product_base_type=self.product_base_type,
                product_type=product_type,
                product_name=product_name,
                data=instance_data,
                creator=self,
            )

            self.apply_staging_dir(instance)
            instance.transient_data["node"] = instance_node

            self._add_instance_to_context(instance)

            set_node_data(
                instance_node, INSTANCE_DATA_KNOB, instance.data_to_store())

            return instance

        except Exception as exc:
            raise NukeCreatorError(f"Creator error: {exc}") from exc

    def collect_instances(self):
        cached_instances = _collect_and_cache_nodes(self)

        for (node, data) in cached_instances[self.identifier]:
            created_instance = CreatedInstance.from_existing(
                data, self
            )
            attr_def_keys = {
                attr_def.key
                for attr_def in self.get_attr_defs_for_instance(
                    created_instance
                )
            }
            attr_def_keys.discard(None)

            self.apply_staging_dir(created_instance)
            created_instance.transient_data["node"] = node
            self._add_instance_to_context(created_instance)

            for key in (
                set(created_instance["creator_attributes"].keys())
                - attr_def_keys
            ):
                created_instance["creator_attributes"].pop(key)

    def update_instances(self, update_list):
        for created_inst, changes in update_list:
            instance_node = created_inst.transient_data["node"]

            # in case node is not existing anymore (user erased it manually)
            try:
                instance_node.fullName()
            except ValueError:
                self._remove_instance_from_context(created_inst)
                continue

            # update instance node name if product name changed
            if "productName" in changes.changed_keys:
                instance_node.setName(
                    sanitize_node_name(changes["productName"].new_value)
                )

            set_node_data(
                instance_node,
                INSTANCE_DATA_KNOB,
                created_inst.data_to_store()
            )

    def remove_instances(self, instances):
        for instance in instances:
            remove_instance(instance)
            self._remove_instance_from_context(instance)

    def get_pre_create_attr_defs(self):
        return [
            BoolDef(
                "use_selection",
                default=not self.create_context.headless,
                label="Use selection"
            )
        ]

    def get_creator_settings(self, project_settings, settings_key=None):
        if not settings_key:
            settings_key = self.__class__.__name__
        return project_settings["nuke"]["create"][settings_key]


class NukeWriteCreator(NukeCreator):
    """Add Publishable Write node"""

    identifier = "create_write"
    label = "Create Write"
    product_type = "write"
    product_base_type = "write"
    icon = MaterialSymbolsIcon("photo_library")
    node_class = "Write"

    # default to be applied if settings is missing
    temp_rendering_path_template = (
        "{work}/renders/nuke/{product[name]}/{product[name]}.{frame}.{ext}")

    render_target = "local"  # default to be applied if settings is missing

    # conditional reviewable
    conditional_reviewable = {}

    def get_linked_knobs(self):
        linked_knobs = []
        if "channels" in self.instance_attributes:
            linked_knobs.append("channels")
        if "ordered" in self.instance_attributes:
            linked_knobs.append("render_order")
        if "use_range_limit" in self.instance_attributes:
            linked_knobs.extend(["___", "first", "last", "use_limit"])

        return linked_knobs

    def integrate_links(self, node_selection, node, outputs=True):
        # skip if no selection
        if not node_selection:  # selection should contain either 1 or no node.
            return

        # collect dependencies
        input_nodes = node_selection
        dependent_nodes = node_selection[0].dependent() if outputs else []

        # relinking to collected connections
        for i, input in enumerate(input_nodes):
            node.setInput(i, input)

        # make it nicer in graph
        node.autoplace()

        # relink also dependent nodes
        for dep_nodes in dependent_nodes:
            dep_nodes.setInput(0, node)

    def _get_current_selected_nodes(
        self,
        pre_create_data,
        class_name=None,
    ):
        """Get current node selection.

        Arguments:
            pre_create_data (dict): The creator initial data.
            class_name (Optional[str]): Filter on a class name.

        Returns:
            list[nuke.Node]: node selection.

        Raises:
            NukeCreatorError:
                When the selection contains more than 1 Write node.
        """
        if not pre_create_data.get("use_selection"):
            return []

        selected_nodes = super()._get_current_selected_nodes(
            pre_create_data,
            class_name=class_name,
        )

        if len(selected_nodes) > 1:
            raise NukeCreatorError("Select only one node")

        return selected_nodes

    def update_instances(self, update_list):
        super().update_instances(update_list)
        for created_inst, changes in update_list:
            # ensure was not deleted by super()
            if self.create_context.get_instance_by_id(created_inst.id):
                self._update_write_node_filepath(created_inst, changes)

    def _update_write_node_filepath(self, created_inst, changes):
        """Update instance node on context changes.

        Whenever any of productName, folderPath, task or productType
        changes then update:
        - output filepath of the write node
        - instance node's name to the product name
        """
        keys = ("productName", "folderPath", "task", "productType")
        if not any(key in changes.changed_keys for key in keys):
            # No relevant changes, no need to update
            return

        data = created_inst.data_to_store()
        # Update values with new formatted path
        instance_node = created_inst.transient_data["node"]
        formatting_data = copy.deepcopy(data)
        write_node = nuke.allNodes(
            group=instance_node, filter=self.node_class
        )[0]
        _, ext = os.path.splitext(write_node["file"].value())
        formatting_data.update({"ext": ext[1:]})

        # Retieve render template and staging directory.
        fpath_template = get_render_path_template(
            self.temp_rendering_path_template, ext)
        formatting_data["work"] = get_work_default_directory(formatting_data)
        fpath = StringTemplate(fpath_template).format_strict(formatting_data)

        staging_dir = self.apply_staging_dir(created_inst)
        if staging_dir:
            basename = os.path.basename(fpath)
            staging_path = pathlib.Path(staging_dir)/ basename
            fpath = staging_path.as_posix()

        write_node["file"].setValue(fpath)

    def get_pre_create_attr_defs(self):
        attrs_defs = super().get_pre_create_attr_defs()
        attrs_defs.append(self._get_render_target_enum())

        return attrs_defs

    def get_attr_defs_for_instance(self, instance):
        if instance.get("creator_identifier") != self.identifier:
            return []

        attr_defs = [self._get_render_target_enum()]

        # add reviewable attribute
        if "reviewable" in self.instance_attributes:
            attr_defs.append(
                BoolDef(
                    "review",
                    default=True,
                    label="Review"
                )
            )
        if "conditional_reviewable" in self.instance_attributes:
            is_review_enabled = self._is_review_enabled(instance)
            tooltip = (
                "Review is always enabled for this task type"
                " (set by studio settings)."
            )
            attr_defs.append(
                BoolDef(
                    "review",
                    default=is_review_enabled,
                    label="Review",
                    tooltip=tooltip if is_review_enabled else "",
                    visible=is_review_enabled,
                )
            )
        if "slate_gen" in self.instance_attributes:
            attr_defs.append(
                BoolDef(
                    "slate_gen",
                    default=True,
                    label="Slate Generation"
                )
            )

        return attr_defs

    def _is_review_enabled(self, instance)-> bool:
        """Return whether the Review toggle is enabled for the
        current task type.

        The Review toggle is enabled when the current task type is included in
        ``conditional_reviewable``.
        """
        reviewable_task_types = self.conditional_reviewable.get("task_types")
        if not reviewable_task_types:
            return True
        folder_path = instance.get("folderPath")
        task_name = instance.get("task")
        task_entity = self.create_context.get_task_entity(
            folder_path, task_name
        )
        task_type = task_entity.get("taskType")
        return bool(task_type in reviewable_task_types)

    def _get_render_target_enum(self):
        rendering_targets = {
            "local": "Local machine rendering",
            "frames": "Use existing frames"
        }

        if "farm_rendering" in self.instance_attributes:
            rendering_targets.update({
                "frames_farm": "Use existing frames - farm",
                "farm": "Farm rendering",
            })

        return EnumDef(
            "render_target",
            items=rendering_targets,
            default=self.render_target,
            label="Render target",
            tooltip="Define the render target."
        )

    def create(self, product_name, instance_data, pre_create_data):
        if not pre_create_data:
            # add no selection for headless
            pre_create_data = {
                "use_selection": False
            }

        # pass values from precreate to instance
        self._pass_pre_attributes_to_instance(
            instance_data,
            pre_create_data,
            [
                "active_frame",
                "render_target"
            ]
        )
        # make sure selected nodes are added
        node_selection = self._get_current_selected_nodes(pre_create_data)

        # make sure the product name is unique
        self.check_existing_product(product_name)

        product_type = instance_data.get("productType")
        if not product_type:
            product_type = self.product_base_type
        try:
            instance = CreatedInstance(
                product_base_type=self.product_base_type,
                product_type=product_type,
                product_name=product_name,
                data=instance_data,
                creator=self,
            )

            staging_dir = self.apply_staging_dir(instance)
            instance_node = self.create_instance_node(
                product_name,
                instance_data,
                staging_dir=staging_dir,
                node_selection=node_selection,
            )

            instance.transient_data["node"] = instance_node

            self._add_instance_to_context(instance)

            set_node_data(
                instance_node,
                INSTANCE_DATA_KNOB,
                instance.data_to_store()
            )

            exposed_write_knobs(
                self.project_settings,
                self.__class__.__name__,
                instance_node,
                self.node_class,
            )

            return instance

        except Exception as exc:
            raise NukeCreatorError(f"Creator error: {exc}") from exc

    def apply_settings(self, project_settings):
        """Method called on initialization of plugin to apply settings."""
        # plugin settings for particular creator
        super().apply_settings(project_settings)
        plugin_settings = self.get_creator_settings(project_settings)
        # enabled
        self.enabled: bool = plugin_settings.get("enabled", True)
        # order
        self.order: int = plugin_settings.get("order", 0)
        temp_rendering_path_template = (
            plugin_settings.get("temp_rendering_path_template")
            or self.temp_rendering_path_template
        )
        # individual attributes
        self.instance_attributes = plugin_settings.get(
            "instance_attributes") or self.instance_attributes
        # conditional reviewable
        self.conditional_reviewable = plugin_settings.get(
            "conditional_reviewable") or self.conditional_reviewable
        self.conditional_reviewable = plugin_settings.get(
            "conditional_reviewable", []
        )
        self.prenodes = plugin_settings["prenodes"]
        self.default_variants = plugin_settings.get(
            "default_variants") or self.default_variants
        self.render_target = plugin_settings.get(
            "render_target") or self.render_target
        self.temp_rendering_path_template = temp_rendering_path_template


def get_instance_group_node_children(instance):
    """Return list of instance group node children.

    Args:
        instance (pyblish.Instance): pyblish instance

    Returns:
        list[nuke.Node]: list of children nodes

    """
    node = instance.data["transientData"]["node"]

    if not isinstance(node, nuke.Group):
        return []

    return node.nodes()


def get_colorspace_from_node(node):
    # DeepWrite nodes do not have a colorspace, so return None.
    if node.Class() == "DeepWrite":
        return None

    # Add version data to instance
    colorspace = node["colorspace"].value()

    # remove default part of the string
    if "default (" in colorspace:
        colorspace = re.sub(r"default.\(|\)", "", colorspace)

    return colorspace


def get_review_presets_config():
    settings = get_current_project_settings()
    review_profiles = (
        settings["core"]
        ["publish"]
        ["ExtractReview"]
        ["profiles"]
    )

    outputs = {}
    for profile in review_profiles:
        outputs.update(profile.get("outputs", {}))

    return [str(name) for name, _prop in outputs.items()]


def get_publish_config():
    settings = get_current_project_settings()
    return settings["nuke"].get("publish", {})


def get_creator_class_name(instance: pyblish.api.Instance) -> str:
    """Return creator class name from publish instance.

    Often used as lookup in settings for creator-specific overrides.

    Args:
        instance (pyblish.api.Instance): Instance to process.

    Returns:
        str: The creator class name.

    """
    creator_identifier = instance.data["creator_identifier"]
    creator = instance.context.data["create_context"].creators.get(
        creator_identifier
    )
    return creator.__class__.__name__


class NukeLoader(LoaderPlugin):
    container_id_knob = "containerId"
    container_id = None

    node_color_invalid = LOADER_CATEGORY_COLORS["invalid"]
    node_color_not_found = LOADER_CATEGORY_COLORS["not_found"]
    node_color_latest = LOADER_CATEGORY_COLORS["latest"]
    node_color_outdated = LOADER_CATEGORY_COLORS["outdated"]

    def reset_container_id(self):
        self.container_id = "".join(random.choice(
            string.ascii_uppercase + string.digits) for _ in range(10))

    def get_container_id(self, node):
        id_knob = node.knob(self.container_id_knob)
        return id_knob.value() if id_knob else None

    def get_members(self, source):
        """Return nodes that has same "containerId" as `source`

        A node that is a container itself is not a member. A copy of the
        source node has the same "containerId" as the source node, but it
        is managed as its own container.
        """
        source_id = self.get_container_id(source)
        return [node for node in nuke.allNodes(recurseGroups=True)
                if self.get_container_id(node) == source_id
                and node is not source
                and not parse_container(node)] if source_id else []

    def set_as_member(self, node):
        source_id = self.get_container_id(node)

        if source_id:
            node[self.container_id_knob].setValue(source_id)
        else:
            HIDEN_FLAG = 0x00040000
            _knob = Knobby(
                "String_Knob",
                self.container_id,
                flags=[
                    nuke.READ_ONLY,
                    HIDEN_FLAG
                ])
            knob = _knob.create(self.container_id_knob)
            node.addKnob(knob)

    def clear_members(self, parent_node):
        parent_class = parent_node.Class()
        members = self.get_members(parent_node)

        dependent_nodes = None
        for node in members:
            _depndc = [n for n in node.dependent() if n not in members]
            if not _depndc:
                continue

            dependent_nodes = _depndc
            break

        for member in members:
            if member.Class() == parent_class:
                continue
            self.log.info("removing node: `{}".format(member.name()))
            nuke.delete(member)

        return dependent_nodes

    @classmethod
    def get_node_color(cls, category: str) -> int | None:
        """Get node color based on category and container.

        Args:
            category (str): category of the node, as returned from
                `ayon_core.filter_containers`
                Known categories:
                - latest
                - outdated
                - invalid
                - not_found

        Returns:
            int | None: color of the node or None if category is not known

        """
        if category == "invalid":
            return cls.node_color_invalid
        if category == "not_found":
            return cls.node_color_not_found
        if category == "latest":
            return cls.node_color_latest
        if category == "outdated":
            return cls.node_color_outdated

        # unknown category
        return None

    def update_node_color(self, node: nuke.Node, context: dict) -> None:
        """Set the node's tile color by whether its version is the latest.

        Args:
            node (nuke.Node): Node to color.
            context (dict): Representation context the node was loaded with.

        """
        version_entity = context["version"]
        # Hero versions count as latest, like in `filter_containers`
        is_latest = version_entity["version"] < 0 or (
            ayon_api.version_is_latest(
                context["project"]["name"], version_entity["id"]
            )
        )
        color = self.get_node_color("latest" if is_latest else "outdated")
        node["tile_color"].setValue(color)


class NukeGroupLoader(LoaderPlugin):
    """Loader with basic logic of managing load and updates to what should
    be encompassed on a Single Group node inside Nuke.

    Child classes usually override only `on_load` and `on_update` to adjust
    the behavior.

    Exposes 'helper' method `connect_active_viewer` for child classes.
    This is not used by default but can be used by child classes for easy
    access to them.
    """
    settings_category = "nuke"

    ignore_attr = ["useLifetime"]
    node_color = "0x3469ffff"

    def on_load(
        self,
        group_node: nuke.Node,
        namespace: str,
        context: dict,
        options: Optional[dict] = None
    ):
        """Logic to be implemented on subclass to describe what to do on load.

        Subclasses written before `options` existed, with only
        `(group_node, namespace, context)`, are still supported: they are
        called without it.
        """
        # Override to do anything
        pass

    def _call_on_load(self, group_node, namespace, context, options):
        """Call `on_load`, with `options` only if the subclass takes them."""
        if self._on_load_takes_options():
            self.on_load(group_node, namespace, context, options)
        else:
            self.on_load(group_node, namespace, context)

    def _on_load_takes_options(self) -> bool:
        try:
            parameters = inspect.signature(self.on_load).parameters.values()
        except (TypeError, ValueError):
            return False
        positional = 0
        for parameter in parameters:
            if parameter.kind is parameter.VAR_POSITIONAL:
                return True
            if parameter.kind in (
                parameter.POSITIONAL_ONLY, parameter.POSITIONAL_OR_KEYWORD
            ):
                positional += 1
        # group_node, namespace, context, options
        return positional >= 4

    def on_update(
        self,
        group_node: nuke.Node,
        namespace: str,
        context: dict
    ) -> nuke.Node:
        """Logic to be implemented on subclass to describe what to do on load.

        Returns:
            nuke.Node: The group node. This can be a new group node if it is
                to replace the original group node.

        """
        # Override to do anything
        return group_node

    def _create_group(self, object_name: str, context: dict):
        """Create a group node with a unique name

        Arguments:
            object_name (str): name of the object to create.
            context (dict): context of version

        Returns:
            nuke.Node: created group node
        """
        return nuke.createNode(
            "Group",
            "name {}_1".format(object_name),
            inpanel=False
        )

    @undo_chunk("Load Group")
    def load(self, context, name=None, namespace=None, options=None):
        """
        Loading function to get the soft effects to particular read node

        Arguments:
            context (dict): context of version
            name (str): name of the version
            namespace (str): namespace name
            options (dict): compulsory attribute > not used

        Returns:
            nuke.Node: containerised nuke node object
        """

        namespace = namespace or context["folder"]["name"]
        object_name = sanitize_node_name(f"{name}_{namespace}")

        group_node = self._create_group(object_name, context)
        self._call_on_load(group_node, namespace, context, options)
        # On load may have deleted the group node. If it did, then we stop here
        if not group_node:
            return

        self._set_node_color(group_node, context)

        self.log.info(
            "Loaded setup: `{}`".format(group_node["name"].value()))

        data_imprint = self._get_imprint_data(context)
        return containerise(
            node=group_node,
            name=name,
            namespace=namespace,
            context=context,
            loader=self.__class__.__name__,
            data=data_imprint)

    @undo_chunk("Update Group")
    def update(self, container, context):
        """Update the Loader's path

        Nuke automatically tries to reset some variables when changing
        the loader's path to a new file. These automatic changes are to its
        inputs:

        """
        group_node: nuke.Node = container["node"]  # Group node
        namespace: str = container["namespace"]

        # Trigger load logic on the created group
        group_node = self.on_update(group_node, namespace, context)

        # change color of node
        self._set_node_color(group_node, context)

        # Update the imprinted representation
        data_imprint = self._get_imprint_data(context)
        update_container(
            group_node,
            data_imprint
        )

        self.log.info(
            "updated to version: {}".format(context["version"]["version"])
        )

    def switch(self, container, context):
        self.update(container, context)

    @undo_chunk("Remove Group")
    def remove(self, container):
        node = container["node"]
        nuke.delete(node)

    def connect_active_viewer(self, group_node):
        """
        Finds Active viewer and
        place the node under it, also adds
        name of group into Input Process of the viewer

        Arguments:
            group_node (nuke node): nuke group node object

        """
        group_node_name = group_node["name"].value()

        viewer = [n for n in nuke.allNodes() if "Viewer1" in n["name"].value()]
        if len(viewer) > 0:
            viewer = viewer[0]
        else:
            msg = "Please create Viewer node before you run this action again"
            self.log.error(msg)
            nuke.message(msg)
            return None

        # get coordinates of Viewer1
        xpos = viewer["xpos"].value()
        ypos = viewer["ypos"].value()

        ypos += 150

        viewer["ypos"].setValue(ypos)

        # set coordinates to group node
        group_node["xpos"].setValue(xpos)
        group_node["ypos"].setValue(ypos + 50)

        # add group node name to Viewer Input Process
        viewer["input_process_node"].setValue(group_node_name)

        # put backdrop under
        create_backdrop(
            label="Input Process",
            layer=2,
            nodes=[viewer, group_node],
            color="0x7c7faaff")

        return True

    def _set_node_color(self, node, context):
        """Set node color based on whether version is latest"""
        is_latest = ayon_api.version_is_latest(
            context["project"]["name"], context["version"]["id"]
        )
        color_value = self.node_color if is_latest else "0xd84f20ff"
        node["tile_color"].setValue(int(color_value, 16))

    def _get_imprint_data(self, context: dict) -> dict:
        """Return data to be imprinted from version."""
        version_entity = context["version"]
        version_attributes = version_entity["attrib"]
        data = {
            "version": version_entity["version"],
            "colorspaceInput": version_attributes.get("colorSpace"),
            # For updating
            "representation": context["representation"]["id"]
        }
        for k in [
            "frameStart",
            "frameEnd",
            "handleStart",
            "handleEnd",
            "source",
            "fps"
        ]:
            data[k] = version_attributes.get(k)

        for key, value in dict(**data).items():
            if value is None:
                self.log.warning(
                    f"Skipping imprinting of key with 'None' value` {key}")
                data.pop(key)

        return data


def get_latest_version_ids(
    contexts: Iterable[RepresentationContext],
) -> set[str]:
    """Ids of the versions that are the last version of their product.

    One request per project, for any number of contexts.

    Args:
        contexts (Iterable[RepresentationContext]): Loaded representations.

    Returns:
        set[str]: Ids of the versions that are the latest.

    """
    product_ids_by_project = defaultdict(set)
    for context in contexts:
        product_ids_by_project[context.project_name].add(
            context.product_entity["id"]
        )

    latest_ids = set()
    for project_name, product_ids in product_ids_by_project.items():
        for version_entity in ayon_api.get_last_versions(
            project_name, product_ids, fields={"id"}
        ).values():
            if version_entity:
                latest_ids.add(version_entity["id"])
    return latest_ids


class NukeLoadPlugin(LoadPlugin):
    """Base class for Nuke load plugins.

    A container is the node imprinted by 'containerise', found again by its
        full name, the container's scene identifier. Nodes a plugin adds
        next to it, e.g. retimes, are its members: they have the container
        node's 'containerId'.

    The script is scanned once per collection for all plugins, see
        'collect_containers'. Each operation is one undo step, see
        'operation_scope'.
        Nodes are colored by whether their version is the latest once per
        batch, with one server request.
    """
    skip_discovery = True
    settings_category = "nuke"

    container_id_knob = "containerId"

    node_color_invalid = LOADER_CATEGORY_COLORS["invalid"]
    node_color_not_found = LOADER_CATEGORY_COLORS["not_found"]
    node_color_latest = LOADER_CATEGORY_COLORS["latest"]
    node_color_outdated = LOADER_CATEGORY_COLORS["outdated"]

    def apply_settings(self, project_settings: dict[str, Any]) -> None:
        super().apply_settings(project_settings)
        self.project_settings = project_settings

    @classmethod
    def get_node_color(cls, category: str) -> int | None:
        """Node color of a container category.

        Args:
            category (str): Category as returned by 'filter_containers':
                'latest', 'outdated', 'invalid' or 'not_found'.

        Returns:
            int | None: Color, None for an unknown category.

        """
        return {
            "invalid": cls.node_color_invalid,
            "not_found": cls.node_color_not_found,
            "latest": cls.node_color_latest,
            "outdated": cls.node_color_outdated,
        }.get(category)

    def set_version_color(self, node: nuke.Node, is_latest: bool) -> None:
        """Color a loaded node by whether its version is the latest."""
        node["tile_color"].setValue(
            self.get_node_color("latest" if is_latest else "outdated")
        )

    @contextlib.contextmanager
    def operation_scope(self, operation: str):
        # One undo step for the whole operation, e.g. loading a selection
        with undo_chunk(f"AYON {operation.capitalize()}"):
            yield

    def collect_containers(self) -> list[ContainerItem]:
        data = self.load_context.collection_shared_data
        records_by_loader = data.get("nuke_containers")
        if records_by_loader is None:
            records_by_loader = defaultdict(list)
            for record in ls():
                records_by_loader[record["loader"]].append(record)
            data["nuke_containers"] = records_by_loader
        return [
            self.container_from_record(record)
            for record in records_by_loader.get(self.identifier, [])
        ]

    def container_from_record(self, record: dict[str, Any]) -> ContainerItem:
        """Container of a node, as 'parse_container' reads it.

        The imprinted data stay on the node, plugins read them from there.
            The record is kept as 'host_record' for inventory actions.
        """
        return ContainerItem(
            load_plugin_identifier=self.identifier,
            scene_identifier=record["objectName"],
            project_name=(
                record.get("project_name")
                or self.load_context.get_project_name()
            ),
            representation_id=record["representation"],
            label=record["name"],
            namespace=record["namespace"],
            version_locked=bool(record.get("version_locked")),
            transient_data={"host_record": record},
        )

    def get_node(self, container: ContainerItem) -> nuke.Node:
        """Container node of a container.

        Raises:
            LoadError: When the node is not in the script.

        """
        node = nuke.toNode(container.scene_identifier)
        if node is None:
            raise LoadError(
                f"Container node '{container.scene_identifier}' not found"
            )
        return node

    def containerise(
        self,
        node: nuke.Node,
        context: RepresentationContext,
        data: dict[str, Any] | None = None,
    ) -> ContainerItem:
        """Imprint the node as container of this plugin.

        Args:
            node (nuke.Node): Container node.
            context (RepresentationContext): Loaded representation.
            data (dict[str, Any] | None): Additional data to imprint.

        Returns:
            ContainerItem: Container of the node.

        """
        containerise(
            node,
            name=context.product_name,
            namespace=context.folder_entity["name"],
            context=context.to_legacy_dict(),
            loader=self.identifier,
            data=data,
        )
        return self.container_from_record(parse_container(node))

    def update_container(
        self,
        node: nuke.Node,
        context: RepresentationContext,
        data: dict[str, Any] | None = None,
    ) -> None:
        """Imprint the representation the node was updated to."""
        update_container(node, {
            **(data or {}),
            "representation": context.representation_id,
            "project_name": context.project_name,
        })

    def get_replaced_containers(
        self, container: ContainerItem, node: nuke.Node
    ) -> list[ContainerItem] | None:
        """Return value of an update that may have replaced the node.

        Returns:
            list[ContainerItem] | None: Container of 'node' when it is not
                the container's node anymore, e.g. recreated under another
                name. None when the container was updated in place.

        """
        if node.fullName() == container.scene_identifier:
            return None
        return [self.container_from_record(parse_container(node))]

    def _remove_container(self, container: ContainerItem) -> None:
        nuke.delete(self.get_node(container))

    def switch(
        self, container: ContainerItem, context: RepresentationContext
    ) -> list[ContainerItem]:
        # The new node takes the place and connections of the old one, also
        #   those of its members, e.g. nodes after a clip's retime.
        old_node = self.get_node(container)
        old_nodes = [old_node] + self.get_members_by_container_id().get(
            self.get_container_id(old_node), []
        )
        old_names = {node.fullName() for node in old_nodes}
        position = (old_node.xpos(), old_node.ypos())
        inputs = [old_node.input(index) for index in range(old_node.inputs())]
        outputs = [
            (dependent, index)
            for node in old_nodes
            for dependent in node.dependent(nuke.INPUTS)
            if dependent.fullName() not in old_names
            for index in range(dependent.inputs())
            if dependent.input(index) is not None
            and dependent.input(index).fullName() in old_names
        ]
        containers = super().switch(container, context)
        if containers:
            node = self.get_node(containers[0])
            node.setXYpos(*position)
            for index, input_node in enumerate(inputs):
                if input_node is not None:
                    node.setInput(index, input_node)
            for dependent, index in outputs:
                dependent.setInput(index, node)
        return containers

    def load(self, items):
        results = super().load(items)
        self._set_version_colors(
            (container, result.item.context)
            for result in results
            for container in result.containers
        )
        return results

    def update(self, items):
        results = super().update(items)
        self._set_version_colors(
            (container, result.item[1])
            for result in results
            for container in result.containers
        )
        return results

    def _set_version_colors(
        self,
        items: Iterable[tuple[ContainerItem, RepresentationContext]],
    ) -> None:
        items = list(items)
        if not items:
            return
        try:
            latest_ids = get_latest_version_ids(
                context for _, context in items
            )
        except Exception:
            # The nodes are loaded, a failed query only leaves them uncolored
            self.log.warning(
                "Failed to get the latest versions", exc_info=True
            )
            return

        for container, context in items:
            node = nuke.toNode(container.scene_identifier)
            if node is None:
                continue
            version_entity = context.version_entity
            # Hero versions count as latest, like in `filter_containers`
            is_latest = (
                version_entity["version"] < 0
                or version_entity["id"] in latest_ids
            )
            self.set_version_color(node, is_latest)

    # --- Members ---
    @staticmethod
    def new_container_id() -> str:
        return "".join(
            random.choice(string.ascii_uppercase + string.digits)
            for _ in range(10)
        )

    def get_container_id(self, node: nuke.Node) -> str | None:
        id_knob = node.knob(self.container_id_knob)
        return id_knob.value() if id_knob else None

    def get_members_by_container_id(self) -> dict[str, list[nuke.Node]]:
        """Member nodes of all containers, from one scan of the script.

        A node that is a container itself is not a member. A copy of a
            container node has the same 'containerId', but it is managed as
            its own container.
        """
        members_by_id = defaultdict(list)
        for node in nuke.allNodes(recurseGroups=True):
            container_id = self.get_container_id(node)
            if container_id and not parse_container(node):
                members_by_id[container_id].append(node)
        return members_by_id

    def set_as_member(self, node: nuke.Node, container_id: str) -> None:
        if node.knob(self.container_id_knob) is not None:
            node[self.container_id_knob].setValue(container_id)
            return
        hidden_flag = 0x00040000
        knob = Knobby(
            "String_Knob",
            container_id,
            flags=[nuke.READ_ONLY, hidden_flag],
        ).create(self.container_id_knob)
        node.addKnob(knob)

    def clear_members(
        self, parent_node: nuke.Node, members: list[nuke.Node]
    ) -> list[nuke.Node] | None:
        """Delete members of another class than the parent node.

        Returns:
            list[nuke.Node] | None: Nodes outside the members that the first
                member with such dependents fed, to connect new members to.

        """
        parent_class = parent_node.Class()
        dependent_nodes = None
        for node in members:
            dependents = [n for n in node.dependent() if n not in members]
            if dependents:
                dependent_nodes = dependents
                break

        for member in members:
            if member.Class() == parent_class:
                continue
            self.log.info("removing node: `{}".format(member.name()))
            nuke.delete(member)
        return dependent_nodes


class NukeGroupLoadPlugin(NukeLoadPlugin):
    """Load plugin that loads into a single Group node.

    Subclasses usually override only 'on_load' and 'on_update'.

    Exposes 'connect_active_viewer' for subclasses that put the group in
        the viewer's input process.
    """
    skip_discovery = True

    ignore_attr = ["useLifetime"]
    node_color = "0x3469ffff"

    def on_load(
        self,
        group_node: nuke.Node,
        namespace: str,
        context: RepresentationContext,
        options: dict[str, Any],
    ) -> None:
        """Fill the group created on load, override in subclasses."""
        pass

    def on_update(
        self,
        group_node: nuke.Node,
        namespace: str,
        context: RepresentationContext,
    ) -> nuke.Node:
        """Update the group to another representation.

        Returns:
            nuke.Node: The group node, a new one when it replaced the
                original group node.

        """
        return group_node

    def _create_group(
        self, object_name: str, context: RepresentationContext
    ) -> nuke.Node:
        return nuke.createNode(
            "Group",
            "name {}_1".format(object_name),
            inpanel=False
        )

    def _load_representation(self, item):
        context = item.context
        namespace = context.folder_entity["name"]
        object_name = sanitize_node_name(
            f"{context.product_name}_{namespace}"
        )

        group_node = self._create_group(object_name, context)
        self.on_load(group_node, namespace, context, dict(item.options))
        # On load may have deleted the group node
        if not group_node:
            return []

        self.log.info(
            "Loaded setup: `{}`".format(group_node["name"].value()))
        return [self.containerise(
            group_node, context, data=self._get_imprint_data(context)
        )]

    def _update_container(self, container, context):
        group_node = self.get_node(container)
        group_node = self.on_update(group_node, container.namespace, context)
        self.update_container(
            group_node, context, self._get_imprint_data(context)
        )
        self.log.info(
            "updated to version: {}".format(
                context.version_entity["version"]
            )
        )
        return self.get_replaced_containers(container, group_node)

    def set_version_color(self, node, is_latest):
        color_value = self.node_color if is_latest else "0xd84f20ff"
        node["tile_color"].setValue(int(color_value, 16))

    connect_active_viewer = NukeGroupLoader.connect_active_viewer

    def _get_imprint_data(self, context: RepresentationContext) -> dict:
        """Return data to be imprinted from version."""
        version_entity = context.version_entity
        version_attributes = version_entity["attrib"]
        data = {
            "version": version_entity["version"],
            "colorspaceInput": version_attributes.get("colorSpace"),
        }
        for k in [
            "frameStart",
            "frameEnd",
            "handleStart",
            "handleEnd",
            "source",
            "fps"
        ]:
            data[k] = version_attributes.get(k)

        for key, value in dict(**data).items():
            if value is None:
                self.log.warning(
                    f"Skipping imprinting of key with 'None' value` {key}")
                data.pop(key)

        return data


class ExporterReview(object):
    """
    Base class object for generating review data from Nuke

    Args:
        klass (pyblish.plugin): pyblish plugin parent
        instance (pyblish.instance): instance of pyblish context

    """
    data = None
    publish_on_farm = False

    def __init__(self,
                 klass,
                 instance,
                 multiple_presets=True
                 ):

        self.log = klass.log
        self.instance = instance
        self.multiple_presets = multiple_presets
        self.path_in = self.instance.data.get("path", None)
        if self.path_in:
            # A Write node can have a `%04d` frame token instead of `####`
            dirname, basename = os.path.split(self.path_in)
            basename = re.sub(
                r"%0?(\d*)d",
                lambda match: "#" * max(int(match.group(1) or 1), 1),
                basename,
            )
            self.path_in = os.path.join(dirname, basename).replace("\\", "/")
        self.staging_dir = self.instance.data["stagingDir"]
        self.collection = self.instance.data.get("collection", None)
        self.data = {"representations": []}
        if is_write_version_synced(self.instance.data):
            self.staging_dir = self._update_staging_dir(
                self.instance.context.data["currentFile"],
                self.staging_dir
            )
            os.makedirs(self.staging_dir, exist_ok=True)

    def get_file_info(self):
        if self.collection:
            # get path
            self.fname = os.path.basename(
                self.collection.format("{head}{padding}{tail}")
            )
            self.fhead = self.collection.format("{head}")

            # get first and last frame
            self.first_frame = min(self.collection.indexes)
            self.last_frame = max(self.collection.indexes)

            # make sure slate frame is not included
            frame_start_handle = self.instance.data["frameStartHandle"]
            if frame_start_handle > self.first_frame:
                self.first_frame = frame_start_handle

        else:
            self.fname = os.path.basename(self.path_in)
            self.fhead = os.path.splitext(self.fname)[0] + "."
            self.first_frame = self.instance.data["frameStartHandle"]
            self.last_frame = self.instance.data["frameEndHandle"]

        if "#" in self.fhead:
            self.fhead = self.fhead.replace("#", "")[:-1]

        # Path the Read node of the baking reads
        self.read_path = self.path_in
        if self.is_movie_input():
            # Nuke writes a movie path with a frame token (`render.####.mov`
            #  of older Write nodes) as one file named by its first frame
            dirname, basename = os.path.split(self.path_in)
            basename = re.sub(
                r"#+",
                lambda match: str(self.first_frame).zfill(len(match.group())),
                basename,
            )
            self.read_path = os.path.join(
                dirname, basename).replace("\\", "/")

    def is_movie_input(self):
        """Return whether the rendered input is a movie (one file).

        Returns:
            bool: True when the input path has a movie extension.
        """
        if not self.path_in or self.collection:
            return False
        ext = os.path.splitext(self.path_in)[1].lower()
        return ext in MOVIE_EXTENSIONS

    def get_representation_data(
        self,
        tags=None,
        range=False,
        custom_tags=None,
        colorspace=None,
    ):
        """Add representation data to self.data

        Args:
            tags (list[str], optional): list of defined tags.
                                        Defaults to None.
            range (bool, optional): flag for adding ranges.
                                    Defaults to False.
            custom_tags (list[str], optional): user inputted custom tags.
                                               Defaults to None.
            colorspace (str, optional): colorspace name.
                                        Defaults to None.
        """
        add_tags = tags or []
        repre = {
            "name": self.name,
            "outputName": self.name,
            "ext": self.ext,
            "files": self.file,
            "stagingDir": self.staging_dir,
            "tags": [self.name.replace("_", "-")] + add_tags,
            "data": {
                # making sure that once intermediate file is published
                # as representation, we will be able to then identify it
                # from representation.data.isIntermediate
                "isIntermediate": True,
                "isMultiIntermediates": self.multiple_presets
            },
        }

        if custom_tags:
            repre["custom_tags"] = custom_tags

        if range:
            repre.update({
                "frameStart": self.first_frame,
                "frameEnd": self.last_frame,
            })
        if ".{}".format(self.ext) not in VIDEO_EXTENSIONS:
            filenames = get_filenames_without_hash(
                self.file, self.first_frame, self.last_frame)
            repre["files"] = filenames

        if self.publish_on_farm:
            repre["tags"].append("publish_on_farm")

        # add colorspace data to representation
        if colorspace:
            set_colorspace_data_to_representation(
                repre,
                self.instance.context.data,
                colorspace=colorspace,
                log=self.log
            )
        self.data["representations"].append(repre)

    def get_imageio_baking_profile(self):
        from . import lib as opnlib
        project_settings = self.instance.context.data["project_settings"]
        nuke_imageio = opnlib.get_nuke_imageio_settings(project_settings)

        if nuke_imageio["baking_target"]["enabled"]:
            return nuke_imageio["baking_target"]
        else:
            # viewer is having display and view keys only and it is
            # display_view type
            return {
                "type": "display_view",
                "display_view": nuke_imageio["viewer"],
            }

    def _update_staging_dir(self, current_file, staging_dir):
        """Update staging dir with current file version.

        Staging dir is used as a place where intermediate review files should
        be stored. If render path contains version portion, which is replaced
        by version from workfile, it must be reflected even for baking scripts.
        """
        try:
            root_version = get_version_from_path(current_file)
            padding = len(root_version)
            root_version = int(root_version)
        except (TypeError, IndexError):
            self.log.warning(
                f"Current file '{current_file}' doesn't contain version "
                "number. No replacement necessary",
                exc_info=True)
            return staging_dir
        try:
            staging_dir_version = "v" + get_version_from_path(staging_dir)
        except (TypeError, IndexError):
            self.log.warning(
                f"Staging directory '{staging_dir}' doesn't contain version "
                "number. No replacement necessary",
                exc_info=True)
            return staging_dir

        new_version = "v" + str("{" + ":0>{}".format(padding) + "}").format(
            root_version
        )
        self.log.debug(
            f"Update version in staging dir from {staging_dir_version} "
            f"to {new_version}"
        )
        return staging_dir.replace(staging_dir_version, new_version)

class ExporterReviewLut(ExporterReview):
    """
    Generator object for review lut from Nuke

    Args:
        klass (pyblish.plugin): pyblish plugin parent
        instance (pyblish.instance): instance of pyblish context


    """
    _temp_nodes = []

    def __init__(self,
                 klass,
                 instance,
                 name=None,
                 ext=None,
                 cube_size=None,
                 lut_size=None,
                 lut_style=None,
                 multiple_presets=True):
        # initialize parent class
        super(ExporterReviewLut, self).__init__(
            klass, instance, multiple_presets)

        # deal with now lut defined in viewer lut
        if hasattr(klass, "viewer_lut_raw"):
            self.viewer_lut_raw = klass.viewer_lut_raw
        else:
            self.viewer_lut_raw = False

        self.name = name or "baked_lut"
        self.ext = ext or "cube"
        self.cube_size = cube_size or 32
        self.lut_size = lut_size or 1024
        self.lut_style = lut_style or "linear"

        # set frame start / end and file name to self
        self.get_file_info()

        self.log.info("File info was set...")

        self.file = self.fhead + self.name + ".{}".format(self.ext)
        self.path = os.path.join(
            self.staging_dir, self.file).replace("\\", "/")

    def clean_nodes(self):
        for node in self._temp_nodes:
            nuke.delete(node)
        self._temp_nodes = []
        self.log.info("Deleted nodes...")

    def generate_lut(self, **kwargs):
        bake_viewer_process = kwargs["bake_viewer_process"]
        bake_viewer_input_process_node = kwargs[
            "bake_viewer_input_process"]

        # ---------- start nodes creation

        # CMSTestPattern
        cms_node = nuke.createNode("CMSTestPattern")
        cms_node["cube_size"].setValue(self.cube_size)
        # connect
        self._temp_nodes.append(cms_node)
        self.previous_node = cms_node

        if bake_viewer_process:
            # Node View Process
            if bake_viewer_input_process_node:
                ipn = duplicate_viewer_input_process_node()
                if ipn is not None:
                    # connect
                    ipn.setInput(0, self.previous_node)
                    self._temp_nodes.append(ipn)
                    self.previous_node = ipn
                    self.log.debug(
                        "ViewProcess...   `{}`".format(self._temp_nodes))

            if not self.viewer_lut_raw:
                # OCIODisplay
                dag_node = nuke.createNode("OCIODisplay")
                # connect
                dag_node.setInput(0, self.previous_node)
                self._temp_nodes.append(dag_node)
                self.previous_node = dag_node
                self.log.debug(
                    "OCIODisplay...   `{}`".format(self._temp_nodes))

        # GenerateLUT
        gen_lut_node = nuke.createNode("GenerateLUT")
        gen_lut_node["file"].setValue(self.path)
        gen_lut_node["file_type"].setValue(".{}".format(self.ext))
        gen_lut_node["lut1d"].setValue(self.lut_size)
        gen_lut_node["style1d"].setValue(self.lut_style)
        # connect
        gen_lut_node.setInput(0, self.previous_node)
        self._temp_nodes.append(gen_lut_node)
        # ---------- end nodes creation

        # Export lut file
        nuke.execute(
            gen_lut_node.name(),
            int(self.first_frame),
            int(self.first_frame))

        self.log.info("Exported...")

        # ---------- generate representation data
        self.get_representation_data()

        # ---------- Clean up
        self.clean_nodes()

        return self.data


class ExporterReviewMov(ExporterReview):
    """
    Metaclass for generating review mov files

    Args:
        klass (pyblish.plugin): pyblish plugin parent
        instance (pyblish.instance): instance of pyblish context

    """
    _temp_nodes = {}

    def __init__(self,
                 klass,
                 instance,
                 name=None,
                 write_knobs=None,
                 multiple_presets=True
                 ):
        # initialize parent class
        super(ExporterReviewMov, self).__init__(
            klass, instance, multiple_presets)
        # passing presets for nodes to self
        self.nodes = klass.nodes if hasattr(klass, "nodes") else {}

        # deal with now lut defined in viewer lut
        self.viewer_lut_raw = klass.viewer_lut_raw
        self.write_colorspace = instance.data["colorspace"]
        self.color_channels = instance.data["color_channels"]
        self.formatting_data = instance.data["anatomyData"]
        self.custom_write_knobs = write_knobs["custom"]
        self.name = name or "baked"
        self.ext = write_knobs["file_type"]

        # set frame start / end and file name to self
        self.get_file_info()

        self.log.info("File info was set...")

        if ".{}".format(self.ext) in VIDEO_EXTENSIONS:
            self.file = "{}{}.{}".format(
                self.fhead, self.name, self.ext)
        else:
            # Output is image (or image sequence)
            # When the file is an image it's possible it
            # has extra information after the `fhead` that
            # we want to preserve, e.g. like frame numbers
            # or frames hashes like `####`
            filename_no_ext = os.path.splitext(
                os.path.basename(self.path_in))[0]
            after_head = filename_no_ext[len(self.fhead):]
            self.file = "{}{}.{}.{}".format(
                self.fhead, self.name, after_head, self.ext)
        self.path = os.path.join(
            self.staging_dir, self.file).replace("\\", "/")

    def clean_nodes(self, node_name):
        for node in self._temp_nodes[node_name]:
            nuke.delete(node)
        self._temp_nodes[node_name] = []
        self.log.info("Deleted nodes...")

    def render(self, render_node_name):
        self.log.info("Rendering...  ")
        # Render Write node
        nuke.execute(
            render_node_name,
            int(self.first_frame),
            int(self.last_frame))

        self.log.info("Rendered...")

    def save_file(self):
        import shutil
        with maintained_selection():
            self.log.info("Saving nodes as file...  ")
            # create nk path
            path = f"{os.path.splitext(self.path)[0]}.nk"
            # save file to the path
            if not os.path.exists(os.path.dirname(path)):
                os.makedirs(os.path.dirname(path))
            shutil.copyfile(self.instance.context.data["currentFile"], path)

        self.log.info("Nodes exported...")
        return path

    def generate_mov(self, farm=False, delete=True, **kwargs):
        # colorspace data
        colorspace = self.write_colorspace

        # get colorspace settings
        # get colorspace data from context
        config_data, _ = get_colorspace_settings_from_publish_context(
            self.instance.context.data)

        add_tags = []
        self.publish_on_farm = farm
        read_raw = kwargs["read_raw"]
        bake_viewer_process = kwargs["bake_viewer_process"]
        bake_viewer_input_process_node = kwargs[
            "bake_viewer_input_process"]

        baking_colorspace = self.get_imageio_baking_profile()

        colorspace_override = kwargs["colorspace_override"]
        if colorspace_override["enabled"]:
            baking_colorspace = colorspace_override

        fps = self.instance.context.data["fps"]

        self.log.debug(f">> baking_view_profile   `{baking_colorspace}`")

        add_custom_tags = kwargs.get("add_custom_tags", [])

        self.log.info(f"__ add_custom_tags: `{add_custom_tags}`")

        product_name = self.instance.data["productName"]
        self._temp_nodes[product_name] = []

        # Read node
        r_node = nuke.createNode("Read")
        r_node["file"].setValue(self.read_path)
        # do not use the localized files when publishing,
        # use the original files, because Nuke may think the
        # cached localized files are still up-to-date and use them
        r_node["localizationPolicy"].setValue(3)
        first_frame = self.first_frame
        last_frame = self.last_frame
        movie_input = self.is_movie_input()
        if movie_input:
            # Nuke numbers the frames of a movie from 1. The movie may not
            #  exist yet (farm), so its frame range is set, not read.
            first_frame = 1
            last_frame = self.last_frame - self.first_frame + 1
        r_node["first"].setValue(first_frame)
        r_node["origfirst"].setValue(first_frame)
        r_node["last"].setValue(last_frame)
        r_node["origlast"].setValue(last_frame)
        r_node["colorspace"].setValue(self.write_colorspace)
        r_node["on_error"].setValue(kwargs.get("fill_missing_frames", "0"))

        # do not rely on defaults, set explicitly
        # to be sure it is set correctly
        if movie_input:
            # Shift the movie frames to the frame range of the instance
            r_node["frame_mode"].setValue("start at")
            r_node["frame"].setValue(str(self.first_frame))
        else:
            r_node["frame_mode"].setValue("expression")
            r_node["frame"].setValue("")

        if read_raw:
            r_node["raw"].setValue(1)
        # connect to Read node
        self._shift_to_previous_node_and_temp(
            product_name, r_node, "Read...   `{}`"
        )

        # only create colorspace baking if toggled on
        if bake_viewer_process:
            if bake_viewer_input_process_node:
                # View Process node
                ipn = duplicate_viewer_input_process_node()
                if ipn is not None:
                    # connect to ViewProcess node
                    self._connect_to_above_nodes(
                        ipn, product_name, "ViewProcess...   `{}`"
                    )

            if not self.viewer_lut_raw:
                # OCIODisplay
                if baking_colorspace["type"] == "display_view":
                    display_view = baking_colorspace["display_view"]

                    display_view_f = get_formatted_display_and_view_as_dict(
                        display_view, self.formatting_data
                    )

                    if not display_view_f:
                        raise ValueError(
                            "Invalid display and view profile: "
                            f"'{display_view}'"
                        )

                    # assign display and view
                    display = display_view_f["display"]
                    view = display_view_f["view"]

                    message = "OCIODisplay...   '{}'"
                    node = nuke.createNode("OCIODisplay")

                    # display could not be set in nuke_default config
                    if display:
                        node["display"].setValue(display)

                    node["view"].setValue(view)

                    if config_data:
                        # convert display and view to colorspace
                        colorspace = get_display_view_colorspace_name(
                            config_path=config_data["path"],
                            display=display, view=view
                        )

                # OCIOColorSpace
                elif baking_colorspace["type"] == "colorspace":
                    baking_colorspace = baking_colorspace["colorspace"]
                    # format colorspace string with anatomy data
                    baking_colorspace = get_formatted_colorspace(
                        baking_colorspace, self.formatting_data
                    )
                    if not baking_colorspace:
                        raise ValueError(
                            "Invalid baking color space: "
                            f"'{baking_colorspace}'"
                        )
                    node = nuke.createNode("OCIOColorSpace")
                    message = "OCIOColorSpace...   '{}'"
                    # no need to set input colorspace since it is driven by
                    # working colorspace
                    node["out_colorspace"].setValue(baking_colorspace)
                    colorspace = baking_colorspace

                else:
                    raise ValueError(
                        "Invalid baking color space type: "
                        f"{baking_colorspace['type']}"
                    )

                self._connect_to_above_nodes(
                    node, product_name, message
                )

        # add reformat node
        reformat_nodes_config = kwargs["reformat_nodes_config"]
        if reformat_nodes_config["enabled"]:
            reposition_nodes = reformat_nodes_config["reposition_nodes"]
            for reposition_node in reposition_nodes:
                node_class = reposition_node["node_class"]
                knobs = reposition_node["knobs"]
                node = nuke.createNode(node_class)
                set_node_knobs_from_settings(node, knobs)

                # connect in order
                self._connect_to_above_nodes(
                    node, product_name, "Reposition node...   `{}`"
                )
            # append reformatted tag
            add_tags.append("reformatted")

        # Write node
        write_node = nuke.createNode("Write")
        self.log.debug(f"Path: {self.path}")
        write_node["file"].setValue(str(self.path))
        self._set_write_node_defaults(write_node, fps)
        self._set_custom_knobs(write_node, self.custom_write_knobs, self.log)

        # connect
        write_node.setInput(0, self.previous_node)
        self._temp_nodes[product_name].append(write_node)
        self.log.debug(f"Write...   `{self._temp_nodes[product_name]}`")
        # ---------- end nodes creation

        # ---------- render or save to nk
        if self.publish_on_farm:
            # Save in place then copy as a separate workfile so the baked
            # content get saved without touching Nuke current root instance.
            # Cannot use nuke.scriptSave(), it has no effect in terminal mode.
            nuke.scriptSaveAs(
                self.instance.context.data["currentFile"], overwrite=1)
            path_nk = self.save_file()
            self.data.update({
                "bakeScriptPath": path_nk,
                "bakeWriteNodeName": write_node.name(),
                "bakeRenderPath": self.path
            })
        else:
            self.render(write_node.name())

        # ---------- generate representation data
        tags = ["review", "need_thumbnail"]

        if delete:
            tags.append("delete")

        self.get_representation_data(
            tags=tags + add_tags,
            custom_tags=add_custom_tags,
            range=True,
            colorspace=colorspace,
        )

        self.log.debug(f"Representation...   `{self.data}`")

        self.clean_nodes(product_name)
        # Commit to cleaned workfile + session.
        nuke.scriptSaveAs(
            self.instance.context.data["currentFile"], overwrite=1)

        return self.data

    def _shift_to_previous_node_and_temp(self, product_name, node, message):
        self._temp_nodes[product_name].append(node)
        self.previous_node = node
        self.log.debug(message.format(self._temp_nodes[product_name]))

    def _connect_to_above_nodes(self, node, product_name, message):
        node.setInput(0, self.previous_node)
        self._shift_to_previous_node_and_temp(product_name, node, message)

    def _set_write_node_defaults(self, write_node, fps) -> None:
        """Set default write node configuration.

        Args:
            write_node: The write node to configure.
            fps: Frames per second for the write node.
        """
        write_node["file_type"].setValue(str(self.ext))
        write_node["channels"].setValue(str(self.color_channels))
        write_node["raw"].setValue(1)
        mov64_fps_knob = write_node.knob("mov64_fps")
        if mov64_fps_knob is not None:
            mov64_fps_knob.setValue(float(fps))

    def _set_custom_knobs(self, write_node, custom_knobs, log) -> None:
        """Set custom knobs on the write node.

        Args:
            write_node: The write node to configure.
            custom_knobs: List of custom knob configurations.
            log: Logger for logging warnings and information.
        """
        if not custom_knobs:
            return

        for knob in custom_knobs:
            to_type = knob["type"]
            value = convert_knob_value_to_correct_type(
                to_type, knob[to_type]
            )
            name = knob["name"]
            if name not in write_node.knobs():
                log.warning(
                    f"Knob '{name}' does not exist on the write node. "
                    "Skipping setting this knob."
                )
                continue
            write_node[name].setValue(value)


def convert_to_valid_instaces():
    """Check and convert to latest publisher instances

    Also save as new minor version of workfile.
    """
    def product_base_type_to_identifier(product_base_type):
        mapping = {
            "render": "create_write_render",
            "prerender": "create_write_prerender",
            "still": "create_write_image",
            "model": "create_model",
            "camera": "create_camera",
            "nukenodes": "create_backdrop",
            "gizmo": "create_gizmo",
            "source": "create_source"
        }
        return mapping[product_base_type]

    from ayon_nuke.api import workio

    task_name = get_current_task_name()

    # save into new workfile
    current_file = workio.current_file()

    # add file suffix if not
    if "_publisherConvert" not in current_file:
        new_workfile = (
            current_file[:-3]
            + "_publisherConvert"
            + current_file[-3:]
        )
    else:
        new_workfile = current_file

    path = new_workfile.replace("\\", "/")
    nuke.scriptSaveAs(new_workfile, overwrite=1)
    nuke.Root()["name"].setValue(path)
    nuke.Root()["project_directory"].setValue(os.path.dirname(path))
    nuke.Root().setModified(False)

    _remove_old_knobs(nuke.Root())

    # loop all nodes and convert
    for node in nuke.allNodes(recurseGroups=True):
        transfer_data = {
            "creator_attributes": {}
        }
        creator_attr = transfer_data["creator_attributes"]

        if node.Class() in ["Viewer", "Dot"]:
            continue

        if get_node_data(node, INSTANCE_DATA_KNOB):
            continue

        # get data from avalon knob
        avalon_knob_data = get_avalon_knob_data(
            node, ["avalon:", "ak:"])

        if not avalon_knob_data:
            continue

        if avalon_knob_data["id"] not in {
            AYON_INSTANCE_ID, AVALON_INSTANCE_ID
        }:
            continue

        transfer_data.update({
            k: v for k, v in avalon_knob_data.items()
            if k not in ["families", "creator"]
        })

        transfer_data["task"] = task_name

        product_base_type = (
            avalon_knob_data.get("productBaseType")
            or avalon_knob_data.get("productType")
            or avalon_knob_data.get("family")
        )

        # establish families
        families_ak = avalon_knob_data.get("families", [])

        if node.knob("suspend_publish") is not None:
            creator_attr["suspended_publish"] = (
                node["suspend_publish"].value())

        # get review knob value
        if node.knob("review") is not None:
            creator_attr["review"] = (
                node["review"].value())

        if node.knob("publish") is not None:
            transfer_data["active"] = (
                node["publish"].value())

        # add identifier
        transfer_data["creator_identifier"] = product_base_type_to_identifier(
            product_base_type
        )

        # Add all nodes in group instances.
        if node.Class() == "Group":
            # only alter families for render product type
            if families_ak and "write" in families_ak.lower():
                target = node["render"].value()
                if target == "Use existing frames":
                    creator_attr["render_target"] = "frames"
                elif target == "Local":
                    # Local rendering
                    creator_attr["render_target"] = "local"
                elif target == "On farm":
                    # Farm rendering
                    creator_attr["render_target"] = "farm"

                if node.knob("deadlinePriority") is not None:
                    transfer_data["farm_priority"] = (
                        node["deadlinePriority"].value())
                if node.knob("deadlineChunkSize") is not None:
                    creator_attr["farm_chunk"] = (
                        node["deadlineChunkSize"].value())
                if node.knob("deadlineConcurrentTasks") is not None:
                    creator_attr["farm_concurrency"] = (
                        node["deadlineConcurrentTasks"].value())

        _remove_old_knobs(node)

        # add new instance knob with transfer data
        set_node_data(
            node, INSTANCE_DATA_KNOB, transfer_data)

    nuke.scriptSave()


def _remove_old_knobs(node):
    remove_knobs = [
        "review", "publish", "render", "suspend_publish", "warn", "divd",
        "deadlinePriority", "deadlineChunkSize", "deadlineConcurrentTasks",
        "Deadline"
    ]

    # remove all old knobs
    for knob in node.allKnobs():
        try:
            if knob.name() in remove_knobs:
                node.removeKnob(knob)
            elif "avalon" in knob.name():
                node.removeKnob(knob)
        except ValueError:
            pass


def exposed_write_knobs(settings, plugin_name, instance_node, node_class):
    exposed_knobs = settings["nuke"]["create"][plugin_name].get(
        "exposed_knobs", []
    )
    if exposed_knobs:
        instance_node.addKnob(nuke.Text_Knob('', 'Write Knobs'))
    write_node = nuke.allNodes(group=instance_node, filter=node_class)[0]
    link_knobs(exposed_knobs, write_node, instance_node)
