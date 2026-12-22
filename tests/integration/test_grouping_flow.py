"""
The rooms of an AirPlay sender as a temporary group (setting "group_rooms").

Runs the provider's grouping against a stand-in for Music Assistant's player controller,
which records what the plugin asks of it.
"""

from __future__ import annotations

import asyncio
import contextlib
import pathlib
import time
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest
from music_assistant_models.enums import PlayerType

if TYPE_CHECKING:
    from music_assistant.mass import MusicAssistant

GROUP = PlayerType.GROUP
PLAYER = PlayerType.PLAYER


class FakePlayers:
    """Music Assistant's player controller, as far as the grouping uses it."""

    def __init__(self, players: dict[str, SimpleNamespace]) -> None:
        self.players = players
        self.calls: list[tuple[Any, ...]] = []
        self.created = 0

    def __iter__(self):
        return iter(self.players.values())

    def resolve_player_id(self, player_id: str) -> str:
        return player_id

    def get_player(self, player_id: str) -> SimpleNamespace | None:
        return self.players.get(player_id)

    async def create_group_player(
        self, provider: str, name: str, members: list[str], dynamic: bool
    ) -> SimpleNamespace:
        self.created += 1
        player_id = f"syncgroup_{self.created}"
        group = SimpleNamespace(
            player_id=player_id,
            name=name,
            type=GROUP,
            static_group_members=list(members),
            group_members=list(members),
        )
        self.players[player_id] = group
        self.calls.append(("create", provider, name, tuple(members), dynamic))
        return group

    async def cmd_set_members(
        self,
        target_player: str,
        player_ids_to_add: list[str] | None = None,
        player_ids_to_remove: list[str] | None = None,
    ) -> None:
        self.calls.append(
            (
                "members",
                target_player,
                tuple(player_ids_to_add or ()),
                tuple(player_ids_to_remove or ()),
            )
        )

    async def remove_group_player(self, player_id: str) -> None:
        self.players.pop(player_id, None)
        self.calls.append(("remove", player_id))

    async def cmd_volume_set(self, player_id: str, volume: int) -> None:
        self.calls.append(("volume", player_id, volume))

    async def cmd_stop(self, player_id: str) -> None:
        self.calls.append(("stop", player_id))

    async def pause_audio_source(self, player_id: str, source_id: str, provider: str) -> None:
        self.calls.append(("pause", player_id, source_id))


def _player(
    player_id: str, kind: PlayerType = PLAYER, members: list[str] | None = None
) -> SimpleNamespace:
    return SimpleNamespace(
        player_id=player_id,
        name=player_id,
        type=kind,
        static_group_members=members or [],
        group_members=members or [],
    )


def _daemon(player_id: str, client_ip: str, since: float) -> SimpleNamespace:
    return SimpleNamespace(
        player_id=player_id,
        airplay_name=f"{player_id} | Music Assistant",
        client_active=True,
        client_active_since=since,
        stop_called=False,
        remote=SimpleNamespace(client_ip=client_ip, dacp_id=None, sender_name="Test"),
        sender_key=None,
        follower=False,
        active_player_id=None,
        in_use_by_player=None,
        pending_start_task=None,
        stream_started_at=0.0,
        backlog=None,
        sender_paused=False,
        pending_pause_task=None,
        paused_player_id=None,
        first_volume_event_received=False,
        airplay2_session=True,
        stream_paused=False,
        pending_end_task=None,
        port=7000,
        realtime_stream=False,
        last_room_volume=None,
        pausing_task=None,
        last_sender_volume=None,
        last_sender_change_at=0.0,
        last_volume_sent=None,
        last_volume_sent_at=0.0,
        open_stream_pause=None,
        metadata_reader=None,
        stream_metadata=SimpleNamespace(title="Song", description="AirPlay: Test"),
    )


def _create_task(coro: Any) -> asyncio.Task[Any]:
    """Create a task as Music Assistant does: it runs up to its first wait right away."""
    return asyncio.Task(coro, loop=asyncio.get_running_loop(), eager_start=True)


