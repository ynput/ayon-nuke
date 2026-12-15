"""Benchmark the load API against the legacy loaders in Nuke.

Loads, lists, updates and removes 'LoadClip' containers of a published
image sequence with:
- legacy: 'LoadClip' of a git ref (default 'origin/develop'), called the
    way the loader tool and scene inventory of ayon-core develop do.
- new: the 'LoadClip' load plugin of this checkout via 'LoadContext'.

Uses the server: both sides query what their loader queries (settings,
latest versions), the representation contexts are queried once before the
"loader only" steps. Server requests are counted per step, multiply them
by the latency of a remote server to compare.

WARNING: Clears the current script.

Run in Nuke's terminal mode, with the ayon-core client of the load API
branch and its python dependencies. Pass numbers as '--option=<value>',
Nuke takes a number argument at the end as the frame range:

    Nuke -t tests/nuke/benchmark_load_api.py
        --ayon-core <ayon-core>/client
        --site-packages <ayon-core>/.venv/Lib/site-packages
        --project <project name> --folder <folder path>
        --product <product name> --representation=exr
        --load-version=1 --update-version=2 --count=100

Needs AYON_SERVER_URL, AYON_API_KEY and AYON_BUNDLE_NAME (a bundle with
Nuke settings) in the environment.
"""
import argparse
import os
import subprocess
import sys
import tempfile
import time

import nuke

