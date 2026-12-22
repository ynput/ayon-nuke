import nuke

import os
import importlib
from collections import OrderedDict, defaultdict

import pyblish.api
from qtpy import QtCore

from ayon_core.host import (
    ApplicationInformation,
    ContextChangeData,
    HostBase,
    IWorkfileHost,
    ILoadHost,
    IPublishHost
)

from ayon_core.host.interfaces import SaveWorkfileContext

from ayon_core.lib import Logger, emit_event
from ayon_core.pipeline import (
    register_loader_plugin_path,
    register_creator_plugin_path,
    register_inventory_action_path,
    register_workfile_build_plugin_path,
    AYON_INSTANCE_ID,
    AYON_CONTAINER_ID,
    get_current_folder_path,
    get_current_task_name,
)
from ayon_core.pipeline.workfile import BuildWorkfile
# TODO: Import directly once 'package.py' requires an ayon-core version
#   with task in-use notification (ynput/ayon-core#2160). Until then the
#   addon also works with older ayon-core versions.
try:
    from ayon_core.host import ITaskInUseHost
    from ayon_core.pipeline.workfile.task_usage import (
        install_task_usage_tracker,
    )
    HAS_TASK_IN_USE = True
except ImportError:
    class ITaskInUseHost:
        """Interface is not available in older ayon-core versions."""

    HAS_TASK_IN_USE = False

from ayon_nuke import NUKE_ROOT_DIR

# Function 'get_current_project_settings' was moved in ayon-core 1.5.1
try:
    from ayon_core.pipeline.context_tools import get_current_project_settings
except ImportError:
    from ayon_core.settings import get_current_project_settings

# Function 'save_next_version' was introduced in ayon-core 1.5.0
try:
    from ayon_core.pipeline.workfile import save_next_version
except ImportError:
    from ayon_core.pipeline.context_tools import (
        version_up_current_workfile as save_next_version
    )

from .lib import (
    Context,
    ROOT_DATA_KNOB,
    INSTANCE_DATA_KNOB,
    CONTAINER_DATA_KNOB,
    get_main_window,
    WorkfileSettings,
    launch_workfiles_app,
    check_inventory_versions,
    get_legacy_knob_id,
    read_legacy_knob_data,
    remove_legacy_knob_data,
    _write_legacy_knob_data,
    prompt_reset_context,
    dirmap_file_name_filter,
    add_scripts_menu,
    add_scripts_gizmo,
    get_node_data,
    set_node_data,
    get_instance_data,
    MENU_LABEL,
)
from .workfile_template_builder import (
    build_workfile_template,
    create_placeholder,
    update_placeholder,
    open_template,
    trigger_on_new_file,
)
from .workio import (
    open_file,
    save_file,
    file_extensions,
    has_unsaved_changes,
    current_file
)
from .constants import ASSIST
from . import push_to_project

log = Logger.get_logger(__name__)

PLUGINS_DIR = os.path.join(NUKE_ROOT_DIR, "plugins")
PUBLISH_PATH = os.path.join(PLUGINS_DIR, "publish")
LOAD_PATH = os.path.join(PLUGINS_DIR, "load")
CREATE_PATH = os.path.join(PLUGINS_DIR, "create")
INVENTORY_PATH = os.path.join(PLUGINS_DIR, "inventory")
WORKFILE_BUILD_PATH = os.path.join(PLUGINS_DIR, "workfile_build")

# registering pyblish gui regarding settings in presets
if os.getenv("PYBLISH_GUI", None):
    pyblish.api.register_gui(os.getenv("PYBLISH_GUI", None))


