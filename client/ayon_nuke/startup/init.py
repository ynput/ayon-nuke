import sys


def _is_frame_server_worker() -> bool:
    """Return whether this Nuke process is a Frame Server render worker.

    Nuke starts its Frame Server workers with Foundry's worker script. They
    only render frames for the GUI session, so they do not need the host.
    Nuke has no flag for these processes: it finds them by this script name
    too, in `promptFrameServerKill` of its
    `pythonextensions/site-packages/hiero/ui/nuke_bridge/FnNsFrameServer.py`.
    """
    script = sys.argv[0] if sys.argv else ""
    return script.replace("\\", "/").endswith(
        "/frameserver/nuke/workerapplication.py"
    )


if not _is_frame_server_worker():
    from ayon_core.pipeline import install_host
    from ayon_nuke.api import NukeHost

    # Attempt to register host.
    try:
        host = NukeHost()
        install_host(host)

    # Current environment might not be 100% fully AYON compatible.
    # e.g. on farm, using Deadline or RoyalRender native Nuke plugin.
    # If an incomplete AYON environment is provided, the host
    # will not be able to install.
    # We still allow Nuke to start as-is, might be enough for rendering.
    # Otherwise it'll raise on AYON dependency with more meaningful error.
    except Exception as error:
        print(
            f"Cannot initialize AYON Nuke host: {error}. "
            "This might result in unexpected results."
        )
