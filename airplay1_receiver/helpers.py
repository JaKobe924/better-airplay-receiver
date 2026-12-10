"""Helpers of the AirPlay 1 Receiver plugin that need Music Assistant."""

from __future__ import annotations

import os
import shutil

from music_assistant.helpers.process import check_output

from .shairport import MIN_SHAIRPORT_SYNC_VERSION, is_supported_version

# lets an admin point the plugin at a shairport-sync build of their own (e.g. a classic
# AirPlay build next to the AirPlay 2 build of the system)
SHAIRPORT_SYNC_BINARY_ENV = "MA_AIRPLAY1_SHAIRPORT_SYNC"


async def get_shairport_sync_binary() -> str:
    """
    Return the path of the installed shairport-sync binary.

    The binary named in the environment variable MA_AIRPLAY1_SHAIRPORT_SYNC wins,
    otherwise shairport-sync is looked up on the PATH.

    :raises RuntimeError: When shairport-sync is not installed, too old, built for AirPlay 2,
        or built without the pipe backend or metadata support.
    """
    min_version = ".".join(str(part) for part in MIN_SHAIRPORT_SYNC_VERSION)
    configured = os.environ.get(SHAIRPORT_SYNC_BINARY_ENV)
    binary = shutil.which(configured) if configured else shutil.which("shairport-sync")
    if not binary:
        msg = (
            f"shairport-sync is not installed: the AirPlay 1 Receiver needs a classic AirPlay "
            f"build of version {min_version}+."
        )
        raise RuntimeError(msg)
    try:
        returncode, output = await check_output(binary, "--version")
    except OSError as err:
        raise RuntimeError(f"Unable to run shairport-sync: {err}") from err
    version = output.decode(errors="ignore").strip()
    if returncode != 0 or not is_supported_version(version):
        msg = (
            f"shairport-sync {version} ({binary}) can not be used: the AirPlay 1 Receiver needs "
            f"a classic AirPlay build (not AirPlay 2) of version {min_version}+, with the pipe "
            f"backend and metadata support. Set {SHAIRPORT_SYNC_BINARY_ENV} to use another build."
        )
        raise RuntimeError(msg)
    return binary