class NukeHost(
    HostBase, IWorkfileHost, ILoadHost, IPublishHost, ITaskInUseHost
):
    name = "nuke"
    about_to_save = False

    def get_app_information(self):
        return ApplicationInformation(
            app_name="Nuke",
            app_version=nuke.NUKE_VERSION_STRING,
        )

    def open_workfile(self, filepath):
        return open_file(filepath)

    def save_workfile(self, filepath=None):
        return save_file(filepath)

    def get_current_workfile(self):
        return current_file()

    def workfile_has_unsaved_changes(self):
        return has_unsaved_changes()

    def get_workfile_extensions(self):
        return file_extensions()

    def get_containers(self):
        return ls()

    def install(self):
        """Installing all requirements for Nuke host"""

        pyblish.api.register_host("nuke")

        self.log.info("Registering Nuke plug-ins..")
        pyblish.api.register_plugin_path(PUBLISH_PATH)
        register_loader_plugin_path(LOAD_PATH)
        register_creator_plugin_path(CREATE_PATH)
        register_inventory_action_path(INVENTORY_PATH)
        register_workfile_build_plugin_path(WORKFILE_BUILD_PATH)

    def setup_ui_callbacks_and_menu(self):
        """Setup AYON menus."""
        if not nuke.GUI:
            raise RuntimeError("Cannot set up in non-GUI mode.")

        project_settings = get_current_project_settings()
        add_nuke_callbacks(project_settings)

        _install_menu(project_settings)

        add_scripts_menu()
        add_scripts_gizmo()

        if HAS_TASK_IN_USE:
            install_task_usage_tracker(self)

        launch_workfiles_app()

    def get_context_data(self):
        root_node = nuke.root()
        return get_node_data(root_node, ROOT_DATA_KNOB)

    def update_context_data(self, data, changes):
        root_node = nuke.root()
        # Overwrite what was stored so that keys which are not in the
        # context data anymore, like legacy keys, are not preserved.
        set_node_data(root_node, ROOT_DATA_KNOB, data, overwrite=True)

    def _before_workfile_save(
        self, save_workfile_context: SaveWorkfileContext
    ) -> None:
        """Before workfile is saved.

        This method is called before the workfile is saved in the host.

        Args:
            save_workfile_context (SaveWorkfileContext): Workfile path with
                target folder and task context.

        """
        super()._before_workfile_save(save_workfile_context)
        self.about_to_save = True

    def _after_workfile_save(
        self, save_workfile_context: SaveWorkfileContext
    ) -> None:
        """After workfile is saved.

        This method is called after the workfile is saved in the host.

        Args:
            save_workfile_context (SaveWorkfileContext): Workfile path with
                target folder and task context.

        """
        super()._after_workfile_save(save_workfile_context)
        self.about_to_save = False

    def _after_context_change(self, context_change_data: ContextChangeData):
        """After context is changed.

        This method is called after the context is changed.

        Args:
            context_change_data (ContextChangeData): Object with information
                about context change.

        """
        super()._after_context_change(context_change_data)

        if not nuke.GUI:
            return

        change_context_label()

        if self.about_to_save:
            # Let's prompt the user to update the context settings or not
            prompt_reset_context()


def add_nuke_callbacks(project_settings: dict = None):
    """Adding all available nuke callbacks"""
    if project_settings is None:
        project_settings = get_current_project_settings()

    nuke_settings = project_settings["nuke"]

    nuke.addOnCreate(on_root_create, nodeClass="Root")
    QtCore.QCoreApplication.instance().aboutToQuit.connect(_on_about_to_quit)

    nuke.addOnScriptLoad(on_script_load)
    nuke.addOnScriptLoad(emit_event, args=("open",))

    # set checker for last versions on loaded containers
    nuke.addOnScriptSave(check_inventory_versions)
    nuke.addOnScriptSave(emit_event, args=("save",))

    if nuke_settings["dirmap"]["enabled"]:
        log.info("Added Nuke's dir-mapping callback ...")
        # Add dirmap for file paths.
        nuke.addFilenameFilter(dirmap_file_name_filter)

    log.info("Added Nuke callbacks ...")


_quitting = False
_startup_root_handled = False


def _on_about_to_quit() -> None:
    global _quitting
    _quitting = True


def on_root_create() -> None:
    """Callback function for on root node create.

    The logic is deferred until Nuke finished creating the root, because
    Nuke 17.1v3 applies the Root format defaults to the startup script only
    after the Root onCreate callbacks ran, overriding what was set there.

    Nuke also creates new roots while quitting. The deferred call can still
    run after `aboutToQuit` then, so it does nothing once Nuke quits.

    Only the script a Nuke process starts with gets the workfile template.
    File > New Comp starts a new Nuke process, but File > Close Comp creates
    a new root in the same process: that script gets the template only with
    `on_script_create/build_template_on_close_comp`, as a new file.
    """
    QtCore.QTimer.singleShot(0, _on_root_create)


