from __future__ import annotations

import dataclasses
from copy import deepcopy

import nuke

from ayon_core.lib import BoolDef, EnumDef
from ayon_core.pipeline.load import LoadItemResult
from ayon_nuke.api.lib import (
    get_imageio_file_rules_colorspace,
    get_imageio_input_colorspace,
    maintained_selection,
    sanitize_node_name,
)
from ayon_nuke.api import colorspace_exists_on_node, parse_container

from ayon_core.lib.transcoding import (
    VIDEO_EXTENSIONS,
    IMAGE_EXTENSIONS
)
from ayon_nuke.api import plugin


class LoadClip(plugin.NukeLoadPlugin):
    """Load clip into Nuke

    Either it is image sequence or video file.
    """
    product_base_types = {
        "source",
        "plate",
        "render",
        "prerender",
        "review",
    }
    representations = {"*"}
    extensions = set(
        ext.lstrip(".") for ext in IMAGE_EXTENSIONS.union(VIDEO_EXTENSIONS)
    )

    label = "Load Clip"
    order = -20
    icon = {
        "type": "awesome-font", "name": "fa.file-video-o", "color": "white"
    }

    # Loaded from settings
    representations_include = []

    script_start = int(nuke.root()["first_frame"].value())

    # option gui
    options_defaults = {
        "set_frame_range": True,
        "start_at_workfile": False,
        "add_retime": True,
        "node_type": "auto",
    }

    node_name_template = "{class_name}_{ext}"

    def apply_settings(self, project_settings):
        super().apply_settings(project_settings)
        if self.representations_include:
            self.representations = set(self.representations_include)

    def get_options(self, contexts):
        return [
            BoolDef(
                "set_frame_range",
                label="Set frame range from version data",
                default=self.options_defaults["set_frame_range"]
            ),
            BoolDef(
                "start_at_workfile",
                label="Start at workfile's start frame",
                default=self.options_defaults["start_at_workfile"]
            ),
            BoolDef(
                "add_retime",
                label="Load with retime",
                default=self.options_defaults["add_retime"]
            ),
            EnumDef(
                "node_type",
                label="Read Node Type",
                tooltip="Which type of Read Node to create.",
                items=["auto", "Read", "DeepRead"],
                default="auto",
            ),
        ]

    def load(self, item):
        """Load asset via database."""
        context = item.context
        options = item.options
        project_name = context.project_name
        repre_entity = context.representation_entity
        version_entity = context.version_entity
        version_attributes = version_entity["attrib"]
        version_data = version_entity["data"]
        name = context.product_name

        # unique for each instance
        container_id = self.new_container_id()

        # Calculate the node type before frame in path is replaced with hashes.
        node_type = options.get(
            "node_type",
            self.options_defaults["node_type"],
        )
        if node_type == "auto":
            original_filepath = self.filepath_from_context(context)
            node_type = nuke.tcl("node_for_sequence", original_filepath)

        is_sequence = len(repre_entity["files"]) > 1

        path_context = context
        if is_sequence:
            path_context = dataclasses.replace(
                context,
                representation_entity=(
                    self._representation_with_hash_in_frame(repre_entity)
                ),
            )

        filepath = self.filepath_from_context(path_context)
        filepath = filepath.replace("\\", "/")
        self.log.debug("_ filepath: {}".format(filepath))

        start_at_workfile: bool = options.get(
            "start_at_workfile", self.options_defaults["start_at_workfile"])
        set_frame_range: bool = options.get(
            "set_frame_range", self.options_defaults["set_frame_range"]
        )
        add_retime: bool = options.get(
            "add_retime", self.options_defaults["add_retime"])

        repre_id = repre_entity["id"]

        self.log.debug(
            "Representation id `{}` ".format(repre_id))

        first, last = self._get_frame_range(version_attributes)

        # If a slate is present, the frame range is 1 frame longer for movies,
        # but file sequences it's the first frame that is 1 frame lower.
        slate_frames = repre_entity["data"].get("slateFrames", 0)
        extension = "." + repre_entity["context"]["ext"]
        files_count = len(repre_entity["files"])

        if first is not None and last is not None:
            if not is_sequence:
                duration = last - first
                first = 1
                last = first + duration
            if extension in VIDEO_EXTENSIONS:
                last += slate_frames
            elif extension in IMAGE_EXTENSIONS and files_count != 1:
                first -= slate_frames

        if not filepath:
            self.log.warning(
                "Representation id `{}` is failing to load".format(repre_id))
            return []

        read_name = self._get_node_name(context)
        read_node = nuke.createNode(
            node_type,
            "name {}".format(read_name),
            inpanel=False
        )

        read_node["file"].fromUserText(filepath)
        if read_node.Class() == "Read":
            self.set_colorspace_to_node(
                read_node,
                filepath,
                project_name,
                version_entity,
                repre_entity
            )
        if set_frame_range and first is not None and last is not None:
            self._set_range_to_node(read_node, first, last)

        if start_at_workfile:
            self._start_at_workfile_frame(read_node, slate_frames)

        version_name = version_entity["version"]
        if version_name < 0:
            version_name = "hero"

        # update the name of the current undo step
        nuke.Undo.name(f"{self.identifier}: {name} v{version_name}")

        data_imprint = {
            "version": version_name,
            "option_set_start_frame": set_frame_range
        }

        # add attributes from the version to imprint metadata knob
        for key in [
            "frameStart",
            "frameEnd",
            "source",
            "fps",
            "handleStart",
            "handleEnd",
        ]:
            value = version_attributes.get(key, str(None))
            if isinstance(value, str):
                value = value.replace("\\", "/")
            data_imprint[key] = value

        if add_retime and version_data.get("retime"):
            data_imprint["addRetime"] = True

        container = self.containerise(read_node, context, data=data_imprint)

        if add_retime and version_data.get("retime"):
            self._make_retimes(
                read_node,
                version_attributes,
                version_data,
                container_id,
                [],
            )

        self.set_as_member(read_node, container_id)

        return [container]

    def _representation_with_hash_in_frame(self, repre_entity):
        """Convert frame key value to padded hash

        Args:
            repre_entity (dict): Representation entity.

        Returns:
            dict: altered representation data

        """
        new_repre_entity = deepcopy(repre_entity)
        context = new_repre_entity["context"]

        # Get the frame from the context and hash it
        frame = context["frame"]
        hashed_frame = "#" * len(str(frame))

        # Replace the frame with the hash in the originalBasename
        if (
            "{originalBasename}" in new_repre_entity["attrib"]["template"]
        ):
            origin_basename = context["originalBasename"]
            context["originalBasename"] = origin_basename.replace(
                frame, hashed_frame
            )

        # Replace the frame with the hash in the frame
        new_repre_entity["context"]["frame"] = hashed_frame
        return new_repre_entity

    def update_batch(self, items):
        # Members of all containers from one scan of the script
        members_by_id = self.get_members_by_container_id()
        results = []
        for item in items:
            container, context = item
            try:
                self._update(container, context, members_by_id)
                results.append(LoadItemResult(item, [container]))
            except Exception as exc:
                self.log.warning("Update failed", exc_info=True)
                results.append(LoadItemResult.from_exception(item, exc))
        self._set_version_colors(
            (container, context)
            for (container, context), result in zip(items, results)
            if result.success
        )
        return results

    def update(self, container, context):
        self._update(
            container, context, self.get_members_by_container_id()
        )

    def _update(self, container, context, members_by_id):
        """Update the Loader's path

        Nuke automatically tries to reset some variables when changing
        the loader's path to a new file. These automatic changes are to its
        inputs:

        """

        project_name = context.project_name
        version_entity = context.version_entity
        repre_entity = context.representation_entity

        version_attributes = version_entity["attrib"]
        version_data = version_entity["data"]
        version_name = version_entity["version"]

        is_sequence = len(repre_entity["files"]) > 1

        read_node = self.get_node(container)

        # update undo name
        name = container.label or read_node.name()
        undo_name = f"Update: {name} to v{version_name}"
        nuke.Undo.name(undo_name)

        path_context = context
        if is_sequence:
            repre_entity = self._representation_with_hash_in_frame(
                repre_entity
            )
            path_context = dataclasses.replace(
                context, representation_entity=repre_entity
            )

        filepath = self.filepath_from_context(path_context).replace("\\", "/")
        self.log.debug("_ filepath: {}".format(filepath))

        start_at_workfile = "start at" in read_node['frame_mode'].value()
        set_frame_range: bool = parse_container(read_node).get(
            "option_set_start_frame", self.options_defaults["set_frame_range"]
        )

        add_retime = [
            key for key in read_node.knobs().keys()
            if "addRetime" in key
        ]

        repre_id = repre_entity["id"]
        first, last = self._get_frame_range(version_attributes)
        handle_start = version_attributes.get("handleStart") or 0
        handle_end = version_attributes.get("handleEnd") or 0

        if first is not None and last is not None and not is_sequence:
            duration = last - first
            first = 1
            last = first + duration

        if not filepath:
            self.log.warning(
                "Representation id `{}` is failing to load".format(repre_id))
            return

        read_node["file"].fromUserText(filepath)

        if read_node.Class() == "Read":
            self.set_colorspace_to_node(
                read_node,
                filepath,
                project_name,
                version_entity,
                repre_entity
            )
        if set_frame_range and first is not None and last is not None:
            self._set_range_to_node(read_node, first, last)
        else:
            first = int(read_node['first'].value())
            last = int(read_node['last'].value())

        if start_at_workfile:
            self._start_at_workfile_frame(read_node)

        updated_dict = {
            "frameStart": str(first),
            "frameEnd": str(last),
            "version": str(version_name),
            "source": version_attributes.get("source"),
            "handleStart": str(handle_start),
            "handleEnd": str(handle_end),
            "fps": str(version_attributes.get("fps")),
        }

        # Update the imprinted representation
        self.update_container(read_node, context, updated_dict)
        self.log.info(f"updated to version: {version_name}")

        container_id = self.get_container_id(read_node)
        members = members_by_id.pop(container_id, [])
        if add_retime and version_data.get("retime"):
            self._make_retimes(
                read_node,
                version_attributes,
                version_data,
                container_id,
                members,
            )
        else:
            self.clear_members(read_node, members)

        self.set_as_member(read_node, container_id)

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

    def remove_batch(self, containers):
        # Members of all containers from one scan of the script
        members_by_id = self.get_members_by_container_id()
        results = []
        for container in containers:
            try:
                self._remove(container, members_by_id)
                results.append(LoadItemResult(container))
            except Exception as exc:
                self.log.warning("Remove failed", exc_info=True)
                results.append(LoadItemResult.from_exception(container, exc))
        return results

    def remove(self, container):
        self._remove(container, self.get_members_by_container_id())

    def _remove(self, container, members_by_id):
        # The node is a Read or DeepRead node, see the node type option
        read_node = self.get_node(container)
        # A copy of the read node has the same members, they are removed
        #   with the first one.
        members = members_by_id.pop(self.get_container_id(read_node), [])
        nuke.delete(read_node)
        for member in members:
            nuke.delete(member)

    def _set_range_to_node(
        self, read_node: nuke.Node, first: int, last: int
    ):
        read_node['origfirst'].setValue(int(first))
        read_node['first'].setValue(int(first))
        read_node['origlast'].setValue(int(last))
        read_node['last'].setValue(int(last))

    def _start_at_workfile_frame(self, read_node, slate_frames=0):
        """Set read node to start at workfile's start frame"""
        read_node['frame_mode'].setValue("start at")
        start_frame = self.script_start - slate_frames
        read_node['frame'].setValue(str(start_frame))

    def _make_retimes(
        self,
        parent_node,
        version_attributes,
        version_data,
        container_id,
        members,
    ):
        """Create all retime and timewarping nodes with copied animation

        The re-created retime nodes get the read node's container id, so
        they stay its members (cleared by the next update, seen by Load
        Effects).
        """
        speed = version_data.get('speed', 1)
        time_warp_nodes = version_data.get('timewarps', [])
        last_node = None
        self.log.debug("__ source_id: {}".format(container_id))
        self.log.debug("__ members: {}".format(members))

        handle_start = version_attributes.get("handleStart") or 0
        dependent_nodes = self.clear_members(parent_node, members)

        with maintained_selection():
            parent_node['selected'].setValue(True)

            if speed != 1:
                rtn = nuke.createNode(
                    "Retime",
                    "speed {}".format(abs(speed))
                )

                rtn["before"].setValue("continue")
                rtn["after"].setValue("continue")
                rtn["reverse"].setValue(speed < 0)

                rtn["input.first_lock"].setValue(True)
                rtn["input.first"].setValue(
                    version_attributes["frameStart"]
                )
                rtn["input.last_lock"].setValue(True)
                rtn["input.last"].setValue(
                    version_attributes["frameEnd"]
                )

                self.set_as_member(rtn, container_id)
                last_node = rtn

            if time_warp_nodes != []:
                start_anim = self.script_start + (handle_start / speed)
                for timewarp in time_warp_nodes:
                    twn = nuke.createNode(
                        timewarp["Class"],
                        "name {}".format(timewarp["name"])
                    )
                    if isinstance(timewarp["lookup"], list):
                        # if array for animation
                        twn["lookup"].setAnimated()
                        for i, value in enumerate(timewarp["lookup"]):
                            twn["lookup"].setValueAt(
                                (start_anim + i) + value,
                                (start_anim + i))
                    else:
                        # if static value `int`
                        twn["lookup"].setValue(timewarp["lookup"])

                    self.set_as_member(twn, container_id)
                    last_node = twn

            if dependent_nodes:
                # connect to original inputs
                for i, n in enumerate(dependent_nodes):
                    last_node.setInput(i, n)

    def _get_node_name(self, context):
        repre_entity = context.representation_entity
        folder_name = context.folder_entity["name"]
        product_name = context.product_name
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
            "ext": repre_entity["context"]["representation"],
            "id": repre_entity["id"],
            "class_name": self.identifier
        }

        return sanitize_node_name(self.node_name_template.format(**name_data))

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
            f"Colorspace from representation colorspaceData: {colorspace}"
        )

        if not colorspace:
            # Get backward compatible colorspace key.
            colorspace = repre_entity["data"].get("colorspace")
            self.log.debug(
                f"Colorspace from representation colorspace: {colorspace}"
            )

        # Get backward compatible version data key if colorspace is not found.
        if not colorspace:
            colorspace = version_entity["attrib"].get("colorSpace")
            self.log.debug(
                f"Colorspace from version colorspace: {colorspace}"
            )

        new_parsed_colorspace = get_imageio_file_rules_colorspace(
            filepath, project_name, self.project_settings
        )
        self.log.debug(f"Colorspace new filerules: {new_parsed_colorspace}")

        # colorspace from `project_settings/nuke/imageio/regexInputs`
        old_parsed_colorspace = get_imageio_input_colorspace(
            filepath, self.project_settings
        )
        self.log.debug(f"Colorspace old filerules: {old_parsed_colorspace}")

        return (
            new_parsed_colorspace
            or old_parsed_colorspace
            or colorspace
        )

    def _get_frame_range(self, version_attributes):
        """Get first and last frame from version attributes, including handles.

        Args:
            version_attributes (dict): version attributes

        Returns:
            tuple: first and last frame numbers
        """
        first = version_attributes.get("frameStart")
        last = version_attributes.get("frameEnd")
        if first is None or last is None:
            return None, None

        first -= version_attributes.get("handleStart") or 0
        last += version_attributes.get("handleEnd") or 0
        return first, last
