from __future__ import annotations
import os
import re
import copy
import json
import functools
import warnings
import pathlib
import platform
import tempfile
import contextlib
from collections import OrderedDict

import nuke
from qtpy import QtCore, QtWidgets
import ayon_api

from ayon_core.host import HostDirmap

from ayon_core.lib import (
    env_value_to_bool,
    Logger,
    StringTemplate,
    BoolDef,
    UILabelDef,
)

from ayon_core.tools.attribute_defs.dialog import (
    AttributeDefinitionsDialog
)

from ayon_core.settings import (
    get_project_settings,
    get_current_project_settings,
)
from ayon_core.addon import AddonsManager
from ayon_core.pipeline.template_data import (
    get_template_data_with_names,
    get_template_data,
)
from ayon_core.pipeline import (
    Anatomy,
    registered_host,
    get_current_host_name,
    get_current_project_name,
    get_current_folder_path,
    get_current_task_name,
    AYON_INSTANCE_ID,
    AVALON_INSTANCE_ID,
    get_current_context,
)
from ayon_core.pipeline.create import CreateContext
from ayon_core.pipeline.load import filter_containers, get_loaders_by_name

from ayon_core.pipeline.colorspace import (
    get_current_context_imageio_config_preset,
    get_imageio_file_rules,
    get_imageio_file_rules_colorspace_from_filepath,
)
from ayon_core.resources import get_ayon_icon_filepath

from .gizmo_menu import GizmoMenu
from .constants import (
    ASSIST,
    LOADER_CATEGORY_COLORS,
)

from .utils import get_node_outputs

from .colorspace import (
    get_formatted_display_and_view,
    create_viewer_profile_string,
    get_knob_menu_names,
)

log = Logger.get_logger(__name__)

MENU_LABEL = os.getenv("AYON_MENU_LABEL") or "AYON"
NODE_TAB_NAME = MENU_LABEL
DATA_GROUP_KEY = "{}DataGroup".format(MENU_LABEL.capitalize())
JSON_PREFIX = "JSON:::"
ROOT_DATA_KNOB = "publish_context"
INSTANCE_DATA_KNOB = "publish_instance"
CONTAINER_DATA_KNOB = "ayon_container"
# Prefixes of the knobs that container and instance data were stored in
# before, with a knob for each key. Those are only read for backwards
# compatibility, see `read_legacy_knob_data`.
LEGACY_KNOB_PREFIXES = ("avalon:", "ak:")
# Publish instance data keys used by OpenPype and the AYON key replacing it
LEGACY_INSTANCE_DATA_KEYS = {
    "subset": "productName",
    "family": "productType",
    "asset": "folderPath",
}

#: Extensions Nuke writes as one file for the whole frame range.
#: Not `ayon_core`'s `VIDEO_EXTENSIONS`: that also holds `.yuv`, which Nuke
#: writes as an image sequence, one file per frame.
MOVIE_EXTENSIONS = {
    # QuickTime and ffmpeg writer containers
    ".mov", ".mp4", ".m4v", ".mkv", ".webm", ".avi",
    # MXF writer
    ".mxf",
    # GIF writer
    ".gif",
}


class DeprecatedWarning(DeprecationWarning):
    pass


def deprecated(new_destination):
    """Mark functions as deprecated.

    It will result in a warning being emitted when the function is used.
    """

    func = None
    if callable(new_destination):
        func = new_destination
        new_destination = None

    def _decorator(decorated_func):
        if new_destination is None:
            warning_message = (
                " Please check content of deprecated function to figure out"
                " possible replacement."
            )
        else:
            warning_message = " Please replace your usage with '{}'.".format(
                new_destination
            )

        @functools.wraps(decorated_func)
        def wrapper(*args, **kwargs):
            warnings.simplefilter("always", DeprecatedWarning)
            warnings.warn(
                (
                    "Call to deprecated function '{}'"
                    "\nFunction was moved or removed.{}"
                ).format(decorated_func.__name__, warning_message),
                category=DeprecatedWarning,
                stacklevel=4
            )
            return decorated_func(*args, **kwargs)
        return wrapper

    if func is None:
        return _decorator
    return _decorator(func)


class Context:
    main_window = None
    context_action_item = None
    project_name = os.getenv("AYON_PROJECT_NAME")
    # Workfile related code
    workfiles_launched = False
    workfiles_tool_timer = None


def get_main_window():
    """Acquire Nuke's main window"""
    if Context.main_window is None:

        top_widgets = QtWidgets.QApplication.topLevelWidgets()
        name = "Foundry::UI::DockMainWindow"
        for widget in top_widgets:
            if (
                widget.inherits("QMainWindow")
                and widget.metaObject().className() == name
            ):
                Context.main_window = widget
                break
    return Context.main_window


def set_node_data(node, knob_name, data, overwrite=False):
    """Write data to an invisible node knob.

    Will create a new one if it doesn't exist,
    or update the one already created.

    Args:
        node (nuke.Node): node object
        knob_name (str): knob name
        data (dict): data to be stored in knob
        overwrite (bool): Replace the data already stored in the knob
            instead of updating it. Keys that are not in `data` are then
            removed from the knob.
    """
    # Look up the knob by name, because `node.knobs()` builds a dictionary
    # of all knobs of the node on each call.
    knob = node.knob(knob_name)

    # if exists then update data
    if knob is not None:
        if not overwrite:
            stored_data = _read_knob_data(knob)
            stored_data.update(data)
            data = stored_data
        knob.setValue(f"{JSON_PREFIX}{json.dumps(data)}")
        return

    # else create new
    knob_value = JSON_PREFIX + json.dumps(data)
    knob = nuke.String_Knob(knob_name)
    knob.setValue(knob_value)
    knob.setFlag(nuke.INVISIBLE)
    node.addKnob(knob)


def get_node_data(node, knob_name):
    """Read data from node.

    Args:
        node (nuke.Node): node object
        knob_name (str): knob name

    Returns:
        dict: data stored in knob
    """
    knob = node.knob(knob_name)
    if knob is None:
        return {}
    return _read_knob_data(knob)


def _read_knob_data(knob):
    """Read data from a knob that was written by `set_node_data`.

    Args:
        knob (nuke.Knob): knob object

    Returns:
        dict: data stored in knob
    """
    rawdata = knob.getValue()
    if (
        isinstance(rawdata, str)
        and rawdata.startswith(JSON_PREFIX)
    ):
        try:
            return json.loads(rawdata[len(JSON_PREFIX):])
        except json.JSONDecodeError:
            pass
    return {}


def update_node_data(node, knob_name, data):
    """Update already present data.

    Args:
        node (nuke.Node): node object
        knob_name (str): knob name
        data (dict): data to update knob value
    """
    set_node_data(node, knob_name, data)


def get_legacy_knob_id(node):
    """Return the `id` stored in the legacy data knobs of the node.

    This is a cheap way to tell whether a node has legacy container or
    instance data, without reading all of it.

    Args:
        node (nuke.Node): node object

    Returns:
        Optional[str]: The id, or None if the node has no legacy data.
    """
    for prefix in LEGACY_KNOB_PREFIXES:
        knob = node.knob(f"{prefix}id")

        if knob is not None:
            return knob.value()
    return None


def read_legacy_knob_data(node):
    """Read data stored in the legacy data knobs of the node.

    Container data, and long ago also instance data, used to be stored with
    a knob for each key, named like `avalon:{key}`. Data is not written
    like that anymore, see `set_node_data`, but scripts that have it must
    still be readable.

    Args:
        node (nuke.Node): node object

    Returns:
        dict: Data stored in the legacy data knobs.
    """
    data = {}
    for knob in node.allKnobs():
        knob_name = knob.name()
        if not knob_name.startswith(LEGACY_KNOB_PREFIXES):
            continue

        key = knob_name.split(":", 1)[-1]
        knob_class = knob.Class()
        if key in data or knob_class == "Tab_Knob":
            continue

        try:
            value = knob.value()
        except Exception:
            log.debug(
                f"Error in knob {knob_name}, node {node['name'].value()}")
            continue

        # Read-only data was at some point imprinted as text knobs. Those
        # are still read, unless they have no value.
        if knob_class == "Text_Knob" and not value:
            continue
        data[key] = value

    return data


def remove_legacy_knob_data(node):
    """Remove the legacy data knobs from the node.

    The knobs group and the tab that the legacy data knobs were created in
    are removed as well. The tab only if no other knobs are left in it.

    Args:
        node (nuke.Node): node object

    Returns:
        bool: Whether any legacy data knobs were removed.
    """
    knobs = node.allKnobs()
    names = [knob.name() for knob in knobs]
    remove_indices = {
        index for index, name in enumerate(names)
        if name.startswith(LEGACY_KNOB_PREFIXES)
    }
    if not remove_indices:
        return False

    # The legacy data knobs were created in a knobs group as:
    #   {tab}, {group}, "warn", "divd", {data knobs}, {group}_End
    # Where the group was named after the tab, e.g. the tab "AYON" has
    # the group "AyonDataGroup".
    index = min(remove_indices) - 1
    group_indices = set()
    while index > 0 and names[index] in {"warn", "divd"}:
        group_indices.add(index)
        index -= 1

    group_name = names[index]
    if (
        index > 0
        and knobs[index].Class() == "Tab_Knob"
        and group_name.endswith("DataGroup")
    ):
        group_indices.add(index)
        remove_indices.update(group_indices)
        group_end_name = f"{group_name}_End"
        if group_end_name in names:
            remove_indices.add(names.index(group_end_name))

        # Remove the tab if no knobs remain after it. Nuke does not remove
        # a tab that still has knobs in it.
        tab_index = index - 1
        if (
            knobs[tab_index].Class() == "Tab_Knob"
            and f"{names[tab_index]}DataGroup".lower() == group_name.lower()
            and remove_indices.issuperset(range(index, len(knobs)))
        ):
            remove_indices.add(tab_index)

    # Remove in reverse order, because the knobs inside a group need to be
    # removed before the group itself.
    for index in sorted(remove_indices, reverse=True):
        node.removeKnob(knobs[index])
    return True


def convert_legacy_instance_data(data):
    """Convert legacy (OpenPype) publish instance data to AYON data.

    The legacy instance id and the legacy `subset`, `family` and `asset`
    keys are replaced by what AYON uses now. Data that is not legacy data
    is left as it is.

    Args:
        data (dict): Publish instance data, which is changed in-place.

    Returns:
        dict: The converted publish instance data.
    """
    if data.get("id") == AVALON_INSTANCE_ID:
        data["id"] = AYON_INSTANCE_ID

    for legacy_key, key in LEGACY_INSTANCE_DATA_KEYS.items():
        if legacy_key not in data:
            continue
        value = data.pop(legacy_key)
        if data.get(key) is None:
            data[key] = value
    return data


def get_instance_data(node):
    """Read publish instance data from node.

    Instance data stored by OpenPype is returned converted to AYON instance
    data. The data on the node itself is not changed by this, that is
    converted once the instance data is written to the node again, like
    when saving changes in the publisher.

    Args:
        node (nuke.Node): node object

    Returns:
        dict: Publish instance data stored on the node.
    """
    return convert_legacy_instance_data(
        get_node_data(node, INSTANCE_DATA_KNOB)
    )


class Knobby(object):
    """[DEPRECATED] For creating knob which it's type isn't
                    mapped in `create_knobs`

    Args:
        type (string): Nuke knob type name
        value: Value to be set with `Knob.setValue`, put `None` if not required
        flags (list, optional): Knob flags to be set with `Knob.setFlag`
        *args: Args other than knob name for initializing knob class

    """

    def __init__(self, type, value, flags=None, *args):
        self.type = type
        self.value = value
        self.flags = flags or []
        self.args = args

    def create(self, name, nice=None):
        knob_cls = getattr(nuke, self.type)
        knob = knob_cls(name, nice, *self.args)
        if self.value is not None:
            knob.setValue(self.value)
        for flag in self.flags:
            knob.setFlag(flag)
        return knob


def create_knobs(data, tab=None):
    """Create knobs by data

    Depending on the type of each dict value and creates the correct Knob.

    Mapped types:
        bool: nuke.Boolean_Knob
        int: nuke.Int_Knob
        float: nuke.Double_Knob
        list: nuke.Enumeration_Knob
        str: nuke.String_Knob

        dict: If it's a nested dict (all values are dict), will turn into
            A tabs group. Or just a knobs group.

    Args:
        data (dict): collection of attributes and their value
        tab (string, optional): Knobs' tab name

    Returns:
        list: A list of `nuke.Knob` objects

    """
    def nice_naming(key):
        """Convert camelCase name into UI Display Name"""
        words = re.findall('[A-Z][^A-Z]*', key[0].upper() + key[1:])
        return " ".join(words)

    # Turn key-value pairs into knobs
    knobs = list()

    if tab:
        knobs.append(nuke.Tab_Knob(tab))

    for key, value in data.items():
        # Knob name
        if isinstance(key, tuple):
            name, nice = key
        else:
            name, nice = key, nice_naming(key)

        # Create knob by value type
        if isinstance(value, Knobby):
            knobby = value
            knob = knobby.create(name, nice)

        elif isinstance(value, float):
            knob = nuke.Double_Knob(name, nice)
            knob.setValue(value)

        elif isinstance(value, bool):
            knob = nuke.Boolean_Knob(name, nice)
            knob.setValue(value)
            knob.setFlag(nuke.STARTLINE)

        elif isinstance(value, int):
            knob = nuke.Int_Knob(name, nice)
            knob.setValue(value)

        elif isinstance(value, str):
            knob = nuke.String_Knob(name, nice)
            knob.setValue(value)

        elif isinstance(value, list):
            knob = nuke.Enumeration_Knob(name, nice, value)

        elif isinstance(value, dict):
            if all(isinstance(v, dict) for v in value.values()):
                # Create a group of tabs
                begain = nuke.BeginTabGroup_Knob()
                end = nuke.EndTabGroup_Knob()
                begain.setName(name)
                end.setName(name + "_End")
                knobs.append(begain)
                for k, v in value.items():
                    knobs += create_knobs(v, tab=k)
                knobs.append(end)
            else:
                # Create a group of knobs
                knobs.append(nuke.Tab_Knob(
                    name, nice, nuke.TABBEGINCLOSEDGROUP))
                knobs += create_knobs(value)
                knobs.append(
                    nuke.Tab_Knob(name + "_End", nice, nuke.TABENDGROUP))
            continue

        else:
            raise TypeError(
                f"Unsupported type for key: '{key}': {type(value)}")

        knobs.append(knob)

    return knobs