def _on_root_create() -> None:
    global _startup_root_handled
    if _quitting:
        return

    is_startup_root = not _startup_root_handled
    _startup_root_handled = True

    # adding favorites to file browser
    WorkfileSettings.set_favorites()

    # Root created callback is also triggered on scene load because that also
    # creates a new root node. So we check if current file is None to run
    # logic that we only want to apply on new scene creation.
    if current_file() is None:
        was_modified = nuke.root().modified()
        workfile_settings = WorkfileSettings()
        on_script_create_settings = (
            workfile_settings.project_settings
            ["nuke"]
            ["workfile_callbacks"]
            ["on_script_create"]
        )

        if on_script_create_settings["set_resolution"]:
            workfile_settings.reset_resolution()

        if on_script_create_settings["set_frame_range"]:
            workfile_settings.reset_frame_range_handles()

        if on_script_create_settings["set_colorspace"]:
            workfile_settings.set_colorspace()

        if is_startup_root:
            start_workfile_template_builder()
        elif on_script_create_settings["build_template_on_close_comp"]:
            trigger_on_new_file()

        # The template builder may have saved a first workfile version
        if not was_modified and current_file() is None:
            nuke.root().setModified(False)

    elif is_startup_root:
        # Started with a workfile: New Comp should build as a new file.
        os.environ["AYON_NUKE_INITIALIZED"] = "True"


def start_workfile_template_builder() -> None:
    """Trigger workfile template builder when a new file is created."""
    from .workfile_template_builder import (
        trigger_on_app_launch,
        trigger_on_new_file,
    )
    if not os.getenv("AYON_NUKE_INITIALIZED"):
        log.info("Triggering workfile template builder on application launch.")
        trigger_on_app_launch()
        # File > New Comp starts a new Nuke process, which inherits this
        # marker and so builds the template as a new file.
        os.environ["AYON_NUKE_INITIALIZED"] = "True"
    else:
        log.info("Triggering workfile template builder on new file.")
        trigger_on_new_file()


def on_script_load() -> None:
    """Callback function for on script load."""
    log.info("On script load...")
    # fix ffmpeg settings on script
    if nuke.env["LINUX"]:
        nuke.tcl('load ffmpegReader')
        nuke.tcl('load ffmpegWriter')
    else:
        nuke.tcl('load movReader')
        nuke.tcl('load movWriter')

    # set apply all workfile settings on script load and save
    workfile_settings = WorkfileSettings()
    on_script_load_settings = (
        workfile_settings.project_settings
        ["nuke"]
        ["workfile_callbacks"]
        ["on_script_open"]
    )

    if on_script_load_settings["set_resolution"]:
        workfile_settings.reset_resolution()

    if on_script_load_settings["set_frame_range"]:
        workfile_settings.reset_frame_range_handles()

    if on_script_load_settings["set_colorspace"]:
        workfile_settings.set_colorspace()

    # set checker for last versions on loaded containers
    check_inventory_versions(show_popup=True)


def reload_config():
    """Attempt to reload pipeline at run-time.

    CAUTION: This is primarily for development and debugging purposes.

    """

    for module in (
        "ayon_nuke.api.actions",
        "ayon_nuke.api.menu",
        "ayon_nuke.api.plugin",
        "ayon_nuke.api.lib",
    ):
        log.info("Reloading module: {}...".format(module))

        module = importlib.import_module(module)

        try:
            importlib.reload(module)
        except AttributeError as e:
            from importlib import reload
            log.warning("Cannot reload module: {}".format(e))
            reload(module)


def get_context_label():
    return "{0}, {1}".format(
        get_current_folder_path(),
        get_current_task_name()
    )