@pytest.fixture
def plugin(mass: MusicAssistant, tmp_path: pathlib.Path) -> Any:
    """
    The provider, with a stand-in for Music Assistant and recorded playback starts.

    The real Music Assistant (mass) only loads the community provider, so it can be imported.
    """
    del mass
    from music_assistant.providers.better_airplay_receiver import provider  # noqa: PLC0415
    from music_assistant.providers.better_airplay_receiver.grouping import (  # noqa: PLC0415
        GroupStore,
    )

    # the room "diele" is a group player of one speaker, as in Music Assistant setups
    # that sync a room's speakers; the others are speakers themselves
    players = FakePlayers(
        {
            "diele": _player("diele", GROUP, ["diele_speaker"]),
            "diele_speaker": _player("diele_speaker"),
            "wohnzimmer": _player("wohnzimmer"),
            "schlafzimmer": _player("schlafzimmer"),
        }
    )
    delayed: list[tuple[Any, tuple[Any, ...]]] = []
    instance = object.__new__(provider.BetterAirPlayReceiverProvider)
    instance.mass = SimpleNamespace(
        players=players,
        providers=[SimpleNamespace(domain="sync_group", instance_id="sync_group")],
        create_task=_create_task,
        # delayed calls, to be run by the test
        call_later=lambda delay, target, *args: delayed.append((target, args)),
    )
    instance.logger = SimpleNamespace(
        info=lambda *a: None, warning=lambda *a: None, debug=lambda *a: None
    )
    instance.delayed = delayed
    instance._group_rooms = True
    instance._senders = {}
    instance._daemons = {}
    instance._unload_called = False
    instance._warned_no_sync_group = False
    instance._group_store = GroupStore(str(tmp_path / "groups.json"))
    instance.started = []

    async def _start_playback(daemon: SimpleNamespace, player_id: str) -> None:
        instance.started.append((daemon.player_id, player_id))
        daemon.in_use_by_player = player_id

    instance._start_playback = _start_playback
    instance._on_stream_start = lambda daemon: None
    instance.config = SimpleNamespace(instance_id="better_airplay_receiver")
    instance.stopped = []

    async def _write_silence(daemon: SimpleNamespace) -> None:
        return None

    def _set_client_active(daemon: SimpleNamespace, active: bool) -> None:
        daemon.client_active = active
        if not active:
            instance.stopped.append(daemon.player_id)

    instance._write_silence_to_unblock_stream = _write_silence
    instance._set_client_active = _set_client_active
    instance._clear_active_player = lambda daemon: setattr(daemon, "in_use_by_player", None)
    instance._stop_waiting = lambda daemon: None
    instance._refresh_source_caps = lambda daemon: None
    # whether the sender keeps its connection (None: it can not be seen)
    instance.connected = True

    async def _sender_connected(daemon: SimpleNamespace) -> bool | None:
        return instance.connected

    instance._sender_connected = _sender_connected
    return instance


@pytest.fixture(autouse=True)
def _no_waits(monkeypatch: pytest.MonkeyPatch, mass: MusicAssistant) -> None:
    """The checks after a stream ended run at once."""
    del mass
    from music_assistant.providers.better_airplay_receiver import provider  # noqa: PLC0415

    monkeypatch.setattr(provider, "STREAM_END_CHECK_DELAY", 0)
    monkeypatch.setattr(provider, "PAUSED_CONNECTION_POLL", 0)


async def _settle() -> None:
    for _ in range(10):
        await asyncio.sleep(0)


def _add(plugin: Any, daemon: SimpleNamespace) -> SimpleNamespace:
    plugin._daemons[daemon.player_id] = daemon
    return daemon


async def test_one_room_plays_on_a_group_too(plugin: Any) -> None:
    schlafzimmer = _add(plugin, _daemon("schlafzimmer", "10.0.0.2", 1.0))
    await plugin._apply_rooms()
    assert plugin.mass.players.calls == [
        ("create", "sync_group", "Test AirPlay", ("schlafzimmer",), True)
    ]
    assert plugin.started == [("schlafzimmer", "syncgroup_1")]
    assert schlafzimmer.follower is False
    assert plugin._volume_player(schlafzimmer) == "schlafzimmer"


async def test_rooms_of_one_device_play_as_its_group(plugin: Any) -> None:
    diele = _add(plugin, _daemon("diele", "10.0.0.1", 1.0))
    wohnzimmer = _add(plugin, _daemon("wohnzimmer", "10.0.0.1", 1.001))
    await plugin._apply_rooms()
    players = plugin.mass.players
    # the speakers of the rooms, not the group player of a room
    assert players.calls == [
        ("create", "sync_group", "Test AirPlay", ("diele_speaker", "wohnzimmer"), True)
    ]
    assert plugin.started == [("diele", "syncgroup_1")]
    assert (diele.follower, wohnzimmer.follower) == (False, True)
    assert "syncgroup_1" in plugin._group_store.load()
    # each room's volume goes to its own room
    assert plugin._volume_player(wohnzimmer) == "wohnzimmer"
    assert plugin._volume_player(diele) == "diele"