def imprint(node, data, tab=None):
    """Store attributes with value on node

    Parse user data into Node knobs.
    Use `collections.OrderedDict` to ensure knob order.

    Args:
        node(nuke.Node): node object from Nuke
        data(dict): collection of attributes and their value

    Returns:
        None

    Examples:
        ```
        import nuke
        from ayon_nuke.api import lib

        node = nuke.createNode("NoOp")
        data = {
            # Regular type of attributes
            "myList": ["x", "y", "z"],
            "myBool": True,
            "myFloat": 0.1,
            "myInt": 5,

            # Creating non-default imprint type of knob
            "MyFilePath": lib.Knobby("File_Knob", "/file/path"),
            "divider": lib.Knobby("Text_Knob", ""),

            # Manual nice knob naming
            ("my_knob", "Nice Knob Name"): "some text",

            # dict type will be created as knob group
            "KnobGroup": {
                "knob1": 5,
                "knob2": "hello",
                "knob3": ["a", "b"],
            },

            # Nested dict will be created as tab group
            "TabGroup": {
                "tab1": {"count": 5},
                "tab2": {"isGood": True},
                "tab3": {"direction": ["Left", "Right"]},
            },
        }
        lib.imprint(node, data, tab="Demo")

        ```

    """
    for knob in create_knobs(data, tab):
        # If knob name exists we set the value. Technically there could be
        # multiple knobs with the same name, but the intent is not to have
        # duplicated knobs so we do not account for that.
        existing_knob = node.knob(knob.name())
        if existing_knob is not None:
            existing_knob.setValue(knob.value())
        else:
            node.addKnob(knob)


@deprecated("ayon_nuke.api.lib.set_node_data")
def set_avalon_knob_data(node, data=None, prefix="avalon:"):
    """[DEPRECATED] Sets data into nodes's avalon knob

    This function is not used by ayon-nuke anymore and will be removed.
    Use `set_node_data` instead.

    Arguments:
        node (nuke.Node): Nuke node to imprint with data,
        data (dict, optional): Data to be imprinted into AvalonTab
        prefix (str, optional): filtering prefix

    Returns:
        node (nuke.Node)

    Examples:
        data = {
            'folderPath': 'sq020sh0280',
            'productBaseType': 'render',
            'productName': 'productMain'
        }
    """
    return _write_legacy_knob_data(node, data, prefix)


def _write_legacy_knob_data(node, data=None, prefix="avalon:"):
    """Write data into the legacy data knobs of the node.

    Each key is stored in its own knob, named with the prefix. Releases
    before the container data knob (`CONTAINER_DATA_KNOB`) can only read
    containers that are stored like this.

    Arguments:
        node (nuke.Node): Nuke node to imprint with data,
        data (dict, optional): Data to be imprinted
        prefix (str, optional): prefix of the knob names

    Returns:
        node (nuke.Node)
    """
    data = data or dict()
    create = OrderedDict()

    # remove node key from container data before
    # setting it into the node's avalon knob
    data = {
        key: value
        for key, value in data.items()
        if key not in ("node", "objectName")
    }

    tab_name = NODE_TAB_NAME
    editable = ["folderPath", "productName", "name", "namespace"]

    existed_knobs = node.knobs()

    for key, value in data.items():
        knob_name = prefix + key
        gui_name = key

        if knob_name in existed_knobs:
            # Set value
            try:
                node[knob_name].setValue(value)
            except TypeError:
                node[knob_name].setValue(str(value))
        else:
            # New knob
            name = (knob_name, gui_name)  # Hide prefix on GUI
            # Keep booleans as boolean knob, so these are not read back
            # as the string "True" or "False".
            if key in editable or isinstance(value, bool):
                create[name] = value
            else:
                create[name] = Knobby("String_Knob",
                                      str(value),
                                      flags=[nuke.READ_ONLY])
    if tab_name in existed_knobs:
        tab_name = None
    else:
        tab = OrderedDict()
        warn = Knobby("Text_Knob", "Warning! Do not change following data!")
        divd = Knobby("Text_Knob", "")
        head = [
            (("warn", ""), warn),
            (("divd", ""), divd),
        ]
        tab[DATA_GROUP_KEY] = OrderedDict(head + list(create.items()))
        create = tab

    imprint(node, create, tab=tab_name)
    return node


@deprecated("ayon_nuke.api.lib.get_node_data")
def get_avalon_knob_data(node, prefix="avalon:", create=True):
    """[DEPRECATED]  Gets a data from nodes's avalon knob

    This function is not used by ayon-nuke anymore and will be removed.
    Use `get_node_data` instead, or `read_legacy_knob_data` to read the
    data of scripts that still have the avalon knobs.

    Arguments:
        node (obj): Nuke node to search for data,
        prefix (str | list[str]): filtering prefix

    Returns:
        data (dict)
    """

    data = {}
    if node.knob(NODE_TAB_NAME) is None:
        return data

    # check if lists
    if not isinstance(prefix, list):
        prefix = [prefix]

    # loop prefix
    for p in prefix:
        # check if the node is avalon tracked
        try:
            # check if data available on the node
            _ = node[DATA_GROUP_KEY].value()
        except NameError:
            # if it doesn't then create it
            if create:
                node = set_avalon_knob_data(node)
                return get_avalon_knob_data(node)
            return {}

        # get data from filtered knobs
        data.update({k.replace(p, ''): node[k].value()
                    for k in node.knobs().keys()
                    if p in k})

    return data


def add_write_node(name, file_path, knobs, node_class="Write", **kwarg):
    """Adding nuke write node

    Arguments:
        name (str): nuke node name
        file_path (str): file path to write
        knobs (list[dict]): nuke knobs to be set from settings
        node_class (str): nuke node class
        kwarg (dict): formatting attributes data for nuke knobs,
            must at least include `frame_range` key.

    Returns:
        node (obj): nuke write node
    """
    use_range_limit = kwarg.get("use_range_limit", None)

    w = nuke.createNode(
        node_class,
        "name {}".format(name),
        inpanel=False
    )

    w["file"].setValue(file_path)

    # finally add knob overrides
    set_node_knobs_from_settings(w, knobs, **kwarg)

    if use_range_limit:
        w["use_limit"].setValue(True)
        w["first"].setValue(kwarg["frame_range"][0])
        w["last"].setValue(kwarg["frame_range"][1])

    return w


@deprecated("ayon_nuke.api.lib.read_legacy_knob_data")
def read_avalon_data(node):
    """[DEPRECATED] Return data from the avalon knobs of given `node`

    This function is not used by ayon-nuke anymore and will be removed.
    Use `read_legacy_knob_data` instead.

    Args:
        node (nuke.Node): Nuke node object

    Returns:
        dict: Data stored in the avalon knobs.

    """
    return read_legacy_knob_data(node)


def sanitize_node_name(name: str) -> str:
    """Return `name` as a valid Nuke node name.

    Nuke node names can only have letters, digits and underscores and can't
    start with a digit. Other characters, like the `.` and `-` that folder
    and product names may have, become underscores.

    Examples:
        >>> sanitize_node_name("renderMain_sh010.v2")
        'renderMain_sh010_v2'
        >>> sanitize_node_name("010_plate")
        '_010_plate'
    """
    name = re.sub(r"[^A-Za-z0-9_]", "_", name)
    if name[:1].isdigit():
        name = f"_{name}"
    return name


def get_node_path(path, padding=4):
    """Get filename for the Nuke write with padded number as '#'

    Arguments:
        path (str): The path to render to.

    Returns:
        tuple: head, padding, tail (extension)

    Examples:
        >>> get_frame_path("test.exr")
        ('test', 4, '.exr')

        >>> get_frame_path("filename.#####.tif")
        ('filename.', 5, '.tif')

        >>> get_frame_path("foobar##.tif")
        ('foobar', 2, '.tif')

        >>> get_frame_path("foobar_%08d.tif")
        ('foobar_', 8, '.tif')
    """
    filename, ext = os.path.splitext(path)

    # Find a final number group
    if '%' in filename:
        match = re.match('.*?(%[0-9]+d)$', filename)
        if match:
            padding = int(match.group(1).replace('%', '').replace('d', ''))
            # remove number from end since fusion
            # will swap it with the frame number
            filename = filename.replace(match.group(1), '')
    elif '#' in filename:
        match = re.match('.*?(#+)$', filename)

        if match:
            padding = len(match.group(1))
            # remove number from end since fusion
            # will swap it with the frame number
            filename = filename.replace(match.group(1), '')

    return filename, padding, ext


def get_nuke_imageio_settings(project_settings: dict | None = None):
    """Get the `nuke/imageio` project settings.

    Args:
        project_settings (Optional[dict]): Project settings, if the caller
            already has them. Getting the project settings returns a deep
            copy of all the project's settings, so pass them in when this
            is used repeatedly (e.g. for each node in a loop).

    Returns:
        dict: The `nuke/imageio` settings.
    """
    if project_settings is None:
        project_settings = get_project_settings(Context.project_name)
    return project_settings["nuke"]["imageio"]


@functools.lru_cache(maxsize=16)
def _get_task_type(project_name, folder_path, task_name):
    """Return task type of the given task, cached per context.

    Cached because override matching runs for every write node, e.g. on
    workfile open, and task type of an existing task does not change.

    Returns:
        Optional[str]: Task type or None if task could not be found.
    """
    if not task_name:
        return None

    folder_entity = ayon_api.get_folder_by_path(
        project_name, folder_path, fields={"id"}
    )
    if not folder_entity:
        return None

    task_entity = ayon_api.get_task_by_name(
        project_name, folder_entity["id"], task_name, fields={"taskType"}
    )
    if not task_entity:
        return None
    return task_entity["taskType"]


def get_current_task_type():
    """Return task type of the current context task.

    Returns:
        Optional[str]: Task type or None if there is no current task.
    """
    context = get_current_context()
    return _get_task_type(
        context["project_name"],
        context["folder_path"],
        context["task_name"],
    )


def get_matching_override_node(
    node_class,
    plugin_name,
    product_name,
    project_settings: dict | None = None,
):
    """Find matching override node for the given configuration.

    Override node matches when node class and plugin match and, if set
    in settings, current task type is one of its task types and product
    name matches one of its product name regexes.

    Args:
        node_class (str): Nuke node class name
        plugin_name (str): Plugin name
        product_name (str): Product name
        project_settings (Optional[dict]): Project settings, queried if not
            provided.

    Returns:
        dict or None: Matching override node or None if not found
    """
    imageio_nodes = get_nuke_imageio_settings(project_settings)["nodes"]
    override_nodes = imageio_nodes["override_nodes"]

    for override_node in override_nodes:
        node_class_preset = override_node["nuke_node_class"]

        if override_node.get("custom_class"):
            node_class_preset = override_node["custom_class"]

        if node_class not in node_class_preset:
            continue

        if plugin_name not in override_node["plugins"]:
            continue

        # empty task types means the override applies to all task types
        task_types = override_node.get("task_types")
        if task_types and get_current_task_type() not in task_types:
            continue

        product_names = override_node["product_names"]

        if (
            product_names
            and not any(
                re.search(s.lower(), product_name.lower())
                for s in product_names
            )
        ):
            continue

        return override_node

    return None


def get_imageio_node_setting(
    node_class,
    plugin_name,
    product_name,
    project_settings: dict | None = None,
):
    """Get preset data for dataflow (fileType, compression, bitDepth)

    Args:
        node_class (str): Nuke node class name
        plugin_name (str): Plugin name
        product_name (str): Product name
        project_settings (Optional[dict]): Project settings, queried if not
            provided. Pass them in if the caller already has them, e.g. when
            calling this for many nodes. They are not modified.

    Returns:
        dict or None: Required node settings, with the knobs resolved for
            this product, or None if there is no matching required node.
    """
    imageio_nodes = get_nuke_imageio_settings(project_settings)["nodes"]
    required_nodes = imageio_nodes["required_nodes"]

    imageio_node = None
    for node in required_nodes:
        node_class_preset = node["nuke_node_class"]
        if node.get("custom_class"):
            node_class_preset = node["custom_class"]
        if (
            node_class in node_class_preset
            and plugin_name in node["plugins"]
        ):
            imageio_node = node
            break

    if not imageio_node:
        return

    # The knobs of the node are replaced below, so work on a copy to not
    # modify the (possibly shared) project settings.
    imageio_node = copy.deepcopy(imageio_node)

    # Check if a node override exists for this configuration
    override_imageio_node = get_matching_override_node(
        node_class, plugin_name, product_name, project_settings
    )

    # If node override exists,
    # use only override knobs
    # (don't merge with original master knobs)
    if override_imageio_node:
        imageio_node["knobs"] = copy.deepcopy(
            override_imageio_node.get("knobs", [])
        )
    else:
        # Otherwise apply partial overrides to original master knobs
        imageio_node["knobs"] = get_imageio_node_override_setting(
            node_class,
            plugin_name,
            product_name,
            imageio_node["knobs"],
            project_settings,
        )
    return imageio_node