def _install_menu(project_settings: dict):
    """Install AYON menu into Nuke's main menu bar."""
    # local imports, modules not available in non-GUI mode
    from ayon_core.tools.utils import host_tools

    # uninstall original AYON menu
    main_window = get_main_window()
    menubar = nuke.menu("Nuke")
    menu = menubar.addMenu(MENU_LABEL)

    if not ASSIST:
        label = get_context_label()
        context_action_item = menu.addCommand("Context")
        context_action_item.setEnabled(False)

        Context.context_action_item = context_action_item

        context_action = context_action_item.action()
        context_action.setText(label)

        # add separator after context label
        menu.addSeparator()

    if project_settings["core"]["tools"]["ayon_menu"].get(
            "version_up_current_workfile"):
        # To allow overriding the default version up shortcut we directly
        # set the shortcut, because applying the shortcut later in
        # add_shortcuts_from_presets would not override an existing one.
        shortcut_str: str = project_settings["nuke"]["general"].get(
            "menu", {}
        ).get("version_up_workfile", "")
        menu.addCommand(
            "Version Up Workfile",
            lambda: save_next_version(),
            shortcut_str
        )

    def _show_workfiles():
        # Make sure parent is not set
        # - this makes Workfiles tool as separated window which
        #   avoid issues with reopening
        # - it is possible to explicitly change on top flag of the tool
        host_tools.show_workfiles(parent=None, on_top=False)

    menu.addCommand(
        "Work Files...",
        _show_workfiles
    )

    menu.addSeparator()
    if not ASSIST:
        # only add parent if nuke version is 14 or higher
        # known issue with no solution yet
        menu.addCommand(
            "Create...",
            lambda: host_tools.show_publisher(
                parent=main_window,
                tab="create"
            )
        )
        # only add parent if nuke version is 14 or higher
        # known issue with no solution yet
        menu.addCommand(
            "Publish...",
            lambda: host_tools.show_publisher(
                parent=main_window,
                tab="publish"
            )
        )

    menu.addCommand(
        "Load...",
        lambda: host_tools.show_loader(
            parent=main_window,
            use_context=True
        )
    )
    menu.addCommand(
        "Manage...",
        lambda: host_tools.show_scene_inventory(parent=main_window)
    )
    menu.addSeparator()
    menu.addCommand(
        "Set Resolution",
        lambda: WorkfileSettings().reset_resolution()
    )
    menu.addCommand(
        "Set Frame Range",
        lambda: WorkfileSettings().reset_frame_range_handles()
    )
    menu.addCommand(
        "Set Colorspace",
        lambda: WorkfileSettings().set_colorspace()
    )
    menu.addCommand(
        "Apply All Settings",
        lambda: WorkfileSettings().set_context_settings()
    )

    menu.addSeparator()
    menu.addCommand(
        "Build Workfile",
        lambda: BuildWorkfile().process()
    )

    menu_template = menu.addMenu("Template Builder")
    menu_template.addCommand(
        "Build Workfile from template",
        lambda: build_workfile_template()
    )

    if not ASSIST:
        menu_template.addSeparator()
        menu_template.addCommand(
            "Open template",
            lambda: open_template()
        )
        menu_template.addCommand(
            "Create Place Holder",
            lambda: create_placeholder()
        )
        menu_template.addCommand(
            "Update Place Holder",
            lambda: update_placeholder()
        )

    menu.addCommand(
        "Push to Project",
        lambda: push_to_project.main()
    )

    menu.addSeparator()
    menu.addCommand(
        "Experimental tools...",
        lambda: host_tools.show_experimental_tools_dialog(parent=main_window)
    )
    menu.addSeparator()
    # add reload pipeline only in debug mode
    if bool(os.getenv("NUKE_DEBUG")):
        menu.addSeparator()
        menu.addCommand("Reload Pipeline", reload_config)

    # adding shortcuts
    add_shortcuts_from_presets(project_settings)


def change_context_label():
    if ASSIST:
        return

    context_action_item = Context.context_action_item
    if context_action_item is None:
        return
    context_action = context_action_item.action()

    old_label = context_action.text()
    new_label = get_context_label()

    context_action.setText(new_label)

    log.info("Task label changed from `{}` to `{}`".format(
        old_label, new_label))