async def test_two_devices_get_their_own_groups(plugin: Any) -> None:
    _add(plugin, _daemon("diele", "10.0.0.1", 1.0))
    _add(plugin, _daemon("wohnzimmer", "10.0.0.1", 1.0))
    _add(plugin, _daemon("schlafzimmer", "10.0.0.2", 1.0))
    await plugin._apply_rooms()
    assert ("diele", "syncgroup_1") in plugin.started
    assert ("schlafzimmer", "syncgroup_2") in plugin.started
    assert plugin.mass.players.created == 2
    assert plugin.mass.players.players["syncgroup_2"].name == "Test AirPlay 2"


async def test_a_room_joins_and_leaves(plugin: Any) -> None:
    diele = _add(plugin, _daemon("diele", "10.0.0.1", 1.0))
    await plugin._apply_rooms()
    assert plugin.started == [("diele", "syncgroup_1")]

    # Wohnzimmer is added on the iPhone: it joins the group, Diele's audio plays on
    wohnzimmer = _add(plugin, _daemon("wohnzimmer", "10.0.0.1", 5.0))
    await plugin._apply_rooms()
    assert plugin.mass.players.calls[-1] == ("members", "syncgroup_1", ("wohnzimmer",), ())
    assert plugin.started == [("diele", "syncgroup_1")]
    assert wohnzimmer.follower is True

    # Schlafzimmer is added too: only the members change
    _add(plugin, _daemon("schlafzimmer", "10.0.0.1", 9.0))
    await plugin._apply_rooms()
    assert plugin.mass.players.calls[-1] == ("members", "syncgroup_1", ("schlafzimmer",), ())
    assert plugin.started[-1] == ("diele", "syncgroup_1")

    # Diele, the leader, is deselected: Wohnzimmer's audio takes over on the group
    diele.client_active = False
    del plugin._daemons["diele"]
    await plugin._apply_rooms()
    assert plugin.started[-1] == ("wohnzimmer", "syncgroup_1")
    assert wohnzimmer.follower is False
    assert plugin.mass.players.calls[-1] == ("members", "syncgroup_1", (), ("diele_speaker",))

    # down to Wohnzimmer: the group stays, with Wohnzimmer alone
    plugin._daemons["schlafzimmer"].client_active = False
    await plugin._apply_rooms()
    assert plugin.started[-1] == ("wohnzimmer", "syncgroup_1")
    assert plugin.mass.players.calls[-1] == ("members", "syncgroup_1", (), ("schlafzimmer",))
    assert "syncgroup_1" in plugin._group_store.load()


async def test_the_end_of_a_device_removes_its_group(plugin: Any) -> None:
    diele = _add(plugin, _daemon("diele", "10.0.0.1", 1.0))
    wohnzimmer = _add(plugin, _daemon("wohnzimmer", "10.0.0.1", 1.0))
    await plugin._apply_rooms()
    diele.client_active = wohnzimmer.client_active = False
    await plugin._apply_rooms()
    assert plugin.mass.players.calls[-2:] == [("stop", "syncgroup_1"), ("remove", "syncgroup_1")]
    assert plugin._senders == {}


async def test_without_sync_groups_the_rooms_play_apart(plugin: Any) -> None:
    plugin.mass.providers = []
    _add(plugin, _daemon("diele", "10.0.0.1", 1.0))
    _add(plugin, _daemon("wohnzimmer", "10.0.0.1", 1.0))
    await plugin._apply_rooms()
    assert sorted(plugin.started) == [("diele", "diele"), ("wohnzimmer", "wohnzimmer")]


async def test_leftover_groups_are_removed(plugin: Any) -> None:
    players = plugin.mass.players
    players.players["syncgroup_old"] = _player("syncgroup_old", GROUP)
    players.players["users_group"] = _player("users_group", GROUP)
    plugin._group_store.add("syncgroup_old")
    await plugin._remove_leftover_groups(wait=False)
    assert players.calls == [("remove", "syncgroup_old")]
    assert "users_group" in players.players
    assert plugin._group_store.load() == {}