def get_imageio_node_override_setting(
    node_class,
    plugin_name,
    product_name,
    knobs_settings,
    project_settings: dict | None = None,
):
    """Get imageio node overrides from settings

    Args:
        node_class (str): Nuke node class name
        plugin_name (str): Plugin name
        product_name (str): Product name
        knobs_settings (list[dict]): Knobs to apply the overrides to. This
            list is modified and returned.
        project_settings (Optional[dict]): Project settings, queried if not
            provided.

    Returns:
        list[dict]: The `knobs_settings` with the overrides applied.
    """
    # find matching override node
    override_imageio_node = get_matching_override_node(
        node_class, plugin_name, product_name, project_settings
    )

    # add overrides to imageio_node
    if override_imageio_node:
        # get all knob names in imageio_node
        knob_names = [k["name"] for k in knobs_settings]

        for oknob in override_imageio_node["knobs"]:
            oknob_name = oknob["name"]
            oknob_type = oknob["type"]
            oknob_value = oknob[oknob_type]
            for knob in knobs_settings:
                # add missing knobs into imageio_node
                if oknob_name not in knob_names:
                    # copy so the result does not share data with settings
                    knobs_settings.append(copy.deepcopy(oknob))
                    knob_names.append(oknob_name)
                    continue

                if oknob_name != knob["name"]:
                    continue

                knob_type = knob["type"]
                # override matching knob name
                if not oknob_value:
                    # remove original knob if no value found in oknob
                    knobs_settings.remove(knob)
                else:
                    # override knob value with oknob's
                    knob[knob_type] = copy.deepcopy(oknob_value)

    return knobs_settings


# TODO: move into ./colorspace.py
def get_imageio_input_colorspace(
    filename, project_settings: dict | None = None
):
    """Get input file colorspace based on regex in settings.

    Args:
        filename (str): File path to match the regex inputs against.
        project_settings (Optional[dict]): Project settings, queried if not
            provided.

    Returns:
        str or None: The colorspace of the last matching regex input.
    """
    imageio_regex_inputs = (
        get_nuke_imageio_settings(project_settings)["regex_inputs"]["inputs"]
    )

    preset_clrsp = None
    for regexInput in imageio_regex_inputs:
        if bool(re.search(regexInput["regex"], filename)):
            preset_clrsp = str(regexInput["colorspace"])

    return preset_clrsp


def get_imageio_file_rules_colorspace(filepath, project_name):
    """Get colorspace of the file from the imageio file rules.

    The OCIO config of the current context is only resolved when file
    rules are set, because resolving it queries the server.

    Args:
        filepath (str): File path to match the file rules against.
        project_name (str): Project name.

    Returns:
        Optional[str]: Colorspace of the matching file rule.
    """
    file_rules = get_imageio_file_rules(project_name, "nuke")
    if not file_rules:
        return None
    return get_imageio_file_rules_colorspace_from_filepath(
        filepath,
        "nuke",
        project_name,
        config_data=get_current_context_imageio_config_preset(),
        file_rules=file_rules,
    )


def get_viewer_input_process_node():
    """Return the Viewer input process node that is baked into reviews.

    This is the node `duplicate_viewer_input_process_node` duplicates to bake
    the Viewer input process (e.g. a LUT) into review outputs.

    Note:
        Only the last Viewer of `nuke.allNodes()` (newest first, so usually
        the oldest Viewer) counts. If that Viewer has no input process node
        set, None is returned even when another Viewer has one.

    Returns:
        Optional[nuke.Node]: The input process node, if any.

    Raises:
        NameError: When the input process node set on a Viewer does not
            exist in the script.
    """
    ipn_node = None
    for v_ in nuke.allNodes(filter="Viewer"):
        ipn = v_['input_process_node'].getValue()
        ipn_node = nuke.toNode(ipn)

        # skip if no input node is set
        if not ipn:
            continue

        if ipn == "VIEWER_INPUT" and not ipn_node:
            # since it is set by default we can ignore it
            # nobody usually use this but use it if
            # it exists in nodes
            continue

        if not ipn_node:
            # in case a Viewer node is transferred from
            # different workfile with old values
            raise NameError((
                "Input process node name '{}' set in "
                "Viewer '{}' is doesn't exists in nodes"
            ).format(ipn, v_.name()))

    return ipn_node


def duplicate_viewer_input_process_node():
    """Return a duplicate of the Viewer input process node to bake with.

    Returns:
        Optional[nuke.Node]: The duplicate, if there is an input process node.
    """
    reset_selection()

    ipn_node = get_viewer_input_process_node()
    if ipn_node:
        return duplicate_node(ipn_node)


# Backwards compatibility
get_view_process_node = duplicate_viewer_input_process_node


def check_inventory_versions(show_popup=False):
    """Update loaded container nodes' colors based on version state.

    This will group containers by their version to outdated, not found,
    invalid or latest and colorize the nodes based on the category.
    """
    if not nuke.GUI:
        return

    # Collect and filter the containers only once, because it requires
    # iterating all nodes in the script and querying the server.
    try:
        host = registered_host()
        containers = host.get_containers()
        project_name = get_current_project_name()

        filtered_containers = filter_containers(containers, project_name)
    except Exception as error:
        log.warning(error, exc_info=True)
        return

    if show_popup:
        try:
            # Match `any_outdated_containers` which ignores locked versions
            if any(
                container.get("version_locked") is not True
                for container in filtered_containers.outdated
            ):
                log.warning("Scene has outdated content.")
                _show_outdated_content_popup()
        except Exception as error:
            log.warning(error, exc_info=True)

    # Colorize nodes
    try:
        loaders_by_name = get_loaders_by_name()
        for category, containers in filtered_containers._asdict().items():
            for container in containers:
                loader = loaders_by_name.get(container.get("loader"))
                get_node_color = getattr(loader, "get_node_color", None)
                if get_node_color is not None:
                    color = get_node_color(category)
                else:
                    color = LOADER_CATEGORY_COLORS.get(category)
                if color:
                    container["node"]["tile_color"].setValue(color)
    except Exception as error:
        log.warning(error)


def _show_outdated_content_popup():
    # Get main window
    parent = get_main_window()
    if parent is None:
        log.info("Skipping outdated content pop-up "
                 "because Nuke window can't be found.")
        return

    from ayon_core.tools.utils import SimplePopup

    # Show outdated pop-up
    def _on_show_inventory():
        from ayon_core.tools.utils import host_tools
        host_tools.show_scene_inventory(parent=parent)

    dialog = SimplePopup(parent=parent)
    dialog.setWindowTitle("Nuke scene has outdated content")
    dialog.set_message("There are outdated containers in "
                      "your Nuke scene.")
    dialog.on_clicked.connect(_on_show_inventory)
    dialog.show()


# Render targets that publish frames already on disk.
EXISTING_FRAMES_RENDER_TARGETS = frozenset({"frames", "frames_farm"})


def is_write_version_synced(instance_data):
    """Whether the render path of an instance follows the workfile version.

    Only a custom staging dir carries a version that is synced with the
    workfile: the Write node path at collection, the review staging dir and
    the path after the workfile version-up. Existing frames are published
    from where they were rendered, so their path never moves: a synced path
    would point the review and slate at a new, empty folder.

    Args:
        instance_data (dict): `instance.data` of a render instance.

    Returns:
        bool: True when the render path must follow the workfile version.
    """
    if not instance_data.get("stagingDir_is_custom"):
        return False
    render_target = instance_data.get("render_target")
    return render_target not in EXISTING_FRAMES_RENDER_TARGETS


def writes_version_sync(write_node, log):
    """Callback synchronizing version of publishable write nodes

    Tries to find version string in render path of write node and bump it to
    workfile version.

    Args:
        write_node (nuke.Node)
        log (logging.Logger) - logger to output messages into Publisher

    """
    try:
        rootVersion = get_version_from_path(nuke.root().name())
        padding = len(rootVersion)
        new_version = "v" + str("{" + ":0>{}".format(padding) + "}").format(
            int(rootVersion)
        )
    except Exception:
        log.warning("Scene name doesn't have version part.", exc_info=True)
        return

    try:
        write_path = write_node["file"].value()
        node_version = "v" + get_version_from_path(write_path)
        node_new_file = write_path.replace(node_version, new_version)

        def replace_match(match):
            x_value = int(match.group(1))  # Extract the number X
            return '#' * x_value  # Return '#' repeated X times

        # Use regex to find all occurrences of '%0Xd' with `#`s
        node_new_file = re.sub(r'%0*(\d+)d', replace_match, node_new_file)

        log.debug(f"Overwriting Write path to '{node_new_file}'")
        write_node["file"].setValue(node_new_file)
        render_dir = os.path.dirname(node_new_file)
        if not os.path.isdir(render_dir):
            log.warning(f"Path '{render_dir}' does not exist! Creating it.")
            os.makedirs(render_dir)
    except Exception:
        log.warning(
            f"Write node: `{write_node.name()}` has no version "
            f"in path: '{write_path}'. Expected format as `.vXXX` or `_vXXX`.",
            exc_info=True
        )

def get_version_from_path(file):
    """Find version number in file path string.

    Looks for formats:
    - `_v0001`
    - `.v001`
    - `/v001/` - difference from ayon-core.path_tools.get_version_from_path

    Args:
        file (str): file path

    Returns:
        str: version number in string ('001')
    """

    pattern = re.compile(r"[\._/]v([0-9]+)", re.IGNORECASE)
    try:
        return pattern.findall(file)[-1]
    except IndexError:
        log.error(
            "templates:get_version_from_workfile:"
            "`{}` missing version string."
            "Example `v004`".format(file)
        )


def has_tcl_expressions(text: str) -> bool:
    """Check if text contains TCL expressions.

    Note:
        This does not check if the expressions are valid!
        Only if common TCL expression characters are present.

    """
    return "[" in text or "$" in text


def get_render_path_template(template: str, ext: str) -> str:
    """Return the render path template suited to the file type.

    A movie holds all frames in one file, so the frame token is not part of
    its path (`render.####.mov` writes `render.1001.mov`). An image sequence
    keeps the token, one file per frame.

    Args:
        template (str): Render path template, e.g. the
            `temp_rendering_path_template` setting.
        ext (str): Extension of the render, with or without a leading dot.

    Returns:
        str: The template without the frame token for a movie, unchanged
            otherwise.
    """
    if ".{}".format(ext.lower().lstrip(".")) not in MOVIE_EXTENSIONS:
        return template

    # Drop the frame token together with one of the separators around it, so
    # `.{product}.{frame}.{ext}` becomes `.{product}.{ext}` and not `..`.
    for pattern, replacement in (
        (r"\.\{frame\}\.", "."),
        (r"[_-]\{frame\}\.", "."),
        (r"\.\{frame\}[_-]", "."),
        (r"[_-]\{frame\}[_-]", "."),
        (r"\{frame\}[._-]", ""),
        (r"[._-]\{frame\}", ""),
        (r"\{frame\}", ""),
    ):
        if re.search(pattern, template):
            return re.sub(pattern, replacement, template, count=1)
    return template


def get_work_default_directory(data):
    """Helping function for formatting of anatomy paths

    Arguments:
        data (dict): dictionary with attributes used for formatting

    Return:
        path (str)
    """

    project_name = get_current_project_name()
    anatomy = Anatomy(project_name)

    frame_padding = anatomy.templates_obj.frame_padding

    version = data.get("version")
    if version is None:
        file = script_name()
        data["version"] = get_version_from_path(file)

    folder_path = data["folderPath"]
    task_name = data["task"]
    host_name = get_current_host_name()

    context_data = get_template_data_with_names(
        project_name, folder_path, task_name, host_name
    )
    data.update(context_data)
    product_type = data["productType"]
    product_base_type = data.get("productBaseType")
    if not product_base_type:
        product_base_type = product_type

    data.update({
        "subset": data["productName"],
        "family": product_base_type,
        "product": {
            "name": data["productName"],
            "type": product_type,
            "basetype": product_base_type,
        },
        "frame": "#" * frame_padding,
    })

    work_default_dir_template = anatomy.get_template_item(
        "work",
        "default",
        "directory"
    )
    normalized_dir = work_default_dir_template.format_strict(data).normalized()
    return str(normalized_dir).replace("\\", "/")


def script_name() -> str:
    """Returns nuke script path"""
    return nuke.root().knob("name").value()


def add_button_render_single_image(node: nuke.Node) -> None:
    """Add a button to render a single image for the given node.

    Args:
        node (nuke.Node): The node for which the render single image
        button is being added.
    """
    name = "Render"
    label = "Render Local"
    value = (
        "from ayon_nuke.api.utils import render_single_frame;"
        "render_single_frame(nuke.thisNode())"
    )
    knob = nuke.PyScript_Knob(name, label, value)
    knob.clearFlag(nuke.STARTLINE)
    node.addKnob(knob)


def add_button_render_on_farm(node):
    name = "renderOnFarm"
    label = "Render On Farm"
    value = (
        "from ayon_nuke.api.utils import submit_render_on_farm;"
        "submit_render_on_farm(nuke.thisNode())"
    )
    knob = nuke.PyScript_Knob(name, label, value)
    knob.clearFlag(nuke.STARTLINE)
    node.addKnob(knob)


def add_button_write_to_read(node):
    name = "createReadNode"
    label = "Read From Rendered"
    value = (
        "from ayon_nuke.api.utils import read_from_rendered;"
        "read_from_rendered(nuke.thisNode())"
    )
    knob = nuke.PyScript_Knob(name, label, value)
    knob.clearFlag(nuke.STARTLINE)
    node.addKnob(knob)


