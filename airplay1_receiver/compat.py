"""
Compatibility with the Music Assistant versions this plugin runs on.

The audio source session API of the player controller moved between releases:

- 2.11 (e.g. 2.11.0rc5): methods on ``mass.players`` itself
  (``get_audio_source_session``, ``update_source_metadata``, ``refresh_source``).
- later (dev): a sub-object ``mass.players.audio_sources``
  (``get``, ``update_metadata``, ``refresh``).

These helpers call whichever exists.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from music_assistant.mass import MusicAssistant
    from music_assistant_models.media_items import AudioSource
    from music_assistant_models.streamdetails import StreamMetadata


def _sessions(mass: MusicAssistant) -> Any | None:
    """Return the audio source session registry of newer releases, if there is one."""
    sessions = getattr(mass.players, "audio_sources", None)
    # in 2.11 the name is free; only an object with the session API counts
    if sessions is not None and hasattr(sessions, "update_metadata"):
        return sessions
    return None


def get_source_session(mass: MusicAssistant, player_id: str) -> Any | None:
    """Return the audio source session playing on a player, if any."""
    if (sessions := _sessions(mass)) is not None:
        return sessions.get(player_id)
    getter = getattr(mass.players, "get_audio_source_session", None)
    return getter(player_id) if getter else None


def update_source_metadata(
    mass: MusicAssistant,
    player_id: str,
    source_id: str,
    provider_instance_id: str,
    stream_metadata: StreamMetadata,
) -> None:
    """Push live metadata of an audio source to the player it plays on."""
    if (sessions := _sessions(mass)) is not None:
        sessions.update_metadata(player_id, source_id, provider_instance_id, stream_metadata)
        return
    mass.players.update_source_metadata(player_id, source_id, provider_instance_id, stream_metadata)


def refresh_source(mass: MusicAssistant, player_id: str, source: AudioSource) -> None:
    """
    Hand a rebuilt AudioSource (changed capability flags) to the session playing it.

    The controls a player shows come from the object its session holds, so a change of
    ``can_play_pause`` etc. only reaches the clients through this call.
    """
    if (sessions := _sessions(mass)) is not None:
        sessions.refresh(player_id, source)
        return
    if (refresh := getattr(mass.players, "refresh_source", None)) is not None:
        refresh(player_id, source)