async def test_a_long_pause_keeps_the_group(plugin: Any) -> None:
    """The idle timeout of a paused sender pauses its group, and a resume plays on there."""
    diele = _add(plugin, _daemon("diele", "10.0.0.1", 1.0))
    wohnzimmer = _add(plugin, _daemon("wohnzimmer", "10.0.0.1", 1.0))
    await plugin._apply_rooms()
    players = plugin.mass.players

    # every room of the iPhone pauses; only the leader pauses the group. The iPhone
    # flushes as it pauses, and the refill after the flush is no resume
    for daemon in (diele, wohnzimmer):
        plugin._handle_play_state_change(daemon, "paused")
        plugin._handle_play_state_change(daemon, "flushed")
        plugin._handle_play_state_change(daemon, "resumed")
    assert diele.sender_paused and wohnzimmer.sender_paused
    await _settle()
    assert [call for call in players.calls if call[0] == "pause"] == [
        ("pause", "syncgroup_1", "diele")
    ]

    # the idle timeout passes: the session and the group stay
    plugin._handle_play_state_change(diele, "stopped")
    plugin._handle_play_state_change(wohnzimmer, "stopped")
    assert plugin.stopped == []
    assert diele.client_active and wohnzimmer.client_active
    assert ("remove", "syncgroup_1") not in players.calls

    # the resume plays on the group again
    plugin._handle_play_state_change(diele, "unpaused")
    plugin._handle_play_state_change(wohnzimmer, "unpaused")
    await asyncio.sleep(0)
    assert plugin.started[-1] == ("diele", "syncgroup_1")
    assert diele.sender_paused is False


async def test_a_disconnect_while_paused_ends_the_session(plugin: Any) -> None:
    diele = _add(plugin, _daemon("diele", "10.0.0.1", 1.0))
    plugin._rooms_changed = lambda: None
    plugin._handle_play_state_change(diele, "paused")
    plugin._cancel_pending_pause(diele)
    plugin._handle_play_state_change(diele, "stopped")
    assert diele.client_active
    # paused, the disconnect (its stream ends, the connection closes) ends it
    plugin.connected = False
    plugin._handle_play_state_change(diele, "ended")
    await diele.pending_end_task
    assert plugin.stopped == ["diele"]
    assert diele.sender_paused is False


async def test_a_disconnect_ends_the_session_at_once(plugin: Any) -> None:
    diele = _add(plugin, _daemon("diele", "10.0.0.1", 1.0))
    plugin._rooms_changed = lambda: None
    plugin.connected = False
    plugin._handle_play_state_change(diele, "ended")
    await diele.pending_end_task
    assert plugin.stopped == ["diele"]


async def test_without_a_connection_view_a_stream_end_waits_for_the_idle_timeout(
    plugin: Any,
) -> None:
    diele = _add(plugin, _daemon("diele", "10.0.0.1", 1.0))
    plugin._rooms_changed = lambda: None
    plugin.connected = None
    plugin._handle_play_state_change(diele, "ended")
    await diele.pending_end_task
    assert plugin.stopped == []
    assert diele.sender_paused is False


async def test_a_realtime_pause_ends_the_stream(plugin: Any) -> None:
    """
    An AirPlay 2 client streaming in realtime pauses by ending its stream.

    It stays connected; its next stream resumes where it paused.
    """
    diele = _add(plugin, _daemon("diele", "10.0.0.1", 1.0))
    diele.realtime_stream = True
    await plugin._apply_rooms()
    plugin.connected = True
    plugin._handle_play_state_change(diele, "ended")
    await _settle()
    assert diele.stream_paused
    assert diele.sender_paused
    # AirPlay 2 pauses at once
    assert plugin.mass.players.calls[-1] == ("pause", "syncgroup_1", "diele")
    # the idle timeout keeps the pause
    plugin._handle_play_state_change(diele, "stopped")
    assert plugin.stopped == []
    # the next stream can be set up while still paused: its audio resumes it
    plugin._handle_play_state_change(diele, "began")
    assert diele.stream_paused
    assert plugin.started == [("diele", "syncgroup_1")]
    plugin._handle_play_state_change(diele, "resumed")
    assert not diele.stream_paused
    assert not diele.sender_paused
    assert diele.pending_end_task is None
    await diele.pending_start_task
    assert plugin.started[-1] == ("diele", "syncgroup_1")


async def test_a_realtime_pause_then_disconnect(plugin: Any) -> None:
    diele = _add(plugin, _daemon("diele", "10.0.0.1", 1.0))
    diele.realtime_stream = True
    await plugin._apply_rooms()
    plugin._rooms_changed = lambda: None
    plugin._handle_play_state_change(diele, "ended")
    await _settle()
    assert diele.stream_paused
    plugin.connected = False
    await diele.pending_end_task
    assert plugin.stopped == ["diele"]
    assert not diele.stream_paused


