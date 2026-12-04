import os

import clique
import pyblish.api
from ayon_core.pipeline import publish
from ayon_nuke import api as napi
from ayon_nuke.api.utils import (
    get_write_frame_range,
    is_extracted_slate_file,
)

import nuke  # noqa


class CollectNukeWrites(pyblish.api.InstancePlugin,
                        publish.ColormanagedPyblishPluginMixin):
    """Collect all write nodes."""

    order = pyblish.api.CollectorOrder + 0.0021
    label = "Collect Writes"
    hosts = ["nuke", "nukeassist"]
    families = ["render", "prerender", "image"]

    settings_category = "nuke"

    # cache
    _write_nodes = {}
    _frame_ranges = {}

    def process(self, instance):
        instance_name = instance.data["name"]
        self._write_nodes.pop(instance_name, None)
        self._frame_ranges.pop(instance_name, None)

        # compatibility. This is mainly focused on `renders`folders which
        # were previously not cleaned up (and could be used in read notes)
        # this logic should be removed and replaced with custom staging dir
        if instance.data.get("stagingDir_persistent") is None:
            instance.data["stagingDir_persistent"] = True

        # add slate family to instance.data["families"]
        if (
            instance.data.get("slate_gen")
            and "slate" not in instance.data["families"]
        ):
            instance.data["families"].append("slate")

        group_node = instance.data["transientData"]["node"]

        render_target = instance.data["render_target"]

        write_node = self._write_node_helper(instance)

        if write_node is None:
            self.log.warning(
                "Created node '{}' is missing write node!".format(
                    group_node.name()
                )
            )
            return

        # get colorspace and add to version data
        colorspace = napi.get_colorspace_from_node(write_node)

        collected_frame_range = None
        if render_target == "frames":
            _, collected_frame_range = self._set_existing_files_data(
                instance, colorspace
            )

        elif render_target == "frames_farm":
            collected_frames, collected_frame_range = (
                self._collect_existing_frames(instance)
            )

            self._set_expected_files(instance, collected_frames)

            self._add_farm_instance_data(instance)

        if render_target == "farm":
            self._add_farm_instance_data(instance)

        # set additional instance data
        self._set_additional_instance_data(
            instance,
            render_target,
            colorspace,
            collected_frame_range=collected_frame_range,
        )

    def _set_existing_files_data(self, instance, colorspace):
        """Set existing files data to instance data.

        Args:
            instance (pyblish.api.Instance): pyblish instance
            colorspace (str): colorspace

        Returns:
            tuple[list[str], tuple[int, int] | None]: collected frames and
                collected `(first, last)` frame range.
        """
        collected_frames, collected_frame_range = (
            self._collect_existing_frames(instance)
        )

        representation = self._get_existing_frames_representation(
            instance, collected_frames
        )

        # Inject colorspace data only if files were collected and a colorspace
        # is available (e.g., Deep does not define a colorspace).
        if representation.get("files") and colorspace:
            self.set_representation_colorspace(
                representation, instance.context,
                colorspace=colorspace
            )

        instance.data["representations"].append(representation)

        return collected_frames, collected_frame_range

    def _set_expected_files(self, instance, collected_frames):
        """Set expected files to instance data.

        Args:
            instance (pyblish.api.Instance): pyblish instance
            collected_frames (list): collected frames
        """
        write_node = self._write_node_helper(instance)

        write_file_path = nuke.filename(write_node)
        output_dir = os.path.dirname(write_file_path)

        expected_files = [
            os.path.join(output_dir, source_file)
            for source_file in collected_frames
        ]

        instance.data["expectedFiles"] = expected_files

    def _get_frame_range_data(self, instance):
        """Get frame range data from instance.

        Args:
            instance (pyblish.api.Instance): pyblish instance

        Returns:
            tuple: first_frame, last_frame
        """

        instance_name = instance.data["name"]

        if self._frame_ranges.get(instance_name):
            # return cashed write node
            return self._frame_ranges[instance_name]

        write_node = self._write_node_helper(instance)
        first_frame, last_frame = get_write_frame_range(write_node)

        # add to cache
        self._frame_ranges[instance_name] = (first_frame, last_frame)

        return first_frame, last_frame

    def _set_additional_instance_data(
        self,
        instance,
        render_target,
        colorspace,
        collected_frame_range=None,
    ):
        """Set additional instance data.

        Args:
            instance (pyblish.api.Instance): pyblish instance
            render_target (str): render target
            colorspace (str): colorspace
            collected_frame_range (tuple[int, int] | None): `(first, last)`
                frame range collected from existing files, if any.
        """
        product_base_type = instance.data["productBaseType"]

        # add targeted family to families
        instance.data["families"].append(
            f"{product_base_type}.{render_target}"
        )
        self.log.debug("Appending render target to families: {}.{}".format(
            product_base_type, render_target)
        )

        write_node = self._write_node_helper(instance)
        if instance.data.get("stagingDir_is_custom", False):
            self.log.info(
                "Custom staging dir detected. "
                "Syncing write nodes output path."
            )
            napi.lib.writes_version_sync(write_node, self.log)

        # Determine defined file type
        path = write_node["file"].value()
        ext = os.path.splitext(path)[1].lstrip(".")

        # determine defined channel type
        color_channels = write_node["channels"].value()

        # get frame range data
        handle_start = instance.context.data["handleStart"]
        handle_end = instance.context.data["handleEnd"]
        write_first_frame, write_last_frame = self._get_frame_range_data(
            instance
        )
        if collected_frame_range is not None:
            first_frame, last_frame = collected_frame_range
        else:
            first_frame, last_frame = write_first_frame, write_last_frame

        # get output paths
        write_file_path = nuke.filename(write_node)
        output_dir = os.path.dirname(write_file_path)

        # TODO: remove this when we have proper colorspace support
        version_data = {
            "colorspace": colorspace
        }

        time_warp_node = _find_downstream_time_warp_node(
            instance.data["transientData"]["node"]
        )
        if time_warp_node:
            time_warp_dict = {
                "Class": time_warp_node.Class(),
                "name": time_warp_node["name"].value(),
                "lookup": [],
            }
            lookup_knob = time_warp_node["lookup"]
            for frame_number in range(
                # Excluding handles to match the logic when
                # loading timewarps - @splidje
                int(nuke.root()["first_frame"].getValue()) + handle_start,
                int(nuke.root()["last_frame"].getValue()) - handle_end + 1,
            ):
                # The format for this lookup list is
                # the frame offset per frame
                # - rather than the absolute input frame number.
                time_warp_dict["lookup"].append(
                    lookup_knob.valueAt(frame_number) - frame_number
                )
            version_data.update({
                "retime": True,
                "timewarps": [time_warp_dict],
            })

        instance.data.update({
            "versionData": version_data,
            "path": write_file_path,
            "outputDir": output_dir,
            "ext": ext,
            "color_channels": color_channels,
            "resolutionWidth": write_node.width(),
            "resolutionHeight": write_node.height(),
            "pixelAspect": write_node.pixelAspect(),
        })

        if colorspace:
            instance.data["colorspace"] = colorspace

        if product_base_type == "render":
            if collected_frame_range is not None:
                cut_start = write_first_frame + handle_start
                cut_end = write_last_frame - handle_end
                if cut_start <= cut_end:
                    instance_handle_start = max(
                        0, min(cut_start, last_frame) - first_frame
                    )
                    instance_handle_end = max(
                        0, last_frame - max(cut_end, first_frame)
                    )
                else:
                    instance_handle_start = 0
                    instance_handle_end = 0
            else:
                instance_handle_start = handle_start
                instance_handle_end = handle_end

            instance.data.update({
                "handleStart": instance_handle_start,
                "handleEnd": instance_handle_end,
                "frameStart": first_frame + instance_handle_start,
                "frameEnd": last_frame - instance_handle_end,
                "frameStartHandle": first_frame,
                "frameEndHandle": last_frame,
            })
        else:
            instance.data.update({
                "handleStart": 0,
                "handleEnd": 0,
                "frameStart": first_frame,
                "frameEnd": last_frame,
                "frameStartHandle": first_frame,
                "frameEndHandle": last_frame,
            })

    def _write_node_helper(self, instance):
        """Helper function to get write node from instance.

        Also sets instance transient data with child nodes.

        Args:
            instance (pyblish.api.Instance): pyblish instance

        Returns:
            nuke.Node | None: write node
        """
        instance_name = instance.data["name"]

        if self._write_nodes.get(instance_name):
            # return cashed write node
            return self._write_nodes[instance_name]

        # get all child nodes from group node
        child_nodes = napi.get_instance_group_node_children(instance)

        # set child nodes to instance transient data
        instance.data["transientData"]["childNodes"] = child_nodes

        write_node = None
        for node_ in child_nodes:
            if node_.Class() in {"Write", "DeepWrite"}:
                write_node = node_

        if write_node:
            # for slate frame extraction
            instance.data["transientData"]["writeNode"] = write_node
            # add to cache
            self._write_nodes[instance_name] = write_node

            return self._write_nodes[instance_name]

    def _get_existing_frames_representation(
        self,
        instance,
        collected_frames
    ):
        """Get existing frames representation.

        Args:
            instance (pyblish.api.Instance): pyblish instance
            collected_frames (list): collected frames

        Returns:
            dict: representation
        """
        write_node = self._write_node_helper(instance)

        write_file_path = nuke.filename(write_node)
        output_dir = os.path.dirname(write_file_path)

        # Determine defined file type
        path = write_node["file"].value()
        ext = os.path.splitext(path)[1].lstrip(".")

        representation = {
            "name": ext,
            "ext": ext,
            "stagingDir": output_dir,
            "tags": []
        }

        if instance.data.get("slate_gen"):
            representation["tags"].append("slate-frame")

        if len(collected_frames) == 1:
            representation["files"] = collected_frames[0]
        else:
            representation["files"] = list(collected_frames)

        return representation

    def _get_frame_start_str(self, first_frame, last_frame):
        """Get frame start string.

        Args:
            first_frame (int): first frame
            last_frame (int): last frame

        Returns:
            str: frame start string
        """
        # convert first frame to string with padding
        return (
            "{{:0{}d}}".format(len(str(last_frame)))
        ).format(first_frame)

    def _add_slate_frame_to_collected_frames(
        self,
        instance,
        collected_frames,
        first_frame
    ):
        """Add slate frame to collected frames.

        Args:
            instance (pyblish.api.Instance): pyblish instance
            collected_frames (list): collected frames
            first_frame (int): first frame

        Returns:
            list: collected frames
        """
        if "slate" not in instance.data["families"]:
            return collected_frames

        write_node = self._write_node_helper(instance)
        expected_slate_frame = first_frame - 1
        expected_slate_path = write_node["file"].evaluate(expected_slate_frame)

        if expected_slate_path == write_node["file"].evaluate(first_frame):
            # A movie has no frame token, so its slate frame is not a file
            # of its own and the movie must not be collected twice.
            return collected_frames

        if (
            os.path.exists(expected_slate_path)
            or (
                # When submitting to farm using existing frames on disk
                # and slate generation is enabled then ensure to add
                # the slate frame even though it may not exist yet
                instance.data["render_target"] == "frames_farm"
                and instance.data.get("slate_gen")
            )
        ):
            slate_frame = os.path.basename(expected_slate_path)
            collected_frames.insert(0, slate_frame)

        return collected_frames

    def _add_farm_instance_data(self, instance):
        """Add farm publishing related instance data.

        Args:
            instance (pyblish.api.Instance): pyblish instance
        """

        # make sure rendered sequence on farm will
        # be used for extract review
        if not instance.data.get("review"):
            instance.data["useSequenceForReview"] = False

        # Farm rendering
        instance.data.update({
            "transfer": False,
            "farm": True  # to skip integrate
        })
        self.log.info("Farm rendering ON ...")

        if instance.data.get("slate_gen"):
            write_node = self._write_node_helper(instance)
            slate_representation_ext = instance.data.setdefault(
                "slateRepresentationExt", [])
            slate_representation_ext.append(
                write_node["file_type"].value())

    def _collect_existing_frames(self, instance):
        """Collect existing rendered frames and their frame range.

        Args:
            instance (pyblish.api.Instance): pyblish instance

        Returns:
            tuple[list[str], tuple[int, int] | None]: collected filenames
                (including slate frame when applicable) and `(first, last)`
                frame range of the collected rendered frames, or `None` when
                no frames were found on disk.
        """
        first_frame, last_frame = self._get_frame_range_data(instance)

        write_node = self._write_node_helper(instance)

        write_file_path = nuke.filename(write_node)
        output_dir = os.path.dirname(write_file_path)

        existing_files = (
            set(os.listdir(output_dir)) if os.path.isdir(output_dir) else set()
        )

        node_file_knob = write_node["file"]
        rendered_frames = []
        collected_frames = []
        seen_filenames = set()
        for frame in range(first_frame, last_frame + 1):
            filename = os.path.basename(node_file_knob.evaluate(frame))
            if filename not in existing_files:
                continue
            if is_extracted_slate_file(
                os.path.join(output_dir, filename),
                existing_files=existing_files,
            ):
                continue
            rendered_frames.append(frame)
            if filename not in seen_filenames:
                seen_filenames.add(filename)
                collected_frames.append(filename)

        if not rendered_frames:
            return [], None

        collected_range = (rendered_frames[0], rendered_frames[-1])

        collected_frames = self._add_slate_frame_to_collected_frames(
            instance,
            collected_frames,
            collected_range[0],
        )

        collections, _ = clique.assemble(collected_frames)
        if len(collections) == 1:
            instance.data["collection"] = collections[0]

        return collected_frames, collected_range

    def _get_collected_frames(self, instance):
        """Get collected frames.

        Args:
            instance (pyblish.api.Instance): pyblish instance

        Returns:
            list: collected frames
        """
        collected_frames, _ = self._collect_existing_frames(instance)
        return collected_frames


def _find_downstream_time_warp_node(start_node):
    for node in start_node.dependent(nuke.INPUTS, forceEvaluate=False):
        if node.Class() == "TimeWarp":
            return node
