"""Render On Farm publishes only the pressed write instance.

`CollectRenderOnFarm` must take the workfile instance and the other write
instances out of the publish. A mandatory workfile instance stays active in
the create context, so the collector is what keeps it from publishing a new
workfile version on every click.
"""

import nuke
import pyblish.api
import pyblish.util

from ayon_nuke.plugins.publish.collect_headless_farm import (
    CollectRenderOnFarm,
)


class _RecordProcessed(pyblish.api.InstancePlugin):
    order = pyblish.api.ExtractorOrder
    families = ["*"]
    processed = []

    def process(self, instance):
        self.processed.append(instance.name)


def _add_instance(context, name, product_base_type, node=None):
    instance = context.create_instance(name)
    instance.data.update({
        "productBaseType": product_base_type,
        "family": product_base_type,
        "families": [],
        "transientData": {"node": node},
    })
    return instance


def test_only_pressed_write_instance_is_published():
    pressed = nuke.createNode("Write", inpanel=False)
    other = nuke.createNode("Write", inpanel=False)

    context = pyblish.api.Context()
    context.data["render_on_farm"] = True
    context.data["node_name"] = pressed.name()
    _add_instance(context, "workfileMain", "workfile")
    _add_instance(context, "renderPressed", "render", pressed)
    _add_instance(context, "renderOther", "render", other)

    _RecordProcessed.processed = []
    pyblish.util.publish(
        context, plugins=[CollectRenderOnFarm, _RecordProcessed]
    )

    assert _RecordProcessed.processed == ["renderPressed"]
    assert context.data["increment_script_version"] is False