async def test_a_new_stream_at_once_is_no_pause(plugin: Any) -> None:
    diele = _add(plugin, _daemon("diele", "10.0.0.1", 1.0))
    diele.realtime_stream = True
    await plugin._apply_rooms()
    plugin._handle_play_state_change(diele, "ended")
    plugin._handle_play_state_change(diele, "began")
    await _settle()
    assert diele.pending_end_task is None
    assert not diele.sender_paused


async def test_the_pause_of_a_group_whose_stream_restarts(plugin: Any) -> None:
    """While no stream claims the source, the player it was started on is paused."""
    diele = _add(plugin, _daemon("diele", "10.0.0.1", 1.0))
    diele.active_player_id = "syncgroup_1"
    # an AirPlay 1 client pauses with a flush
    diele.airplay2_session = False
    plugin._handle_play_state_change(diele, "flushed")
    assert diele.pending_pause_task is not None
    diele.pending_pause_task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await diele.pending_pause_task


async def test_a_resume_plays_on_where_it_was_started(plugin: Any) -> None:
    """Without a recorded pause, a resume plays on the player the room was started on."""
    diele = _add(plugin, _daemon("diele", "10.0.0.1", 1.0))
    await plugin._apply_rooms()
    # Music Assistant ended the paused stream; the pause was not recorded
    diele.in_use_by_player = None
    plugin._handle_play_state_change(diele, "paused")
    plugin._cancel_pending_pause(diele)
    plugin._handle_play_state_change(diele, "unpaused")
    await diele.pending_start_task
    assert plugin.started[-1] == ("diele", "syncgroup_1")


async def test_a_resume_waits_for_a_start_under_way(plugin: Any) -> None:
    diele = _add(plugin, _daemon("diele", "10.0.0.1", 1.0))
    gate = asyncio.Event()

    async def _slow() -> None:
        await gate.wait()

    diele.pending_start_task = asyncio.ensure_future(_slow())
    diele.paused_player_id = "syncgroup_1"
    diele.sender_paused = True
    plugin._handle_play_state_change(diele, "unpaused")
    await asyncio.sleep(0)
    assert plugin.started == []
    gate.set()
    await diele.pending_start_task
    assert plugin.started == [("diele", "syncgroup_1")]


async def test_a_pause_without_a_stream_type(plugin: Any) -> None:
    """
    After an idle timeout within one connection no stream type comes again.

    The play rate still tells an AirPlay 2 client, which pauses at once.
    """
    diele = _add(plugin, _daemon("diele", "10.0.0.1", 1.0))
    await plugin._apply_rooms()
    diele.airplay2_session = False
    for state in ("paused", "flushed", "resumed"):
        plugin._handle_play_state_change(diele, state)
    assert diele.sender_paused
    await _settle()
    assert plugin.mass.players.calls[-1] == ("pause", "syncgroup_1", "diele")
    assert diele.paused_player_id == "syncgroup_1"


async def test_group_rooms_entry(mass: MusicAssistant) -> None:
    """The setting is offered and on by default."""
    from music_assistant.providers.better_airplay_receiver.provider import (  # noqa: PLC0415
        latency_config_entries,
    )

    del mass
    entry = next(e for e in latency_config_entries() if e.key == "group_rooms")
    assert entry.default_value is True


async def test_a_pause_from_music_assistant_on_a_realtime_stream(plugin: Any) -> None:
    """
    Paused from Music Assistant, a realtime client restarts its stream at once.

    The new stream stays silent until Music Assistant plays on; its audio resumes.
    """
    from music_assistant_models.enums import SourceControl  # noqa: PLC0415

    diele = _add(plugin, _daemon("diele", "10.0.0.1", 1.0))
    diele.realtime_stream = True
    await plugin._apply_rooms()
    sent = []

    async def _send_remote_command(daemon: SimpleNamespace, command: str) -> None:
        sent.append(command)

    plugin._send_remote_command = _send_remote_command
    await plugin.on_source_control("diele", SourceControl.PAUSE)
    await _settle()
    assert plugin.mass.players.calls[-1] == ("pause", "syncgroup_1", "diele")
    assert diele.sender_paused
    # the client ends its stream and sets up the next one at once
    plugin._handle_play_state_change(diele, "ended")
    plugin._handle_play_state_change(diele, "began")
    await _settle()
    assert diele.pending_end_task is None
    assert plugin.started == [("diele", "syncgroup_1")]
    # Music Assistant plays on: the client's audio comes again
    diele.in_use_by_player = None
    await plugin.on_source_control("diele", SourceControl.PLAY)
    plugin._handle_play_state_change(diele, "resumed")
    assert not diele.sender_paused
    await diele.pending_start_task
    assert plugin.started[-1] == ("diele", "syncgroup_1")
    assert len(sent) == 2