def add_button_clear_rendered(node):
    name = "clearRendered"
    label = "Clear Rendered"
    value = (
        "from ayon_nuke.api.utils import clear_rendered_from_node;"
        "clear_rendered_from_node(nuke.thisNode())"
    )
    knob = nuke.PyScript_Knob(name, label, value)
    node.addKnob(knob)


def create_prenodes(
    prev_node,
    nodes_setting,
    plugin_name=None,
    product_name=None,
    project_settings: dict | None = None,
    **kwargs
):
    last_node = None
    for_dependency = {}
    for node in nodes_setting:
        # get attributes
        name = node["name"]
        nodeclass = node["nodeclass"]
        knobs = node["knobs"]

        # create node
        now_node = nuke.createNode(
            nodeclass,
            "name {}".format(name),
            inpanel=False
        )

        # add for dependency linking
        for_dependency[name] = {
            "node": now_node,
            "dependent": node["dependent"]
        }

        if all([plugin_name, product_name]):
            # find imageio overrides
            get_imageio_node_override_setting(
                now_node.Class(),
                plugin_name,
                product_name,
                knobs,
                project_settings,
            )

        # add data to knob
        set_node_knobs_from_settings(now_node, knobs, **kwargs)

        # switch actual node to previous
        last_node = now_node

    for _node_name, node_prop in for_dependency.items():
        if not node_prop["dependent"]:
            node_prop["node"].setInput(
                0, prev_node)
        elif node_prop["dependent"] in for_dependency:
            _prev_node = for_dependency[node_prop["dependent"]]["node"]
            node_prop["node"].setInput(
                0, _prev_node)
        else:
            log.warning("Dependency has wrong name of node: {}".format(
                node_prop
            ))

    return last_node


def create_write_node(
    name,
    data,
    input=None,
    prenodes=None,
    linked_knobs=None,
    project_settings: dict | None = None,
    node_class="Write",
    **kwargs
):
    """Creating write node which is group node

    Arguments:
        name (str): name of node
        data (dict): creator write instance data
        input (node)[optional]: selected node to connect to
        prenodes (Optional[list[dict]]): nodes to be created before write
            with dependency
        review (bool)[optional]: adding review knob
        farm (bool)[optional]: rendering workflow target
        project_settings (Optional[dict]): project settings, queried if not
            provided. Creators can pass their `self.project_settings`.
        kwargs (dict)[optional]: additional key arguments for formatting

    Example:
        prenodes = {
            "nodeName": {
                "nodeclass": "Reformat",
                "dependent": [
                    following_node_01,
                    ...
                ],
                "knobs": [
                    {
                        "type": "text",
                        "name": "knob_name",
                        "value": "knob value"
                    },
                    ...
                ]
            },
            ...
        }


    Return:
        node (obj): group node with AYON data as Knobs
    """
    # Ensure name does not contain any invalid characters.
    special_chars = re.escape("!@#$%^&*()=[]{}|\\;',.<>/?~+-")
    special_chars_regex = re.compile(f"[{special_chars}]")
    found_special_characters = list(special_chars_regex.findall(name))

    msg = (
        f"Special characters found in name \"{name}\": "
        f"{' '.join(found_special_characters)}"
    )
    assert not found_special_characters, msg

    prenodes = prenodes or []

    # filtering variables
    plugin_name = data["creator"]
    product_name = data["productName"]

    # get knob settings for write node
    imageio_writes = get_imageio_node_setting(
        node_class=node_class,
        plugin_name=plugin_name,
        product_name=product_name,
        project_settings=project_settings,
    )

    ext = None
    knobs = imageio_writes["knobs"]
    knob_names = {knob["name"]: knob for knob in knobs}

    if "ext" in knob_names:
        knob_type = knob_names["ext"]["type"]
        ext = knob_names["ext"][knob_type]

    # For most extensions, setting the "file_type"
    # is enough, however sometimes they differ, e.g.:
    # ext = sxr / file_type = exr
    # ext = jpg / file_type = jpeg
    elif "file_type" in knob_names:
        knob_type = knob_names["file_type"]["type"]
        ext = knob_names["file_type"][knob_type]

    if not ext:
        raise RuntimeError(
            "Could not determine extension from settings for "
            f"plugin_name={plugin_name} product_name={product_name}"
        )

    data.update({
        "imageio_writes": imageio_writes,
        "ext": ext
    })

    # build file path to workfiles
    data["work"] = get_work_default_directory(data)
    fpath_template = get_render_path_template(data["fpath_template"], ext)
    fpath = StringTemplate(fpath_template).format_strict(data)
    if has_tcl_expressions(fpath):
        fpath = nuke.tcl("subst", fpath)

    # Override output directory is provided staging directory.
    if data.get("staging_dir"):
        basename = os.path.basename(fpath)
        staging_path = pathlib.Path(data["staging_dir"]) / basename
        fpath = staging_path.as_posix()

    # create directory
    if not os.path.isdir(os.path.dirname(fpath)):
        log.warning("Path does not exist! I am creating it.")
        os.makedirs(os.path.dirname(fpath))

    GN = nuke.createNode("Group", "name {}".format(name))

    prev_node = None
    with GN:
        if input:
            input_name = str(input.name()).replace(" ", "")
            # if connected input node was defined
            prev_node = nuke.createNode(
                "Input",
                "name {}".format(input_name),
                inpanel=False
            )
        else:
            # generic input node connected to nothing
            prev_node = nuke.createNode(
                "Input",
                "name {}".format("rgba"),
                inpanel=False
            )

        # creating pre-write nodes `prenodes`
        last_prenode = create_prenodes(
            prev_node,
            prenodes,
            plugin_name,
            product_name,
            project_settings=project_settings,
            **kwargs
        )
        if last_prenode:
            prev_node = last_prenode

        # creating write node
        write_node = now_node = add_write_node(
            "inside_{}".format(name),
            fpath,
            imageio_writes["knobs"],
            node_class,
            **data
        )
        # connect to previous node
        now_node.setInput(0, prev_node)

        # switch actual node to previous
        prev_node = now_node

        now_node = nuke.createNode("Output", "name Output1", inpanel=False)

        # connect to previous node
        now_node.setInput(0, prev_node)

    # add divider
    GN.addKnob(nuke.Text_Knob('', 'Rendering'))

    # Add linked knobs.
    linked_knob_names = []

    # add input linked knobs and create group only if any input
    if linked_knobs:
        linked_knob_names.append("_grp-start_")
        linked_knob_names.extend(linked_knobs)
        linked_knob_names.append("_grp-end_")

    linked_knob_names.append("Render")

    for _k_name in linked_knob_names:
        if "_grp-start_" in _k_name:
            knob = nuke.Tab_Knob(
                "rnd_attr", "Rendering attributes", nuke.TABBEGINCLOSEDGROUP)
            GN.addKnob(knob)
        elif "_grp-end_" in _k_name:
            knob = nuke.Tab_Knob(
                "rnd_attr_end", "Rendering attributes", nuke.TABENDGROUP)
            GN.addKnob(knob)
        else:
            if "___" in _k_name:
                # add divider
                GN.addKnob(nuke.Text_Knob(""))

            elif  _k_name == "Render" and plugin_name == "CreateWriteImage":
                add_button_render_single_image(GN)

            else:
                # add linked knob by _k_name
                link = nuke.Link_Knob("")
                link.makeLink(write_node.name(), _k_name)
                link.setName(_k_name)

                # make render
                if "Render" in _k_name:
                    link.setLabel("Render Local")
                link.setFlag(0x1000)
                GN.addKnob(link)

    # Adding render farm submission button.
    if data.get("render_on_farm", False):
        add_button_render_on_farm(GN)

    # adding write to read button
    add_button_write_to_read(GN)

    # adding clear rendered button
    add_button_clear_rendered(GN)

    # set tile color
    tile_color = next(
        iter(
            k[k["type"]] for k in imageio_writes["knobs"]
            if "tile_color" in k["name"]
        ), [255, 0, 0, 255]
    )
    new_tile_color = []
    for c in tile_color:
        if isinstance(c, float):
            c = int(c * 255)
        new_tile_color.append(c)
    GN["tile_color"].setValue(
        color_gui_to_int(new_tile_color))

    return GN


def set_node_knobs_from_settings(node, knob_settings, **kwargs):
    """Overriding knob values from settings

    Using `schema_nuke_knob_inputs` for knob type definitions.

    Args:
        node (nuke.Node): nuke node
        knob_settings (list): list of dict. Keys are `type`, `name`, `value`
        kwargs (dict)[optional]: keys for formattable knob settings
    """
    for knob in knob_settings:
        knob_name = knob["name"]
        if knob_name not in node.knobs():
            continue

        knob_type = knob["type"]
        knob_value = knob[knob_type]
        if knob_type == "expression":
            node[knob_name].setExpression(knob_value)
            continue

        # first deal with formattable knob settings
        if knob_type == "formatable":
            template = knob_value["template"]
            to_type = knob_value["to_type"]
            try:
                knob_value = template.format(**kwargs)
            except KeyError as msg:
                raise KeyError(
                    "Not able to format expression: {}".format(msg))

            # convert value to correct type
            if to_type == "2d_vector":
                knob_value = knob_value.split(";").split(",")

            knob_type = to_type

        if not knob_value:
            continue

        knob_value = convert_knob_value_to_correct_type(
            knob_type, knob_value)

        node[knob_name].setValue(knob_value)


def convert_knob_value_to_correct_type(knob_type, knob_value):
    # Convert 'text' to string to avoid unicode
    if knob_type == "text":
        return str(knob_value)

    if knob_type == "boolean":
        return bool(knob_value)

    if knob_type == "decimal_number":
        return float(knob_value)

    if knob_type == "number":
        return int(knob_value)

    if knob_type == "color_gui":
        new_color = []
        for value in knob_value:
            if isinstance(value, float):
                value = int(value * 255)
            new_color.append(value)
        return color_gui_to_int(new_color)

    if knob_type == "box":
        return [
            knob_value["x"], knob_value["y"],
            knob_value["r"], knob_value["t"]
        ]

    if knob_type == "vector_2d":
        return [knob_value["x"], knob_value["y"]]

    if knob_type == "vector_3d":
        return [knob_value["x"], knob_value["y"], knob_value["z"]]

    return knob_value


def color_to_int(r, g, b, a=255):
    """Convert a rgb(a) to color to a nuke compatible int color.

    Args:
        r (int): red value (0-255)
        g (int): green value (0-255)
        b (int): blue value (0-255)
        a (int): alpha value (0-255)

    Returns:
        int: nuke compatible int color

    """
    hex_value = f"{r:0>2x}{g:0>2x}{b:0>2x}{a:0>2x}"
    return int(hex_value, 16)


def color_gui_to_int(color_gui):
    return color_to_int(*color_gui)


def get_backdrop_nodes(backdrop_node):
    """Return all nodes contained within a backdrop node.

    In GUI mode uses the native ``BackdropNode.getNodes()`` method.
    In headless/terminal mode that method is unavailable, so we fall back
    to a manual positional check: any node whose top-left corner (xpos, ypos)
    falls inside the backdrop's bounding rectangle is considered a member.

    Args:
        backdrop_node (nuke.BackdropNode): The backdrop node to query.

    Returns:
        list[nuke.Node]: Nodes contained within the backdrop.
    """
    if nuke.GUI:
        return backdrop_node.getNodes()

    # Headless fallback: find nodes whose position falls inside the backdrop.
    # Note: this may include nodes that are inside only partially (by their top
    # left corner) instead of the full node because `node.screenWidth()` and
    # `node.screenHeight()` always return 0 in terminal mode.
    x_min = backdrop_node.xpos()
    y_min = backdrop_node.ypos()
    x_max = x_min + backdrop_node["bdwidth"].value()
    y_max = y_min + backdrop_node["bdheight"].value()
    contained = []
    for node in nuke.allNodes(
        group=backdrop_node.parent(),
        recurseGroups=False
    ):
        if node is backdrop_node:
            continue

        # Skip if out of bounds
        node_x_min = node.xpos()
        if node_x_min < x_min:
            continue
        node_y_min = node.ypos()
        if node_y_min < y_min:
            continue
        node_x_max = node_x_min + node.screenWidth()
        if node_x_max > x_max:
            continue
        node_y_max = node_y_min + node.screenHeight()
        if node_y_max > y_max:
            continue
        contained.append(node)
    return contained


def get_upstream_dependencies(node):
    """Return the nodes that a node directly depends on.

    These are the inputs and hidden inputs of the node. Groups (including
    gizmos) are followed into: their internal Output node is included. An
    Input node inside a group is followed out of the group: the connected
    input of the parent group is included.

    Args:
        node (nuke.Node): Node to get the dependencies for.

    Returns:
        list[nuke.Node]: The nodes the node depends on.
    """
    dependencies = node.dependencies(nuke.INPUTS | nuke.HIDDEN_INPUTS)
    if isinstance(node, nuke.Group):
        # Precomp and LiveGroup are groups too, but without an output node
        output_node = node.output()
        if output_node is not None:
            dependencies.append(output_node)
    elif node.Class() == "Input":
        parent = node.parent()
        if parent is not None and parent.Class() != "Root":
            input_node = parent.input(int(node["number"].value()))
            if input_node is not None:
                dependencies.append(input_node)
    return dependencies


