"""
Better AirPlay Receiver plugin provider implementation.

Based on the AirPlay Receiver plugin of Music Assistant (Apache-2.0), extended with
adjustable latency settings (global and per player) that are passed to shairport-sync.
"""

from __future__ import annotations

import asyncio
import fcntl
import hashlib
import os
import re
import select
import socket
import struct
import termios
import time
from contextlib import suppress
from dataclasses import dataclass, field, replace
from functools import partial
from typing import TYPE_CHECKING, Any, cast

from music_assistant.constants import VERBOSE_LOG_LEVEL
from music_assistant.helpers.config_entries import (
    CONF_CONNECTED_PLAYERS,
    CONF_PUBLISH_NAME_TEMPLATE,
    create_connected_players_entry,
    create_publish_name_template_entry,
    resolve_publish_name,
)
from music_assistant.helpers.named_pipe import AsyncNamedPipeWriter
from music_assistant.helpers.player import (
    PlayerAvailabilityTracker,
    can_start_playback,
    get_available_player,
)
from music_assistant.helpers.process import AsyncProcess, check_output
from music_assistant.helpers.util import (
    get_ip_pton,
    get_publish_ip_candidates,
    interface_name_for_ip,
)
from music_assistant.models.media_capabilities import SourceControlValue
from music_assistant.models.plugin import PluginProvider
from music_assistant_models.config_entries import ConfigEntry, ConfigValueOption
from music_assistant_models.enums import (
    ConfigEntryType,
    ContentType,
    EventType,
    ImageType,
    MediaType,
    PlayerType,
    ProviderFeature,
    SourceControl,
    StreamType,
)
from music_assistant_models.errors import (
    AudioError,
    MediaNotFoundError,
    PlayerCommandFailed,
    PlayerUnavailableError,
    SetupFailedError,
    UnsupportedFeaturedException,
)
from music_assistant_models.media_items import (
    AudioFormat,
    AudioSource,
    MediaItemImage,
    ProviderMapping,
)
from music_assistant_models.streamdetails import StreamDetails, StreamMetadata
from zeroconf import Error as ZeroconfError
from zeroconf.asyncio import AsyncServiceInfo