async def test_the_volume_of_a_grouped_room_reaches_the_sender(plugin: Any) -> None:
    """While the rooms play as a group, a room's volume moves its slider at the sender."""
    wohnzimmer = _add(plugin, _daemon("wohnzimmer", "10.0.0.1", 1.0))
    await plugin._apply_rooms()
    sent = []

    async def _send_volume_to_sender(daemon: SimpleNamespace, volume: int) -> None:
        sent.append((daemon.player_id, volume))

    plugin._send_volume_to_sender = _send_volume_to_sender
    plugin._volume_sync_enabled = lambda daemon: True
    plugin._stored_ids_of = lambda player_id: {player_id}
    room = plugin.mass.players.players["wohnzimmer"]
    room.volume_level = 30
    plugin._follow_room_volume("wohnzimmer")
    # an update that leaves the volume alone sends nothing
    plugin._follow_room_volume("wohnzimmer")
    room.volume_level = 45
    plugin._follow_room_volume("wohnzimmer")
    await _settle()
    assert sent == [("wohnzimmer", 30), ("wohnzimmer", 45)]
    # the group's own volume is not a room's
    await plugin.on_volume_change("wohnzimmer", 80)
    assert sent == [("wohnzimmer", 30), ("wohnzimmer", 45)]
    assert wohnzimmer.last_room_volume == 45


async def test_a_resume_waits_for_the_pause_under_way(plugin: Any) -> None:
    """Played on again while Music Assistant still pauses: the start follows the pause."""
    diele = _add(plugin, _daemon("diele", "10.0.0.1", 1.0))
    await plugin._apply_rooms()
    order = []
    release = asyncio.Event()

    async def _pause_audio_source(player_id: str, source_id: str, instance_id: str) -> None:
        order.append("pause begins")
        await release.wait()
        order.append("pause done")

    async def _start_playback(daemon: SimpleNamespace, player_id: str) -> None:
        order.append("start")

    plugin.mass.players.pause_audio_source = _pause_audio_source
    plugin._start_playback = _start_playback
    plugin._handle_play_state_change(diele, "paused")
    await _settle()
    assert order == ["pause begins"]
    plugin._handle_play_state_change(diele, "unpaused")
    await _settle()
    assert order == ["pause begins"]
    release.set()
    await diele.pending_start_task
    assert order == ["pause begins", "pause done", "start"]
    assert diele.pausing_task is None


async def test_a_long_pause_from_music_assistant_on_a_realtime_stream(plugin: Any) -> None:
    """
    Past the idle timeout the active state begins again before the audio comes.

    The pause holds until the audio resumes it.
    """
    from music_assistant_models.enums import SourceControl  # noqa: PLC0415

    diele = _add(plugin, _daemon("diele", "10.0.0.1", 1.0))
    diele.realtime_stream = True
    await plugin._apply_rooms()

    async def _send_remote_command(daemon: SimpleNamespace, command: str) -> None:
        return None

    plugin._send_remote_command = _send_remote_command
    plugin._rooms_changed = lambda: None
    await plugin.on_source_control("diele", SourceControl.PAUSE)
    await _settle()
    plugin._handle_play_state_change(diele, "ended")
    await _settle()
    # the idle timeout passes; the client playing on makes it active again, and its
    # audio only comes once the player reads again: that resumes at once
    plugin._handle_play_state_change(diele, "stopped")
    assert diele.sender_paused
    diele.in_use_by_player = None
    plugin._handle_play_state_change(diele, "playing")
    assert not diele.sender_paused
    plugin._handle_play_state_change(diele, "began")
    await diele.pending_start_task
    plugin._handle_play_state_change(diele, "resumed")
    await _settle()
    assert plugin.started == [("diele", "syncgroup_1"), ("diele", "syncgroup_1")]


async def test_a_long_buffered_pause_waits_for_the_play_rate(plugin: Any) -> None:
    diele = _add(plugin, _daemon("diele", "10.0.0.1", 1.0))
    await plugin._apply_rooms()
    plugin._rooms_changed = lambda: None
    plugin._handle_play_state_change(diele, "paused")
    await _settle()
    plugin._handle_play_state_change(diele, "stopped")
    plugin._handle_play_state_change(diele, "playing")
    assert diele.sender_paused
    diele.in_use_by_player = None
    plugin._handle_play_state_change(diele, "unpaused")
    await diele.pending_start_task
    assert plugin.started == [("diele", "syncgroup_1"), ("diele", "syncgroup_1")]