def iter_upstream_nodes(nodes, dependencies_cache=None):
    """Yield the nodes and all nodes upstream of them.

    Each node is yielded only once. See `get_upstream_dependencies` for which
    connections are followed.

    Args:
        nodes (Iterable[nuke.Node]): Nodes to start from.
        dependencies_cache (Optional[dict[nuke.Node, list[nuke.Node]]]):
            Cache of `get_upstream_dependencies` results per node. Pass the
            same dictionary to multiple calls to query each node only once,
            as long as the node graph does not change in between.

    Yields:
        nuke.Node: The nodes and their upstream nodes.
    """
    if dependencies_cache is None:
        dependencies_cache = {}

    queue = list(nodes)
    visited = set()
    while queue:
        node = queue.pop()
        if node in visited:
            continue
        visited.add(node)
        yield node

        dependencies = dependencies_cache.get(node)
        if dependencies is None:
            dependencies = get_upstream_dependencies(node)
            dependencies_cache[node] = dependencies
        queue.extend(dependencies)


def get_container_members(container):
    """Return the nodes that belong to a loaded container.

    A container is its container node. A container loaded as a backdrop also
    includes the nodes on the backdrop.

    Args:
        container (dict[str, Any]): Container as returned by the host's
            `get_containers()`.

    Returns:
        set[nuke.Node]: The member nodes of the container.
    """
    node = container["node"]
    members = {node}
    if node.Class() == "BackdropNode":
        members.update(get_backdrop_nodes(node))
    return members


def create_backdrop(label="", color=None, layer=0,
                    nodes=None):
    """
    Create Backdrop node

    Arguments:
        color (str): nuke compatible string with color code
        layer (int): layer of node usually used (self.pos_layer - 1)
        label (str): the message
        nodes (list): list of nodes to be wrapped into backdrop

    """
    assert isinstance(nodes, list), "`nodes` should be a list of nodes"

    # Calculate bounds for the backdrop node.
    bdX = min([node.xpos() for node in nodes])
    bdY = min([node.ypos() for node in nodes])
    bdW = max([node.xpos() + node.screenWidth() for node in nodes]) - bdX
    bdH = max([node.ypos() + node.screenHeight() for node in nodes]) - bdY

    # Expand the bounds to leave a little border. Elements are offsets
    # for left, top, right and bottom edges respectively
    left, top, right, bottom = (-20, -65, 20, 60)
    bdX += left
    bdY += top
    bdW += (right - left)
    bdH += (bottom - top)

    bdn = nuke.createNode("BackdropNode")
    bdn["z_order"].setValue(layer)

    if color:
        bdn["tile_color"].setValue(int(color, 16))

    bdn["xpos"].setValue(bdX)
    bdn["ypos"].setValue(bdY)
    bdn["bdwidth"].setValue(bdW)
    bdn["bdheight"].setValue(bdH)

    if label:
        bdn["label"].setValue(label)

    bdn["note_font_size"].setValue(20)
    return bdn


