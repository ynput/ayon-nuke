from pydantic import validator
from ayon_server.settings import (
    BaseSettingsModel,
    SettingsField,
    ensure_unique_names,
    task_types_enum
)
from .common import (
    KnobModel,
    ColorspaceConfigurationModel,
    validate_json_dict,
)

#: Characters that would break `str.format` field names, so metadata keys
#: containing them cannot be used in burnin or slate templates. Mirrors the
#: runtime check in the `CollectBurninMetadata` publish plugin.
_INVALID_METADATA_KEY_CHARS = frozenset("{}:[].!")


def nuke_render_publish_types_enum():
    """Return all nuke render families available in creators."""
    return [
        {"value": "render", "label": "Render"},
        {"value": "prerender", "label": "Prerender"},
        {"value": "image", "label": "Image"}
    ]


def nuke_product_base_types_enum():
    """Return all nuke families available in creators."""
    return [
        {"value": "nukenodes", "label": "Nukenodes"},
        {"value": "model", "label": "Model"},
        {"value": "camera", "label": "Camera"},
        {"value": "gizmo", "label": "Gizmo"},
        {"value": "source", "label": "Source"}
    ] + nuke_render_publish_types_enum()


def nuke_export_formats_enum():
    """Return all nuke export format available in creators."""
    return [
        {"value": "abc", "label": "Alembic"},
        {"value": "fbx", "label": "FBX"},
    ]


def _handle_missing_frames_enum():
    return [
        {"value": "0", "label": "Fail on missing"},
        {"value": "1", "label": "Generate blank frame"},
        {"value": "2", "label": "Use checkerboard"},
        {"value": "3", "label": "Use closest existing"},
    ]


class NodeModel(BaseSettingsModel):
    name: str = SettingsField(
        "",
        title="Node name"
    )
    nodeclass: str = SettingsField(
        "",
        title="Node class"
    )
    dependent: str = SettingsField(
        "",
        title="Incoming dependency"
    )
    knobs: list[KnobModel] = SettingsField(
        default_factory=list,
        title="Knobs",
    )

    @validator("knobs")
    def ensure_unique_names(cls, value):
        """Ensure name fields within the lists have unique names."""
        ensure_unique_names(value)
        return value


class CollectSyncWorkfileVersionModel(BaseSettingsModel):
    sync_workfile_version_on_product_base_types: list[str] = SettingsField(
        default_factory=list,
        enum_resolver=nuke_product_base_types_enum,
        title="Product base types"
    )


class CollectBurninMetadataModel(BaseSettingsModel):
    """Expose Nuke metadata stream values as burnin keys.

    Values are read from the metadata entering the instance's Write node
    (e.g. added by an upstream ModifyMetaData node). Use a key in burnin
    templates as `{camera/focal}`. Keys whose values differ per frame are
    exposed as a list with one value per frame (animated burnin), constant
    values are exposed as a single value.
    """
    enabled: bool = SettingsField(True, title="Enabled")
    optional: bool = SettingsField(False, title="Optional")
    active: bool = SettingsField(False, title="Active")
    metadata_keys: list[str] = SettingsField(
        default_factory=list,
        title="Metadata keys",
        description=(
            "Exact metadata keys (e.g. 'camera/focal') or prefixes ending "
            "with '/' (e.g. 'camera/' collects all 'camera/*' keys). Keys "
            "cannot contain any of: { } : [ ] . !"
        ),
    )

    @validator("metadata_keys")
    def validate_metadata_keys(cls, value):
        keys = []
        for key in value:
            key = key.strip()
            if not key:
                raise ValueError("Metadata key must not be empty.")
            invalid_chars = _INVALID_METADATA_KEY_CHARS.intersection(key)
            if invalid_chars:
                raise ValueError(
                    f"Metadata key '{key}' contains one of the invalid "
                    f"characters: {''.join(sorted(invalid_chars))}"
                )
            if key not in keys:
                keys.append(key)
        return keys


class OptionalPluginModel(BaseSettingsModel):
    enabled: bool = SettingsField(True)
    optional: bool = SettingsField(False, title="Optional")
    active: bool = SettingsField(False, title="Active")


class ValidateKnobsModel(BaseSettingsModel):
    enabled: bool = SettingsField(False, title="Enabled")
    knobs: str = SettingsField(
        "{}",
        title="Knobs",
        widget="textarea",
    )

    @validator("knobs")
    def validate_json(cls, value):
        return validate_json_dict(value)