async def test_connecting_again_within_the_idle_timeout(plugin: Any) -> None:
    """After a disconnect, a new stream before the idle timeout begins a new session."""
    diele = _add(plugin, _daemon("diele", "10.0.0.1", 1.0))
    sessions = []
    plugin._rooms_changed = lambda: sessions.append(diele.client_active)
    plugin.connected = False
    plugin._handle_play_state_change(diele, "ended")
    await diele.pending_end_task
    assert not diele.client_active
    # the client connects again: no new active state, only its stream begins
    plugin._handle_play_state_change(diele, "began")
    assert diele.client_active
    assert sessions[-1] is True
    # the idle timeout of the ended session must not end anything twice
    plugin.stopped.clear()
    diele.client_active = False
    plugin._handle_play_state_change(diele, "stopped")
    assert plugin.stopped == []


async def test_connecting_again_before_the_rooms_settled(plugin: Any) -> None:
    """The group is still there and unchanged, but the source has to start on it again."""
    diele = _add(plugin, _daemon("diele", "10.0.0.1", 1.0))
    await plugin._apply_rooms()
    assert plugin.started == [("diele", "syncgroup_1")]
    # the end of the session let go of the player; the client is back before the settling
    diele.in_use_by_player = diele.active_player_id = None
    await plugin._apply_rooms()
    assert plugin.started == [("diele", "syncgroup_1"), ("diele", "syncgroup_1")]
    # nothing changed: it plays on
    await plugin._apply_rooms()
    assert len(plugin.started) == 2


async def test_a_paused_sender_starts_with_its_resume(plugin: Any) -> None:
    diele = _add(plugin, _daemon("diele", "10.0.0.1", 1.0))
    plugin._handle_play_state_change(diele, "paused")
    await plugin._apply_rooms()
    assert plugin.mass.players.created == 1
    assert plugin.started == []
    plugin._handle_play_state_change(diele, "unpaused")
    await _settle()
    assert plugin.started == [("diele", "syncgroup_1")]


async def test_pause_play_pause_ends_paused(plugin: Any) -> None:
    """Paused again while the first pause is under way: no start may land after it."""
    diele = _add(plugin, _daemon("diele", "10.0.0.1", 1.0))
    await plugin._apply_rooms()
    order = []
    release = asyncio.Event()

    async def _pause_audio_source(player_id: str, source_id: str, instance_id: str) -> None:
        await release.wait()
        order.append("pause")

    async def _start_playback(daemon: SimpleNamespace, player_id: str) -> None:
        order.append("start")

    plugin.mass.players.pause_audio_source = _pause_audio_source
    plugin._start_playback = _start_playback
    for state in ("paused", "unpaused", "paused"):
        plugin._handle_play_state_change(diele, state)
    release.set()
    for _ in range(5):
        await _settle()
    assert order == ["pause", "pause"]
    assert diele.sender_paused
    plugin._handle_play_state_change(diele, "unpaused")
    for _ in range(5):
        await _settle()
    assert order == ["pause", "pause", "start"]


async def test_a_pause_waits_for_the_start_under_way(plugin: Any) -> None:
    diele = _add(plugin, _daemon("diele", "10.0.0.1", 1.0))
    await plugin._apply_rooms()
    gate = asyncio.Event()

    async def _slow() -> None:
        await gate.wait()

    diele.pending_start_task = asyncio.ensure_future(_slow())
    plugin._handle_play_state_change(diele, "paused")
    await _settle()
    assert ("pause", "syncgroup_1", "diele") not in plugin.mass.players.calls
    gate.set()
    await _settle()
    assert plugin.mass.players.calls[-1] == ("pause", "syncgroup_1", "diele")


async def test_a_long_classic_pause_resumes_with_the_active_state(plugin: Any) -> None:
    """AirPlay 1: the audio only comes once the player reads again, as in realtime."""
    diele = _add(plugin, _daemon("diele", "10.0.0.1", 1.0))
    await plugin._apply_rooms()
    diele.airplay2_session = False
    diele.sender_paused = True
    diele.paused_player_id = "syncgroup_1"
    plugin._handle_play_state_change(diele, "stopped")
    plugin._handle_play_state_change(diele, "playing")
    await _settle()
    assert not diele.sender_paused
    assert plugin.started[-1] == ("diele", "syncgroup_1")
    assert len(plugin.started) == 2