class WorkfileSettings(object):
    """
    All settings for workfile will be set

    This object is setting all possible root settings to the workfile.
    Including Colorspace, Frame ranges, Resolution format. It can set it
    to Root node or to any given node.

    Arguments:
        root_node (nuke.Node): nuke's root node
        project_settings (dict): project settings, queried if not provided
        project (dict): project entity, current project if not provided

    """

    # missing native OCIO configs already shown to the artist this session
    _reported_native_ocio_configs = set()

    def __init__(
            self,
            root_node=None,
            project_settings=None,
            **kwargs):
        project_entity = kwargs.get("project")
        if project_entity is None:
            project_name = get_current_project_name()
        else:
            project_name = project_entity["name"]

        self._project_name = project_name
        self._folder_path = get_current_folder_path()
        self._task_name = get_current_task_name()
        self._context_label = "{} > {}".format(self._folder_path,
                                               self._task_name)
        self._root_node = root_node or nuke.root()
        self._project_setting = project_settings

    @functools.cached_property
    def folder_entity(self) -> dict:
        """Folder entity of the current context, queried on first use."""
        return ayon_api.get_folder_by_path(
            self._project_name, self._folder_path
        )

    @functools.cached_property
    def task_entity(self) -> dict:
        """Task entity of the current context, queried on first use."""
        return ayon_api.get_task_by_name(
            self._project_name, self.folder_entity["id"], self._task_name
        )

    @functools.cached_property
    def formatting_data(self) -> dict:
        """Template data of the current context, prepared on first use."""
        return get_template_data(
            Anatomy.get_project_entity_from_cache(self._project_name),
            self.folder_entity,
            self.task_entity,
            "nuke",
            settings=self.project_settings,
        )

    @property
    def project_settings(self) -> dict:
        """Get project settings

        Returns:
            dict: project settings for the current project
        """
        if not self._project_setting:
            self._project_setting = get_project_settings(self._project_name)
        return self._project_setting

    # TODO: move into ./colorspace.py
    def set_viewers_colorspace(self, imageio_nuke):
        """Adds correct colorspace to viewer

        Arguments:
            imageio_nuke (dict): nuke colorspace configurations

        """
        filter_knobs: set[str] = {
            "viewerProcess",
            "wipe_position",
            "monitorOutOutputTransform"
        }
        viewer_process = get_formatted_display_and_view(
            imageio_nuke["viewer"], self.formatting_data, self._root_node
        )
        if not viewer_process:
            log.error(
                f"Unable to resolve valid display/view from settings"
                f" for Viewer: {imageio_nuke['viewer']}"
            )
            return

        output_transform = get_formatted_display_and_view(
            imageio_nuke["monitor"], self.formatting_data, self._root_node
        )
        if not output_transform:
            log.error(
                f"Unable to resolve valid display/view from settings"
                f" for Monitor OUT: {imageio_nuke['monitor']}"
            )

        erased_viewers = []
        for v in nuke.allNodes(filter="Viewer"):
            # set viewProcess to preset from settings
            v["viewerProcess"].setValue(viewer_process)
            if viewer_process != v["viewerProcess"].value():
                copy_inputs = v.dependencies()
                copy_knobs = {
                    knob_name: knob.toScript()
                    for knob_name, knob in v.knobs().items()
                    if knob_name not in filter_knobs
                }

                # delete viewer with wrong settings
                erased_viewers.append(v["name"].value())
                nuke.delete(v)

                # create new viewer
                nv = nuke.createNode("Viewer")

                # connect to original inputs
                for i, n in enumerate(copy_inputs):
                    nv.setInput(i, n)

                # set copied knobs
                for knob_name, knob_value in copy_knobs.items():
                    try:
                        nv[knob_name].fromScript(knob_value)
                    except Exception as e:
                        log.warning(
                            f"Failed to set knob '{knob_name}' with script "
                            f"'{knob_value}' on new viewer node "
                            f"'{nv['name'].value()}': {e}"
                        )

                # set viewerProcess
                nv["viewerProcess"].setValue(viewer_process)
                nv["monitorOutOutputTransform"].setValue(output_transform)

        if erased_viewers:
            log.warning(
                f"Attention! Deleted viewer nodes: {erased_viewers}."
                " It had wrong color profile"
            )

    # TODO: move into ./colorspace.py
    def set_root_colorspace(self, imageio_host):
        """Adds correct colorspace to root

        Arguments:
            imageio_host (dict): host colorspace configurations

        """
        config_data = get_current_context_imageio_config_preset(
            project_settings=self.project_settings,
            template_data=self.formatting_data,
        )

        workfile_settings = imageio_host["workfile"]
        color_management = workfile_settings["color_management"]
        native_ocio_config = workfile_settings["native_ocio_config"]

        if not config_data:
            # no ocio config found and no custom path used
            native_config_available = native_ocio_config in (
                get_knob_menu_names(self._root_node["OCIO_config"])
            )
            if color_management == "OCIO" and not native_config_available:
                # leave the script as it is, the workfile colorspaces
                # belong to the missing config
                self._report_missing_native_ocio_config(native_ocio_config)
                return

            if self._root_node["colorManagement"].value() \
                        not in color_management:
                self._root_node["colorManagement"].setValue(color_management)

            # second set ocio version, the Nuke workflow does not use it
            if native_config_available and \
                    self._root_node["OCIO_config"].value() \
                    not in native_ocio_config:
                self._root_node["OCIO_config"].setValue(native_ocio_config)

        else:
            # OCIO config path is defined from prelaunch hook
            self._root_node["colorManagement"].setValue("OCIO")

            # print previous settings in case some were found in workfile
            residual_path = self._root_node["customOCIOConfigPath"].value()
            if residual_path:
                log.info("Residual OCIO config path found: `{}`".format(
                    residual_path
                ))

        # set ocio config path
        if config_data:
            config_path = config_data["path"].replace("\\", "/")
            log.info("OCIO config path found: `{}`".format(
                config_path))

            # check if there's a mismatch between environment and settings
            correct_settings = self._is_settings_matching_environment(
                config_data)

            # if there's no mismatch between environment and settings
            if correct_settings:
                self._set_ocio_config_path_to_workfile(config_data)

        workfile_settings_output = {}
        # get monitor lut from settings respecting Nuke version differences
        monitor_lut_data = self._get_monitor_settings(
            workfile_settings["monitor_out_lut"],
            workfile_settings["monitor_lut"]
        )
        workfile_settings_output.update(monitor_lut_data)
        workfile_settings_output.update(
            {
                "workingSpaceLUT": workfile_settings["working_space"],
                "int8Lut": workfile_settings["int_8_lut"],
                "int16Lut": workfile_settings["int_16_lut"],
                "logLut": workfile_settings["log_lut"],
                "floatLut": workfile_settings["float_lut"],
            }
        )

        # then set the rest
        missing_values = []
        for knob, value_ in workfile_settings_output.items():
            # skip unfilled ocio config path
            # it will be dict in value
            if isinstance(value_, dict):
                continue
            # skip empty values
            if not value_:
                continue
            value_ = str(value_)
            # Nuke would append a value missing in the current config to
            # the menu with only a console warning
            if value_ not in get_knob_menu_names(self._root_node[knob]):
                missing_values.append(f"{knob}: '{value_}'")
                continue
            self._root_node[knob].setValue(value_)

        if missing_values:
            log.warning(
                "Workfile colorspace settings not found in the current OCIO"
                " config, kept the current values of: {}".format(
                    ", ".join(missing_values)
                )
            )

    def _report_missing_native_ocio_config(self, native_ocio_config):
        """Tell the artist the native OCIO config is not in this Nuke.

        Nuke would append a missing config to the `OCIO_config` menu with
        only a console warning and keep using `nuke-default`, e.g.
        `aces_1.2` which Nuke 17 does not ship anymore. The message is
        shown once per session, as this runs on every script open; the
        error is logged each time.

        Args:
            native_ocio_config (str): native OCIO config name from settings
        """
        # `custom` is a config file path, set by the global OCIO config
        configs = [
            item.split("\t")[0]
            for item in self._root_node["OCIO_config"].values()
            if item.split("\t")[0] != "custom"
        ]
        message = (
            "The native OCIO config {config} from the AYON settings is not"
            " available in Nuke {version}, so the workfile colorspace was"
            " not set.\n\n"
            "Configs available in this Nuke:\n"
            "{configs}\n\n"
            "Pick one of them, with workfile colorspaces from that config,"
            " in the settings:\n"
            "Nuke > Color Management (imageio) > Workfile >"
            " Native OpenColorIO Config\n\n"
            "Or use a global OCIO config instead:\n"
            "Core > Color Management (ImageIO)"
        ).format(
            config=native_ocio_config,
            version=nuke.NUKE_VERSION_STRING,
            configs="\n".join(
                "\u2022 {}".format(config) for config in configs
            ),
        )
        log.error(message)
        reported = WorkfileSettings._reported_native_ocio_configs
        if native_ocio_config not in reported:
            reported.add(native_ocio_config)
            nuke.message(message)

    def _get_monitor_settings(self, monitor_out_lut, thumbnails_lut):
        """Get root monitor knob values from the workfile settings

        Args:
            monitor_out_lut (str): Monitor Out display and view
            thumbnails_lut (str): Thumbnails display and view

        Returns:
            dict: monitor settings
        """
        output_data = {}
        m_display, m_viewer = get_viewer_config_from_string(monitor_out_lut)
        t_display, t_viewer = get_viewer_config_from_string(thumbnails_lut)

        output_data["monitorOutLUT"] = create_viewer_profile_string(
            m_viewer, m_display, path_like=False)
        # monitorLut is the root's Thumbnails knob
        output_data["monitorLut"] = create_viewer_profile_string(
            t_viewer, t_display, path_like=False)

        return output_data

    def _is_settings_matching_environment(self, config_data):
        """Check if OCIO config path is different from environment

        Args:
            config_data (dict): OCIO config data from settings

        Returns:
            bool: True if settings are matching environment, False otherwise
        """
        current_ocio_path = os.environ["OCIO"]
        settings_ocio_path = config_data["path"]

        # normalize all paths to forward slashes
        current_ocio_path = current_ocio_path.replace("\\", "/")
        settings_ocio_path = settings_ocio_path.replace("\\", "/")

        if current_ocio_path != settings_ocio_path:
            message = """
It seems like there's a mismatch between the OCIO config path set in your Nuke
settings and the actual path set in your OCIO environment.

To resolve this, please follow these steps:
1. Close Nuke if it's currently open.
2. Reopen Nuke.

Please note the paths for your reference:

- The OCIO environment path currently set:
  `{env_path}`

- The path in your current Nuke settings:
  `{settings_path}`

Reopening Nuke should synchronize these paths and resolve any discrepancies.
"""
            nuke.message(
                message.format(
                    env_path=current_ocio_path,
                    settings_path=settings_ocio_path
                )
            )
            return False

        return True

    def _set_ocio_config_path_to_workfile(self, config_data):
        """Set OCIO config path to workfile

        Path set into nuke workfile. It is trying to replace path with
        environment variable if possible. If not, it will set it as it is.

        Args:
            config_data (dict): OCIO config data from settings

        """
        # replace path with env var if possible
        ocio_path = self._replace_ocio_path_with_env_var(config_data)
        log.info("Setting OCIO config path to: %s", ocio_path)

        root = self._root_node
        root["customOCIOConfigPath"].setValue(ocio_path)
        root["OCIO_config"].setValue("custom")

    def _get_included_vars(self, config_template):
        """Get all environment variables included in template

        Args:
            config_template (str): OCIO config template from settings

        Returns:
            list: list of environment variables included in template
        """
        # resolve all environments for whitelist variables
        included_vars = [
            "BUILTIN_OCIO_ROOT",
        ]

        # include all project root related env vars
        for env_var in os.environ:
            if env_var.startswith("AYON_PROJECT_ROOT_"):
                included_vars.append(env_var)

        # use regex to find env var in template with format {ENV_VAR}
        # this way we make sure only template used env vars are included
        env_var_regex = r"\{([A-Z0-9_]+)\}"
        env_var = re.findall(env_var_regex, config_template)
        if env_var:
            included_vars.append(env_var[0])

        return included_vars

    def _replace_ocio_path_with_env_var(self, config_data):
        """Replace OCIO config path with environment variable

        Environment variable is added as TCL expression to path. TCL expression
        is also replacing backward slashes found in path for windows
        formatted values.

        Args:
            config_data (dict[str, str]): OCIO config dict from settings

        Returns:
            str: OCIO config path with environment variable TCL expression
        """
        config_path = config_data["path"].replace("\\", "/")
        config_template = config_data["template"]

        included_vars = self._get_included_vars(config_template)

        # make sure we return original path if no env var is included
        new_path = config_path

        for env_var in included_vars:
            env_path = os.getenv(env_var)
            if not env_path:
                continue

            # it has to be directory current process can see
            if not os.path.isdir(env_path):
                continue

            # make sure paths are in same format
            env_path = env_path.replace("\\", "/")
            path = config_path.replace("\\", "/")

            # check if env_path is in path and replace to first found positive
            if env_path in path:
                # with regsub we make sure path format of slashes is correct
                resub_expr = (
                    "[regsub -all {{\\\\}} [getenv {}] \"/\"]").format(env_var)

                new_path = path.replace(
                    env_path, resub_expr
                )
                break

        return new_path

    # TODO: move into ./colorspace.py
    def set_writes_colorspace(self):
        """Adds correct colorspace to write node dict

        """
        for node in nuke.allNodes(filter="Group", group=self._root_node):
            log.info("Setting colorspace to `{}`".format(node.name()))

            # get data from the legacy data knobs
            avalon_knob_data = {}
            if get_legacy_knob_id(node) is not None:
                avalon_knob_data = read_legacy_knob_data(node)
            node_data = get_instance_data(node)

            # Skip nodes that are no instance, e.g. loaded containers
            if not avalon_knob_data and not node_data:
                continue

            if (
                # backward compatibility
                # TODO: remove this once old avalon data api will be removed
                avalon_knob_data
                and avalon_knob_data.get("id") not in {
                    AYON_INSTANCE_ID, AVALON_INSTANCE_ID
                }
            ):
                continue
            elif (
                node_data
                and node_data.get("id") != AYON_INSTANCE_ID
            ):
                continue

            if (
                # backward compatibility
                # TODO: remove this once old avalon data api will be removed
                avalon_knob_data
                and "creator" not in avalon_knob_data
            ):
                continue
            elif (
                node_data
                and "creator_identifier" not in node_data
            ):
                continue

            # Only set colorspace on write nodes, not on nodes such
            # as DeepWrite, and return early when no write node is present.
            write_node = None
            node.begin()
            for x in nuke.allNodes():
                if x.Class() == "Write":
                    write_node = x
            node.end()

            if not write_node:
                continue

            nuke_imageio_writes = None
            if avalon_knob_data:
                # this shouldn't happen anymore, only with very old data
                # and should be removed later when all avalon data api is
                # also removed.
                nuke_imageio_writes = get_imageio_node_setting(
                    node_class="Write",
                    plugin_name=avalon_knob_data["creator"],
                    product_name=avalon_knob_data["productName"],
                    project_settings=self.project_settings,
                )
            elif node_data:
                nuke_imageio_writes = get_write_node_template_attr(
                    node=node,
                    node_class="Write",
                    project_settings=self.project_settings,
                )

            if not nuke_imageio_writes:
                continue

            # Exclude exposed knobs from colorspace nodes.
            # This ensures that any values overwritten by the user is
            # not changed by the colorspace knobs set.
            colorspace_knobs = nuke_imageio_writes["knobs"]
            if node_data:
                # Legacy avalon knob data has no `creator_identifier` to
                # find the creator settings (and its exposed knobs) by.
                all_create_settings = self.project_settings["nuke"]["create"]
                plugin_names_mapping = {
                    "create_write_image": "CreateWriteImage",
                    "create_write_prerender": "CreateWritePrerender",
                    "create_write_render": "CreateWriteRender"
                }
                identifier = node_data["creator_identifier"]
                creator_settings = all_create_settings[
                    plugin_names_mapping[identifier]
                ]
                exposed_knobs = creator_settings.get("exposed_knobs")
                if exposed_knobs:
                    colorspace_knobs = [
                        entry for entry in colorspace_knobs
                        if entry["name"] not in exposed_knobs
                    ]

            set_node_knobs_from_settings(write_node, colorspace_knobs)

    # TODO: move into ./colorspace.py
    def set_reads_colorspace(self, read_clrs_inputs: list[dict[str, str]]):
        """Setting colorspace to Read nodes

        Looping through all read nodes and tries to set colorspace based
        on regex rules in presets
        """
        changes = {}
        for node in nuke.allNodes("Read"):
            file = nuke.filename(node)
            # Read node may return `None` if never set to any value
            if file is None:
                continue

            # check if any colorspace presets for read is matching
            preset_colorspace = None

            for input_ in read_clrs_inputs:
                if not bool(re.search(input_["regex"], file)):
                    continue
                preset_colorspace = input_["colorspace"]

            if preset_colorspace is not None:
                current = node["colorspace"].value()
                future = str(preset_colorspace)
                if current != future:
                    changes[node.name()] = {
                        "from": current,
                        "to": future
                    }

        if changes:
            # Limit items shown in the UI
            # to avoid display issues with long lists.
            MAX_ITEMS = 10

            items = list(changes.items())
            details = []

            msg = (
                "Read node is not set to the correct colorspace:\n\n"
                if len(items) == 1
                else "Read nodes are not set to the correct colorspace:\n\n"
            )

            for i, (node_name, knobs) in enumerate(items):
                line = (
                    f" - node: '{node_name}' is now '{knobs['from']}' "
                    f"but should be '{knobs['to']}'"
                )
                details.append(line)

                if i < MAX_ITEMS:
                    msg += line + "\n"

            remaining = len(items) - MAX_ITEMS
            if remaining > 0:
                print("\n".join(details))
                msg += (
                    f"\n...and {remaining} more "
                    f"{'node' if remaining == 1 else 'nodes'}.\n"
                    "\nA detailed list has been printed to the Script Editor."
                )

            msg += (
                "\n\nWould you like to change it?"
                if len(items) == 1
                else "\n\nWould you like to change them?"
            )

            if nuke.ask(msg):
                for node_name, knobs in changes.items():
                    node = nuke.toNode(node_name)
                    node["colorspace"].setValue(knobs["to"])
                    log.info(
                        "Setting `{0}` to `{1}`".format(
                            node_name,
                            knobs["to"]
                        )
                    )

    # TODO: move into ./colorspace.py
    def set_colorspace(self):
        """Setting colorspace following presets
        """
        # get imageio
        nuke_colorspace = get_nuke_imageio_settings(self.project_settings)

        log.info("Setting colorspace to workfile...")
        try:
            self.set_root_colorspace(nuke_colorspace)
        except AttributeError as _error:
            msg = "Set Colorspace to workfile error: {}".format(_error)
            nuke.message(msg)

        log.info("Setting colorspace to viewers...")
        try:
            self.set_viewers_colorspace(nuke_colorspace)
        except AttributeError as _error:
            msg = "Set Colorspace to viewer error: {}".format(_error)
            nuke.message(msg)

        log.info("Setting colorspace to write nodes...")
        try:
            self.set_writes_colorspace()
        except AttributeError as _error:
            nuke.message(_error)
            log.error(_error)

        log.info("Setting colorspace to read nodes...")
        read_clrs_inputs = nuke_colorspace["regex_inputs"].get("inputs", [])
        if read_clrs_inputs:
            self.set_reads_colorspace(read_clrs_inputs)

    def reset_frame_range_handles(self):
        """Set frame range to current folder."""

        if "attrib" not in self.task_entity:
            msg = "Task {} doesn't have set any 'attrib'".format(
                self._context_label
            )
            log.warning(msg)
            nuke.message(msg)
            return

        task_attributes = self.task_entity["attrib"]

        missing_cols = []
        check_cols = ["fps", "frameStart", "frameEnd",
                      "handleStart", "handleEnd"]

        for col in check_cols:
            if col not in task_attributes:
                missing_cols.append(col)

        if len(missing_cols) > 0:
            missing = ", ".join(missing_cols)
            msg = "'{}' are not set for task '{}'!".format(
                missing, self._context_label)
            log.warning(msg)
            nuke.message(msg)
            return

        # get handles values
        handle_start = task_attributes["handleStart"]
        handle_end = task_attributes["handleEnd"]
        frame_start = task_attributes["frameStart"]
        frame_end = task_attributes["frameEnd"]

        fps = float(task_attributes["fps"])
        frame_start_handle = frame_start - handle_start
        frame_end_handle = frame_end + handle_end

        self._root_node["lock_range"].setValue(False)
        self._root_node["fps"].setValue(fps)
        self._root_node["first_frame"].setValue(frame_start_handle)
        self._root_node["last_frame"].setValue(frame_end_handle)
        self._root_node["lock_range"].setValue(True)

        # update node graph so knobs are updated
        update_node_graph()

        frame_range = '{0}-{1}'.format(frame_start, frame_end)

        for node in nuke.allNodes(filter="Viewer"):
            node['frame_range'].setValue(frame_range)
            node['frame_range_lock'].setValue(True)

        if nuke.GUI and not frame_start <= nuke.frame() <= frame_end:
            nuke.frame(frame_start)

        if not ASSIST:
            set_node_data(
                self._root_node,
                INSTANCE_DATA_KNOB,
                {
                    "handleStart": int(handle_start),
                    "handleEnd": int(handle_end)
                }
            )
        else:
            log.warning(
                "NukeAssist mode is not allowing "
                "updating custom knobs..."
            )

    def reset_resolution(self):
        """Set resolution to project resolution."""
        log.info("Resetting resolution")
        project_name = get_current_project_name()
        task_attributes = self.task_entity["attrib"]

        format_data = {
            "width": task_attributes["resolutionWidth"],
            "height": task_attributes["resolutionHeight"],
            "pixel_aspect": task_attributes["pixelAspect"],
            "name": project_name
        }

        pixel_aspect = format_data["pixel_aspect"]
        if (
            any(value is None for value in format_data.values())
            or pixel_aspect <= 0
        ):
            msg = ("Missing set shot attributes in DB."
                   "\nContact your supervisor!."
                   "\n\nWidth: `{width}`"
                   "\nHeight: `{height}`"
                   "\nPixel Aspect: `{pixel_aspect}`").format(**format_data)
            log.error(msg)
            nuke.message(msg)
            return

        root_format = None
        for format in nuke.formats():
            if format_data["name"] == format.name():
                root_format = format
                break

        if root_format is None:
            # Nuke parses decimals in a format string with the process
            # locale, so the pixel aspect is set on the format instead.
            # The whole number is only a placeholder: it is replaced by
            # `setPixelAspect` below, and keeps a name like `2024_show`
            # from being read as the pixel aspect.
            format_string = "{width} {height} 1 {name}".format(
                **format_data)
            log.info("Creating new format: {}".format(format_string))
            root_format = nuke.addFormat(format_string)

        # Enforce the format to be correct.
        root_format.setWidth(int(format_data["width"]))
        root_format.setHeight(int(format_data["height"]))
        root_format.setPixelAspect(pixel_aspect)

        # Make sure the placeholder pixel aspect did not stay, it would
        # silently publish square pixels for an anamorphic task.
        if abs(root_format.pixelAspect() - pixel_aspect) > 1e-4:
            log.warning(
                "Format %r has pixel aspect %r instead of %r.",
                root_format.name(),
                root_format.pixelAspect(),
                pixel_aspect,
            )

        try:
            # Use the name of the format itself, not a name assumed to
            # have been parsed from the format string.
            nuke.root()["format"].setValue(root_format.name())
            log.info("Root format is set.")

        except Exception as error:
            log.error(
                "Failed to set root format from %r: %r",
                format_data,
                error,
                exc_info=True,
            )
            raise

        # update node graph so knobs are updated
        update_node_graph()

    def make_format_string(self, **kwargs):
        """Format string of a Nuke format.

        Not used by `reset_resolution` anymore: Nuke reads the decimals of
        the string with the process locale. Kept for studio code.
        """
        if kwargs.get("r"):
            return (
                "{width} "
                "{height} "
                "{x} "
                "{y} "
                "{r} "
                "{t} "
                "{pixel_aspect:.2f} "
                "{name}".format(**kwargs)
            )
        else:
            return (
                "{width} "
                "{height} "
                "{pixel_aspect:.2f} "
                "{name}".format(**kwargs)
            )

    def set_context_settings(self):
        self.reset_resolution()
        self.reset_frame_range_handles()
        # add colorspace menu item
        self.set_colorspace()

    @staticmethod
    def set_favorites():
        from .utils import set_context_favorites, FavoriteDef

        work_dir = os.getenv("AYON_WORKDIR")
        # TODO validate functionality
        # - does expect the structure is '{root}/{project}/{folder}'
        # - this used folder name expecting it is unique in project
        folder_path = get_current_folder_path()
        folder_name = folder_path.split("/")[-1]

        # project
        # get project's root and split to parts
        projects_root = os.path.normpath(work_dir.split(
            Context.project_name)[0])
        # add project name
        project_dir = os.path.join(projects_root, Context.project_name) + "/"

        # folder
        folder_root = os.path.normpath(work_dir.split(folder_name)[0])
        # add folder name
        folder_dir = os.path.join(folder_root, folder_name) + "/"

        # workdir
        favorite_items = [
            FavoriteDef(
                "Project dir", project_dir.replace("\\", "/")
            ),
            FavoriteDef("Shot dir", folder_dir.replace("\\", "/")),
            FavoriteDef("Work dir", work_dir.replace("\\", "/")),
        ]
        set_context_favorites(favorite_items)