class ExtractReviewDataModel(BaseSettingsModel):
    """Add a raw reviewable representation from the output of a write node.

    This can be useful when you don't want to use e.g. Extract Review
    Intermediates with baking streams but are already writing ready for
    review images that don't need custom baking.
    """
    enabled: bool = SettingsField(False, title="Enabled")


class BakingStreamFilterModel(BaseSettingsModel):
    task_types: list[str] = SettingsField(
        default_factory=list,
        title="Task types",
        enum_resolver=task_types_enum
    )
    product_base_types: list[str] = SettingsField(
        default_factory=list,
        enum_resolver=nuke_render_publish_types_enum,
        title="Sync workfile versions for product base types."
    )
    product_names: list[str] = SettingsField(
        default_factory=list, title="Product names")


class ReformatNodesRepositionNodes(BaseSettingsModel):
    node_class: str = SettingsField("", title="Node class")
    knobs: list[KnobModel] = SettingsField(
        default_factory=list,
        title="Node knobs")


class ReformatNodesConfigModel(BaseSettingsModel):
    """Only reposition nodes supported.

    You can add multiple reformat nodes and set their knobs.
    Order of reformat nodes is important. First reformat node will
    be applied first and last reformat node will be applied last.
    """
    enabled: bool = SettingsField(False)
    reposition_nodes: list[ReformatNodesRepositionNodes] = SettingsField(
        default_factory=list,
        title="Reposition knobs"
    )


class WriteKnobsModel(BaseSettingsModel):
    file_type: str = SettingsField(default="mov", title="File type")
    custom: list[KnobModel] = SettingsField(
        title="Additional Knobs",
        default_factory=lambda: [
            KnobModel(
                type="text",
                name="mov64_codec",
                text="ap4h",
            ),
            KnobModel(
                type="boolean",
                name="mov64_write_timecode",
                boolean=True,
            )
        ]
    )


class IntermediateOutputModel(BaseSettingsModel):
    name: str = SettingsField("", title="Output name")
    publish: bool = SettingsField(
        False,
        title="Publish"
    )
    filter: BakingStreamFilterModel = SettingsField(
        title="Filter", default_factory=BakingStreamFilterModel)
    read_raw: bool = SettingsField(
        False,
        title="Input read node RAW switch"
    )
    write_knobs: WriteKnobsModel = SettingsField(
        default_factory=WriteKnobsModel,
        title="Write Knobs",
        description=(
            "Configure knobs on the output write node"
        )
    )
    bake_viewer_process: bool = SettingsField(
        True,
        title="Bake viewer process",
        section="Baking target",
    )
    colorspace_override: ColorspaceConfigurationModel = SettingsField(
        title="Target baking colorspace override",
        description="Override Baking target with colorspace or display/view",
        default_factory=ColorspaceConfigurationModel
    )
    bake_viewer_input_process: bool = SettingsField(
        True,
        title="Bake viewer input process node (LUT)",
        section="Baking additional",
    )
    reformat_nodes_config: ReformatNodesConfigModel = SettingsField(
        default_factory=ReformatNodesConfigModel,
        title="Reformat Nodes")

    add_custom_tags: list[str] = SettingsField(
        title="Custom tags",
        default_factory=list,
        section="Representation definition",
    )

    fill_missing_frames:str = SettingsField(
        title="Handle missing frames",
        default="0",
        description="What to do about missing frames from entity frame range."
                    "Used for filling gaps for Custom Frames",
        enum_resolver=_handle_missing_frames_enum,
    )


class ExtractReviewIntermediatesModel(BaseSettingsModel):
    enabled: bool = SettingsField(False, title="Enabled")
    viewer_lut_raw: bool = SettingsField(False, title="Viewer lut raw")
    outputs: list[IntermediateOutputModel] = SettingsField(
        default_factory=list,
        title="Baking streams"
    )


class FSubmissionNoteModel(BaseSettingsModel):
    enabled: bool = SettingsField(False, title="enabled")
    template: str = SettingsField("", title="Template")


class FSubmistingForModel(BaseSettingsModel):
    enabled: bool = SettingsField(False, title="enabled")
    template: str = SettingsField("", title="Template")


class FVFXScopeOfWorkModel(BaseSettingsModel):
    enabled: bool = SettingsField(False, title="enabled")
    template: str = SettingsField("", title="Template")


class ExtractCameraFormatModel(BaseSettingsModel):
    export_camera_format: str = SettingsField(
        "abc",
        enum_resolver=nuke_export_formats_enum,
        conditional_enum=True,
        title="Camera export format",
        description="Switch between different camera export formats",
    )