def add_shortcuts_from_presets(project_settings: dict):
    menubar = nuke.menu("Nuke")
    nuke_presets = project_settings["nuke"]["general"]

    menu_shortctuts = nuke_presets.get("menu", {})
    if menu_shortctuts:
        menu_label_mapping = {
            "create": "Create...",
            "manage": "Manage...",
            "load": "Load...",
            "build_workfile": "Build Workfile",
            "publish": "Publish...",
        }

        menu = menubar.findItem(MENU_LABEL)
        for command_name, shortcut_str in menu_shortctuts.items():
            # Note: workfile version up shortcut is added directly in
            # _install_menu to allow overriding default shortcut.
            if command_name == "version_up_workfile":
                continue

            if not shortcut_str:
                continue

            item_label = menu_label_mapping[command_name]
            menuitem = menu.findItem(item_label)
            if not menuitem:
                continue

            log.info("menu_name `{}` | menu_label `{}`".format(
                command_name, MENU_LABEL
            ))
            log.info("Adding Shortcut `{}` to `{}`".format(
                shortcut_str, command_name
            ))
            menuitem.setShortcut(shortcut_str)


def containerise(node,
                 name,
                 namespace,
                 context,
                 loader=None,
                 data=None):
    """Bundle `node` into an assembly and imprint it with metadata

    Containerisation enables a tracking of version, author and origin
    for loaded assets.

    Arguments:
        node (nuke.Node): Nuke's node object to imprint as container
        name (str): Name of resulting assembly
        namespace (str): Namespace under which to host container
        context (dict): Asset information
        loader (str, optional): Name of node used to produce this container.

    Returns:
        node (nuke.Node): containerised nuke's node object

    """
    data = OrderedDict(
        [
            ("schema", "ayon:container-3.0"),
            ("id", AYON_CONTAINER_ID),
            ("name", name),
            ("namespace", namespace),
            ("loader", str(loader)),
            ("representation", context["representation"]["id"]),
            ("project_name", context["project"]["name"]),
        ],

        **data or dict()
    )

    imprint_container(node, data)

    # set tab to first native
    node.setTab(0)

    return node


def imprint_container(node, data):
    """Imprint container data on the node.

    The container data is still imprinted in the legacy data knobs, with a
    knob for each key, because older releases can only read containers that
    are stored like that. Next releases will store it in the container data
    knob (`CONTAINER_DATA_KNOB`) instead, which is already read.

    A container that already has the container data knob, because the
    script was saved with such a next release, is updated in that knob.
    Otherwise the node would end up with both, of which one is outdated.

    Arguments:
        node (nuke.Node): Nuke's node object to imprint as container
        data (dict): The container data to imprint.

    """
    data = {
        key: value
        for key, value in data.items()
        # Data added by `parse_container` that should not be stored
        if key not in ("node", "objectName")
    }
    # Containers loaded with the legacy container id are converted
    data["id"] = AYON_CONTAINER_ID

    if node.knob(CONTAINER_DATA_KNOB) is not None:
        set_node_data(node, CONTAINER_DATA_KNOB, data, overwrite=True)
        remove_legacy_knob_data(node)
        return

    _write_legacy_knob_data(node, data)


def remove_container_data(node):
    """Remove the imprinted container data from the node.

    Arguments:
        node (nuke.Node): Nuke's node object to remove container data from

    """
    knob = node.knob(CONTAINER_DATA_KNOB)
    if knob is not None:
        node.removeKnob(knob)
    remove_legacy_knob_data(node)

    # Nuke adds a "User" tab for a knob that is not added to a tab, like the
    # container data knob. Do not leave that tab behind if it is empty now.
    last_knob = node.knob(node.numKnobs() - 1)
    if last_knob.Class() == "Tab_Knob" and last_knob.name() == "User":
        node.removeKnob(last_knob)


def parse_container(node):
    """Returns containerised data of a node

    Reads the imprinted data from `containerise`.

    Arguments:
        node (nuke.Node): Nuke's node object to read imprinted data

    Returns:
        dict: The container schema data for this container node.

    """
    data = get_node_data(node, CONTAINER_DATA_KNOB)
    if not data:
        # Backwards compatibility for containers imprinted in legacy data
        # knobs. Skip nodes without a legacy id knob early, because reading
        # all legacy data is expensive to do for each node in the script.
        if get_legacy_knob_id(node) is None:
            return
        data = read_legacy_knob_data(node)

    # If not all required data return the empty container
    required = ["schema", "id", "name",
                "namespace", "loader", "representation"]
    if not all(key in data for key in required):
        return

    # Store the node's name
    data.update({
        "objectName": node.fullName(),
        "node": node,
    })

    return data


