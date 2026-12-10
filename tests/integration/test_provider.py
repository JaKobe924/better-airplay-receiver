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


@pytest.mark.skipif(not os.environ.get("MA_AIRPLAY2_BUNDLE"), reason="needs an AirPlay 2 bundle")
async def test_airplay2_mode_reports_taken_ptp_ports(mass: MusicAssistant) -> None:
    """With the AirPlay player provider holding UDP 319/320, the plugin says why it fails."""
    airplay = await mass.config._create_provider_instance("airplay", {})
    airplay_provider = mass.get_provider(airplay.instance_id)
    assert airplay_provider is not None
    if not await airplay_provider.wait_ptp_daemon_ready(10):
        pytest.skip("the AirPlay provider's PTP daemon did not start here")
    with pytest.raises(Exception, match="NQPTP") as err:
        await mass.config._create_provider_instance(DOMAIN, {"airplay_mode": "airplay2"})
    print(f"error shown to the user: {err.value}")