class ExctractSlateFrameParamModel(BaseSettingsModel):
    f_submission_note: FSubmissionNoteModel = SettingsField(
        title="f_submission_note",
        default_factory=FSubmissionNoteModel
    )
    f_submitting_for: FSubmistingForModel = SettingsField(
        title="f_submitting_for",
        default_factory=FSubmistingForModel
    )
    f_vfx_scope_of_work: FVFXScopeOfWorkModel = SettingsField(
        title="f_vfx_scope_of_work",
        default_factory=FVFXScopeOfWorkModel
    )


class ExtractSlateFrameModel(BaseSettingsModel):
    viewer_lut_raw: bool = SettingsField(False, title="Viewer lut raw")
    key_value_mapping: ExctractSlateFrameParamModel = SettingsField(
        title="Key value mapping",
        default_factory=ExctractSlateFrameParamModel
    )


class PublishPluginsModel(BaseSettingsModel):
    CollectSyncWorkfileVersion: CollectSyncWorkfileVersionModel = (
        SettingsField(
            title="Collect Sync Workfile Version",
            default_factory=CollectSyncWorkfileVersionModel,
            section="Collectors",
        )
    )
    CollectBurninMetadata: CollectBurninMetadataModel = SettingsField(
        title="Collect Burnin Metadata",
        default_factory=CollectBurninMetadataModel,
    )
    ValidateCorrectAssetContext: OptionalPluginModel = SettingsField(
        title="Validate Correct Folder Name",
        default_factory=OptionalPluginModel,
        section="Validators"
    )
    ValidateKnobs: ValidateKnobsModel = SettingsField(
        title="Validate Knobs",
        default_factory=ValidateKnobsModel
    )
    ValidateOutputResolution: OptionalPluginModel = SettingsField(
        title="Validate Output Resolution",
        default_factory=OptionalPluginModel
    )
    ValidateExposedKnobs: OptionalPluginModel = SettingsField(
        title="Validate Exposed Knobs",
        default_factory=OptionalPluginModel
    )
    ValidateProxyMode: OptionalPluginModel = SettingsField(
        title="Validate Proxy Mode",
        default_factory=OptionalPluginModel
    )
    ValidateRenderedFrames: OptionalPluginModel = SettingsField(
        title="Validate Rendered Frames",
        default_factory=OptionalPluginModel
    )
    ValidateFrameRange: OptionalPluginModel = SettingsField(
        title="Validate Frame Range",
        default_factory=OptionalPluginModel,
        description=(
            "Validate the Write node of render and prerender instances "
            "renders the frame range including handles of the task (or "
            "folder) the instance publishes to."
        )
    )
    ValidateNukeWriteNode: OptionalPluginModel = SettingsField(
        title="Validate Nuke Write Node",
        default_factory=OptionalPluginModel
    )
    ValidateGizmo: OptionalPluginModel = SettingsField(
        title="Validate Gizmo",
        default_factory=OptionalPluginModel
    )
    ValidateBackdrop: OptionalPluginModel = SettingsField(
        title="Validate Backdrop",
        default_factory=OptionalPluginModel
    )
    ValidateScriptAttributes: OptionalPluginModel = SettingsField(
        title="Validate workfile attributes",
        default_factory=OptionalPluginModel,
        description=(
            "Validates the Nuke script's root settings (frame range, "
            "handles, resolution and fps) match the current task's "
            "attributes. Runs on every publish, regardless of which "
            "products are published."
        )
    )
    ExtractReviewData: ExtractReviewDataModel = SettingsField(
        title="Extract Review Data",
        default_factory=ExtractReviewDataModel
    )

    ExtractReviewIntermediates: ExtractReviewIntermediatesModel = (
        SettingsField(
            title="Extract Review Intermediates",
            default_factory=ExtractReviewIntermediatesModel
        )
    )
    ExtractCameraFormat: ExtractCameraFormatModel = SettingsField(
        title="Extract Camera Format",
        default_factory=ExtractCameraFormatModel
    )
    ExtractSlateFrame: ExtractSlateFrameModel = SettingsField(
        title="Extract Slate Frame",
        default_factory=ExtractSlateFrameModel
    )
    IncrementScriptVersion: OptionalPluginModel = SettingsField(
        title="Increment Workfile Version",
        default_factory=OptionalPluginModel,
        section="Integrators",
        description=(
            "Bumps up version of workfile if there are no errors in previous "
            "plugins."
        )
    )
    IncrementWriteNodePath: OptionalPluginModel = SettingsField(
        title="Increment path in Write node",
        default_factory=OptionalPluginModel,
        section="Integrators",
        description=(
            "Updates version portion of path in Write node with current "
            "workfile version. This allows have versioned intermediate "
            "`renders` subfolders. "
            "It depends on setting `ayon+settings://core/tools/publish/custom_staging_dir_profiles/0`"
        )
    )