def get_write_node_template_attr(
    node, node_class="Write", project_settings: dict | None = None
):
    """Gets all defined data from presets

    Args:
        node (nuke.Node): Write group node with AYON instance data.
        node_class (str): Nuke node class name of the write node.
        project_settings (Optional[dict]): Project settings, queried if not
            provided. Pass them in when calling this for multiple nodes.

    Returns:
        dict or None: The required node settings for the write node.
    """

    # TODO: add identifiers to settings and rename settings key
    plugin_names_mapping = {
        "create_write_image": "CreateWriteImage",
        "create_write_prerender": "CreateWritePrerender",
        "create_deepwrite_prerender": "CreateDeepWritePrerender",
        "create_write_render": "CreateWriteRender",
        "create_deepwrite_render": "CreateDeepWriteRender",
    }
    # get AYON data from node
    node_data = get_instance_data(node)
    identifier = node_data["creator_identifier"]

    # return template data
    return get_imageio_node_setting(
        node_class=node_class,
        plugin_name=plugin_names_mapping[identifier],
        product_name=node_data["productName"],
        project_settings=project_settings,
    )


def get_dependent_nodes(nodes):
    """Get all dependent nodes connected to the list of nodes.

    Looking for connections outside the nodes in incoming argument.
    This only checks for direct connections (nuke.INPUTS). It ignores others,
    like hidden links (nuke.HIDDEN_INPUTS) and expressions (nuke.EXPRESSIONS).

    Arguments:
        nodes (list): list of nuke.Node objects

    Returns:
        connections_in: dictionary of nodes and its dependencies
        connections_out: dictionary of nodes and its dependency
    """

    connections_in = dict()
    connections_out = dict()
    node_names: set[str] = {n.name() for n in nodes}
    for node in nodes:
        # collect all inputs outside
        inputs = node.dependencies(nuke.INPUTS)
        test_in = [
            (i, input_) for i, input_ in enumerate(inputs)
            if input_.name() not in node_names
        ]
        if test_in:
            connections_in[node] = test_in

        # collect last connected output; only one dependent node is allowed
        outputs = node.dependent(nuke.INPUTS, forceEvaluate=False)
        test_out = next(
            (
                output for output in reversed(outputs)
                if output.name() not in node_names
            ),
            None
        )
        if test_out:
            connections_out[node] = test_out

    return connections_in, connections_out


def update_node_graph():
    # Resetting frame will update knob values
    try:
        root_node_lock = nuke.root()["lock_range"].value()
        nuke.root()["lock_range"].setValue(not root_node_lock)
        nuke.root()["lock_range"].setValue(root_node_lock)

        current_frame = nuke.frame()
        nuke.frame(1)
        nuke.frame(int(current_frame))
    except Exception as error:
        log.warning(error)


def find_free_space_to_paste_nodes(
    nodes,
    group=nuke.root(),
    direction="right",
    offset=300
):
    """
    For getting coordinates in DAG (node graph) for placing new nodes

    Arguments:
        nodes (list): list of nuke.Node objects
        group (nuke.Node) [optional]: object in which context it is
        direction (str) [optional]: where we want it to be placed
                                    [left, right, top, bottom]
        offset (int) [optional]: what offset it is from rest of nodes

    Returns:
        xpos (int): x coordinace in DAG
        ypos (int): y coordinace in DAG
    """
    if len(nodes) == 0:
        return 0, 0

    group_xpos = list()
    group_ypos = list()

    # get local coordinates of all nodes
    nodes_xpos = list()
    nodes_ypos = list()
    for node in nodes:
        xpos = node.xpos()
        ypos = node.ypos()
        nodes_xpos.extend((xpos, xpos + node.screenWidth()))
        nodes_ypos.extend((ypos, ypos + node.screenHeight()))

    # get complete screen size of all nodes to be placed in
    nodes_screen_width = max(nodes_xpos) - min(nodes_xpos)
    nodes_screen_heigth = max(nodes_ypos) - min(nodes_ypos)

    # get screen size (r,l,t,b) of all nodes in `group`
    # use a set to exclude the nodes with a fast lookup
    exclude_nodes = set(nodes)
    with group:
        for node in nuke.allNodes():
            if node in exclude_nodes:
                continue
            xpos = node.xpos()
            ypos = node.ypos()
            group_xpos.extend((xpos, xpos + node.screenWidth()))
            group_ypos.extend((ypos, ypos + node.screenHeight()))

        if len(group_xpos) == 0:
            group_xpos = [0]
        if len(group_ypos) == 0:
            group_ypos = [0]

        # calc output left
        if direction in "left":
            xpos = min(group_xpos) - abs(nodes_screen_width) - abs(offset)
            ypos = min(group_ypos)
            return xpos, ypos
        # calc output right
        if direction in "right":
            xpos = max(group_xpos) + abs(offset)
            ypos = min(group_ypos)
            return xpos, ypos
        # calc output top
        if direction in "top":
            xpos = min(group_xpos)
            ypos = min(group_ypos) - abs(nodes_screen_heigth) - abs(offset)
            return xpos, ypos
        # calc output bottom
        if direction in "bottom":
            xpos = min(group_xpos)
            ypos = max(group_ypos) + abs(offset)
            return xpos, ypos


@contextlib.contextmanager
def maintained_selection(exclude_nodes=None):
    """Maintain selection during context

    Maintain selection during context and unselect
    all nodes after context is done.

    Arguments:
        exclude_nodes (list[nuke.Node]): list of nodes to be unselected
                                         before context is done

    Example:
        >>> with maintained_selection():
        ...     node["selected"].setValue(True)
        >>> print(node["selected"].value())
        False
    """
    if exclude_nodes:
        for node in exclude_nodes:
            node["selected"].setValue(False)

    previous_selection = nuke.selectedNodes()

    try:
        yield
    finally:
        # unselect all selection in case there is some
        reset_selection()

        for node in previous_selection:
            try:
                node["selected"].setValue(True)
            except ValueError:
                # Could fail if a node was deleted during the context.
                # See: https://github.com/ynput/ayon-nuke/pull/331 for details.
                pass


@contextlib.contextmanager
def swap_node_with_dependency(old_node, new_node):
    """Swap node with dependency

    Swap node with dependency and reconnect all inputs and outputs.
    It removes old node.

    Arguments:
        old_node (nuke.Node): node to be replaced
        new_node (nuke.Node): node to replace with

    Example:
        >>> old_node_name = old_node["name"].value()
        >>> print(old_node_name)
        old_node_name_01
        >>> with swap_node_with_dependency(old_node, new_node) as node_name:
        ...     new_node["name"].setValue(node_name)
        >>> print(new_node["name"].value())
        old_node_name_01
    """
    # preserve position
    xpos, ypos = old_node.xpos(), old_node.ypos()
    # preserve selection after all is done
    outputs = get_node_outputs(old_node)
    inputs = old_node.dependencies()
    node_name = old_node["name"].value()

    try:
        nuke.delete(old_node)

        yield node_name
    finally:

        # Reconnect inputs
        for i, node in enumerate(inputs):
            new_node.setInput(i, node)
        # Reconnect outputs
        if outputs:
            for n, pipes in outputs.items():
                for i in pipes:
                    n.setInput(i, new_node)
        # return to original position
        new_node.setXYpos(xpos, ypos)


def reset_selection():
    """Deselect all selected nodes"""
    for node in nuke.selectedNodes():
        node["selected"].setValue(False)


def select_nodes(nodes):
    """Selects all inputted nodes

    Arguments:
        nodes (Union[list, tuple, set]): nuke nodes to be selected
    """
    assert isinstance(nodes, (list, tuple, set)), \
        "nodes has to be list, tuple or set"

    for node in nodes:
        node["selected"].setValue(True)


def launch_workfiles_app():
    """Show workfiles tool on nuke launch.

    Trigger to show workfiles tool on application launch. Can be executed only
    once all other calls are ignored.

    Workfiles tool show is deferred after application initialization using
    QTimer.
    """

    if Context.workfiles_launched:
        return

    Context.workfiles_launched = True

    # get all important settings
    open_at_start = env_value_to_bool(
        env_key="AYON_WORKFILE_TOOL_ON_START",
        default=None)

    # return if none is defined
    if not open_at_start:
        return

    # Show workfiles tool using timer
    # - this will be probably triggered during initialization in that case
    #   the application is not be able to show uis so it must be
    #   deferred using timer
    # - timer should be processed when initialization ends
    #       When applications starts to process events.
    timer = QtCore.QTimer()
    timer.timeout.connect(_launch_workfile_app)
    timer.setInterval(100)
    Context.workfiles_tool_timer = timer
    timer.start()


def _launch_workfile_app():
    # Safeguard to not show window when application is still starting up
    #   or is already closing down.
    if not nuke.GUI:
        raise RuntimeError("Invalid in non-GUI mode.")

    closing_down = QtWidgets.QApplication.closingDown()
    starting_up = QtWidgets.QApplication.startingUp()

    # Stop the timer if application finished start up of is closing down
    if closing_down or not starting_up:
        Context.workfiles_tool_timer.stop()
        Context.workfiles_tool_timer = None

    # Skip if application is starting up or closing down
    if starting_up or closing_down:
        return

    # Make sure on top is enabled on first show so the window is not hidden
    #   under main nuke window
    #   - this happened on Centos 7 and it is because the focus of nuke
    #       changes to the main window after showing because of initialization
    #       which moves workfiles tool under it
    from ayon_core.tools.utils import host_tools
    host_tools.show_workfiles(parent=None, on_top=True)


def update_content_on_context_change():
    """Update creator instances when the current folder/task changes."""
    host = registered_host()
    create_context = CreateContext(host, discover_publish_plugins=False)

    project_entity = create_context.get_current_project_entity()
    folder_entity = create_context.get_current_folder_entity()
    task_entity = create_context.get_current_task_entity()

    current_folder_path = folder_entity["path"]
    current_task = task_entity["name"]

    project_name = project_entity["name"]
    host_name = create_context.host_name

    _changed = False

    for instance in create_context.instances:
        if instance.creator_identifier == "workfile":
            continue

        if (
            instance.get("folderPath") == current_folder_path
            and instance.get("task") == current_task
        ):
            continue

        creator = create_context.creators[instance.creator_identifier]

        product_name = creator.get_product_name(
            project_name=project_name,
            project_entity=project_entity,
            folder_entity=folder_entity,
            task_entity=task_entity,
            variant=instance.get("variant"),
            host_name=host_name,
        )

        instance["folderPath"] = current_folder_path
        instance["task"] = current_task
        instance["productName"] = product_name

        _changed = True

    if _changed:
        create_context.save_changes()


def prompt_reset_context():
    """Prompt the user what context settings to reset.
    This prompt is used on saving to a different task to allow the scene to
    get matched to the new context.
    """
    definitions = [
        UILabelDef(
            label=(
                "You are saving your workfile into a different folder or task."
                "\n\n"
                "Would you like to update some settings to the new context?\n"
            )
        ),
        BoolDef(
            "resolution",
            label="Resolution",
            tooltip="Reset workfile resolution",
            default=True
        ),
        BoolDef(
            "frame_range_fps",
            label="Frame Range / FPS",
            tooltip="Reset workfile start/end frame ranges and fps",
            default=True
        ),
        BoolDef(
            "colorspace",
            label="Colorspace",
            tooltip="Reset workfile colorspace",
            default=True
        ),
        BoolDef(
            "instances",
            label="Publish instances",
            tooltip="Update all publish instance's folder and task to match "
                    "the new folder and task",
            default=True
        ),
    ]

    dialog = AttributeDefinitionsDialog(definitions)
    dialog.setWindowTitle("Saving to different context.")
    try:
        if not dialog.exec_():
            return None

        options = dialog.get_values()

        settings = WorkfileSettings()
        if options.get("resolution"):
            settings.reset_resolution()
        if options.get("frame_range_fps"):
            settings.reset_frame_range_handles()
        if options.get("colorspace"):
            settings.set_colorspace()
        if options.get("instances"):
            update_content_on_context_change()
    finally:
        dialog.deleteLater()


def add_scripts_menu():
    try:
        from . import launchfornuke
    except ImportError:
        log.warning(
            "Skipping studio.menu install, because "
            "'scriptsmenu' module seems unavailable."
        )
        return

    # load configuration of custom menu
    project_name = get_current_project_name()
    project_settings = get_project_settings(project_name)
    config = project_settings["nuke"]["scriptsmenu"]["definition"]
    _menu = project_settings["nuke"]["scriptsmenu"]["name"]

    if not config:
        log.warning("Skipping studio menu, no definition found.")
        return

    # run the launcher for Maya menu
    studio_menu = launchfornuke.main(title=_menu)

    # apply configuration
    studio_menu.build_from_configuration(studio_menu, config)


