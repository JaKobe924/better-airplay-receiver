"""
Integration tests against a real Music Assistant server.

Needs a Music Assistant server checkout installed in the active virtual environment
(see the README, "Entwicklung"):

    pytest tests/integration
"""

from __future__ import annotations

from typing import TYPE_CHECKING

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
