"""AYON's `init.py` does not install the host in Frame Server workers.

NukeX starts its Frame Server workers with the environment of the session,
so each worker ran AYON's `init.py` and its server requests too.
"""

import os
import sys

import pytest

import ayon_core.pipeline
from ayon_nuke import NUKE_ROOT_DIR

INIT_PY = os.path.join(NUKE_ROOT_DIR, "startup", "init.py")
WORKER_SCRIPT = (
    "pythonextensions/site-packages/foundry/frameserver/nuke/"
    "workerapplication.py"
)


def _run_init_py():
    """Run `init.py` like Nuke does, `runpy` would replace `sys.argv[0]`."""
    with open(INIT_PY, encoding="utf-8") as stream:
        code = compile(stream.read(), INIT_PY, "exec")
    exec(code, {"__name__": "__main__", "__file__": INIT_PY})


@pytest.fixture
def installed_hosts(monkeypatch):
    hosts = []
    monkeypatch.setattr(ayon_core.pipeline, "install_host", hosts.append)
    return hosts


@pytest.mark.parametrize(
    "script",
    [
        f"C:/Program Files/Nuke17.1v3/{WORKER_SCRIPT}",
        f"C:\\Program Files\\Nuke17.1v3\\{WORKER_SCRIPT}".replace("/", "\\"),
        f"/usr/local/Nuke17.1v3/{WORKER_SCRIPT}",
    ],
)
def test_frame_server_worker_skips_host_install(
    monkeypatch, installed_hosts, script
):
    monkeypatch.setattr(
        sys, "argv", [script, "--parenturl=tcp://localhost:5598"]
    )

    _run_init_py()

    assert installed_hosts == []


@pytest.mark.parametrize("argv", [[""], ["/studio/render.py"]])
def test_other_processes_install_host(monkeypatch, installed_hosts, argv):
    monkeypatch.setattr(sys, "argv", argv)

    _run_init_py()

    assert [type(host).__name__ for host in installed_hosts] == ["NukeHost"]