from .compat import get_source_session, refresh_source, update_source_metadata
from .dacp import DacpError, DacpRemote
from .diagnostics import (
    AUDIO_PIPE_SIZE,
    PIPE_FRAME_BYTES,
    PIPE_REPORT_INTERVAL,
    PIPE_SAMPLE_INTERVAL,
    STREAM_START_GRACE,
    BacklogTracker,
    PipeFillWindow,
    SessionDiagnostics,
    StatisticsParser,
    align_frames,
    describe_full_pipe,
    format_statistics,
    is_stream_start,
    is_trouble_line,
    strip_log_prefix,
)
from .grouping import (
    GROUP_SETTLE,
    GroupStore,
    SenderRooms,
    choose_leader,
    group_name,
    member_changes,
    sender_key,
    unique,
)
from .helpers import get_airplay2_binaries, get_shairport_sync_binary
from .metadata import MdnsService, MetadataReader
from .shairport import (
    ACTIVE_STATE_TIMEOUT_MAX_S,
    ACTIVE_STATE_TIMEOUT_MIN_S,
    AIRPLAY2_PIPE_RATE,
    AIRPLAY2_STREAM_TYPES,
    AIRPLAY_MODE_1,
    AIRPLAY_MODE_2,
    CONF_ACTIVE_STATE_TIMEOUT,
    CONF_AIRPLAY_MODE,
    CONF_DIAGNOSTICS,
    CONF_FIXED_LATENCY,
    CONF_GROUP_ROOMS,
    CONF_LATENCY_OFFSET,
    CONF_PLAYER_LATENCY_OFFSETS,
    CONF_REMOTE_CONTROL,
    CONF_SYNC_VOLUME_TO_SENDER,
    DACP_COMMANDS,
    DEFAULT_ACTIVE_STATE_TIMEOUT_S,
    DEFAULT_AIRPLAY_MODE,
    DEFAULT_LATENCY_OFFSET_MS,
    FIXED_LATENCY_MAX_MS,
    LATENCY_OFFSET_MAX_MS,
    LATENCY_OFFSET_MIN_MS,
    PLUGIN_VERSION,
    LatencySettings,
    airplay_receiver_ports,
    airplay_volume_from_percent,
    has_established_connection,
    is_airplay2_mode,
    parse_player_latency_offsets,
    pipe_bytes_per_second,
    player_offset_for,
    read_tcp_tables,
    remote_pipe_line,
    render_shairport_config,
    speaker_id_from_raop_name,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from music_assistant.mass import MusicAssistant
    from music_assistant.models.player import Player
    from music_assistant_models.config_entries import ProviderConfig
    from music_assistant_models.event import MassEvent
    from music_assistant_models.provider import ProviderManifest

SUPPORTED_FEATURES = {ProviderFeature.AUDIO_SOURCE}

# seconds the silence nudge waits for the audio pipe's consumer to reattach
AUDIO_PIPE_READER_TIMEOUT = 1.0
# seconds a flush of the AirPlay client must last to count as a pause (a seek resumes at once)
FLUSH_PAUSE_DELAY = 2.0
# seconds after a stream ended before its connection is checked (a disconnect closes it)
STREAM_END_CHECK_DELAY = 1.0
# a realtime client that is paused from Music Assistant ends its stream about 2.5 s later: a
# stream still open after this many seconds means that it plays on already
REALTIME_PAUSE_CHECK = 4.0
# seconds between the checks of the connection of a sender paused by ending its stream
PAUSED_CONNECTION_POLL = 5.0
# seconds a volume the sender reports is taken as the echo of a volume we sent it
VOLUME_ECHO_WINDOW = 3.0
# seconds in which every volume the sender reports is taken as a step of the change we sent
VOLUME_STEP_WINDOW = 1.5
# seconds a resume or pause waits for a playback start that is under way
START_WAIT_TIMEOUT = 15.0
# a shairport-sync that ran this many seconds started fine: earlier failures no longer count
STABLE_RUNTIME = 600.0
# seconds after a session began in which the volumes the sender reports are its initial ones
VOLUME_START_WINDOW = 2.0
# NQPTP binds its ports right away: an exit within this many seconds is a failed start
NQPTP_STARTUP_CHECK = 1.5
# seconds before an NQPTP that exited while the plugin runs is started again
NQPTP_RESTART_DELAY = 5.0
NQPTP_PORTS = (319, 320)
NQPTP_PORTS_HINT = (
    "AirPlay 2 needs UDP ports 319 and 320 for itself: disable Music Assistant's AirPlay "
    "player provider (it uses them to stream to AirPlay 2 speakers) and stop any other "
    "AirPlay 2 receiver on this host, or switch this plugin to AirPlay 1."
)


def ptp_ports_taken() -> list[int]:
    """Return the PTP ports (UDP 319/320) another process holds on IPv4."""
    taken = []
    for port in NQPTP_PORTS:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            try:
                sock.bind(("0.0.0.0", port))
            except OSError:
                taken.append(port)
    return taken


@dataclass
class _ReceiverDaemon:
    """State for one connected player's shairport-sync receiver."""

    # the connected player this receiver plays on, as stored (also after that player was
    # merged into another one); doubles as the AudioSource item_id and keys the port
    player_id: str
    # player_id sanitized for use in filesystem paths
    safe_player_id: str
    # the name this receiver advertises in the AirPlay device list
    airplay_name: str
    port: int
    # the latency settings this receiver's shairport-sync runs with
    latency: LatencySettings
    audio_pipe: AsyncNamedPipeWriter
    metadata_pipe: AsyncNamedPipeWriter
    config_file: str
    audio_source: AudioSource
    stream_metadata: StreamMetadata
    shairport_proc: AsyncProcess | None = None
    runner_task: asyncio.Task[None] | None = None
    started: asyncio.Event = field(default_factory=asyncio.Event)
    metadata_reader: MetadataReader | None = None
    runner_error_count: int = 0
    runner_started_at: float = 0.0
    stop_called: bool = False
    # Currently active player (the one currently playing or selected)
    active_player_id: str | None = None
    # in_use_by_player: the player currently streaming us. Claimed in
    # on_source_selected (NOT in get_stream_details, which MA calls once per
    # session, not for every stream request). Released in on_source_unselected
    # when the session id matches, or in _clear_active_player on external
    # session disconnect.
    in_use_by_player: str | None = None
    # active_session_id is the controller-provided token for the current
    # stream request — used to reject stale on_source_unselected callbacks
    # after a same-queue reconnect supersedes the previous request.
    active_session_id: str | None = None
    pending_stop_task: asyncio.Task[None] | None = None
    # the in-flight externally-triggered playback start (awaits the pending stop)
    pending_start_task: asyncio.Task[None] | None = None
    # pauses the player once a flush of the AirPlay client is not followed by a resume
    pending_pause_task: asyncio.Task[None] | None = None
    # the pause of the player that is under way (a resume waits for it to go through)
    pausing_task: asyncio.Task[None] | None = None
    # the player the source was paused on, which a resume of the AirPlay client plays on again
    paused_player_id: str | None = None
    # the AirPlay client paused (and did not resume yet): its session lasts through the pause
    sender_paused: bool = False
    # the pause is an ended stream (AirPlay 2 realtime): the next stream resumes it
    stream_paused: bool = False
    # paused from Music Assistant while the realtime stream is still open: a client that plays
    # on before it ends the stream goes on in it, and reports nothing (identifies the pause)
    open_stream_pause: object | None = None
    # after a stream ended: tells a pause from a disconnect, and watches the paused connection
    pending_end_task: asyncio.Task[None] | None = None
    first_volume_event_received: bool = False  # Track if we've received the first volume event
    # an AirPlay client streams to this receiver (shairport-sync's active state)
    client_active: bool = False
    # the player a failed playback start waits for, until it can play
    waiting_player_id: str | None = None
    unsubscribe_waiting: Callable[[], None] | None = None
    # the mDNS services published on behalf of the running shairport-sync process, by
    # service type (classic AirPlay hands over _raop, AirPlay 2 also _airplay)
    mdns_infos: dict[str, AsyncServiceInfo] = field(default_factory=dict)
    mdns_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    # remote control (DACP) of the AirPlay sender; created with the receiver
    remote: DacpRemote | None = None
    # the volume the sender last reported, and the one we last sent it (with its time),
    # to keep the two volume directions from echoing each other
    last_sender_volume: int | None = None
    # the volume of the receiver's room last seen while its sender's rooms play as a group
    last_room_volume: int | None = None
    last_volume_sent: int | None = None
    last_volume_sent_at: float = 0.0
    # when the sender last changed the player's volume, whose updates then trail behind
    last_sender_change_at: float = 0.0
    # the receiver's speaker id at the sender (from its RAOP service name)
    speaker_id: int | None = None
    # AirPlay 2 build: remote control commands for shairport-sync, which controls AirPlay 2
    # senders over their event channel (they no longer take DACP)
    remote_pipe: AsyncNamedPipeWriter | None = None
    # the current session is AirPlay 2 (stream type "Realtime" or "Buffered")
    airplay2_session: bool = False
    # the stream is AirPlay 2 realtime: it has no play rate, its pause ends the stream or
    # stops the audio, and the refill after it ('prsm') is the resume
    realtime_stream: bool = False
    # during a session: the task that enlarges the audio pipe and samples its fill level
    pipe_task: asyncio.Task[None] | None = None
    # the audio pipe could not be enlarged (warned once)
    pipe_enlarge_failed: bool = False
    # finds a lasting backlog in the audio pipe, which puts the room out of sync
    backlog: BacklogTracker | None = None
    # diagnostics (setting "diagnostics"): shairport-sync's statistics and the current session
    stats_parser: StatisticsParser = field(default_factory=StatisticsParser)
    session_diagnostics: SessionDiagnostics | None = None
    # shairport-sync prints its configuration until its first session (logged at DEBUG)
    shairport_starting: bool = True
    # when the current stream had its first audio (shairport-sync's "Connection n: ...")
    stream_started_at: float = 0.0
    # grouping (setting "group_rooms"): when the client became active, the sender it
    # belongs to, and whether its audio goes unused because another room of the same
    # sender leads the sender's group
    client_active_since: float = 0.0
    sender_key: str | None = None
    follower: bool = False

    def cover_art_path(self, img_hash: str) -> str:
        """
        Return the provider-scoped image path for this receiver's cover art.

        :param img_hash: Content hash of the current artwork bytes.
        """
        # the player id keeps simultaneous sessions on different receivers from
        # serving each other's artwork through the single provider instance
        return f"cover_art_{self.safe_player_id}_{img_hash}"


class BetterAirPlayReceiverProvider(PluginProvider):
    """AirPlay 1 and 2 receiver plugin: a receiver per connected player."""

    reload_on_streams_network_change = True

    def __init__(
        self, mass: MusicAssistant, manifest: ProviderManifest, config: ProviderConfig
    ) -> None:
        """Initialize MusicProvider."""
        super().__init__(mass, manifest, config, SUPPORTED_FEATURES)
        self._shairport_bin: str | None = None
        # AirPlay 2 receivers need the NQPTP timing daemon, one for all of them
        self._airplay2 = is_airplay2_mode(self.get_config_value(CONF_AIRPLAY_MODE))
        self._diagnostics = self.get_config_value(CONF_DIAGNOSTICS) is True
        # the rooms of one sender play on a temporary group of that sender
        self._group_rooms = self.get_config_value(CONF_GROUP_ROOMS) is True
        self._senders: dict[str, SenderRooms] = {}
        self._group_lock = asyncio.Lock()
        self._settle_task: asyncio.Task[None] | None = None
        self._rooms_dirty = False
        self._group_store = GroupStore(
            os.path.join(mass.storage_path, "better_airplay_receiver", "airplay_groups.json")
        )
        self._warned_no_sync_group = False
        self._nqptp_bin: str | None = None
        self._nqptp_proc: AsyncProcess | None = None
        self._nqptp_task: asyncio.Task[None] | None = None
        self._daemons: dict[str, _ReceiverDaemon] = {}
        # players whose daemon gave up permanently; skipped by reconcile until the
        # player comes back or the provider reloads
        self._failed_player_ids: set[str] = set()
        # seeded where the player events are subscribed, so no event is missed in between
        self._availability: PlayerAvailabilityTracker
        self._reconcile_lock = asyncio.Lock()
        self._unload_called = False
        self._unsubscribe: Callable[[], None] | None = None
        # the connected players are immutable per load: config changes reload the provider
        self._assigned_player_ids: tuple[str, ...] = tuple(
            cast("list[str]", self.get_config_value(CONF_CONNECTED_PLAYERS) or [])
        )
        # One unique AirPlay 2 (7000+) port per connected player. The ports must be
        # stable across restarts: the AirPlay provider uses them to recognize (and
        # ignore) our own shairport-sync advertisements in discovery.
        self._ports = airplay_receiver_ports(self.instance_id, self._assigned_player_ids)
        # _audio_format describes the original AirPlay source (ALAC at 44.1/16,
        # the protocol-native format AirPlay senders use) and is what we
        # advertise to clients for source-format display.
        self._audio_format = AudioFormat(
            content_type=ContentType.ALAC,
            codec_type=ContentType.ALAC,
            sample_rate=44100,
            bit_depth=16,
            channels=2,
        )
        # _decoded_audio_format is what shairport-sync actually pipes into MA
        # after decoding the ALAC stream; the streams controller hands this to
        # ffmpeg as the input format so it can read the FIFO correctly.
        # an AirPlay 2 build transcodes every stream (ALAC or AAC, 44.1 or 48 kHz) to the
        # 48 kHz 32-bit PCM its pipe is configured for
        if self._airplay2:
            self._decoded_audio_format = AudioFormat(
                content_type=ContentType.PCM_S32LE,
                codec_type=ContentType.PCM_S32LE,
                sample_rate=AIRPLAY2_PIPE_RATE,
                bit_depth=32,
                channels=2,
            )
        else:
            self._decoded_audio_format = AudioFormat(
                content_type=ContentType.PCM_S16LE,
                codec_type=ContentType.PCM_S16LE,
                sample_rate=44100,
                bit_depth=16,
                channels=2,
            )

    @property
    def airplay_ports(self) -> set[int]:
        """Return the AirPlay ports of the currently running receiver daemons."""
        return {daemon.port for daemon in self._daemons.values()}

    async def get_config_entries(self) -> tuple[ConfigEntry, ...]:
        """Return runtime options for this provider."""
        return (
            create_connected_players_entry(
                self.mass, cast("list[str]", self.get_config_value(CONF_CONNECTED_PLAYERS) or [])
            ),
            create_publish_name_template_entry(self.get_config_value(CONF_PUBLISH_NAME_TEMPLATE)),
            airplay_mode_config_entry(),
            *latency_config_entries(),
        )

    async def handle_async_init(self) -> None:
        """Handle async initialization of the provider."""
        if self._airplay2:
            try:
                binaries = await get_airplay2_binaries(self.mass, self.logger)
                self._shairport_bin = await get_shairport_sync_binary(
                    airplay2=True, binary=binaries.shairport_sync
                )
            except RuntimeError as err:
                raise SetupFailedError(str(err)) from err
            self._nqptp_bin = binaries.nqptp
            await self._start_nqptp()
        else:
            self._shairport_bin = await get_shairport_sync_binary()
        self.logger.info(
            "Better AirPlay Receiver %s loaded in %s mode (shairport-sync: %s)",
            PLUGIN_VERSION,
            "AirPlay 2" if self._airplay2 else "AirPlay 1",
            self._shairport_bin,
        )

    async def loaded_in_mass(self) -> None:
        """Start the receiver daemons and follow the connected players' lifecycle."""
        await super().loaded_in_mass()
        if self._assigned_player_ids:
            self._availability = PlayerAvailabilityTracker(self.mass)
            self._subscribe_player_events()
        # players come online after plugins load, so on a cold boot this typically starts
        # nothing yet: the events of players becoming available drive the daemon startups
        await self._reconcile()
        # groups of senders left over from a crash or a restart in the middle of a session
        self.mass.create_task(self._remove_leftover_groups())

    async def unload(self, is_removed: bool = False) -> None:
        """Handle close/cleanup of the provider."""
        self._unload_called = True
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        if self._settle_task is not None:
            self._settle_task.cancel()
            self._settle_task = None
        for sender in list(self._senders.values()):
            # a group left behind here is removed at the next start
            with suppress(Exception):
                await asyncio.wait_for(self._remove_group(sender), 5)
        self._senders.clear()
        async with self._reconcile_lock:
            daemons = list(self._daemons.values())
            self._daemons.clear()
        if daemons:
            await asyncio.gather(*(self._stop_receiver(daemon) for daemon in daemons))
            # drop the standing source entries from the players' cached source lists
            for daemon in daemons:
                self.mass.players.trigger_player_update(daemon.player_id)
        await self._stop_nqptp()

    async def get_audio_sources(self) -> list[AudioSource]:
        """Return the AudioSources this plugin currently exposes."""
        return [daemon.audio_source for daemon in self._daemons.values()]

    def get_player_audio_sources(self, player_id: str) -> list[AudioSource]:
        """Return the AudioSource bound to the given connected player, if any."""
        return [
            daemon.audio_source
            for stored_id, daemon in self._daemons.items()
            if self.mass.players.resolve_player_id(stored_id) == player_id
        ]

    async def get_stream_details(self, item_id: str, media_type: MediaType) -> StreamDetails:
        """
        Return StreamDetails for streaming the AirPlay audio to a queue.

        Side-effect-free: ownership is claimed in on_source_selected, which the
        streams controller fires before this method on every stream request;
        this method runs once per session.

        :raises AudioError: When no AirPlay client streams to the receiver.
        """
        daemon = self._daemons.get(item_id)
        if daemon is None:
            raise MediaNotFoundError(f"Unknown AudioSource: {item_id}")
        if not daemon.client_active:
            raise AudioError(
                "AirPlay receiver has no active client — start playback from your "
                "AirPlay-capable device first"
            )
        return StreamDetails(
            provider=self.instance_id,
            item_id=item_id,
            audio_format=self._audio_format,
            decoded_audio_format=self._decoded_audio_format,
            media_type=MediaType.AUDIO_SOURCE,
            stream_type=StreamType.NAMED_PIPE,
            path=daemon.audio_pipe.path,
            stream_metadata=daemon.stream_metadata,
        )

    async def on_source_control(
        self,
        source_id: str,
        action: SourceControl,
        value: SourceControlValue = None,
    ) -> None:
        """
        Forward a control command of Music Assistant to the AirPlay sender (over DACP).

        Play/pause, next and previous reach the sending device (Music app, iTunes ...),
        which then pauses, resumes or skips its stream; the flush/resume that follows on
        the metadata pipe updates the player as for a pause on the device itself.

        :raises PlayerCommandFailed: When the sender can not be controlled.
        """
        del value
        daemon = self._daemons.get(source_id)
        if daemon is None:
            return
        command = {
            SourceControl.PLAY: DACP_COMMANDS["play"],
            SourceControl.PAUSE: DACP_COMMANDS["pause"],
            SourceControl.NEXT: DACP_COMMANDS["next"],
            SourceControl.PREVIOUS: DACP_COMMANDS["previous"],
            SourceControl.STOP: DACP_COMMANDS["pause"],
        }.get(action)
        if command is None:
            raise UnsupportedFeaturedException(f"AirPlay senders can not handle {action}")
        await self._send_remote_command(daemon, command)
        if action == SourceControl.PLAY and daemon.open_stream_pause is not None:
            # played on before the client ended its stream: no event will tell
            self._on_sender_resumed(daemon)
            return
        if action == SourceControl.PAUSE and (player_id := daemon.in_use_by_player):
            # paused from Music Assistant: show it at once instead of after the flush delay;
            # the client's next audio resumes it (a realtime stream reports no pause)
            if daemon.realtime_stream and not daemon.sender_paused:
                daemon.open_stream_pause = pause = object()
                self.mass.call_later(REALTIME_PAUSE_CHECK, self._check_open_stream, daemon, pause)
            daemon.sender_paused = True
            self._cancel_pending_pause(daemon)
            self._schedule_pause(daemon, player_id, delay=0)

    def _check_open_stream(self, daemon: _ReceiverDaemon, pause: object) -> None:
        """
        Play on when a realtime client did not end its stream after a pause.

        :param daemon: The receiver that was paused from Music Assistant.
        :param pause: The pause to check; a later one has its own check.
        """
        if daemon.open_stream_pause is not pause or daemon.stop_called or not daemon.client_active:
            return
        self.logger.info(
            "AirPlay sender on '%s' kept its stream after the pause: it plays on",
            daemon.airplay_name,
        )
        self._on_sender_resumed(daemon)

    async def on_volume_change(self, source_id: str, volume: int) -> None:
        """Move the volume slider of the AirPlay sender along with the player's volume."""
        daemon = self._daemons.get(source_id)
        if daemon is None or not self._volume_sync_enabled(daemon):
            return
        if self._grouped_sender(daemon) is not None:
            # the source plays on the sender's group, whose volume is not this room's: the
            # room's own volume is followed from its player updates (_follow_room_volume)
            return
        await self._send_volume_to_sender(daemon, volume)

    def _follow_room_volume(self, player_id: str) -> None:
        """
        Move the sender's slider of a room along with the room's volume.

        While the sender's rooms play as a group, Music Assistant reports volume changes
        only of the group to the source, so the rooms are followed from their updates; a
        change of the group's volume changes the rooms' volumes too.

        :param player_id: The connected player that was updated.
        """
        player = self.mass.players.get_player(player_id)
        if player is None or player.volume_level is None:
            return
        volume = int(player.volume_level)
        for stored_id in self._stored_ids_of(player_id):
            daemon = self._daemons.get(stored_id)
            if daemon is None or volume == daemon.last_room_volume:
                continue
            daemon.last_room_volume = volume
            if self._grouped_sender(daemon) is None or not self._volume_sync_enabled(daemon):
                continue
            self.logger.debug(
                "Volume of room '%s' changed to %s%%, moving the sender's slider",
                daemon.airplay_name,
                volume,
            )
            self.mass.create_task(self._send_volume_to_sender(daemon, volume))

    async def _send_volume_to_sender(self, daemon: _ReceiverDaemon, volume: int) -> None:
        """
        Set the sender's volume, unless the change came from the sender itself.

        :param daemon: The receiver whose sender to update.
        :param volume: The player volume (0-100).
        """
        if volume == daemon.last_sender_volume:
            # the sender is there already (the change came from it)
            return
        if time.monotonic() - daemon.last_sender_change_at < VOLUME_STEP_WINDOW:
            # the slider moves at the sender: the player still reports the steps before the
            # last one, which would pull the slider back
            return
        daemon.last_volume_sent = volume
        daemon.last_volume_sent_at = time.monotonic()
        if not self._remote_control_enabled or daemon.remote is None:
            return
        if self._uses_remote_pipe(daemon):
            # shairport-sync sets only this speaker's volume at the sender
            with suppress(PlayerCommandFailed):
                await self._send_pipe_command(daemon, "volume", volume)
            return
        try:
            # only this receiver's speaker, not every speaker the sender plays on
            await daemon.remote.set_volume(volume, daemon.speaker_id)
        except DacpError as err:
            # a sender without a volume control must not make the player's volume fail
            self.logger.debug("Could not set the AirPlay sender's volume: %s", err)

    def _uses_remote_pipe(self, daemon: _ReceiverDaemon) -> bool:
        """Return whether the sender of a receiver is controlled through shairport-sync."""
        return daemon.airplay2_session and daemon.remote_pipe is not None

    def _can_control(self, daemon: _ReceiverDaemon) -> bool:
        """Return whether the sender streaming to a receiver can be controlled right now."""
        return self._uses_remote_pipe(daemon) or bool(daemon.remote and daemon.remote.available)

    async def _send_pipe_command(
        self, daemon: _ReceiverDaemon, command: str, volume: float | None = None
    ) -> None:
        """
        Hand a remote control command to a receiver's shairport-sync (AirPlay 2 sessions).

        :raises PlayerCommandFailed: When shairport-sync does not take the command.
        """
        assert daemon.remote_pipe is not None
        line = remote_pipe_line(command, volume)
        self.logger.debug("AirPlay 2 remote control of '%s': %s", daemon.airplay_name, line)
        if not await daemon.remote_pipe.write(line):
            msg = f"the AirPlay receiver '{daemon.airplay_name}' did not take '{command}'"
            self.logger.warning("AirPlay remote control failed: %s", msg)
            raise PlayerCommandFailed(f"AirPlay remote control failed: {msg}")

    async def _send_remote_command(self, daemon: _ReceiverDaemon, command: str) -> None:
        """
        Send a remote control command to the sender streaming to a receiver.

        AirPlay 2 senders are controlled by shairport-sync over their event channel, classic
        AirPlay senders over DACP.

        :raises PlayerCommandFailed: When remote control is off or the sender can't be reached.
        """
        if not self._remote_control_enabled or daemon.remote is None:
            raise PlayerCommandFailed("Remote control of AirPlay senders is switched off")
        if self._uses_remote_pipe(daemon):
            await self._send_pipe_command(daemon, command)
            return
        try:
            await daemon.remote.send(command)
        except DacpError as err:
            self.logger.warning("AirPlay remote control (%s) failed: %s", command, err)
            raise PlayerCommandFailed(f"AirPlay remote control failed: {err}") from err

    def _push_source_to_session(self, daemon: _ReceiverDaemon, player_id: str) -> None:
        """Hand the current source object (with its controls) to a player's session."""
        if self._daemons.get(daemon.player_id) is daemon:
            refresh_source(self.mass, player_id, daemon.audio_source)

    @property
    def _remote_control_enabled(self) -> bool:
        """Return whether remote control of the senders is on (also when never saved)."""
        return self.get_config_value(CONF_REMOTE_CONTROL) is not False

    def _volume_sync_enabled(self, daemon: _ReceiverDaemon) -> bool:
        """Return whether player volume changes go back to the sender of a receiver."""
        return bool(
            self._remote_control_enabled
            and self.get_config_value(CONF_SYNC_VOLUME_TO_SENDER) is not False
            and self._can_control(daemon)
            and daemon.client_active
        )

    def _handle_dacp_update(self, daemon: _ReceiverDaemon, values: dict[str, str]) -> None:
        """
        Store the remote control values of the sender that the metadata pipe handed over.

        :param daemon: The receiver the sender streams to.
        :param values: Any of dacp_id, active_remote, client_ip and sender_name.
        """
        if daemon.remote is None:
            return
        if daemon.remote.update(**values) and daemon.remote.available:
            self.logger.info(
                "AirPlay sender %s (%s) on '%s' offers remote control (DACP-ID %s)",
                daemon.remote.sender_name or "?",
                daemon.remote.client_ip,
                daemon.airplay_name,
                daemon.remote.dacp_id,
            )
        if "sender_name" in values:
            daemon.stream_metadata.description = f"AirPlay: {daemon.remote.sender_name}"
        self._refresh_source_caps(daemon)

    def _refresh_source_caps(self, daemon: _ReceiverDaemon) -> None:
        """Advertise the controls of a receiver's source that work right now."""
        controllable = bool(
            daemon.client_active and self._remote_control_enabled and self._can_control(daemon)
        )
        source = daemon.audio_source
        if (source.can_initiate, source.can_play_pause, source.can_next_previous) == (
            daemon.client_active,
            controllable,
            controllable,
        ):
            return
        became_controllable = controllable and not source.can_play_pause
        daemon.audio_source = replace(
            source,
            can_initiate=daemon.client_active,
            can_play_pause=controllable,
            can_next_previous=controllable,
        )
        self.logger.debug(
            "AirPlay receiver '%s': controls %s (client active: %s, remote: %s)",
            daemon.airplay_name,
            "enabled" if controllable else "disabled",
            daemon.client_active,
            "AirPlay 2"
            if self._uses_remote_pipe(daemon)
            else bool(daemon.remote and daemon.remote.available),
        )
        # the standing source entry feeds the connected player's cached source list
        self.mass.players.trigger_player_update(daemon.player_id)
        # the controls a playing player shows come from the source object its session
        # holds: hand it the rebuilt one
        for player_id in {daemon.in_use_by_player, daemon.active_player_id} - {None}:
            refresh_source(self.mass, player_id, daemon.audio_source)
        if became_controllable and self._volume_sync_enabled(daemon):
            # start the sender's volume slider at the player's volume
            player = self.mass.players.get_player(daemon.player_id)
            if player is not None and player.volume_level is not None:
                self.mass.create_task(self._send_volume_to_sender(daemon, int(player.volume_level)))

    async def on_source_selected(
        self,
        source_id: str,
        player_id: str,
        owner_player_id: str,
        stream_session_id: str,
    ) -> None:
        """
        Handle callback when this AudioSource is selected/started on a player.

        :raises RuntimeError: When no AirPlay client streams to the receiver.
        """
        daemon = self._daemons.get(source_id)
        if daemon is None or not player_id:
            return
        if not daemon.client_active:
            # raised before claiming, so the streams controller cleanly refuses the request
            raise RuntimeError("No AirPlay client is streaming to this receiver")
        # the source plays now, which settles a start that waits for its player
        self._stop_waiting(daemon)

        # Cache the owner_player_id (user-facing MA player) rather than the protocol-
        # level player_id; protocol bridges (e.g. Sendspin's spb_…) can tear
        # down between streams and their ID is then invalid for play_media.
        active_player_id = owner_player_id

        # If another player is still streaming the source, kick it out.
        # The lock claim a few lines below replaces the previous queue's claim;
        # the prior stream's on_source_unselected may fire later, but its
        # session-id guard keeps it from clobbering the new claim.
        if daemon.in_use_by_player and daemon.in_use_by_player != active_player_id:
            prev_player_id = daemon.in_use_by_player
            self.logger.info(
                "Source selected on player %s, stopping playback on %s",
                active_player_id,
                prev_player_id,
            )
            try:
                await self.mass.players.cmd_stop(prev_player_id)
            except Exception as err:  # noqa: BLE001 - a failing stop must not block the new source
                self.logger.debug("Failed to stop previous player %s: %s", prev_player_id, err)

        # Claim ownership for this player. The lock lives here (not in
        # get_stream_details) because this hook runs for every stream request,
        # get_stream_details only once per session.
        daemon.in_use_by_player = owner_player_id
        # Record this request's session id so a later on_source_unselected can
        # tell whether it is the live teardown or a stale callback from a
        # superseded same-queue request.
        daemon.active_session_id = stream_session_id

        # Update the active player
        daemon.active_player_id = active_player_id
        self.logger.debug("Active player set to: %s", active_player_id)
        # the session may have been created with an older copy of the source (controls)
        self.mass.call_later(0.5, self._push_source_to_session, daemon, owner_player_id)

    async def on_source_unselected(
        self, source_id: str, owner_player_id: str, stream_session_id: str
    ) -> None:
        """Release the queue-scoped exclusive claim when MA tears down the stream."""
        daemon = self._daemons.get(source_id)
        if daemon is None:
            return
        # Reject stale callbacks: only release if this is still the active
        # session. A owner_player_id check alone is not sufficient — same-queue
        # reconnects (player drops + reopens the same stream URL before the
        # original request's finally fires) would otherwise let the old
        # request's late callback clear the live claim of the new stream.
        if daemon.active_session_id != stream_session_id:
            return
        daemon.active_session_id = None
        if daemon.in_use_by_player == owner_player_id:
            daemon.in_use_by_player = None

    async def resolve_image(self, path: str) -> bytes:
        """
        Resolve an image from an image path.

        This returns raw bytes of the cover art image received from AirPlay metadata.

        :param path: The image path, carrying the receiver's player id and the
            current cover art content hash suffix.
        """
        for daemon in self._daemons.values():
            if not (daemon.metadata_reader and daemon.metadata_reader.cover_art_bytes):
                continue
            current_hash = hashlib.md5(
                daemon.metadata_reader.cover_art_bytes, usedforsecurity=False
            ).hexdigest()[:8]
            # Only serve when the suffix matches the current artwork's hash, so a
            # stale request can't cache new bytes under an old hash key.
            if path == daemon.cover_art_path(current_hash):
                return daemon.metadata_reader.cover_art_bytes
        return b""

    async def _on_player_event(self, event: MassEvent) -> None:
        """Reconcile the receiver daemons after a connected player's lifecycle event."""
        if self._unload_called:
            return
        # a removal passes the tracker too, so the player's return is recognized
        came_available = self._availability.became_available(event)
        if event.event == EventType.PLAYER_REMOVED and event.object_id:
            if self.mass.players.resolve_player_id(event.object_id) != event.object_id:
                # merged into another player: the receiver plays on that one from now on
                self._subscribe_player_events()
                await self._reconcile()
                return
            # permanent removal: stop the daemon; a temporarily unavailable player
            # (which fires only PLAYER_UPDATED) keeps its running daemon so the
            # advertised device identity stays stable across the outage
            async with self._reconcile_lock:
                for stored_id in self._stored_ids_of(event.object_id):
                    if daemon := self._daemons.pop(stored_id, None):
                        # the session may be consumed by ANOTHER player (cross-select or
                        # sync-group owner); release it so that player is not left bound
                        # to a source that can no longer stream
                        self._clear_active_player(daemon)
                        await self._stop_receiver(daemon)
            return
        if event.event == EventType.PLAYER_UPDATED and event.object_id:
            self._follow_room_volume(event.object_id)
        if came_available and event.object_id:
            # a player that comes back earns a permanently failed daemon a fresh start
            self._failed_player_ids.difference_update(self._stored_ids_of(event.object_id))
        await self._reconcile()

    async def _reconcile(self) -> None:
        """
        Align the running receiver daemons with the connected players.

        Starts a daemon for every connected player that is available, and restarts
        a daemon whose advertised name drifted from the player's current name. A player
        keeps one receiver, also when several connected players were merged into it.
        """
        async with self._reconcile_lock:
            if self._unload_called:
                return
            template = self.get_config_value(CONF_PUBLISH_NAME_TEMPLATE)
            receiver_ids = self._receiver_ids.values()
            for stored_id in self._daemons.keys() - receiver_ids:
                # merged into another connected player, whose own receiver stays
                merged = self._daemons.pop(stored_id)
                self._clear_active_player(merged)
                await self._stop_receiver(merged)
                self.mass.players.trigger_player_update(stored_id)
            for player_id in receiver_ids:
                if player_id in self._failed_player_ids:
                    # this daemon gave up permanently; blocked from restarts until the
                    # player comes back or the provider reloads
                    continue
                player = get_available_player(self.mass, player_id)
                if player is None:
                    # not available (yet): never start a daemon for it; an already
                    # running one is deliberately kept (see _on_player_event)
                    continue
                airplay_name = resolve_publish_name(template, player.name)
                daemon = self._daemons.get(player_id)
                if (
                    daemon is not None
                    and daemon.airplay_name == airplay_name
                    and daemon.latency == self._latency_for(player_id, player)
                ):
                    continue
                if daemon is not None:
                    # the advertised name follows the player name: restart on rename (or
                    # when a per-player latency offset matched by name now applies).
                    # A live session is released first so the consuming player's queue
                    # is not left held by a source the replaced daemon cannot stream
                    # (unload and player removal already release via the controller).
                    self._clear_active_player(daemon)
                    del self._daemons[player_id]
                    await self._stop_receiver(daemon)
                self._start_receiver(player_id, player, airplay_name)
                # the standing source entry feeds the player's cached source list
                self.mass.players.trigger_player_update(player_id)

    @property
    def _connected_player_ids(self) -> tuple[str, ...]:
        """Return the ids the connected players answer to now, also after one was merged."""
        return tuple(self._receiver_ids)

    @property
    def _receiver_ids(self) -> dict[str, str]:
        """
        Return the stored id that keys the receiver of each connected player, by its id now.

        That is the id of the player itself when it is connected, else the first connected
        player that was merged into it: the receiver keeps the port and name it had.
        """
        receiver_ids: dict[str, str] = {}
        for stored_id in self._assigned_player_ids:
            player_id = self.mass.players.resolve_player_id(stored_id)
            if player_id not in receiver_ids or stored_id == player_id:
                receiver_ids[player_id] = stored_id
        return receiver_ids

    def _stored_ids_of(self, player_id: str) -> set[str]:
        """
        Return the stored ids of the connected players that answer to a player id now.

        :param player_id: Id of a player.
        """
        return {
            stored_id
            for stored_id in self._assigned_player_ids
            if self.mass.players.resolve_player_id(stored_id) == player_id
        }

    def _subscribe_player_events(self) -> None:
        """Follow the lifecycle events of the connected players."""
        if self._unsubscribe is not None:
            self._unsubscribe()
        self._unsubscribe = self.mass.subscribe(
            self._on_player_event,
            event_filter=(
                EventType.PLAYER_ADDED,
                EventType.PLAYER_REMOVED,
                EventType.PLAYER_CONFIG_UPDATED,
                EventType.PLAYER_UPDATED,
            ),
            id_filter=self._connected_player_ids,
        )

    def _latency_for(
        self, player_id: str, player: Player | None, log_warnings: bool = False
    ) -> LatencySettings:
        """
        Return the latency settings of the receiver of a connected player.

        :param player_id: The connected player as stored.
        :param player: The player the receiver plays on, to match an offset by its name.
        :param log_warnings: Log why a configured value was changed.
        """
        player_offsets = parse_player_latency_offsets(
            self.get_config_value(CONF_PLAYER_LATENCY_OFFSETS)
        )
        player_offset = player_offset_for(
            player_offsets, player_id, player.name if player else None
        )
        if player_offset is None and player is not None and player.player_id != player_id:
            player_offset = player_offset_for(player_offsets, player.player_id, None)
        latency = LatencySettings.from_values(
            offset_ms=self.get_config_value(CONF_LATENCY_OFFSET),
            fixed_ms=self.get_config_value(CONF_FIXED_LATENCY),
            player_offset_ms=player_offset,
        )
        for warning in latency.warnings if log_warnings else ():
            self.logger.warning("AirPlay receiver for player %s: %s", player_id, warning)
        return latency

    def _start_receiver(self, player_id: str, player: Player, airplay_name: str) -> None:
        """
        Create the receiver state for a connected player and start its daemon.

        :param player_id: The connected player as stored, which keys the receiver and its port.
        :param player: The (available) player this receiver plays on.
        :param airplay_name: The name to advertise in the AirPlay device list.
        """
        safe_player_id = re.sub(r"[^A-Za-z0-9_.-]", "_", player_id)
        receiver_key = f"{self.instance_id}_{safe_player_id}"
        runtime_path = self.mass.runtime_path
        audio_source = AudioSource(
            # the player id is stable across renames, so the source uri survives them
            item_id=player_id,
            provider=self.instance_id,
            name=self.name,
            owner_player_id=player_id,
            provider_mappings={
                ProviderMapping(
                    item_id=player_id,
                    provider_domain=self.domain,
                    provider_instance=self.instance_id,
                    audio_format=self._audio_format,
                )
            },
            can_play_pause=False,
            can_seek=False,
            can_next_previous=False,
            exclusive=True,
            allow_external_trigger=True,
            # passive: only selectable while an AirPlay client streams (see _set_client_active)
            can_initiate=False,
        )
        latency = self._latency_for(player_id, player, log_warnings=True)
        daemon = _ReceiverDaemon(
            player_id=player_id,
            safe_player_id=safe_player_id,
            airplay_name=airplay_name,
            port=self._ports[player_id],
            latency=latency,
            audio_pipe=AsyncNamedPipeWriter(
                f"{runtime_path}/ma_better_airplay_audio_{receiver_key}"
            ),
            metadata_pipe=AsyncNamedPipeWriter(
                f"{runtime_path}/ma_better_airplay_metadata_{receiver_key}"
            ),
            config_file=f"{runtime_path}/ma_better_airplay_shairport_sync_{receiver_key}.conf",
            audio_source=audio_source,
            # no title until a track plays, so the source shows by its own name
            stream_metadata=StreamMetadata(title=""),
        )
        daemon.remote = DacpRemote(self.mass, self.logger)
        if self._airplay2:
            daemon.remote_pipe = AsyncNamedPipeWriter(
                f"{runtime_path}/ma_better_airplay_remote_{receiver_key}"
            )
        self._daemons[player_id] = daemon
        self._setup_shairport_daemon(daemon)

    async def _stop_receiver(self, daemon: _ReceiverDaemon) -> None:
        """Stop a receiver's shairport-sync daemon and release its resources."""
        daemon.stop_called = True
        # before the awaits below, so no waiting start can be spawned meanwhile
        self._stop_waiting(daemon)
        self._end_session_tasks(daemon)

        # a pending stop or deferred start must not wake after the teardown and
        # act on the replaced daemon's session; cancel BOTH before awaiting either
        # (awaiting first could let the other progress meanwhile), and await so a
        # cancellation-delayed player command cannot land after the daemon is gone
        pending_tasks = [
            task
            for task in (
                daemon.pending_stop_task,
                daemon.pending_start_task,
                daemon.pending_pause_task,
                daemon.pausing_task,
                daemon.pending_end_task,
            )
            if task and not task.done()
        ]
        for pending_task in pending_tasks:
            pending_task.cancel()
        for pending_task in pending_tasks:
            # (a task that failed must not cut the teardown short)
            with suppress(Exception, asyncio.CancelledError):
                await pending_task
        daemon.pending_stop_task = None
        daemon.pending_start_task = None
        daemon.pending_pause_task = None
        daemon.pausing_task = None
        daemon.pending_end_task = None

        # Stop metadata reader
        if daemon.metadata_reader:
            await daemon.metadata_reader.stop()
            daemon.metadata_reader = None

        # Stop shairport-sync process
        if daemon.runner_task and not daemon.runner_task.done():
            daemon.runner_task.cancel()
            with suppress(asyncio.CancelledError):
                await daemon.runner_task
            daemon.runner_task = None

        # the runner withdraws the service when its process exits, but a stop that lands
        # while the runner already closes the process cuts that teardown short
        await self._unpublish_mdns_service(daemon)

        # Reset the shairport process reference
        daemon.shairport_proc = None
        daemon.started.clear()

        if daemon.client_active:
            # stopped in the middle of a session: its sender's group goes on without this room
            daemon.client_active = False
            if self._group_rooms and not self._unload_called:
                self._rooms_changed()

    async def _give_up_receiver(self, daemon: _ReceiverDaemon, error: str) -> None:
        """
        Permanently stop a single failed receiver, leaving the other receivers running.

        :param daemon: The receiver whose daemon failed permanently.
        :param error: The daemon's failure description.
        """
        async with self._reconcile_lock:
            # a rename restart, player removal or unload may have replaced or
            # stopped the receiver meanwhile; only the live one gives up
            if self._daemons.get(daemon.player_id) is not daemon:
                return
            del self._daemons[daemon.player_id]
            self._failed_player_ids.add(daemon.player_id)
            self.logger.warning(
                "Giving up on AirPlay receiver '%s' for player %s: %s "
                "Other players are unaffected; reload the provider to retry.",
                daemon.airplay_name,
                daemon.player_id,
                error,
            )
            # release a consuming player so it is not left bound to a dead source
            self._clear_active_player(daemon)
            await self._stop_receiver(daemon)
        # drop the standing source entry from the player's cached source list
        self.mass.players.trigger_player_update(daemon.player_id)

    def _setup_shairport_daemon(self, daemon: _ReceiverDaemon) -> None:
        """Handle setup of the shairport-sync daemon for a receiver."""
        # a delayed restart can fire after the receiver was stopped or replaced
        if daemon.stop_called or self._daemons.get(daemon.player_id) is not daemon:
            return
        daemon.started.clear()
        daemon.runner_task = self.mass.create_task(self._shairport_runner(daemon))

    async def _shairport_runner(self, daemon: _ReceiverDaemon) -> None:
        """Run a receiver's shairport-sync daemon in a background task."""
        assert self._shairport_bin
        self.logger.info(
            "Starting %s receiver '%s' on port %s (latency: %s)",
            "AirPlay 2" if self._airplay2 else "AirPlay 1",
            daemon.airplay_name,
            daemon.port,
            daemon.latency.describe(),
        )
        await self._setup_pipes_and_config(daemon)

        try:
            args: list[str] = [
                self._shairport_bin,
                "--configfile",
                daemon.config_file,
            ]
            daemon.shairport_starting = True
            daemon.runner_started_at = time.monotonic()
            daemon.shairport_proc = shairport = AsyncProcess(
                args, stderr=True, name=f"shairport-sync[{daemon.airplay_name}]"
            )

            # Open the FIFO before shairport-sync starts writing metadata to it.
            daemon.metadata_reader = MetadataReader(
                daemon.metadata_pipe.path, self.logger, partial(self._on_metadata_update, daemon)
            )
            await daemon.metadata_reader.start()

            await shairport.start()

            # Check if process started successfully
            await asyncio.sleep(0.1)
            if shairport.returncode is not None:
                self.logger.error(
                    "shairport-sync exited immediately with code %s", shairport.returncode
                )
                return

            # Keep reading logging from stderr until exit
            self.logger.debug("Starting to read shairport-sync stderr")
            async for stderr_line in shairport.iter_stderr():
                line = stderr_line.strip()
                self._process_shairport_log_line(daemon, line)

        finally:
            await shairport.close()
            self.logger.info(
                "AirPlay Receiver background daemon stopped for %s (exit code: %s)",
                daemon.airplay_name,
                shairport.returncode,
            )

            # Stop metadata reader
            if daemon.metadata_reader:
                await daemon.metadata_reader.stop()

            # nothing answers on the advertised port any more
            await self._unpublish_mdns_service(daemon)

            # Clean up pipes and config
            await self._cleanup_pipes_and_config(daemon)

            self._handle_runner_exit(daemon)

    def _handle_runner_exit(self, daemon: _ReceiverDaemon) -> None:
        """
        Decide how to follow up on a receiver's daemon exit (restart, give up or unload).

        :param daemon: The receiver daemon whose shairport-sync process exited.
        """
        if daemon.stop_called:
            # deliberately stopped (unload, rename restart or player removal)
            return
        if daemon.client_active:
            # it can not report the end of the session any more: without this the next
            # session would count as this one going on, and never start to play
            self._end_session(daemon)
        if time.monotonic() - daemon.runner_started_at > STABLE_RUNTIME:
            daemon.runner_error_count = 0
        if not daemon.started.is_set():
            # the binary produced no output at all: an environment-level problem
            # every receiver would hit alike
            self.unload_with_error("Unable to initialize shairport-sync daemon.")
        # Auto restart if not stopped manually
        elif daemon.runner_error_count >= 5:
            # deferred task (no eager start): this runs on the daemon's own
            # runner task, which the give-up is about to stop
            self.mass.create_task(
                self._give_up_receiver(
                    daemon, "shairport-sync daemon failed to start multiple times."
                ),
                eager_start=False,
            )
        else:
            daemon.runner_error_count += 1
            self.mass.call_later(2, self._setup_shairport_daemon, daemon)

    def _process_shairport_log_line(self, daemon: _ReceiverDaemon, line: str) -> None:
        """
        Process a log line from shairport-sync stderr.

        :param daemon: The receiver daemon the log line originates from.
        :param line: The log line to process.
        """
        # any output proves the binary runs: a subsequent exit is then handled by
        # the supervised restart path (per receiver) instead of unloading the
        # provider as uninitializable
        if not daemon.started.is_set():
            daemon.started.set()
        # Check for fatal errors (log them, but process will exit on its own)
        if "fatal error:" in line.lower() or "unknown option" in line.lower():
            self.logger.error("Fatal error from shairport-sync: %s", line)
            return
        if self._diagnostics:
            self._process_diagnostics_line(daemon, line)
            return
        # Log connection messages at INFO level, everything else at DEBUG
        if "connection from" in line:
            self.logger.info("AirPlay client connected: %s", line)
        else:
            # Note: Play begin/stop events arrive through the metadata pipe,
            # so we don't need to parse stderr logs
            self.logger.debug(line)

    def _process_diagnostics_line(self, daemon: _ReceiverDaemon, line: str) -> None:
        """
        Log a line of shairport-sync while diagnostics are on.

        Statistics lines are logged in a compact form, lines and counters that point at
        dropped, missing or late audio as warnings. The configuration shairport-sync prints
        when it starts goes to DEBUG, everything else to INFO.
        """
        message = strip_log_prefix(line)
        if not message:
            return
        name = daemon.airplay_name
        values = daemon.stats_parser.feed(message)
        if values is not None:
            session = daemon.session_diagnostics
            increased = session.add_statistics(values) if session else {}
            self.logger.info("[%s] statistics: %s", name, format_statistics(values))
            if increased:
                self.logger.warning(
                    "[%s] audio problems since the last statistics: %s",
                    name,
                    ", ".join(f"{key.lower()} +{int(value)}" for key, value in increased.items()),
                )
            return
        if daemon.stats_parser.headings and " | " in message:
            # the heading line of the statistics
            return
        if is_stream_start(message):
            daemon.shairport_starting = False
            daemon.stream_started_at = time.monotonic()
        session = daemon.session_diagnostics
        trouble = session.add_message(message) if session else is_trouble_line(message)
        if trouble:
            self.logger.warning("[%s] shairport-sync: %s", name, message)
        elif daemon.shairport_starting:
            self.logger.debug("[%s] shairport-sync: %s", name, message)
        else:
            self.logger.info("[%s] shairport-sync: %s", name, message)

    def _start_session_tasks(self, daemon: _ReceiverDaemon) -> None:
        """Begin a session: enlarge the audio pipe and, with diagnostics on, observe it."""
        self._end_session_tasks(daemon)
        daemon.shairport_starting = False
        daemon.stream_started_at = time.monotonic()
        if self._diagnostics:
            daemon.session_diagnostics = SessionDiagnostics()
        daemon.backlog = BacklogTracker(pipe_bytes_per_second(self._airplay2))
        daemon.pipe_task = self.mass.create_task(self._watch_audio_pipe(daemon))

    def _on_stream_start(self, daemon: _ReceiverDaemon) -> None:
        """
        A stream starts or resumes: discard stale audio, and give the stream a moment.

        Audio left in the pipe from before (after a pause Music Assistant stops reading, and
        the stop of a session writes silence) would play first and delay this room.
        """
        daemon.stream_started_at = time.monotonic()
        if daemon.backlog is not None:
            daemon.backlog.reset()
        self.mass.create_task(self._discard_stale_audio(daemon))

    async def _discard_stale_audio(self, daemon: _ReceiverDaemon) -> None:
        """Discard the audio waiting in the pipe when a stream starts (see _on_stream_start)."""
        sample = check_audio_pipe(daemon.audio_pipe.path, AUDIO_PIPE_SIZE)
        if sample is None or not (stale := align_frames(sample[0])):
            return
        discarded = await asyncio.to_thread(discard_from_pipe, daemon.audio_pipe.path, stale)
        if not discarded:
            return
        if daemon.session_diagnostics is not None:
            daemon.session_diagnostics.stale_bytes += discarded
        bytes_per_second = pipe_bytes_per_second(self._airplay2)
        self.logger.info(
            "[%s] audio pipe: discarded %.0f ms of stale audio at the stream start",
            daemon.airplay_name,
            1000.0 * discarded / bytes_per_second,
        )

    async def _trim_backlog(self, daemon: _ReceiverDaemon, filled: int) -> None:
        """Discard a lasting backlog in the audio pipe, so the room stays in sync."""
        if daemon.backlog is None:
            return
        if (
            time.monotonic() - daemon.stream_started_at < STREAM_START_GRACE
            or daemon.pending_pause_task is not None
            or daemon.paused_player_id is not None
        ):
            # Music Assistant catches up with the start of a stream by itself, and stops
            # reading while the sender pauses (the stale audio goes at the resume)
            daemon.backlog.reset()
            return
        if not (excess := daemon.backlog.add(time.monotonic(), filled)):
            return
        daemon.backlog.reset()
        discarded = await asyncio.to_thread(discard_from_pipe, daemon.audio_pipe.path, excess)
        if not discarded:
            return
        if daemon.session_diagnostics is not None:
            daemon.session_diagnostics.trims += 1
            daemon.session_diagnostics.trimmed_bytes += discarded
        bytes_per_second = pipe_bytes_per_second(self._airplay2)
        self.logger.info(
            "[%s] audio pipe: Music Assistant lagged %.0f ms behind, discarded it to stay in sync",
            daemon.airplay_name,
            1000.0 * discarded / bytes_per_second,
        )

    def _end_session_tasks(self, daemon: _ReceiverDaemon) -> None:
        """End a session: stop watching the audio pipe and log the diagnostics summary."""
        if daemon.pipe_task is not None:
            daemon.pipe_task.cancel()
            daemon.pipe_task = None
        daemon.backlog = None
        session, daemon.session_diagnostics = daemon.session_diagnostics, None
        if session is not None:
            self.logger.info(
                "[%s] session summary: %s",
                daemon.airplay_name,
                session.summary(pipe_bytes_per_second(self._airplay2)),
            )

    async def _watch_audio_pipe(self, daemon: _ReceiverDaemon) -> None:
        """
        Keep the audio pipe between shairport-sync and Music Assistant large, and observe it.

        A pipe holds 64 KiB by default, at 48 kHz/32 bit only about 170 ms of audio: when
        Music Assistant falls behind for longer, shairport-sync has to wait and may drop
        audio. The pipe is enlarged to AUDIO_PIPE_SIZE whenever it is open (its size is
        lost when both ends close). With diagnostics on, its fill level is reported.
        """
        bytes_per_second = pipe_bytes_per_second(self._airplay2)
        window = PipeFillWindow()
        try:
            while True:
                await asyncio.sleep(PIPE_SAMPLE_INTERVAL)
                if daemon.follower:
                    # nobody reads the pipe of a room whose audio goes unused: opening it
                    # would only let shairport-sync write into it
                    continue
                sample = check_audio_pipe(daemon.audio_pipe.path, AUDIO_PIPE_SIZE)
                if sample is None:
                    continue
                filled, capacity, enlarged_from = sample
                if enlarged_from:
                    self.logger.debug(
                        "[%s] audio pipe enlarged from %d to %d KiB",
                        daemon.airplay_name,
                        enlarged_from // 1024,
                        capacity // 1024,
                    )
                elif capacity < AUDIO_PIPE_SIZE and not daemon.pipe_enlarge_failed:
                    daemon.pipe_enlarge_failed = True
                    self.logger.warning(
                        "Could not enlarge the audio pipe of '%s' (%d KiB, system limit in "
                        "/proc/sys/fs/pipe-max-size?)",
                        daemon.airplay_name,
                        capacity // 1024,
                    )
                await self._trim_backlog(daemon, filled)
                if daemon.session_diagnostics is None:
                    continue
                window.add(
                    filled,
                    capacity,
                    stream_starting=time.monotonic() - daemon.stream_started_at
                    < STREAM_START_GRACE,
                )
                if time.monotonic() - window.started >= PIPE_REPORT_INTERVAL:
                    self._report_pipe_window(daemon, window, bytes_per_second)
                    window = PipeFillWindow()
        finally:
            if window.samples:
                self._report_pipe_window(daemon, window, bytes_per_second)

    def _report_pipe_window(
        self, daemon: _ReceiverDaemon, window: PipeFillWindow, bytes_per_second: int
    ) -> None:
        """Log the fill levels of the audio pipe of one report interval."""
        session = daemon.session_diagnostics
        if not window.samples or session is None:
            return
        session.add_pipe_window(window)
        too_late, session.too_late_since_pipe_report = session.too_late_since_pipe_report, 0.0
        if window.ran_full:
            self.logger.warning(
                "[%s] %s (%s)",
                daemon.airplay_name,
                describe_full_pipe(too_late),
                window.describe(bytes_per_second),
            )
        else:
            self.logger.info(
                "[%s] audio pipe: %s", daemon.airplay_name, window.describe(bytes_per_second)
            )

    async def _setup_pipes_and_config(self, daemon: _ReceiverDaemon) -> None:
        """
        Set up named pipes and configuration file for shairport-sync.

        :raises: OSError if pipe or config file creation fails.
        """
        # Remove any existing pipes and config
        await self._cleanup_pipes_and_config(daemon)

        # Create named pipes for audio and metadata
        await daemon.audio_pipe.create()
        await daemon.metadata_pipe.create()
        if daemon.remote_pipe is not None:
            await daemon.remote_pipe.create()

        # Create configuration file
        await self._create_config_file(daemon)

    async def _cleanup_pipes_and_config(self, daemon: _ReceiverDaemon) -> None:
        """Clean up named pipes and configuration file."""
        await daemon.audio_pipe.remove()
        await daemon.metadata_pipe.remove()
        if daemon.remote_pipe is not None:
            await daemon.remote_pipe.remove()
        await check_output("rm", "-f", daemon.config_file)

    async def _create_config_file(self, daemon: _ReceiverDaemon) -> None:
        """Create a receiver's shairport-sync configuration file from the template."""
        # Read template
        template_path = os.path.join(os.path.dirname(__file__), "bin", "shairport-sync.conf")

        def _read_template() -> str:
            with open(template_path, encoding="utf-8") as f:
                return f.read()

        template = await asyncio.to_thread(_read_template)

        # Start at the connected player's current volume (0-100 mapped to -30.0...0.0 dB)
        player_volume: float | None = None
        if _player := self.mass.players.get_player(daemon.player_id):
            player_volume = _player.volume_level
        config_content = render_shairport_config(
            template,
            name=daemon.airplay_name,
            port=daemon.port,
            metadata_pipe=daemon.metadata_pipe.path,
            audio_pipe=daemon.audio_pipe.path,
            default_volume=airplay_volume_from_percent(player_volume),
            latency=daemon.latency,
            active_state_timeout=self.get_config_value(CONF_ACTIVE_STATE_TIMEOUT),
            airplay2=self._airplay2,
            remote_pipe=daemon.remote_pipe.path if daemon.remote_pipe else None,
            diagnostics=self._diagnostics,
        )

        # Write config file
        def _write_config() -> None:
            with open(daemon.config_file, "w", encoding="utf-8") as f:
                f.write(config_content)

        await asyncio.to_thread(_write_config)

    async def _publish_mdns_service(
        self, daemon: _ReceiverDaemon, proc: AsyncProcess | None, service: MdnsService
    ) -> None:
        """
        Publish, or refresh, the mDNS service a receiver's shairport-sync handed over.

        :param daemon: The receiver the service belongs to.
        :param proc: The shairport-sync process that handed the service over.
        :param service: The service to publish.
        """
        async with daemon.mdns_lock:
            # the process may have exited, and withdrawn its service, in the meantime
            if proc is None or proc is not daemon.shairport_proc or proc.closed:
                return
            service_type = f"{service.service_type}.local."
            # the instance name is a single DNS label of at most 63 bytes, and zeroconf
            # splits names at every dot: a one dot leader looks the same as a dot
            name = service.name.replace(".", "\u2024").encode()[:63].decode("utf-8", "ignore")
            # senders only learn the address Music Assistant is reached on, not those of
            # unrelated interfaces (e.g. Docker or VPN), unless no interface of this host
            # holds that address (e.g. a port-forwarded publish IP)
            ip = await self.mass.streams.get_source_ip() or self.mass.streams.publish_ip
            if interface_name_for_ip(ip):
                ips: tuple[str, ...] = (ip,)
            else:
                ips = await get_publish_ip_candidates(include_ipv6=True)
            aiozc = self.mass.discovery.aiozc
            try:
                info = AsyncServiceInfo(
                    service_type,
                    f"{name}.{service_type}",
                    port=service.port,
                    properties=service.txt,
                    addresses=[await get_ip_pton(address) for address in ips],
                    # a host name of our own: other mDNS responders on this host also
                    # answer for its host name, with addresses senders may not reach
                    server=f"better-airplay-receiver-{self.mass.server_id[:8]}.local.",
                )
                if service_type not in daemon.mdns_infos:
                    # no probing: the name derives from this host's MAC address, and a
                    # restart would otherwise trip over the previous process's goodbye
                    announcing = await aiozc.async_register_service(
                        info, cooperating_responders=True
                    )
                else:
                    announcing = await aiozc.async_update_service(info)
                daemon.mdns_infos[service_type] = info
                # hold the lock until the announcements are out: one sent after a later
                # goodbye would bring the withdrawn service back in the senders' caches
                await announcing
            except (ZeroconfError, OSError) as err:
                self.logger.warning(
                    "Unable to announce AirPlay receiver '%s' on the network: %s",
                    daemon.airplay_name,
                    err,
                )

    async def _unpublish_mdns_service(self, daemon: _ReceiverDaemon) -> None:
        """Withdraw the mDNS services published for a receiver, if any."""
        async with daemon.mdns_lock:
            infos = list(daemon.mdns_infos.values())
            daemon.mdns_infos.clear()
            for info in infos:
                try:
                    # wait for the goodbyes, so a receiver started right after (e.g. on a
                    # reload) announces its services after them
                    await (await self.mass.discovery.aiozc.async_unregister_service(info))
                except (ZeroconfError, OSError) as err:
                    # e.g. zeroconf already closed at shutdown
                    self.logger.debug("Unable to withdraw mDNS service %s: %s", info.name, err)

    async def _start_nqptp(self) -> None:
        """
        Start the NQPTP timing daemon the AirPlay 2 receivers share.

        :raises SetupFailedError: When NQPTP exits right away, typically because UDP
            ports 319/320 are taken.
        """
        assert self._nqptp_bin
        # NQPTP starts even when it gets the ports on IPv6 only (e.g. while Music Assistant's
        # AirPlay provider holds them on IPv4): senders time over IPv4, so check up front
        if taken := ptp_ports_taken():
            msg = (
                f"NQPTP, the timing service of AirPlay 2, can not start: UDP port(s) "
                f"{', '.join(map(str, taken))} are in use. {NQPTP_PORTS_HINT}"
            )
            raise SetupFailedError(msg)
        proc = AsyncProcess([self._nqptp_bin], stderr=True, name="nqptp")
        await proc.start()
        lines: list[str] = []

        async def _read() -> None:
            async for line in proc.iter_stderr():
                if line := line.strip():
                    lines.append(line)
                    self.logger.log(VERBOSE_LOG_LEVEL, "[nqptp] %s", line)

        reader = self.mass.create_task(_read())
        # nqptp binds its ports at once: an exit within this time is a failed start
        with suppress(TimeoutError):
            await asyncio.wait_for(proc.wait(), NQPTP_STARTUP_CHECK)
        if proc.returncode is not None:
            with suppress(TimeoutError):
                await asyncio.wait_for(reader, 2)
            await proc.close()
            detail = lines[-1] if lines else f"exit code {proc.returncode}"
            msg = (
                f"NQPTP, the timing service of AirPlay 2, could not start: {detail}. "
                f"{NQPTP_PORTS_HINT}"
            )
            raise SetupFailedError(msg)
        self._nqptp_proc = proc
        self._nqptp_task = self.mass.create_task(self._watch_nqptp(proc, reader))
        self.logger.debug("NQPTP started")

    async def _watch_nqptp(self, proc: AsyncProcess, reader: asyncio.Task[None]) -> None:
        """Restart NQPTP when it exits while the plugin runs."""
        await reader
        returncode = await proc.wait()
        if self._unload_called or proc is not self._nqptp_proc:
            return
        self.logger.warning("NQPTP exited (code %s), restarting it", returncode)
        await asyncio.sleep(NQPTP_RESTART_DELAY)
        if self._unload_called:
            return
        try:
            await self._start_nqptp()
        except SetupFailedError as err:
            self.logger.error("%s", err)

    async def _stop_nqptp(self) -> None:
        """Stop the NQPTP timing daemon, if it runs."""
        proc, self._nqptp_proc = self._nqptp_proc, None
        task, self._nqptp_task = self._nqptp_task, None
        if task is not None:
            task.cancel()
        if proc is not None:
            await proc.close()

    async def _write_silence_to_unblock_stream(self, daemon: _ReceiverDaemon) -> None:
        """
        Write silence to a receiver's audio pipe to unblock ffmpeg.

        When shairport-sync stops writing but ffmpeg is still reading,
        writing silence will cause ffmpeg to output a chunk, which lets the
        outer consumer make forward progress so the queue's cmd_stop can
        close the stream cleanly.

        We write enough silence to ensure ffmpeg outputs at least one chunk:
        one second of the pipe's PCM format.
        """
        self.logger.debug("Writing silence to audio pipe to unblock stream")
        silence = b"\x00" * pipe_bytes_per_second(self._airplay2)
        # the consumer reopens the pipe shortly after shairport-sync drops it, so the
        # nudge waits for it to come back instead of landing in that gap
        if not await daemon.audio_pipe.wait_for_reader(AUDIO_PIPE_READER_TIMEOUT):
            self.logger.debug("No reader on the audio pipe, skipping the silence write")
            return
        await daemon.audio_pipe.write(silence)

    def _clear_active_player(self, daemon: _ReceiverDaemon) -> None:
        """
        Clear a receiver's active player.

        Called when playback ends to reset the receiver's session state.
        """
        prev_player_id = daemon.active_player_id
        source_session = get_source_session(self.mass, prev_player_id) if prev_player_id else None
        daemon.active_player_id = None
        daemon.in_use_by_player = None
        daemon.active_session_id = None

        if prev_player_id:
            self.logger.debug("Playback ended on player %s, clearing active player", prev_player_id)
            # the player is not playing us any more, so it should stop saying it is
            self.mass.create_task(
                self.mass.players.deselect_source(
                    prev_player_id,
                    stop_playback=False,
                    provider_instance_id=self.instance_id,
                    source_id=daemon.player_id,
                    playback_session_id=(
                        source_session.playback_session_id if source_session else None
                    ),
                )
            )

    def _on_metadata_update(self, daemon: _ReceiverDaemon, metadata: dict[str, Any]) -> None:
        """
        Handle metadata updates from a receiver's shairport-sync daemon.

        :param daemon: The receiver daemon the update originates from.
        :param metadata: Dictionary containing metadata updates.
        """
        self.logger.log(VERBOSE_LOG_LEVEL, "Received metadata update: %s", metadata)

        # the metadata reader outlives the cancelled tasks for a moment during
        # teardown; a stopped daemon must not schedule new work from late events
        if daemon.stop_called:
            return

        if "mdns_service" in metadata:
            service: MdnsService = metadata["mdns_service"]
            if service.service_type == "_raop._tcp":
                # the receiver's id in the sender's speaker list (for per-speaker volume)
                daemon.speaker_id = speaker_id_from_raop_name(service.name)
            self.mass.create_task(
                self._publish_mdns_service(daemon, daemon.shairport_proc, service)
            )
            return

        if "stream_type" in metadata:
            if daemon.session_diagnostics is not None:
                daemon.session_diagnostics.stream_type = metadata["stream_type"]
            airplay2_session = metadata["stream_type"] in AIRPLAY2_STREAM_TYPES
            daemon.realtime_stream = metadata["stream_type"] == "Realtime"
            if airplay2_session != daemon.airplay2_session:
                daemon.airplay2_session = airplay2_session
                if self._uses_remote_pipe(daemon):
                    self.logger.info(
                        "AirPlay 2 sender on '%s' is controlled through shairport-sync",
                        daemon.airplay_name,
                    )
                self._refresh_source_caps(daemon)
            return

        if "dacp" in metadata:
            self._handle_dacp_update(daemon, metadata["dacp"])
            if "sender_name" not in metadata["dacp"]:
                return

        # Handle play state changes (shairport-sync's active state begin/end)
        if "play_state" in metadata:
            self._handle_play_state_change(daemon, metadata["play_state"])
            return

        # Handle metadata start (new track starting)
        if "metadata_start" in metadata:
            return

        # Handle volume changes from AirPlay client
        if "volume" in metadata:
            self._handle_volume_change(daemon, metadata["volume"])

        # Update source metadata fields
        self._update_source_metadata(daemon, metadata)

        # Handle cover art updates
        self._update_cover_art(daemon, metadata)

        # Push the metadata update through to the active queue item's streamdetails
        if daemon.in_use_by_player:
            update_source_metadata(
                self.mass,
                daemon.in_use_by_player,
                daemon.player_id,
                self.instance_id,
                daemon.stream_metadata,
            )

    def _handle_play_state_change(self, daemon: _ReceiverDaemon, play_state: str) -> None:
        """
        Handle the start, pause, resume or end of an AirPlay client's playback.

        :param daemon: The receiver daemon the state change originates from.
        :param play_state: The new play state ("playing", "flushed", "resumed", "paused",
            "unpaused", "began", "ended" or "stopped").
        """
        if daemon.stream_paused and play_state in ("playing", "resumed", "unpaused"):
            # paused by ending its stream: the audio of the next stream is the resume (a
            # paused client can set up its next stream before it plays on)
            self.logger.info("AirPlay sender on '%s' streams again", daemon.airplay_name)
            daemon.stream_paused = False
            self._cancel_pending_end(daemon)
            self._on_sender_resumed(daemon)
            return
        if play_state == "stopped" and not daemon.client_active:
            # the idle timeout after a disconnect, which ended the session already
            return
        if play_state == "began":
            if not daemon.client_active:
                # a client that connects again within the idle timeout of its last
                # session (ended by its disconnect) gets no new active state: its stream
                # begins the session
                self.logger.info(
                    "AirPlay sender on '%s' streams again after its session ended",
                    daemon.airplay_name,
                )
                play_state = "playing"
            else:
                if not daemon.stream_paused:
                    # a new stream right after the last one ended: no pause, nor a disconnect
                    self._cancel_pending_end(daemon)
                return
        if play_state == "ended":
            # a pause (AirPlay 2 realtime) or a disconnect: the connection tells them apart
            daemon.open_stream_pause = None
            self._cancel_pending_end(daemon)
            daemon.pending_end_task = self.mass.create_task(self._after_stream_end(daemon))
            return
        # AirPlay 2 pauses with the play rate, which a seek leaves alone: no wait needed
        pause_delay = FLUSH_PAUSE_DELAY
        if play_state in ("paused", "unpaused"):
            # only AirPlay 2 clients report the play rate (also when no stream type came
            # with the session, as after an idle timeout within one connection)
            if not daemon.airplay2_session:
                daemon.airplay2_session = True
                # it is controlled through shairport-sync now
                self._refresh_source_caps(daemon)
            # a stream with a play rate is buffered, not realtime
            daemon.realtime_stream = False
            pause_delay = 0.0
            play_state = "flushed" if play_state == "paused" else "resumed"
        elif daemon.airplay2_session and play_state in ("flushed", "resumed"):
            # an AirPlay 2 client flushes when it pauses or seeks, and the refill after a
            # flush ('prsm') comes while it is still paused: neither is a pause or resume
            if play_state == "resumed" and daemon.sender_paused and daemon.realtime_stream:
                # a realtime stream has no play rate: its audio after a pause is the resume
                self._on_sender_resumed(daemon)
                return
            if play_state == "resumed" and not daemon.sender_paused:
                # after a seek: what waits in the pipe is from before
                self._on_stream_start(daemon)
            return
        if play_state == "flushed":
            self._on_sender_paused(daemon, pause_delay)
            return
        if play_state == "stopped" and daemon.sender_paused and daemon.client_active:
            # no audio for the idle timeout because the client paused: the player stays
            # paused, and a resume plays on where it paused
            self.logger.info(
                "AirPlay sender on '%s' stays paused, until it resumes or disconnects",
                daemon.airplay_name,
            )
            return
        if play_state == "resumed":
            self._on_sender_resumed(daemon)
            return
        if play_state == "playing":
            if daemon.sender_paused and daemon.client_active:
                # the active state begins again after the idle timeout of a pause, when the
                # client plays on
                if daemon.realtime_stream or not daemon.airplay2_session:
                    # a realtime or classic client plays on: resume now, as its audio
                    # ('prsm') only comes once the player reads the pipe again (Music
                    # Assistant stops reading once its pause timed out)
                    self.logger.info(
                        "AirPlay sender on '%s' is active again: it plays on",
                        daemon.airplay_name,
                    )
                    self._on_sender_resumed(daemon)
                    return
                # a buffered client's play rate ('pres') resumes where it paused
                self.logger.info(
                    "AirPlay sender on '%s' is active again, still paused", daemon.airplay_name
                )
                return
            daemon.sender_paused = False
            self._set_client_active(daemon, True)
            self._on_stream_start(daemon)
            # a new client session replaces a start that still waits for its player
            self._stop_waiting(daemon)
            if self._group_rooms:
                # where it plays depends on the other rooms of its sender
                self._rooms_changed()
                return
            # Initiate playback via the standard play_media flow on the target player
            if not daemon.in_use_by_player:
                if daemon.pending_start_task and not daemon.pending_start_task.done():
                    # a start is already in flight; a second one would double play_media
                    # and leave the first task untracked for teardown cancellation
                    return
                target_player_id = self.mass.players.resolve_player_id(daemon.player_id)
                self.logger.info("Starting AirPlay playback on player %s", target_player_id)
                daemon.active_player_id = target_player_id
                daemon.pending_start_task = self.mass.create_task(
                    self._start_playback(daemon, target_player_id)
                )
        elif play_state == "stopped":
            self.logger.info("AirPlay playback stopped")
            daemon.sender_paused = False
            daemon.stream_paused = False
            daemon.open_stream_pause = None
            self._cancel_pending_end(daemon)
            # the next session reports its own stream type
            daemon.airplay2_session = False
            self._cancel_pending_pause(daemon)
            daemon.paused_player_id = None
            # Reset volume event flag for next session
            daemon.first_volume_event_received = False
            # Get the current player before clearing
            current_player_id = daemon.in_use_by_player
            # Clear active player state (also clears in_use_by_player)
            self._clear_active_player(daemon)
            self._stop_waiting(daemon)
            self._set_client_active(daemon, False)
            # Write silence to the pipe so ffmpeg can produce a chunk and notice the
            # stream has stopped; the stop command below closes the generator path.
            self.mass.create_task(self._write_silence_to_unblock_stream(daemon))
            if self._group_rooms:
                # the other rooms of the sender may play on: settling the rooms stops or
                # moves the sender's playback
                self._rooms_changed()
            # Track the stop so a new session cannot overtake it.
            elif current_player_id:
                daemon.pending_stop_task = self.mass.create_task(
                    self.mass.players.cmd_stop(current_player_id)
                )

    def _on_sender_paused(self, daemon: _ReceiverDaemon, delay: float) -> None:
        """
        Pause the player of a receiver whose AirPlay client paused.

        :param daemon: The receiver whose AirPlay client paused.
        :param delay: Seconds to wait for a resume first.
        """
        already_paused = daemon.sender_paused
        daemon.sender_paused = True
        if daemon.follower or daemon.pending_pause_task is not None:
            # a follower's audio plays nowhere: the leader's pause pauses the group
            return
        # the player the source plays on; while its stream restarts (a group that
        # changes) only the player it was started on is known
        player_id = daemon.in_use_by_player or daemon.active_player_id
        if player_id is None:
            self.logger.info(
                "AirPlay sender on '%s' paused, no player plays it", daemon.airplay_name
            )
            return
        if already_paused and daemon.paused_player_id == player_id:
            # e.g. the client confirms a pause that came from Music Assistant
            return
        self._schedule_pause(daemon, player_id, delay)

    def _schedule_pause(self, daemon: _ReceiverDaemon, player_id: str, delay: float) -> None:
        """Pause a player, after a delay in which a resume of the AirPlay client cancels it."""
        # the task starts right here: without a delay the pause is under way already, which a
        # resume must not cancel but wait for (see pausing_task)
        task = self.mass.create_task(self._pause_after_flush(daemon, player_id, delay=delay))
        if delay:
            daemon.pending_pause_task = task

    def _on_sender_resumed(self, daemon: _ReceiverDaemon) -> None:
        """Play on where the AirPlay client paused, now that it resumed."""
        daemon.sender_paused = False
        daemon.open_stream_pause = None
        if daemon.pending_pause_task is not None and not daemon.pending_pause_task.done():
            self.logger.info(
                "AirPlay sender on '%s' resumed at once, the player plays on",
                daemon.airplay_name,
            )
        self._cancel_pending_pause(daemon)
        self._on_stream_start(daemon)
        self._resume_playback(daemon)

    async def _after_stream_end(self, daemon: _ReceiverDaemon) -> None:
        """
        Tell a pause from a disconnect once the stream of an AirPlay client ended.

        An AirPlay 2 client streaming in realtime pauses by ending its stream and keeps its
        connection; a disconnect closes the connection. Watches the connection of a paused
        client, so a disconnect during the pause ends the session.
        """
        await asyncio.sleep(STREAM_END_CHECK_DELAY)
        connected = await self._sender_connected(daemon)
        if connected is None:
            # the connection can not be seen: only a paused client's stream end is its end
            daemon.pending_end_task = None
            if daemon.sender_paused:
                self._end_session(daemon)
            return
        if not connected:
            daemon.pending_end_task = None
            if daemon.sender_paused or daemon.client_active:
                self.logger.info("AirPlay sender on '%s' disconnected", daemon.airplay_name)
                self._end_session(daemon)
            return
        if not daemon.sender_paused:
            if not daemon.client_active:
                daemon.pending_end_task = None
                return
            self.logger.info(
                "AirPlay sender on '%s' ended its stream but stays connected: it paused",
                daemon.airplay_name,
            )
            daemon.stream_paused = True
            self._on_sender_paused(daemon, 0.0)
        while daemon.sender_paused:
            await asyncio.sleep(PAUSED_CONNECTION_POLL)
            if not daemon.sender_paused:
                break
            if await self._sender_connected(daemon) is False:
                daemon.pending_end_task = None
                self.logger.info(
                    "AirPlay sender on '%s' disconnected while paused", daemon.airplay_name
                )
                self._end_session(daemon)
                return
        daemon.pending_end_task = None

    def _end_session(self, daemon: _ReceiverDaemon) -> None:
        """End the session of an AirPlay client that disconnected (also while paused)."""
        daemon.sender_paused = False
        daemon.stream_paused = False
        self._handle_play_state_change(daemon, "stopped")
        # the next client may send no title or cover: do not show those of this one
        daemon.stream_metadata = StreamMetadata(
            title="", description=daemon.stream_metadata.description
        )
        if daemon.metadata_reader is not None:
            daemon.metadata_reader.cover_art_bytes = None

    async def _sender_connected(self, daemon: _ReceiverDaemon) -> bool | None:
        """Tell whether an AirPlay client is connected to a receiver; None if unknown."""
        tables = await asyncio.to_thread(read_tcp_tables)
        if tables is None:
            return None
        return has_established_connection(tables, daemon.port)

    def _cancel_pending_end(self, daemon: _ReceiverDaemon) -> None:
        """Stop telling a pause from a disconnect after a stream ended (and the watch)."""
        if daemon.pending_end_task is not None:
            daemon.pending_end_task.cancel()
            daemon.pending_end_task = None

    def _resume_playback(self, daemon: _ReceiverDaemon) -> None:
        """
        Play a receiver's source again where it paused, once its AirPlay client resumed.

        The player it paused on, or else the player it was last started on while no stream
        plays it (Music Assistant ends the stream of a paused source).
        """
        player_id = daemon.paused_player_id
        daemon.paused_player_id = None
        if player_id is None and not daemon.follower and daemon.in_use_by_player is None:
            player_id = daemon.active_player_id
        if player_id is None:
            self.logger.debug(
                "AirPlay sender on '%s' resumed (playing on %s)",
                daemon.airplay_name,
                daemon.in_use_by_player or "no player",
            )
            return
        self.logger.info("AirPlay playback resumed, playing on player %s", player_id)
        daemon.active_player_id = player_id
        previous = daemon.pending_start_task
        daemon.pending_start_task = self.mass.create_task(
            self._start_after(daemon, player_id, previous, daemon.pausing_task)
        )

    async def _start_after(
        self,
        daemon: _ReceiverDaemon,
        player_id: str,
        previous: asyncio.Task[None] | None,
        pausing: asyncio.Task[None] | None = None,
    ) -> None:
        """Start playback on a player, once a start or a pause still under way went through."""
        for task, what in ((pausing, "pause"), (previous, "start")):
            if task is not None and not task.done():
                self.logger.info("Resuming on %s once the %s under way is done", player_id, what)
                await self._wait_for_task(task)
        if not daemon.client_active:
            return
        if daemon.sender_paused:
            # paused again meanwhile: the next resume plays on
            if daemon.paused_player_id is None:
                daemon.paused_player_id = player_id
            return
        await self._start_playback(daemon, player_id)

    async def _wait_for_task(self, task: asyncio.Task[None]) -> None:
        """Wait until a start or a pause under way is done, however it ends, within limits."""
        await asyncio.wait({task}, timeout=START_WAIT_TIMEOUT)

    async def _pause_after_flush(
        self, daemon: _ReceiverDaemon, player_id: str, delay: float = FLUSH_PAUSE_DELAY
    ) -> None:
        """
        Show the player as paused once a flush of the AirPlay client is not followed by a resume.

        :param daemon: The receiver whose AirPlay client flushed.
        :param player_id: The player streaming the receiver's source.
        :param delay: Seconds to wait for a resume first (0: the pause came from us).
        """
        if delay:
            await asyncio.sleep(delay)
        daemon.pending_pause_task = None
        if daemon.in_use_by_player not in (None, player_id):
            self.logger.info(
                "AirPlay sender on '%s' paused, but player %s plays it now, not %s",
                daemon.airplay_name,
                daemon.in_use_by_player,
                player_id,
            )
            return
        self.logger.info(
            "AirPlay sender on '%s' paused, pausing player %s", daemon.airplay_name, player_id
        )
        daemon.paused_player_id = player_id
        # a resume that comes while Music Assistant still pauses waits for the pause, else
        # the pause could land after the resume and leave the player paused
        daemon.pausing_task = asyncio.current_task()
        try:
            await self._pause_player(daemon, player_id)
        finally:
            if daemon.pausing_task is asyncio.current_task():
                daemon.pausing_task = None

    async def _pause_player(self, daemon: _ReceiverDaemon, player_id: str) -> None:
        """Pause a player in Music Assistant, once a start under way went through."""
        start = daemon.pending_start_task
        if start is not None and not start.done():
            # else the start could land after the pause, and leave the player playing
            await self._wait_for_task(start)
            if not daemon.sender_paused:
                # resumed meanwhile: that start waits for this pause, and plays on
                return
        # shairport-sync writes nothing while paused, so the stream of the player would wait
        # for audio until it stalls, and a speaker (Sonos) waiting on it is slow to take the
        # stop that silences it
        self.mass.create_task(self._write_silence_to_unblock_stream(daemon))
        try:
            await self.mass.players.pause_audio_source(
                player_id, daemon.player_id, self.instance_id
            )
        except Exception as err:  # noqa: BLE001 - player code, a resume still plays on
            self.logger.warning("Could not pause player %s: %s", player_id, err)

    def _cancel_pending_pause(self, daemon: _ReceiverDaemon) -> None:
        """Cancel the pause a flush of the AirPlay client scheduled, if it is still waiting."""
        if daemon.pending_pause_task is not None:
            daemon.pending_pause_task.cancel()
            daemon.pending_pause_task = None

    async def _start_playback(self, daemon: _ReceiverDaemon, target_player_id: str) -> None:
        """Start playback after any pending stop completes, or once the player can play."""
        pending_stop_task = daemon.pending_stop_task
        if pending_stop_task is not None:
            # Await (even if already done) so a failed stop's exception is retrieved,
            # and continue regardless of how it failed: a stop that can't complete must
            # not keep the next session from starting. The reference is cleared only
            # after the await so concurrent starts (rapid "playing" events before the
            # stream is claimed) all await the same stop instead of racing past it.
            try:
                await pending_stop_task
            except Exception as err:  # noqa: BLE001 - a failed stop must not block the next session
                self.logger.warning("Failed to stop previous AirPlay playback: %s", err)
            # Don't clear a newer stop that replaced ours while we were awaiting.
            if daemon.pending_stop_task is pending_stop_task:
                daemon.pending_stop_task = None
        try:
            await self.mass.player_queues.play_media(target_player_id, str(daemon.audio_source.uri))
        except (PlayerUnavailableError, PlayerCommandFailed):
            if can_start_playback(self.mass, target_player_id):
                raise
            # the AirPlay client starts no new session while it keeps streaming, so the
            # start waits for the player (or a member of a group player) to come back,
            # unless another player took the source meanwhile
            if daemon.client_active and not daemon.in_use_by_player:
                self.logger.info(
                    "Player %s cannot play right now, AirPlay playback starts once it can",
                    target_player_id,
                )
                self._wait_for_player(daemon, target_player_id)

    def _wait_for_player(self, daemon: _ReceiverDaemon, player_id: str) -> None:
        """
        Start a receiver's playback on a player as soon as that player can play.

        :param daemon: The receiver whose playback could not start.
        :param player_id: The player to start the playback on.
        """
        self._stop_waiting(daemon)
        daemon.waiting_player_id = player_id
        # any player can be a member that makes a group player playable
        daemon.unsubscribe_waiting = self.mass.subscribe(
            partial(self._on_waiting_player_event, daemon),
            event_filter=(EventType.PLAYER_ADDED, EventType.PLAYER_UPDATED),
        )

    def _stop_waiting(self, daemon: _ReceiverDaemon) -> None:
        """Stop waiting for a player to start a receiver's playback on."""
        daemon.waiting_player_id = None
        if daemon.unsubscribe_waiting is not None:
            daemon.unsubscribe_waiting()
            daemon.unsubscribe_waiting = None

    def _on_waiting_player_event(self, daemon: _ReceiverDaemon, _event: MassEvent) -> None:
        """Start the playback that waits for its player, once that player can play."""
        # an event dispatched before the wait ended can still arrive afterwards
        player_id = daemon.waiting_player_id
        if player_id is None or not can_start_playback(self.mass, player_id):
            return
        self._stop_waiting(daemon)
        self.logger.info("Player %s can play again, starting AirPlay playback", player_id)
        daemon.pending_start_task = self.mass.create_task(self._start_playback(daemon, player_id))

    def _set_client_active(self, daemon: _ReceiverDaemon, active: bool) -> None:
        """
        Record whether an AirPlay client streams to a receiver.

        While one does, the receiver's source can be selected on a player.

        :param daemon: The receiver the AirPlay client streams to.
        :param active: Whether an AirPlay client streams to the receiver.
        """
        if daemon.client_active == active:
            return
        daemon.client_active = active
        if active:
            daemon.client_active_since = time.monotonic()
            self._start_session_tasks(daemon)
        else:
            daemon.follower = False
            daemon.last_sender_volume = daemon.last_volume_sent = None
            self._end_session_tasks(daemon)
        self._refresh_source_caps(daemon)

    def _handle_volume_change(self, daemon: _ReceiverDaemon, volume: int) -> None:
        """
        Handle volume changes from AirPlay client (iOS/macOS device).

        ignore_volume_control = "yes" means shairport-sync doesn't do software volume control,
        but we still receive volume level changes from the client to apply to the player.

        :param daemon: The receiver daemon the volume change originates from.
        :param volume: The new volume level (0-100).
        """
        previous_sender_volume = daemon.last_sender_volume
        daemon.last_sender_volume = volume
        # A session begins with volumes nobody set just now: the default_airplay_volume of
        # shairport-sync, then the slider's position. They must not override the player's
        # volume, but the first change made at the sender after them counts.
        if (
            not daemon.first_volume_event_received
            or not daemon.client_active
            or time.monotonic() - daemon.client_active_since < VOLUME_START_WINDOW
        ):
            daemon.first_volume_event_received = True
            self.logger.debug(
                "Received initial AirPlay volume (%s%%), skipping to preserve player volume",
                volume,
            )
            return
        # the sender reporting back a volume we just sent it (give or take rounding); in a
        # speaker group it may first report the steps of the change (master, then speaker)
        if daemon.last_volume_sent is not None:
            since_sent = time.monotonic() - daemon.last_volume_sent_at
            if since_sent < VOLUME_STEP_WINDOW or (
                abs(volume - daemon.last_volume_sent) <= 1 and since_sent < VOLUME_ECHO_WINDOW
            ):
                return
        if previous_sender_volume == volume:
            return

        # the player of the room; while the sender's rooms play as a group, every receiver
        # sets the volume of its own room within the group
        player_id = self._volume_player(daemon)
        if not player_id:
            return

        self.logger.debug(
            "AirPlay client volume changed to %s%%, applying to player %s",
            volume,
            player_id,
        )
        daemon.last_sender_change_at = time.monotonic()
        self.mass.create_task(self._set_player_volume(player_id, volume))

    async def _set_player_volume(self, player_id: str, volume: int) -> None:
        """Set the volume of a player to the sender's, if the player can."""
        try:
            await self.mass.players.cmd_volume_set(player_id, volume)
        except (UnsupportedFeaturedException, PlayerCommandFailed, PlayerUnavailableError) as err:
            self.logger.debug("Could not set the volume of player %s: %s", player_id, err)

    def _update_source_metadata(self, daemon: _ReceiverDaemon, metadata: dict[str, Any]) -> None:
        """
        Update a receiver's source metadata fields from AirPlay metadata.

        :param daemon: The receiver daemon the update originates from.
        :param metadata: Dictionary containing metadata updates.
        """
        # Update individual metadata fields
        if "title" in metadata:
            daemon.stream_metadata.title = metadata["title"]

        if "artist" in metadata:
            daemon.stream_metadata.artist = metadata["artist"]

        if "album" in metadata:
            daemon.stream_metadata.album = metadata["album"]

        if "duration" in metadata:
            daemon.stream_metadata.duration = metadata["duration"]

        if "elapsed_time" in metadata:
            daemon.stream_metadata.elapsed_time = metadata["elapsed_time"]
            # Always set elapsed_time_last_updated to current time when we receive elapsed_time
            daemon.stream_metadata.elapsed_time_last_updated = time.time()

    def _update_cover_art(self, daemon: _ReceiverDaemon, metadata: dict[str, Any]) -> None:
        """
        Update a receiver's cover art image URL from AirPlay metadata.

        :param daemon: The receiver daemon the update originates from.
        :param metadata: Dictionary containing metadata updates.
        """
        if (
            "cover_art_timestamp" in metadata
            and daemon.metadata_reader
            and daemon.metadata_reader.cover_art_bytes
        ):
            # Use a content hash in the path so each unique image gets its own
            # thumbnail cache entry (the thumbnail cache is keyed on provider+path).
            img_hash = hashlib.md5(
                daemon.metadata_reader.cover_art_bytes, usedforsecurity=False
            ).hexdigest()[:8]
            image = MediaItemImage(
                type=ImageType.THUMB,
                path=daemon.cover_art_path(img_hash),
                provider=self.instance_id,
                remotely_accessible=False,
            )
            daemon.stream_metadata.image_url = self.mass.metadata.get_image_url(image)
        elif daemon.metadata_reader and daemon.metadata_reader.cover_art_bytes:
            if not daemon.stream_metadata.image_url:
                img_hash = hashlib.md5(
                    daemon.metadata_reader.cover_art_bytes, usedforsecurity=False
                ).hexdigest()[:8]
                image = MediaItemImage(
                    type=ImageType.THUMB,
                    path=daemon.cover_art_path(img_hash),
                    provider=self.instance_id,
                    remotely_accessible=False,
                )
                daemon.stream_metadata.image_url = self.mass.metadata.get_image_url(image)

    # --- grouping the rooms of a sender (setting "group_rooms") ---

    def _grouped_sender(self, daemon: _ReceiverDaemon) -> SenderRooms | None:
        """Return the sender of a receiver while the sender's rooms play as a group."""
        if not self._group_rooms or daemon.sender_key is None:
            return None
        sender = self._senders.get(daemon.sender_key)
        if sender is None or sender.group_player_id is None:
            return None
        if daemon.player_id not in sender.rooms:
            return None
        return sender

    def _volume_player(self, daemon: _ReceiverDaemon) -> str | None:
        """Return the player the sender's volume of a receiver applies to."""
        if self._grouped_sender(daemon) is not None:
            return self.mass.players.resolve_player_id(daemon.player_id)
        return daemon.in_use_by_player

    def _rooms_changed(self) -> None:
        """A room started or stopped: settle the rooms of the senders shortly."""
        self._rooms_dirty = True
        if self._settle_task is None or self._settle_task.done():
            self._settle_task = self.mass.create_task(self._settle_rooms())

    async def _settle_rooms(self) -> None:
        """Settle the rooms of the senders, once the rooms an iPhone picked all started."""
        while self._rooms_dirty and not self._unload_called:
            self._rooms_dirty = False
            await asyncio.sleep(GROUP_SETTLE)
            async with self._group_lock:
                try:
                    await self._apply_rooms()
                except Exception:  # a failed grouping must not stop the next one
                    self.logger.exception("Could not group the AirPlay rooms")

    async def _apply_rooms(self) -> None:
        """Put the rooms each sender streams to on its own player, or on the sender's group."""
        streaming = sorted(
            (
                daemon
                for daemon in self._daemons.values()
                if daemon.client_active and not daemon.stop_called
            ),
            key=lambda daemon: daemon.client_active_since,
        )
        rooms_of: dict[str, list[_ReceiverDaemon]] = {}
        for daemon in streaming:
            remote = daemon.remote
            daemon.sender_key = sender_key(
                remote.client_ip if remote else None,
                remote.dacp_id if remote else None,
                daemon.player_id,
            )
            rooms_of.setdefault(daemon.sender_key, []).append(daemon)
        # senders that stopped first: a room they free may start for another sender
        for key in [key for key in self._senders if key not in rooms_of]:
            await self._end_sender(self._senders.pop(key))
        for key, daemons in rooms_of.items():
            sender = self._senders.setdefault(key, SenderRooms(key))
            sender.rooms = [daemon.player_id for daemon in daemons]
            for daemon in daemons:
                if daemon.remote is not None and daemon.remote.sender_name:
                    sender.name = daemon.remote.sender_name
            await self._settle_sender(sender, daemons)

    async def _settle_sender(self, sender: SenderRooms, daemons: list[_ReceiverDaemon]) -> None:
        """
        Play the audio of one room of a sender where the sender's rooms should hear it.

        Every sender plays on its own group, even with one room, with the audio of the
        leading room; the audio of the other rooms goes unused.
        """
        leader_id = choose_leader(sender.rooms, sender.leader)
        leader = self._daemons.get(leader_id) if leader_id else None
        if leader is None:
            return
        group_id = await self._ensure_group(sender, daemons)
        if group_id is None:
            # no group: every room plays on its own, as without grouping
            await self._play_rooms_apart(sender, daemons)
            return
        target = group_id
        for daemon in daemons:
            follower = daemon is not leader
            if daemon.follower and not follower:
                # its audio is used again: what waits in its pipe is from before
                self._on_stream_start(daemon)
            daemon.follower = follower
        if (sender.leader, sender.target) != (leader_id, target) or (
            # its session ended and began again before the rooms settled
            leader.active_player_id is None
        ):
            sender.leader, sender.target = leader_id, target
            self.logger.info(
                "AirPlay sender %s plays to %s: playing '%s' on group %s",
                sender.name or sender.key,
                ", ".join(daemon.airplay_name for daemon in daemons),
                leader.airplay_name,
                target,
            )
            if leader.sender_paused:
                # nothing to play yet: the resume starts it there
                leader.active_player_id = leader.paused_player_id = target
                return
            await self._play_on(leader, target)

    async def _play_rooms_apart(self, sender: SenderRooms, daemons: list[_ReceiverDaemon]) -> None:
        """Play every room of a sender on its own player (when no group can be made)."""
        sender.leader = sender.target = None
        for daemon in daemons:
            if daemon.follower:
                self._on_stream_start(daemon)
            daemon.follower = False
            own = self.mass.players.resolve_player_id(daemon.player_id)
            if daemon.active_player_id != own:
                await self._play_on(daemon, own)
        if sender.group_player_id is not None:
            await self._remove_group(sender)

    async def _play_on(self, daemon: _ReceiverDaemon, player_id: str) -> None:
        """Start a receiver's audio on a player, and wait until the start went through."""
        self.logger.info("Starting AirPlay playback on player %s", player_id)
        daemon.active_player_id = player_id
        daemon.pending_start_task = task = self.mass.create_task(
            self._start_playback(daemon, player_id)
        )
        try:
            await task
        except Exception as err:  # noqa: BLE001 - player code: the other rooms go on
            self.logger.warning("Could not start AirPlay playback on %s: %s", player_id, err)

    def _room_members(self, daemon: _ReceiverDaemon) -> list[str]:
        """
        Return the speakers of a receiver's room, which a group of a sender is made of.

        A room whose player is a group player contributes its members: Music Assistant
        makes no group of groups.
        """
        player_id = self.mass.players.resolve_player_id(daemon.player_id)
        player = self.mass.players.get_player(player_id)
        if player is None:
            return []
        if player.type != PlayerType.GROUP:
            return [player_id]
        members = list(player.static_group_members) or list(player.group_members)
        speakers = []
        for member_id in members:
            member = self.mass.players.get_player(member_id)
            if member_id != player_id and member is not None and member.type != PlayerType.GROUP:
                speakers.append(member_id)
        return speakers

    def _sync_group_provider(self) -> str | None:
        """Return the instance of Music Assistant's "Sync Group Player" provider, if loaded."""
        for provider in self.mass.providers:
            if provider.domain == "sync_group":
                return provider.instance_id
        return None

    async def _ensure_group(
        self, sender: SenderRooms, daemons: list[_ReceiverDaemon]
    ) -> str | None:
        """
        Create the group of a sender, or bring its members up to date.

        :return: The group player, or None when the rooms can not be grouped.
        """
        members = unique([member for daemon in daemons for member in self._room_members(daemon)])
        if not members:
            return None
        if sender.group_player_id and self.mass.players.get_player(sender.group_player_id):
            add, remove = member_changes(sender.group_members, members)
            if add or remove:
                try:
                    await self.mass.players.cmd_set_members(
                        sender.group_player_id,
                        player_ids_to_add=add or None,
                        player_ids_to_remove=remove or None,
                    )
                except Exception as err:  # noqa: BLE001 - player code
                    self.logger.warning(
                        "Could not change the members of %s: %s", sender.group_player_id, err
                    )
                    return sender.group_player_id
                sender.group_members = members
                self.logger.info(
                    "Group %s of AirPlay sender %s now plays on %s",
                    sender.group_player_id,
                    sender.name or sender.key,
                    ", ".join(members),
                )
            return sender.group_player_id
        sender.group_player_id = None
        provider = self._sync_group_provider()
        if provider is None:
            if not self._warned_no_sync_group:
                self._warned_no_sync_group = True
                self.logger.warning(
                    "Grouping AirPlay rooms needs the 'Sync Group Player' provider of Music "
                    "Assistant; the rooms play on their own"
                )
            return None
        await self._remove_leftover_groups(wait=False)
        name = group_name(sender.name, {player.name for player in self.mass.players})
        try:
            group = await self.mass.players.create_group_player(provider, name, members, True)
        except Exception as err:  # noqa: BLE001 - player code: the rooms play on their own
            self.logger.warning("Could not create the group %s: %s", name, err)
            return None
        self._group_store.add(group.player_id)
        sender.group_player_id = group.player_id
        sender.group_members = members
        joined = list(group.static_group_members) or list(group.group_members)
        if left_out := [member for member in members if member not in joined]:
            self.logger.warning(
                "Music Assistant left %s out of group %s (they can not play together)",
                ", ".join(left_out),
                name,
            )
        self.logger.info(
            "Created group '%s' (%s) for AirPlay sender %s with %s",
            name,
            group.player_id,
            sender.name or sender.key,
            ", ".join(joined or members),
        )
        return group.player_id

    async def _remove_group(self, sender: SenderRooms) -> None:
        """Remove the temporary group of a sender."""
        group_id, sender.group_player_id = sender.group_player_id, None
        sender.group_members = []
        if group_id is None:
            return
        if sender.target == group_id:
            sender.target = None
        try:
            if self.mass.players.get_player(group_id) is not None:
                with suppress(Exception):
                    await self.mass.players.cmd_stop(group_id)
                await self.mass.players.remove_group_player(group_id)
            self._group_store.remove(group_id)
            self.logger.info("Removed group %s of AirPlay sender %s", group_id, sender.name)
        except Exception as err:  # noqa: BLE001 - removed again at the next start
            self.logger.warning("Could not remove the group %s: %s", group_id, err)

    async def _end_sender(self, sender: SenderRooms) -> None:
        """A sender stopped streaming to all its rooms: stop its playback, remove its group."""
        if sender.target is not None and sender.target != sender.group_player_id:
            with suppress(Exception):
                await self.mass.players.cmd_stop(sender.target)
        sender.leader = sender.target = None
        await self._remove_group(sender)

    async def _remove_leftover_groups(self, wait: bool = True) -> None:
        """
        Remove the groups of senders that were left over (a crash, a restart mid-session).

        Only the group players the plugin created itself, as recorded, are removed.

        :param wait: Give the "Sync Group Player" provider time to load its groups first.
        """
        if wait:
            await asyncio.sleep(30)
            if self._unload_called:
                # reloaded meanwhile: the groups may be those of the new instance
                return
        current = {sender.group_player_id for sender in self._senders.values()}
        for group_id in self._group_store.load():
            if group_id in current or self.mass.players.get_player(group_id) is None:
                continue
            try:
                await self.mass.players.remove_group_player(group_id)
            except Exception as err:  # noqa: BLE001 - tried again at the next start
                self.logger.debug("Could not remove the leftover group %s: %s", group_id, err)
                continue
            self._group_store.remove(group_id)
            self.logger.info("Removed the leftover AirPlay group %s", group_id)
        self._group_store.prune()


def airplay_mode_config_entry() -> ConfigEntry:
    """Return the AirPlay version config entry (labels in strings.json)."""
    return ConfigEntry(
        key=CONF_AIRPLAY_MODE,
        type=ConfigEntryType.STRING,
        required=False,
        default_value=DEFAULT_AIRPLAY_MODE,
        options=[
            # keywords: the order of value and title differs between model versions
            ConfigValueOption(value=AIRPLAY_MODE_1, title="AirPlay 1 (classic)"),
            ConfigValueOption(value=AIRPLAY_MODE_2, title="AirPlay 2 (multi-room)"),
        ],
    )


def latency_config_entries() -> tuple[ConfigEntry, ...]:
    """Return the latency and remote control config entries (labels in strings.json)."""
    return (
        ConfigEntry(
            key=CONF_LATENCY_OFFSET,
            type=ConfigEntryType.INTEGER,
            required=False,
            default_value=DEFAULT_LATENCY_OFFSET_MS,
            range=(LATENCY_OFFSET_MIN_MS, LATENCY_OFFSET_MAX_MS),
        ),
        ConfigEntry(
            key=CONF_PLAYER_LATENCY_OFFSETS,
            type=ConfigEntryType.STRING,
            required=False,
            default_value="",
        ),
        ConfigEntry(
            key=CONF_REMOTE_CONTROL,
            type=ConfigEntryType.BOOLEAN,
            required=False,
            default_value=True,
        ),
        ConfigEntry(
            key=CONF_SYNC_VOLUME_TO_SENDER,
            type=ConfigEntryType.BOOLEAN,
            required=False,
            default_value=True,
            depends_on=CONF_REMOTE_CONTROL,
        ),
        ConfigEntry(
            key=CONF_FIXED_LATENCY,
            type=ConfigEntryType.INTEGER,
            required=False,
            default_value=0,
            range=(0, FIXED_LATENCY_MAX_MS),
            advanced=True,
        ),
        ConfigEntry(
            key=CONF_ACTIVE_STATE_TIMEOUT,
            type=ConfigEntryType.INTEGER,
            required=False,
            default_value=DEFAULT_ACTIVE_STATE_TIMEOUT_S,
            range=(ACTIVE_STATE_TIMEOUT_MIN_S, ACTIVE_STATE_TIMEOUT_MAX_S),
            advanced=True,
        ),
        ConfigEntry(
            key=CONF_GROUP_ROOMS,
            type=ConfigEntryType.BOOLEAN,
            required=False,
            default_value=True,
        ),
        ConfigEntry(
            key=CONF_DIAGNOSTICS,
            type=ConfigEntryType.BOOLEAN,
            required=False,
            default_value=False,
            advanced=True,
        ),
    )


def check_audio_pipe(path: str, size: int) -> tuple[int, int, int] | None:
    """
    Enlarge a named pipe to a size, and return how full it is (Linux only).

    Opens the pipe for reading without blocking and closes it again at once, without reading
    from it. Never for writing: Music Assistant's reader waits for a writer when it opens the
    pipe, and would take a writer that comes and goes as the end of the stream.

    :param path: The named pipe.
    :param size: The capacity to enlarge it to, if it is smaller.
    :return: The bytes in the pipe, its capacity and the capacity it was enlarged from (0
        when it was not), or None when the pipe can't be read.
    """
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        capacity = fcntl.fcntl(fd, fcntl.F_GETPIPE_SZ)
        enlarged_from = 0
        if capacity < size:
            try:
                new_capacity = fcntl.fcntl(fd, fcntl.F_SETPIPE_SZ, size)
            except OSError:
                pass
            else:
                enlarged_from, capacity = capacity, new_capacity
        filled = struct.unpack("i", fcntl.ioctl(fd, termios.FIONREAD, b"\0\0\0\0"))[0]
    except (OSError, AttributeError):
        return None
    finally:
        os.close(fd)
    return filled, capacity, enlarged_from


def discard_from_pipe(path: str, size: int, timeout: float = 1.0) -> int:
    """
    Read and discard audio from the front of a named pipe, in whole frames.

    Music Assistant's reader keeps reading meanwhile. Only whole frames are discarded, so
    its stream stays aligned: if the pipe runs empty in the middle of a frame, this waits
    for the rest of it.

    :param path: The named pipe.
    :param size: The bytes to discard at most (rounded down to whole frames).
    :param timeout: How long to wait for the rest of a frame.
    :return: The bytes discarded, a multiple of the frame size unless the writer vanished.
    """
    target = align_frames(size)
    if not target:
        return 0
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except OSError:
        return 0
    discarded = 0
    deadline = time.monotonic() + timeout
    try:
        while discarded < target or discarded % PIPE_FRAME_BYTES:
            goal = target if discarded < target else discarded + (-discarded % PIPE_FRAME_BYTES)
            try:
                chunk = os.read(fd, goal - discarded)
            except BlockingIOError:
                chunk = None
            except OSError:
                break
            if chunk:
                discarded += len(chunk)
                continue
            if chunk == b"" or not discarded % PIPE_FRAME_BYTES:
                # no writer, or the pipe ran empty at a frame boundary: done
                break
            if (remaining := deadline - time.monotonic()) <= 0:
                break
            select.select([fd], [], [], remaining)
    finally:
        os.close(fd)
    return discarded