REPO_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..")
)
LEGACY_LOADER = "client/ayon_nuke/plugins/load/load_clip.py"


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--ayon-core", required=True)
    parser.add_argument("--site-packages", required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--folder", required=True)
    parser.add_argument("--product", required=True)
    parser.add_argument("--representation", default="exr")
    parser.add_argument("--load-version", type=int, required=True)
    parser.add_argument("--update-version", type=int, required=True)
    parser.add_argument("--count", type=int, default=100)
    parser.add_argument("--legacy-ref", default="origin/develop")
    return parser.parse_args(sys.argv[1:])


class Timings:
    def __init__(self):
        self.rows = []
        self.requests = 0

    def count_requests(self):
        import requests

        request = requests.Session.request

        def counted(session, *args, **kwargs):
            self.requests += 1
            return request(session, *args, **kwargs)

        requests.Session.request = counted

    def measure(self, label, func):
        requests_before = self.requests
        start = time.perf_counter()
        result = func()
        seconds = time.perf_counter() - start
        requests_ = self.requests - requests_before
        self.rows.append((label, seconds, requests_))
        print(f"{label}: {seconds:.3f}s, {requests_} requests", flush=True)
        return result


def write_legacy_loader(directory, ref):
    content = subprocess.check_output(
        ["git", "-C", REPO_ROOT, "show", f"{ref}:{LEGACY_LOADER}"]
    )
    with open(os.path.join(directory, "load_clip.py"), "wb") as stream:
        stream.write(content)


def get_representation_id(args, version):
    import ayon_api

    folder = ayon_api.get_folder_by_path(
        args.project, args.folder, fields={"id"}
    )
    product = ayon_api.get_product_by_name(
        args.project, args.product, folder["id"], fields={"id"}
    )
    version_entity = ayon_api.get_version_by_name(
        args.project, version, product["id"], fields={"id"}
    )
    return ayon_api.get_representation_by_name(
        args.project, args.representation, version_entity["id"],
        fields={"id"},
    )["id"]


def count_read_nodes():
    return len(nuke.allNodes(filter="Read"))


def main():
    args = parse_args()
    sys.path.insert(0, args.ayon_core)
    sys.path.insert(
        0, os.path.join(args.ayon_core, "ayon_core", "vendor", "python")
    )
    sys.path.insert(0, os.path.join(REPO_ROOT, "client"))
    sys.path.append(args.site_packages)
    os.environ["AYON_PROJECT_NAME"] = args.project
    os.environ["AYON_HOST_NAME"] = "nuke"

    from ayon_core.pipeline import (
        deregister_loader_plugin_path,
        register_host,
        register_loader_plugin_path,
    )
    from ayon_core.pipeline.load import (
        LoadContext,
        LoadItem,
        discover_loader_plugins,
        load_with_repre_context,
        register_load_plugin_path,
        remove_container,
        update_container,
    )
    from ayon_core.pipeline.load.plugins import LegacyLoadPlugin
    from ayon_core.settings import get_project_settings
    from ayon_nuke.api import NukeHost
    from ayon_nuke.api.pipeline import LOAD_PATH

    timings = Timings()
    timings.count_requests()
    count = args.count
    version_a, version_b = args.load_version, args.update_version

    host = NukeHost()
    register_host(host)
    register_load_plugin_path(LOAD_PATH)

    tmpdir = tempfile.mkdtemp(prefix="ayon_load_bench_")
    write_legacy_loader(tmpdir, args.legacy_ref)
    # Warm up, so neither side pays for the first settings request
    get_project_settings(args.project)

    repre_a = get_representation_id(args, version_a)
    repre_b = get_representation_id(args, version_b)
    contexts = LoadContext(host).get_representation_contexts(
        [repre_a, repre_b]
    )
    context_a, context_b = contexts[repre_a], contexts[repre_b]

    def legacy_records():
        # The node is what develop's `parse_container` added to the records
        return [
            dict(record, node=nuke.toNode(record["objectName"]))
            for record in host.get_containers()
        ]

    # --- Legacy loader, as ayon-core develop calls it
    register_loader_plugin_path(tmpdir)
    timings.measure("legacy discovery (once)", discover_loader_plugins)
    legacy_cls = next(
        plugin for plugin in discover_loader_plugins()
        if plugin.__name__ == "LoadClip"
    )
    # Warm up, so neither side pays for first imports and lookups
    nuke.scriptClear()
    load_with_repre_context(legacy_cls, context_a.to_legacy_dict())
    for record in legacy_records():
        legacy_cls().remove(record)

    timings.measure(
        f"legacy load {count}",
        lambda: [
            load_with_repre_context(legacy_cls, context_a.to_legacy_dict())
            for _ in range(count)
        ],
    )
    assert count_read_nodes() == count
    records = timings.measure(
        f"list {count} (host.get_containers)",
        lambda: list(host.get_containers()),
    )
    assert len(records) == count
    records = legacy_records()
    timings.measure(
        f"legacy update {count} (loader only)",
        lambda: [
            legacy_cls().update(record, context_b.to_legacy_dict())
            for record in records
        ],
    )
    records = legacy_records()
    timings.measure(
        f"legacy update {count} (update_container, as scene inventory)",
        lambda: [
            update_container(record, version_a) for record in records
        ],
    )
    records = legacy_records()
    timings.measure(
        f"legacy remove {count} (loader only)",
        lambda: [legacy_cls().remove(record) for record in records],
    )
    assert count_read_nodes() == 0

    for _ in range(count):
        load_with_repre_context(legacy_cls, context_a.to_legacy_dict())
    records = legacy_records()
    timings.measure(
        f"legacy remove {count} (remove_container, as scene inventory)",
        lambda: [remove_container(record) for record in records],
    )
    assert count_read_nodes() == 0
    deregister_loader_plugin_path(tmpdir)

    # --- New load plugin through LoadContext
    nuke.scriptClear()
    load_context = LoadContext(host)
    timings.measure("new discovery (once)", load_context.get_plugins)
    plugin = load_context.get_plugin("LoadClip")
    assert not isinstance(plugin, LegacyLoadPlugin), plugin
    # Warm up, so neither side pays for first imports and lookups
    load_context.remove_containers(
        load_context.load_representations("LoadClip", [context_a]).containers
    )

    result = timings.measure(
        f"new load {count}",
        lambda: load_context.load_representations(
            "LoadClip", [LoadItem(context_a) for _ in range(count)]
        ),
    )
    assert result.success, result.errors[0].traceback
    assert count_read_nodes() == count

    def collect():
        load_context.reset_containers()
        return list(load_context.get_containers().values())

    containers = timings.measure(
        f"new list {count} (LoadContext)", collect
    )
    assert len(containers) == count
    result = timings.measure(
        f"new update {count} (loader only)",
        lambda: load_context.change_representations(
            [(container, context_b) for container in containers]
        ),
    )
    assert result.success, result.errors[0].traceback
    containers = collect()
    result = timings.measure(
        f"new update {count} (update_containers, with entity queries)",
        lambda: load_context.update_containers(containers, version_a),
    )
    assert result.success, result.errors[0].traceback
    containers = collect()
    result = timings.measure(
        f"new remove {count} (LoadContext)",
        lambda: load_context.remove_containers(containers),
    )
    assert result.success, result.errors[0].traceback
    assert count_read_nodes() == 0

    print()
    print(
        f"Nuke {nuke.NUKE_VERSION_STRING}, {count} Load Clip containers of"
        f" {args.product} v{version_a} -> v{version_b}"
        f" ({args.representation})"
    )
    for label, seconds, requests_ in timings.rows:
        per_item = seconds / count * 1000
        print(
            f"  {seconds:8.3f}s  {per_item:7.2f} ms/item"
            f"  {requests_:5d} requests  {label}"
        )
    sys.stdout.flush()


if __name__ == "__main__":
    main()
