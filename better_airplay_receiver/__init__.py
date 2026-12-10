"""
Better AirPlay Receiver for MA (AirPlay 2): AirPlay 1 and 2 receiver plugin for Music Assistant.

Receives classic AirPlay (AirPlay 1 / RAOP) audio streams with shairport-sync and makes
them available as an audio source on Music Assistant players. Every connected player is
advertised as its own AirPlay receiver. Unlike the built-in AirPlay Receiver, the latency
of shairport-sync can be adjusted in the settings of the plugin: globally, per player,
or as a fixed AirPlay latency.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .provider import BetterAirPlayReceiverProvider
from .shairport import PLUGIN_VERSION, airplay_receiver_ports

if TYPE_CHECKING:
    from music_assistant.mass import MusicAssistant
    from music_assistant.models import ProviderInstanceType
    from music_assistant_models.config_entries import ProviderConfig
    from music_assistant_models.provider import ProviderManifest

__version__ = PLUGIN_VERSION

__all__ = [
    "BetterAirPlayReceiverProvider",
    "__version__",
    "airplay_receiver_ports",
    "setup",
]


async def setup(
    mass: MusicAssistant, manifest: ProviderManifest, config: ProviderConfig
) -> ProviderInstanceType:
    """Initialize provider(instance) with given configuration."""
    return BetterAirPlayReceiverProvider(mass, manifest, config)
