"""
Integration tests against a real Music Assistant server.

Needs a Music Assistant server checkout installed in the active virtual environment
(see the README, "Entwicklung"):

    pytest tests/integration
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from music_assistant.mass import MusicAssistant

DOMAIN = "airplay1_receiver"


async def test_manifest_is_registered(mass: MusicAssistant) -> None:
    """The provider of this repository is registered as a community provider."""
    domains = {manifest.domain for manifest in mass.get_provider_manifests()}
    assert DOMAIN in domains


async def test_latency_config_entries() -> None:
    """The latency settings are offered in the settings of the plugin."""
    from music_assistant.providers.airplay1_receiver.provider import (  # noqa: PLC0415
        latency_config_entries,
    )

    keys = {entry.key for entry in latency_config_entries()}
    assert {
        "latency_offset_ms",
        "player_latency_offsets",
        "fixed_latency_ms",
        "remote_control",
        "sync_volume_to_sender",
    } <= keys


@pytest.mark.skipif(not os.environ.get("MA_AIRPLAY2_BUNDLE"), reason="needs an AirPlay 2 bundle")
async def test_airplay2_mode_starts_nqptp(mass: MusicAssistant) -> None:
    """In AirPlay 2 mode the plugin loads the AirPlay 2 build and runs NQPTP."""
    # a new instance goes through the setup flow, whose last step is this
    config = await mass.config._create_provider_instance(DOMAIN, {"airplay_mode": "airplay2"})
    provider = mass.get_provider(config.instance_id)
    assert provider is not None, "the plugin did not load"
    assert provider._airplay2
    assert provider._nqptp_proc is not None
    assert provider._nqptp_proc.returncode is None
    assert provider._decoded_audio_format.sample_rate == 48000
    await mass.unload_provider(config.instance_id)
    assert provider._nqptp_proc is None


def _udp_sockets(ports: set[int]) -> list[str]:
    """Return the UDP sockets bound to the given ports (from /proc/net/udp and udp6)."""
    found = []
    for table in ("/proc/net/udp", "/proc/net/udp6"):
        with open(table, encoding="ascii") as file:
            for line in file.readlines()[1:]:
                local = line.split()[1]
                address, port = local.rsplit(":", 1)
                if int(port, 16) in ports:
                    found.append(f"{table.rsplit('/', 1)[1]} {address}:{int(port, 16)}")
    return found


@pytest.mark.skipif(not os.environ.get("MA_AIRPLAY2_BUNDLE"), reason="needs an AirPlay 2 bundle")
async def test_airplay2_next_to_the_airplay_provider(mass: MusicAssistant) -> None:
    """Show what happens with the AirPlay player provider's PTP daemon on UDP 319/320."""
    airplay = await mass.config._create_provider_instance("airplay", {})
    airplay_provider = mass.get_provider(airplay.instance_id)
    assert airplay_provider is not None
    ptp_ready = await airplay_provider.wait_ptp_daemon_ready(10)
    print(f"AirPlay provider PTP daemon ready: {ptp_ready}")
    print("sockets before the plugin:", _udp_sockets({319, 320}))
    error = None
    try:
        config = await mass.config._create_provider_instance(DOMAIN, {"airplay_mode": "airplay2"})
    except Exception as err:  # noqa: BLE001
        error = err
    print(f"plugin error: {error!r}")
    provider = None if error else mass.get_provider(config.instance_id)
    nqptp = provider._nqptp_proc if provider else None
    running = bool(nqptp and nqptp.returncode is None)
    print(f"plugin loaded: {provider is not None}, nqptp running: {running}")
    print("sockets with the plugin:", _udp_sockets({319, 320}))
    # either the plugin explains the conflict, or both bound their sockets
    assert error is None or "NQPTP" in str(error)