DEFAULT_PUBLISH_PLUGIN_SETTINGS = {
    "CollectSyncWorkfileVersion": {
        "sync_workfile_version_on_product_base_types": [
            "nukenodes",
            "camera",
            "gizmo",
            "source",
            "render",
            "write"
        ]
    },
    "CollectBurninMetadata": {
        "enabled": True,
        "optional": False,
        "active": True,
        "metadata_keys": [
            "camera/"
        ]
    },
    "ValidateCorrectAssetContext": {
        "enabled": True,
        "optional": True,
        "active": True
    },
    "ValidateKnobs": {
        "enabled": False,
        "knobs": "\n".join([
            '{',
            '    "render": {',
            '        "review": true',
            '    }',
            '}'
        ])
    },
    "ValidateOutputResolution": {
        "enabled": True,
        "optional": True,
        "active": True
    },
    "ValidateExposedKnobs": {
        "enabled": True,
        "optional": False,  # match how it was before it was made optional
        "active": True
    },
    "ValidateProxyMode": {
        "enabled": True,
        "optional": False,  # match how it was before it was made optional
        "active": True
    },
    "ValidateRenderedFrames": {
        "enabled": True,
        "optional": False,  # match how it was before it was made optional
        "active": True
    },
    "ValidateFrameRange": {
        "enabled": True,
        "optional": True,
        "active": True
    },
    "ValidateNukeWriteNode": {
        "enabled": True,
        "optional": False,  # match how it was before it was made optional
        "active": True
    },
    "ValidateGizmo": {
        "enabled": True,
        "optional": True,
        "active": True
    },
    "ValidateBackdrop": {
        "enabled": True,
        "optional": True,
        "active": True
    },
    "ValidateScriptAttributes": {
        "enabled": True,
        "optional": True,
        "active": True
    },
    "ExtractReviewData": {
        "enabled": False
    },
    "ExtractReviewIntermediates": {
        "enabled": True,
        "viewer_lut_raw": False,
        "outputs": [
            {
                "name": "baking",
                "publish": False,
                "filter": {
                    "task_types": [],
                    "product_base_types": [],
                    "product_names": []
                },
                "read_raw": False,
                "colorspace_override": {
                    "enabled": False,
                    "type": "colorspace",
                    "colorspace": "",
                    "display_view": {
                        "display": "",
                        "view": ""
                    }
                },
                "bake_viewer_process": True,
                "bake_viewer_input_process": True,
                "reformat_nodes_config": {
                    "enabled": False,
                    "reposition_nodes": [
                        {
                            "node_class": "Reformat",
                            "knobs": [
                                {
                                    "type": "text",
                                    "name": "type",
                                    "text": "to format"
                                },
                                {
                                    "type": "text",
                                    "name": "format",
                                    "text": "HD_1080"
                                },
                                {
                                    "type": "text",
                                    "name": "filter",
                                    "text": "Lanczos6"
                                },
                                {
                                    "type": "boolean",
                                    "name": "black_outside",
                                    "boolean": True
                                },
                                {
                                    "type": "boolean",
                                    "name": "pbb",
                                    "boolean": False
                                }
                            ]
                        }
                    ]
                },
                "write_knobs": {
                    "file_type": "mov",
                    "custom": [
                        {
                            "type": "text",
                            "name": "mov64_codec",
                            "text": "ap4h",
                        },
                        {
                            "type": "boolean",
                            "name": "mov64_write_timecode",
                            "boolean": True,
                        },
                    ],
                },
                "add_custom_tags": [],
                "fill_missing_frames": "0"
            }
        ]
    },
    "ExtractCameraFormat": {
        "export_camera_format": "abc",
    },
    "ExtractSlateFrame": {
        "viewer_lut_raw": False,
        "key_value_mapping": {
            "f_submission_note": {
                "enabled": True,
                "template": "{comment}"
            },
            "f_submitting_for": {
                "enabled": True,
                "template": "{intent[value]}"
            },
            "f_vfx_scope_of_work": {
                "enabled": False,
                "template": ""
            }
        }
    },
    "IncrementScriptVersion": {
        "enabled": True,
        "optional": True,
        "active": True
    },
    "IncrementWriteNodePath": {
        "enabled": False,
        "optional": True,
        "active": True
    }
}