async def test_the_volume_of_the_sender(plugin: Any) -> None:
    """The volumes a session begins with are skipped, the first change after them counts."""
    diele = _add(plugin, _daemon("diele", "10.0.0.1", time.monotonic()))
    volumes = plugin.mass.players.calls
    plugin._handle_volume_change(diele, 100)
    plugin._handle_volume_change(diele, 30)
    await plugin._apply_rooms()
    assert not [call for call in volumes if call[0] == "volume"]
    diele.client_active_since -= 10
    for volume in (32, 35, 40):
        plugin._handle_volume_change(diele, volume)
    assert volumes[-3:] == [
        ("volume", "diele", 32),
        ("volume", "diele", 35),
        ("volume", "diele", 40),
    ]


async def test_trailing_player_updates_leave_the_sender_alone(plugin: Any) -> None:
    """While the slider moves at the sender, the player's earlier steps do not pull it back."""
    diele = _add(plugin, _daemon("diele", "10.0.0.1", 1.0))
    written = []

    async def _send_pipe_command(daemon: SimpleNamespace, command: str, volume: int) -> None:
        written.append(volume)

    plugin._send_pipe_command = _send_pipe_command
    plugin.get_config_value = lambda key: True
    diele.remote_pipe = object()
    await plugin._apply_rooms()
    plugin._handle_volume_change(diele, 20)
    plugin._handle_volume_change(diele, 30)
    plugin._handle_volume_change(diele, 40)
    await plugin._send_volume_to_sender(diele, 30)
    assert written == []
    # a change made in Music Assistant later reaches it
    diele.last_sender_change_at -= 10
    await plugin._send_volume_to_sender(diele, 55)
    assert written == [55]


async def test_a_crash_of_shairport_sync_ends_the_session(plugin: Any) -> None:
    diele = _add(plugin, _daemon("diele", "10.0.0.1", 1.0))
    settled = []
    plugin._rooms_changed = lambda: settled.append(True)
    plugin.mass.call_later = lambda *args: None
    diele.started = SimpleNamespace(is_set=lambda: True)
    diele.runner_error_count = 3
    diele.runner_started_at = time.monotonic()
    plugin._handle_runner_exit(diele)
    assert plugin.stopped == ["diele"]
    assert settled == [True]
    assert diele.runner_error_count == 4
    assert diele.stream_metadata.title == ""


@pytest.mark.parametrize("played_on_at", ["music_assistant", "client"])
async def test_playing_on_before_a_realtime_stream_ends(plugin: Any, played_on_at: str) -> None:
    """
    A realtime client ends its stream seconds after a pause from Music Assistant.

    Played on before that, it goes on in the same stream and reports nothing.
    """
    from music_assistant_models.enums import SourceControl  # noqa: PLC0415

    diele = _add(plugin, _daemon("diele", "10.0.0.1", 1.0))
    diele.realtime_stream = True
    await plugin._apply_rooms()

    async def _send_remote_command(daemon: SimpleNamespace, command: str) -> None:
        return None

    plugin._send_remote_command = _send_remote_command
    await plugin.on_source_control("diele", SourceControl.PAUSE)
    await _settle()
    assert diele.sender_paused
    if played_on_at == "music_assistant":
        await plugin.on_source_control("diele", SourceControl.PLAY)
        await _settle()
        assert len(plugin.started) == 2
    # the check after the pause: the stream is still open, so the client plays
    for target, args in plugin.delayed:
        target(*args)
    await _settle()
    assert not diele.sender_paused
    assert plugin.started == [("diele", "syncgroup_1"), ("diele", "syncgroup_1")]


async def test_a_pause_that_ends_the_stream_stays(plugin: Any) -> None:
    from music_assistant_models.enums import SourceControl  # noqa: PLC0415

    diele = _add(plugin, _daemon("diele", "10.0.0.1", 1.0))
    diele.realtime_stream = True
    await plugin._apply_rooms()

    async def _send_remote_command(daemon: SimpleNamespace, command: str) -> None:
        return None

    plugin._send_remote_command = _send_remote_command
    await plugin.on_source_control("diele", SourceControl.PAUSE)
    plugin._handle_play_state_change(diele, "ended")
    await _settle()
    for target, args in plugin.delayed:
        target(*args)
    await _settle()
    assert diele.sender_paused
    assert plugin.started == [("diele", "syncgroup_1")]
    plugin._cancel_pending_end(diele)