def update_container(node, keys=None):
    """Returns node with updateted containder data

    Arguments:
        node (nuke.Node): The node in Nuke to imprint as container,
        keys (dict, optional): data which should be updated

    Returns:
        node (nuke.Node): nuke node with updated container data

    Raises:
        TypeError on given an invalid container node

    """
    keys = keys or dict()

    container = parse_container(node)
    if not container:
        raise TypeError("Not a valid container node.")

    container.update(keys)
    imprint_container(node, container)

    return node


def ls():
    """List available containers.

    This function is used by the Container Manager in Nuke. You'll
    need to implement a for-loop that then *yields* one Container at
    a time.
    """
    for n in nuke.allNodes(recurseGroups=True):
        container = parse_container(n)
        if container:
            yield container


def list_instances(creator_id=None):
    """List all created instances to publish from current workfile.

    Instance data stored by OpenPype is returned as AYON instance data. It
    is only converted on the node once the instance data is stored again.

    Args:
        creator_id (Optional[str]): creator identifier

    Returns:
        (list) of dictionaries matching instances format
    """
    instances_by_order = defaultdict(list)
    product_instances = []
    instance_ids = set()

    for node in nuke.allNodes(recurseGroups=True):

        if node.Class() in ["Viewer", "Dot"]:
            continue

        # skip disabled nodes, some nodes have no disable knob
        disable_knob = node.knob("disable")
        if disable_knob is not None and disable_knob.value():
            continue

        # get data from instance data knob
        instance_data = get_instance_data(node)

        if not instance_data:
            continue

        if instance_data["id"] != AYON_INSTANCE_ID:
            continue

        if creator_id and instance_data["creator_identifier"] != creator_id:
            continue

        instance_id = instance_data.get("instance_id")
        if not instance_id:
            pass
        elif instance_id in instance_ids:
            instance_data.pop("instance_id")
        else:
            instance_ids.add(instance_id)

        # node name could change, so update product name data
        _update_product_name_data(instance_data, node)

        render_order_knob = node.knob("render_order")
        if render_order_knob is None:
            product_instances.append((node, instance_data))
            continue

        order = int(render_order_knob.value())
        instances_by_order[order].append((node, instance_data))

    # Sort instances based on order attribute or product name.
    # TODO: remove in future Publisher enhanced with sorting
    ordered_instances = []
    for key in sorted(instances_by_order.keys()):
        instances_by_product = defaultdict(list)
        for node, data_ in instances_by_order[key]:
            product_name = data_.get("productName")
            instances_by_product[product_name].append((node, data_))
        for subkey in sorted(instances_by_product.keys()):
            ordered_instances.extend(instances_by_product[subkey])

    instances_by_product = defaultdict(list)
    for node, data_ in product_instances:
        product_name = data_.get("productName")
        instances_by_product[product_name].append((node, data_))
    for key in sorted(instances_by_product.keys()):
        ordered_instances.extend(instances_by_product[key])

    return ordered_instances


def _update_product_name_data(instance_data, node):
    """Update product name data in instance data.

    Args:
        instance_data (dict): instance creator data
        node (nuke.Node): nuke node
    """
    # make sure node name is product name
    old_product_name = instance_data.get("productName")
    old_variant = instance_data["variant"]
    product_name_root = old_product_name.replace(old_variant, "")

    new_product_name = node.name()
    new_variant = new_product_name.replace(product_name_root, "")

    instance_data["productName"] = new_product_name
    instance_data["variant"] = new_variant


def remove_instance(instance):
    """Remove instance from current workfile metadata.

    Args:
        instance (CreatedInstance): The instance to remove.
    """
    instance_node = instance.transient_data["node"]
    instance_knob = instance_node.knobs()[INSTANCE_DATA_KNOB]
    instance_node.removeKnob(instance_knob)
    nuke.delete(instance_node)


def select_instance(instance):
    """
        Select instance in Node View

        Args:
            instance (CreatedInstance): The instance to select.
    """
    instance_node = instance.transient_data["node"]
    instance_node["selected"].setValue(True)