def add_scripts_gizmo():

    # load configuration of custom menu
    project_settings = get_current_project_settings()
    platform_name = platform.system().lower()

    template_data = None

    def format_template(template: str) -> str:
        nonlocal template_data
        if "{" not in template:
            return template
        if template_data is None:
            template_data = get_current_context_template_data_and_environ()
        return StringTemplate.format_template(template, template_data)

    for gizmo_settings in project_settings["nuke"]["gizmo"]:
        # Get the toolbar.
        toolbar_name = gizmo_settings["toolbar_menu_name"]

        toolbar_icon_path = gizmo_settings["toolbar_icon_path"][platform_name]
        if toolbar_icon_path:
            toolbar_icon_path = format_template(toolbar_icon_path)

        # Create the toolbar
        toolbar_menu = GizmoMenu(
                title=toolbar_name,
                icon=toolbar_icon_path or get_ayon_icon_filepath()
            )

        # Add gizmos based on options
        option = gizmo_settings["options"]
        gizmos = gizmo_settings[option]
        if not gizmos:
            continue

        if option == "gizmo_source_dir":
            gizmo_paths_to_add = []
            for path in gizmos[platform_name]:
                if not path:
                    continue
                path = format_template(path)
                gizmo_paths_to_add.append(path)
            if gizmo_paths_to_add:
                toolbar_menu.add_gizmo_path(gizmo_paths_to_add)
        elif option == "gizmo_definition":
            for gizmo in gizmos:
                for gizmo_item in gizmo["sub_gizmo_list"]:
                    gizmo_item_icon = gizmo_item["icon"]
                    if gizmo_item_icon:
                        gizmo_item["icon"] = format_template(gizmo_item_icon)
            toolbar_menu.build_from_configuration(gizmos)


def get_current_context_template_data_and_environ():
    """Return current context template data and os environ.

    Output contains:
      - Regular template data from `get_template_data`
      - Anatomy Roots
      - os.environ keys

    Returns:
         dict[str, Any]: Template data to fill templates.

    """
    context = get_current_context()
    project_name = context["project_name"]
    folder_path = context["folder_path"]
    task_name = context["task_name"]
    host_name = get_current_host_name()

    project_entity = Anatomy.get_project_entity_from_cache(project_name)
    anatomy = Anatomy(project_name, project_entity=project_entity)
    folder_entity = ayon_api.get_folder_by_path(project_name, folder_path)
    task_entity = ayon_api.get_task_by_name(
        project_name, folder_entity["id"], task_name
    )

    template_data = get_template_data(
        project_entity, folder_entity, task_entity, host_name
    )
    template_data["root"] = anatomy.roots

    template_data.update(os.environ)

    return template_data


class NukeDirmap(HostDirmap):
    def __init__(self, file_name, *args, **kwargs):
        """
        Args:
            file_name (str): full path of referenced file from workfiles
            *args (tuple): Positional arguments for 'HostDirmap' class
            **kwargs (dict): Keyword arguments for 'HostDirmap' class
        """

        self.file_name = file_name
        super(NukeDirmap, self).__init__(*args, **kwargs)

    def on_enable_dirmap(self):
        pass

    def dirmap_routine(self, source_path, destination_path):
        source_path = source_path.lower().replace(os.sep, '/')
        destination_path = destination_path.lower().replace(os.sep, '/')
        if platform.system().lower() == "windows":
            self.file_name = self.file_name.lower().replace(
                source_path, destination_path)
        else:
            self.file_name = self.file_name.replace(
                source_path, destination_path)


class DirmapCache:
    """Caching class to get settings and sitesync easily and only once."""
    _project_name = None
    _project_settings = None
    _sitesync_addon_discovered = False
    _sitesync_addon = None
    _mapping = None

    @classmethod
    def project_name(cls):
        if cls._project_name is None:
            cls._project_name = os.getenv("AYON_PROJECT_NAME")
        return cls._project_name

    @classmethod
    def project_settings(cls):
        if cls._project_settings is None:
            cls._project_settings = get_project_settings(cls.project_name())
        return cls._project_settings

    @classmethod
    def sitesync_addon(cls):
        if not cls._sitesync_addon_discovered:
            cls._sitesync_addon_discovered = True
            cls._sitesync_addon = AddonsManager().get("sitesync")
        return cls._sitesync_addon

    @classmethod
    def mapping(cls):
        return cls._mapping

    @classmethod
    def set_mapping(cls, mapping):
        cls._mapping = mapping


def dirmap_file_name_filter(file_name):
    """Nuke callback function with single full path argument.

        Checks project settings for potential mapping from source to dest.
    """

    dirmap_processor = NukeDirmap(
        file_name,
        "nuke",
        DirmapCache.project_name(),
        DirmapCache.project_settings(),
        DirmapCache.sitesync_addon(),
    )
    if not DirmapCache.mapping():
        DirmapCache.set_mapping(dirmap_processor.get_mappings())

    dirmap_processor.process_dirmap(DirmapCache.mapping())
    if os.path.exists(dirmap_processor.file_name):
        return dirmap_processor.file_name
    return file_name


@contextlib.contextmanager
def node_tempfile():
    """Create a temp file where node is pasted during duplication.

    This is to avoid using clipboard for node duplication.
    """

    tmp_file = tempfile.NamedTemporaryFile(
        mode="w", prefix="AYON_nuke_temp_", suffix=".nk", delete=False
    )
    tmp_file.close()
    node_tempfile_path = tmp_file.name

    try:
        # Yield the path where node can be copied
        yield node_tempfile_path

    finally:
        # Remove the file at the end
        os.remove(node_tempfile_path)


def duplicate_node(node):
    reset_selection()

    # select required node for duplication
    node.setSelected(True)

    with node_tempfile() as filepath:
        # copy selected to temp filepath
        nuke.nodeCopy(filepath)

        # reset selection
        reset_selection()

        # paste node and selection is on it only
        dupli_node = nuke.nodePaste(filepath)

    # reset selection
    reset_selection()

    return dupli_node


def _get_route_lengths(end_node, nodes):
    """Get the longest route to `end_node` from each node upstream of it.

    Args:
        end_node (nuke.Node): The node to walk upstream from.
        nodes (set[nuke.Node]): The nodes the route may go through.

    Returns:
        dict[nuke.Node, int]: The number of connections on the longest
            route from each upstream node to `end_node`. This includes
            `end_node` itself, with a route length of 0.
    """
    route_lengths = {end_node: 0}
    nodes_to_visit = [end_node]
    while nodes_to_visit:
        node = nodes_to_visit.pop()
        for input_node in node.dependencies(nuke.INPUTS | nuke.HIDDEN_INPUTS):
            if input_node not in nodes:
                continue

            # Only walk further up when this is a longer route to the node
            route_length = route_lengths[node] + 1
            if route_length > route_lengths.get(input_node, -1):
                route_lengths[input_node] = route_length
                nodes_to_visit.append(input_node)
    return route_lengths


def get_group_io_nodes(nodes):
    """Get the input and the output node of a group of newly added nodes.

    Nodes with "Input" or "Output" in their name are used when present.
    Otherwise, the nodes with a free input or output are used:

    - Input nodes can have inputs, but have none connected.
    - Output nodes can have outputs, but have none connected.

    The first input node and the first output node are used. When there
    are multiple output nodes, the connected input and output node with
    the longest route between them are used instead, assuming that the
    longest route is the most important one. For example, for `A -> B -> C`
    the input node is A and the output node is C.

    The nodes are expected to be new, so any connection they have is to
    another one of the given nodes. They are sorted by name, so the result
    is consistent when there are multiple candidates, e.g. when a
    placeholder loaded multiple Read nodes.

    Args:
        nodes (list[nuke.Node]): The group of nodes.

    Returns:
        tuple[Optional[nuke.Node], Optional[nuke.Node]]: The input and
            output node. Either is None when there is none, e.g. there is
            no input node when the nodes start with a Read node.
    """

    if not nodes:
        raise ValueError("there is no nodes in the list")

    # Avoid non-connectable nodes, like Backdrops, and sort by name so the
    # result does not depend on the order of the given nodes
    nodes = sorted(
        (
            node for node in nodes
            if node.maxInputs() > 0 or node.maxOutputs() > 0
        ),
        key=lambda node: node.name()
    )

    named_input_node = next(
        (node for node in nodes if "Input" in node.name()), None
    )
    named_output_node = next(
        (node for node in nodes if "Output" in node.name()), None
    )

    # Nodes that can have inputs, but have none connected
    input_nodes = [
        node for node in nodes
        if node.maxInputs() > 0
        and not node.dependencies(nuke.INPUTS | nuke.HIDDEN_INPUTS)
    ]
    # Nodes that can have outputs, but have none connected
    output_nodes = [
        node for node in nodes
        if node.maxOutputs() > 0
        and not node.dependent(
            nuke.INPUTS | nuke.HIDDEN_INPUTS, forceEvaluate=False
        )
    ]

    input_node = input_nodes[0] if input_nodes else None
    output_node = output_nodes[0] if output_nodes else None

    # With multiple output nodes, prefer the connected input and output
    # node with the longest route
    if len(output_nodes) > 1:
        nodes_set = set(nodes)
        longest_route_length = -1
        for end_node in output_nodes:
            route_lengths = _get_route_lengths(end_node, nodes_set)
            for start_node in input_nodes:
                route_length = route_lengths.get(start_node, -1)
                if route_length > longest_route_length:
                    longest_route_length = route_length
                    input_node = start_node
                    output_node = end_node

    if named_input_node is not None:
        input_node = named_input_node
    if named_output_node is not None:
        output_node = named_output_node

    if input_node is None:
        log.debug("No Input found")
    if output_node is None:
        log.debug("No Output found")

    return input_node, output_node


def get_extreme_positions(nodes):
    """Get the 4 numbers that represent the box of a group of nodes."""

    if not nodes:
        raise ValueError("there is no nodes in the list")

    nodes_xpos = [n.xpos() for n in nodes] + \
        [n.xpos() + n.screenWidth() for n in nodes]

    nodes_ypos = [n.ypos() for n in nodes] + \
        [n.ypos() + n.screenHeight() for n in nodes]

    min_x, min_y = (min(nodes_xpos), min(nodes_ypos))
    max_x, max_y = (max(nodes_xpos), max(nodes_ypos))
    return min_x, min_y, max_x, max_y


def refresh_node(node):
    """Correct a bug caused by the multi-threading of nuke.

    Refresh the node to make sure that it takes the desired attributes.
    """

    x = node.xpos()
    y = node.ypos()
    nuke.autoplaceSnap(node)
    node.setXYpos(x, y)


def refresh_nodes(nodes):
    for node in nodes:
        refresh_node(node)


def get_names_from_nodes(nodes):
    """Get list of nodes names.

    Args:
        nodes(List[nuke.Node]): List of nodes to convert into names.

    Returns:
        List[str]: Name of passed nodes.
    """

    return [
        node.name()
        for node in nodes
    ]


def get_nodes_by_names(names):
    """Get list of nuke nodes based on their names.

    Args:
        names (List[str]): List of node names to be found.

    Returns:
        List[nuke.Node]: List of nodes found by name.
    """

    return [
        nuke.toNode(name)
        for name in names
    ]


def get_viewer_config_from_string(input_string):
    """Convert string to display and viewer string

    Args:
        input_string (str): string with viewer

    Raises:
        IndexError: if more then one slash in input string
        IndexError: if missing closing bracket

    Returns:
        tuple[str]: display, viewer
    """
    display = None
    viewer = input_string
    # check if () or / or \ in name
    if "/" in viewer:
        split = viewer.split("/")

        # rise if more then one column
        if len(split) > 2:
            raise IndexError((
                "Viewer Input string is not correct. "
                "more then two `/` slashes! {}"
            ).format(input_string))

        viewer = split[1]
        display = split[0]
    elif "(" in viewer:
        pattern = r"([\w\d\s\.\-]+).*[(](.*)[)]"
        result_ = re.findall(pattern, viewer)
        try:
            result_ = result_.pop()
            display = str(result_[1]).rstrip()
            viewer = str(result_[0]).rstrip()
        except IndexError:
            raise IndexError((
                "Viewer Input string is not correct. "
                "Missing bracket! {}"
            ).format(input_string))

    return (display, viewer)


def get_filenames_without_hash(filename, frame_start, frame_end):
    """Get filenames without frame hash
        i.e. "renderCompositingMain.baking.0001.exr"

    Args:
        filename (str): filename with frame hash
        frame_start (str): start of the frame
        frame_end (str): end of the frame

    Returns:
        list: filename per frame of the sequence
    """
    filenames = []
    for frame in range(int(frame_start), (int(frame_end) + 1)):
        if "#" in filename:
            # use regex to convert #### to {:0>4}
            def replace(match):
                return "{{:0>{}}}".format(len(match.group()))
            filename_without_hashes = re.sub("#+", replace, filename)
            new_filename = filename_without_hashes.format(frame)
            filenames.append(new_filename)
    return filenames


def create_camera_node_by_version():
    """Function to create the camera with the latest node class

    For Nuke version 14.0 or later, the Camera4 camera node class
        would be used. We've dropped support folder older Nuke versions.

    Returns:
        Node: camera node
    """
    return nuke.createNode("Camera4")

def link_knobs(knobs, node, group_node):
    """Link knobs from inside `group_node`"""

    missing_knobs = []
    for knob in knobs:
        if knob in group_node.knobs():
            continue

        if knob not in node.knobs().keys():
            missing_knobs.append(knob)

        link = nuke.Link_Knob("")
        link.makeLink(node.name(), knob)
        link.setName(knob)
        link.setFlag(0x1000)
        group_node.addKnob(link)

    if missing_knobs:
        raise ValueError(
            "Write node exposed knobs missing:\n\n{}\n\nPlease review"
            " project settings.".format("\n".join(missing_knobs))
        )
