"""Helpers of the Better AirPlay Receiver plugin that need Music Assistant."""

from __future__ import annotations

import asyncio
import hashlib
import os
import platform
import shutil
import tarfile
from contextlib import suppress
from dataclasses import dataclass
from typing import TYPE_CHECKING

from music_assistant.helpers.process import check_output

from .shairport import (
    AIRPLAY2_BUNDLE_RELEASE,
    AIRPLAY2_BUNDLE_SHA256,
    MIN_SHAIRPORT_SYNC_VERSION,
    airplay2_bundle_arch,
    airplay2_bundle_url,
    is_supported_version,
)

if TYPE_CHECKING:
    from logging import Logger

    from music_assistant.mass import MusicAssistant

# lets an admin point the plugin at a shairport-sync build of their own (e.g. a classic
# AirPlay build next to the AirPlay 2 build of the system)
SHAIRPORT_SYNC_BINARY_ENV = "MA_BETTER_AIRPLAY_SHAIRPORT_SYNC"
# lets an admin point the plugin at an AirPlay 2 bundle folder of their own
# (with bin/shairport-sync and bin/nqptp), instead of the downloaded one
AIRPLAY2_BUNDLE_ENV = "MA_AIRPLAY2_BUNDLE"
# the folder name of the bundle inside its archive
BUNDLE_FOLDER = "ma-airplay2"
DOWNLOAD_TIMEOUT = 600


@dataclass(frozen=True)
class AirPlay2Binaries:
    """The programs of an AirPlay 2 bundle."""

    shairport_sync: str
    nqptp: str


async def get_shairport_sync_binary(airplay2: bool = False, binary: str | None = None) -> str:
    """
    Return the path of a usable shairport-sync binary.

    For classic AirPlay the binary named in the environment variable
    MA_BETTER_AIRPLAY_SHAIRPORT_SYNC wins, otherwise shairport-sync is looked up on the PATH.

    :param airplay2: An AirPlay 2 build is needed (instead of a classic AirPlay build).
    :param binary: The binary to check (e.g. the one of the AirPlay 2 bundle) instead of
        looking one up.
    :raises RuntimeError: When shairport-sync is not installed, too old, built for the
        other AirPlay version, or built without the pipe backend or metadata support.
    """
    min_version = ".".join(str(part) for part in MIN_SHAIRPORT_SYNC_VERSION)
    kind = "an AirPlay 2 build" if airplay2 else "a classic AirPlay build (not AirPlay 2)"
    if binary is None:
        configured = os.environ.get(SHAIRPORT_SYNC_BINARY_ENV)
        binary = shutil.which(configured) if configured else shutil.which("shairport-sync")
    if not binary:
        msg = f"shairport-sync is not installed: the receiver needs {kind} of {min_version}+."
        raise RuntimeError(msg)
    try:
        returncode, output = await check_output(binary, "--version")
    except OSError as err:
        raise RuntimeError(f"Unable to run shairport-sync ({binary}): {err}") from err
    version = output.decode(errors="ignore").strip()
    if returncode != 0 or not is_supported_version(version, airplay2=airplay2):
        msg = (
            f"shairport-sync {version} ({binary}) can not be used: the receiver needs {kind} "
            f"of version {min_version}+, with the pipe backend and metadata support."
        )
        if not airplay2:
            msg += f" Set {SHAIRPORT_SYNC_BINARY_ENV} to use another build."
        raise RuntimeError(msg)
    return binary


def _bundle_binaries(folder: str) -> AirPlay2Binaries | None:
    """Return the programs of a bundle folder, or None when it is incomplete."""
    binaries = AirPlay2Binaries(
        shairport_sync=os.path.join(folder, "bin", "shairport-sync"),
        nqptp=os.path.join(folder, "bin", "nqptp"),
    )
    if all(os.access(path, os.X_OK) for path in (binaries.shairport_sync, binaries.nqptp)):
        return binaries
    return None


async def get_airplay2_binaries(mass: MusicAssistant, logger: Logger) -> AirPlay2Binaries:
    """
    Return the AirPlay 2 programs, downloading the bundle into the data folder once.

    The bundle lives in Music Assistant's data folder, which survives restarts and
    updates of the container (and of the Home Assistant add-on).

    :param mass: The Music Assistant instance.
    :param logger: The logger to report the download to.
    :raises RuntimeError: When the bundle can not be found or downloaded for this system.
    """
    if configured := os.environ.get(AIRPLAY2_BUNDLE_ENV):
        if binaries := _bundle_binaries(configured):
            return binaries
        msg = f"{AIRPLAY2_BUNDLE_ENV}={configured} holds no bin/shairport-sync and bin/nqptp"
        raise RuntimeError(msg)

    machine = platform.machine()
    arch = airplay2_bundle_arch(machine)
    if arch is None:
        msg = (
            f"AirPlay 2 is not available on this system ({machine}): the AirPlay 2 programs "
            "are built for 64-bit systems only (x86_64 and aarch64)."
        )
        raise RuntimeError(msg)

    base = os.path.join(mass.storage_path, "better_airplay_receiver")
    target = os.path.join(base, f"{AIRPLAY2_BUNDLE_RELEASE}-{arch}")
    if binaries := _bundle_binaries(os.path.join(target, BUNDLE_FOLDER)):
        return binaries

    url = airplay2_bundle_url(arch)
    expected = AIRPLAY2_BUNDLE_SHA256.get(arch)
    logger.info("Downloading the AirPlay 2 programs (about 50 MB) from %s", url)
    archive = os.path.join(base, f"{AIRPLAY2_BUNDLE_RELEASE}-{arch}.tar.gz.part")
    await asyncio.to_thread(os.makedirs, base, exist_ok=True)
    digest = hashlib.sha256()
    try:
        async with mass.http_session.get(url, timeout=DOWNLOAD_TIMEOUT) as response:
            response.raise_for_status()
            # the file is written in a thread, chunk by chunk, to keep the loop free
            file = await asyncio.to_thread(open, archive, "wb")
            try:
                async for chunk in response.content.iter_chunked(1 << 20):
                    digest.update(chunk)
                    await asyncio.to_thread(file.write, chunk)
            finally:
                await asyncio.to_thread(file.close)
    except Exception as err:
        await asyncio.to_thread(_remove, archive)
        msg = f"Unable to download the AirPlay 2 programs from {url}: {err}"
        raise RuntimeError(msg) from err

    if expected and digest.hexdigest() != expected:
        await asyncio.to_thread(_remove, archive)
        msg = (
            f"The downloaded AirPlay 2 programs ({url}) do not match their checksum "
            f"(got {digest.hexdigest()}, expected {expected})"
        )
        raise RuntimeError(msg)

    await asyncio.to_thread(_unpack, archive, target)
    if binaries := _bundle_binaries(os.path.join(target, BUNDLE_FOLDER)):
        logger.info("AirPlay 2 programs installed in %s", target)
        return binaries
    msg = f"The AirPlay 2 download ({url}) holds no usable programs"
    raise RuntimeError(msg)


def _remove(path: str) -> None:
    """Remove a file if it exists."""
    with suppress(FileNotFoundError):
        os.remove(path)


def _unpack(archive: str, target: str) -> None:
    """Unpack the bundle archive into target, replacing what was there, then drop it."""
    staging = f"{target}.tmp"
    shutil.rmtree(staging, ignore_errors=True)
    os.makedirs(staging)
    try:
        with tarfile.open(archive) as tar:
            # the data filter refuses absolute paths, links out of the folder and devices
            tar.extractall(staging, filter="data")
        shutil.rmtree(target, ignore_errors=True)
        os.replace(staging, target)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
        _remove(archive)
