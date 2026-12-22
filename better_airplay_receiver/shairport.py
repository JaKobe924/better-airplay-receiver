"""
Pure helpers around shairport-sync: latency settings, config rendering, ports, version checks.

This module deliberately imports nothing from Music Assistant, so it can be unit tested
on its own (see ``tests/test_shairport.py``).
"""

from __future__ import annotations

import hashlib
import re
from contextlib import suppress
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping

# the plugin version, shown in the log when it loads; keep in step with pyproject.toml
PLUGIN_VERSION = "0.11.12"

# ---------------------------------------------------------------------------
# config entry keys of the latency settings (labels live in strings.json)
# ---------------------------------------------------------------------------
CONF_LATENCY_OFFSET = "latency_offset_ms"
CONF_FIXED_LATENCY = "fixed_latency_ms"
CONF_PLAYER_LATENCY_OFFSETS = "player_latency_offsets"
CONF_ACTIVE_STATE_TIMEOUT = "active_state_timeout"
# remote control of the sender (DACP): play/pause, next/previous, volume
CONF_REMOTE_CONTROL = "remote_control"
CONF_SYNC_VOLUME_TO_SENDER = "sync_volume_to_sender"
CONF_DIAGNOSTICS = "diagnostics"
CONF_GROUP_ROOMS = "group_rooms"

# shairport-sync configuration block that turns the statistics on. log_verbosity 1 adds the
# columns that shairport-sync only prints in a debug mode (missing and late packets, buffer
# levels) and its noteworthy debug messages.
DIAGNOSTICS_CONFIG_BLOCK = (
    "diagnostics =\n"
    "{\n"
    '\tstatistics = "yes";\n'
    "\tlog_verbosity = 1;\n"
    '\tlog_show_file_and_line = "no";\n'
    '\tlog_show_time_since_startup = "no";\n'
    '\tlog_show_time_since_last_message = "no";\n'
    "};\n"
)
CONF_AIRPLAY_MODE = "airplay_mode"

AIRPLAY_MODE_1 = "airplay1"
AIRPLAY_MODE_2 = "airplay2"
DEFAULT_AIRPLAY_MODE = AIRPLAY_MODE_1

# The AirPlay 2 bundle (shairport-sync built for AirPlay 2 plus NQPTP, with their
# libraries), built by .github/workflows/airplay2-bundle.yml and downloaded once into
# Music Assistant's data folder. The checksums pin the exact release files.
AIRPLAY2_BUNDLE_RELEASE = "airplay2-v2"
AIRPLAY2_BUNDLE_URL = (
    "https://github.com/JaKobe924/better-airplay-receiver/releases/download/"
    "{release}/ma-airplay2-{arch}.tar.gz"
)
AIRPLAY2_BUNDLE_SHA256: dict[str, str] = {
    "x86_64": "ff7e8e9b05326417d2b188fc328a40eef1bd091e807039e0047f04706028e18d",
    "aarch64": "f67fc3d13596b97a209b852ce546bb265db9a98ff993c6d30b8f759133701c03",
}
# platform.machine() spellings of the architectures the bundle is built for
AIRPLAY2_BUNDLE_ARCHES = {
    "x86_64": "x86_64",
    "amd64": "x86_64",
    "aarch64": "aarch64",
    "arm64": "aarch64",
}

# classic AirPlay always streams 44.1 kHz
AIRPLAY_SAMPLE_RATE = 44100
# the commands of the remote pipe of the AirPlay 2 build (as the MQTT remote commands)
REMOTE_PIPE_COMMANDS = frozenset(
    {"play", "pause", "playpause", "stop", "nextitem", "previtem", "volumeup", "volumedown"}
)
# stream types (metadata 'styp') of AirPlay 2 sessions; classic sessions are "Classic"
AIRPLAY2_STREAM_TYPES = frozenset({"Realtime", "Buffered"})


def remote_pipe_line(command: str, volume: float | None = None) -> bytes:
    """
    Return the line that sends a command through the remote pipe of a receiver.

    :param command: A command of REMOTE_PIPE_COMMANDS, or "volume".
    :param volume: The volume (0-100) for the "volume" command.
    :raises ValueError: For an unknown command or a missing volume.
    """
    if command == "volume":
        if volume is None:
            raise ValueError("the volume command needs a volume")
        return f"volume {max(0, min(100, round(volume)))}\n".encode()
    if command not in REMOTE_PIPE_COMMANDS:
        raise ValueError(f"unknown remote pipe command: {command}")
    return f"{command}\n".encode()


# what an AirPlay 2 receiver writes to its audio pipe (it transcodes every stream to it)
AIRPLAY2_PIPE_FORMAT = "S32_LE"
AIRPLAY2_PIPE_RATE = 48000

# The offset is added to the latency the sender asks for (classic AirPlay senders ask
# for about 2 s and delay their own video by the same amount). A negative offset makes
# shairport-sync hand the audio to Music Assistant earlier, to make up for the delay
# Music Assistant and the players add; it can never exceed the sender's latency.
LATENCY_OFFSET_MIN_MS = -1900
LATENCY_OFFSET_MAX_MS = 2000
DEFAULT_LATENCY_OFFSET_MS = 0

# `latencies.default` (frames) overrides the latency the sender asks for. shairport-sync
# accepts 4410 .. BUFFER_FRAMES * 352 - 22050 frames (BUFFER_FRAMES = 1024), i.e.
# 100 ms .. ~7673 ms. 0 means: use the latency the sender asks for (recommended).
FIXED_LATENCY_MIN_MS = 100
FIXED_LATENCY_MAX_MS = 7600
FIXED_LATENCY_MIN_FRAMES = 4410
FIXED_LATENCY_MAX_FRAMES = 1024 * 352 - 22050

# the total latency (fixed latency + offset) shairport-sync needs at least
MIN_EFFECTIVE_LATENCY_MS = 100

ACTIVE_STATE_TIMEOUT_MIN_S = 1
ACTIVE_STATE_TIMEOUT_MAX_S = 60
DEFAULT_ACTIVE_STATE_TIMEOUT_S = 10

# the first release that hands its mDNS service over through the metadata pipe
MIN_SHAIRPORT_SYNC_VERSION = (5, 6, 3)

_PLAYER_OFFSET_LINE = re.compile(r"^\s*(?P<player>.+?)\s*[=:]\s*(?P<offset>[+-]?\d+)\s*(?:ms)?\s*$")


def _clamp(value: int, minimum: int, maximum: int) -> int:
    return max(minimum, min(maximum, value))


def _to_int(value: Any, default: int) -> int:
    """Return a config value as int, or the default when it is unset or not a number."""
    if value is None or value == "":
        return default
    try:
        return round(float(value))
    except (TypeError, ValueError):
        return default


def ms_to_frames(milliseconds: float) -> int:
    """Return the number of 44.1 kHz frames in a duration in milliseconds."""
    return round(milliseconds * AIRPLAY_SAMPLE_RATE / 1000)


def parse_player_latency_offsets(raw: Any) -> dict[str, int]:
    """
    Parse the per-player latency offsets of the GUI text field.

    ``<player id or name> = <offset in ms>`` entries, separated by ``;`` or new lines
    (``:`` works instead of ``=``, a trailing ``ms`` is allowed), e.g.
    ``Küche = -800; Wohnzimmer = -1200``. Empty entries and entries starting with ``#``
    are ignored, as are entries that do not parse.

    :param raw: The stored value: a string, or a list of strings.
    """
    if raw is None:
        return {}
    chunks: Iterable[str] = [raw] if isinstance(raw, str) else (str(r) for r in raw)
    lines = [part for chunk in chunks for line in chunk.splitlines() for part in line.split(";")]
    offsets: dict[str, int] = {}
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if match := _PLAYER_OFFSET_LINE.match(stripped):
            offsets[match.group("player").casefold()] = int(match.group("offset"))
    return offsets


@dataclass(frozen=True)
class LatencySettings:
    """The latency settings of one receiver, validated and clamped."""

    # added to the latency of the sender (or the fixed latency), in milliseconds
    offset_ms: int = DEFAULT_LATENCY_OFFSET_MS
    # overrides the latency of the sender, in milliseconds; 0 keeps the sender's latency
    fixed_ms: int = 0
    # why a value given was changed, for the log
    warnings: tuple[str, ...] = field(default=(), compare=False)

    @classmethod
    def from_values(
        cls,
        offset_ms: Any = None,
        fixed_ms: Any = None,
        player_offset_ms: int | None = None,
    ) -> LatencySettings:
        """
        Build validated latency settings from (untrusted) config values.

        :param offset_ms: The global latency offset in ms.
        :param fixed_ms: The fixed AirPlay latency in ms (0 or empty: sender's latency).
        :param player_offset_ms: A per-player offset in ms that replaces the global one.
        """
        warnings: list[str] = []
        offset = _to_int(offset_ms, DEFAULT_LATENCY_OFFSET_MS)
        if player_offset_ms is not None:
            offset = player_offset_ms
        clamped = _clamp(offset, LATENCY_OFFSET_MIN_MS, LATENCY_OFFSET_MAX_MS)
        if clamped != offset:
            warnings.append(
                f"latency offset {offset} ms is out of range "
                f"({LATENCY_OFFSET_MIN_MS}..{LATENCY_OFFSET_MAX_MS} ms), using {clamped} ms"
            )
        offset = clamped

        fixed = _to_int(fixed_ms, 0)
        if fixed < 0:
            warnings.append(f"fixed latency {fixed} ms is negative, using the sender's latency")
            fixed = 0
        elif fixed:
            clamped = _clamp(fixed, FIXED_LATENCY_MIN_MS, FIXED_LATENCY_MAX_MS)
            if clamped != fixed:
                warnings.append(
                    f"fixed latency {fixed} ms is out of range "
                    f"({FIXED_LATENCY_MIN_MS}..{FIXED_LATENCY_MAX_MS} ms), using {clamped} ms"
                )
            fixed = clamped
            # the offset can not take the total latency below what shairport-sync needs
            if fixed + offset < MIN_EFFECTIVE_LATENCY_MS:
                new_offset = MIN_EFFECTIVE_LATENCY_MS - fixed
                warnings.append(
                    f"fixed latency {fixed} ms with offset {offset} ms leaves less than "
                    f"{MIN_EFFECTIVE_LATENCY_MS} ms, using offset {new_offset} ms"
                )
                offset = new_offset
        return cls(offset_ms=offset, fixed_ms=fixed, warnings=tuple(warnings))

    @property
    def offset_seconds(self) -> float:
        """Return the offset as shairport-sync's audio_backend_latency_offset_in_seconds."""
        return self.offset_ms / 1000

    @property
    def fixed_frames(self) -> int | None:
        """Return the fixed latency in frames for latencies.default, None for the sender's."""
        if not self.fixed_ms:
            return None
        return _clamp(
            ms_to_frames(self.fixed_ms), FIXED_LATENCY_MIN_FRAMES, FIXED_LATENCY_MAX_FRAMES
        )

    def describe(self) -> str:
        """Return a short human readable description, for the log."""
        base = f"fixed {self.fixed_ms} ms" if self.fixed_ms else "sender latency"
        return f"{base}, offset {self.offset_ms:+d} ms"


def escape_libconfig_string(value: str) -> str:
    """Escape a value for use inside a quoted libconfig string."""
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ").replace("\r", " ")


def airplay_volume_from_percent(volume: float | None) -> float:
    """Map a player volume (0-100) to an AirPlay volume (-30.0 .. 0.0 dB)."""
    if volume is None:
        volume = 100
    volume = max(0.0, min(100.0, float(volume)))
    return (volume / 100.0) * 30.0 - 30.0


def render_shairport_config(
    template: str,
    *,
    name: str,
    port: int,
    metadata_pipe: str,
    audio_pipe: str,
    default_volume: float,
    latency: LatencySettings,
    active_state_timeout: Any = DEFAULT_ACTIVE_STATE_TIMEOUT_S,
    airplay2: bool = False,
    remote_pipe: str | None = None,
    diagnostics: bool = False,
) -> str:
    """
    Fill the shairport-sync configuration template of one receiver.

    :param template: The contents of bin/shairport-sync.conf.
    :param name: The name to advertise in the AirPlay device list.
    :param port: The RTSP port of this receiver.
    :param metadata_pipe: Path of the metadata FIFO.
    :param audio_pipe: Path of the audio FIFO.
    :param default_volume: The initial AirPlay volume in dB (-30.0 .. 0.0).
    :param latency: The validated latency settings.
    :param active_state_timeout: Seconds of silence before playback counts as ended.
    :param airplay2: The receiver runs an AirPlay 2 build: its pipe carries 48 kHz 32-bit.
    :param diagnostics: Turn on the statistics and noteworthy debug messages of shairport-sync.
    :param remote_pipe: The named pipe the receiver reads remote control commands from (an
        AirPlay 2 build with the remote pipe patch), if any.
    """
    timeout = _clamp(
        _to_int(active_state_timeout, DEFAULT_ACTIVE_STATE_TIMEOUT_S),
        ACTIVE_STATE_TIMEOUT_MIN_S,
        ACTIVE_STATE_TIMEOUT_MAX_S,
    )
    if (frames := latency.fixed_frames) is not None:
        latencies_block = (
            "// Fixed AirPlay latency, set in Music Assistant (overrides the sender's latency)\n"
            f"latencies =\n{{\n\tdefault = {frames};\n}};\n"
        )
    else:
        latencies_block = "// No fixed latency: the latency the sender asks for is used\n"
    replacements = {
        "{AIRPLAY_NAME}": escape_libconfig_string(name),
        "{PORT}": str(int(port)),
        "{METADATA_PIPE}": escape_libconfig_string(metadata_pipe),
        "{AUDIO_PIPE}": escape_libconfig_string(audio_pipe),
        "{DEFAULT_VOLUME}": f"{default_volume:.1f}",
        "{LATENCY_OFFSET}": f"{latency.offset_seconds:.3f}",
        "{ACTIVE_STATE_TIMEOUT}": f"{float(timeout):.1f}",
        "{LATENCIES_BLOCK}": latencies_block,
        "{PIPE_FORMAT_BLOCK}": (
            f'\toutput_format = "{AIRPLAY2_PIPE_FORMAT}";\n\toutput_rate = {AIRPLAY2_PIPE_RATE};\n'
            if airplay2
            else ""
        ),
        "{DIAGNOSTICS_BLOCK}": DIAGNOSTICS_CONFIG_BLOCK if diagnostics else "",
        "{REMOTE_PIPE_LINE}": (
            f'\tremote_pipe_name = "{escape_libconfig_string(remote_pipe)}";\n'
            if remote_pipe
            else ""
        ),
    }
    content = template
    for placeholder, value in replacements.items():
        content = content.replace(placeholder, value)
    return content


def airplay_receiver_ports(instance_id: str, player_ids: Iterable[str]) -> dict[str, int]:
    """
    Return the AirPlay port used for each connected player of a receiver instance.

    Same derivation as Music Assistant's own AirPlay Receiver: deterministic from the
    instance id and player id (stable across restarts), colliding derivations probe
    upwards, staying within 7000-7999.

    :param instance_id: The provider instance id.
    :param player_ids: The connected player ids to derive ports for.
    """
    unique_player_ids = sorted(set(player_ids))
    if len(unique_player_ids) > 1000:
        raise ValueError("More connected players than available AirPlay ports")
    ports: dict[str, int] = {}
    claimed: set[int] = set()
    for player_id in unique_player_ids:
        digest = hashlib.md5(
            f"{instance_id}_{player_id}".encode(), usedforsecurity=False
        ).hexdigest()
        port = 7000 + int(digest, 16) % 1000
        while port in claimed:
            port = 7000 + (port - 7000 + 1) % 1000
        claimed.add(port)
        ports[player_id] = port
    return ports


def is_supported_version(version: str, airplay2: bool = False) -> bool:
    """
    Return whether a shairport-sync build can run the receivers.

    It must be 5.6.3 or newer, with the pipe backend and metadata support, and built for
    the AirPlay version the receivers run (classic AirPlay builds lack "AirPlay2").

    :param version: The version string the binary prints, e.g.
        "5.6.3-FFmpeg-OpenSSL-stdout-pipe-metadata-sysconfdir:/etc".
    :param airplay2: Whether an AirPlay 2 build is needed.
    """
    if not (match := re.match(r"(\d+)\.(\d+)(?:\.(\d+))?", version)):
        return False
    release = tuple(int(part or 0) for part in match.groups())
    capabilities = set(version.split("-"))
    return (
        release >= MIN_SHAIRPORT_SYNC_VERSION
        and {"pipe", "metadata"} <= capabilities
        and ("AirPlay2" in capabilities) == airplay2
    )


def is_airplay2_mode(value: Any) -> bool:
    """
    Return whether the AirPlay version setting selects AirPlay 2.

    Plugin 0.4.0 stored the option's title ("AirPlay 2 (multi-room)") instead of its value
    on Music Assistant 2.11, so that is accepted too.

    :param value: The stored value of the AirPlay version setting.
    """
    if not isinstance(value, str):
        return False
    return value == AIRPLAY_MODE_2 or value.strip().lower().startswith("airplay 2")


def airplay2_bundle_arch(machine: str) -> str | None:
    """
    Return the AirPlay 2 bundle architecture for a platform.machine() value, if any.

    :param machine: The machine name, e.g. "x86_64" or "aarch64".
    """
    return AIRPLAY2_BUNDLE_ARCHES.get(machine.lower())


def airplay2_bundle_url(arch: str, release: str = AIRPLAY2_BUNDLE_RELEASE) -> str:
    """
    Return the download URL of the AirPlay 2 bundle for an architecture.

    :param arch: The bundle architecture ("x86_64" or "aarch64").
    :param release: The release the bundle belongs to.
    """
    return AIRPLAY2_BUNDLE_URL.format(release=release, arch=arch)


def pipe_bytes_per_second(airplay2: bool) -> int:
    """
    Return the bytes per second of the PCM a receiver writes to its audio pipe.

    :param airplay2: The receiver runs an AirPlay 2 build (48 kHz 32-bit stereo),
        otherwise classic AirPlay (44.1 kHz 16-bit stereo).
    """
    return AIRPLAY2_PIPE_RATE * 4 * 2 if airplay2 else AIRPLAY_SAMPLE_RATE * 2 * 2


def player_offset_for(
    offsets: Mapping[str, int], player_id: str, player_name: str | None
) -> int | None:
    """
    Return the per-player latency offset for a player, matched by id or by name.

    :param offsets: The parsed per-player offsets (keys case folded).
    :param player_id: The player's id.
    :param player_name: The player's display name.
    """
    for key in (player_id, player_name):
        if key and (value := offsets.get(key.casefold())) is not None:
            return value
    return None


# ---------------------------------------------------------------------------
# DACP: remote control of the AirPlay sender (iTunes / Music app / iOS)
# ---------------------------------------------------------------------------
# The sender announces a DACP service (`_dacp._tcp`, instance `iTunes_Ctrl_<DACP-ID>`) and
# passes its DACP-ID and an Active-Remote token in the RTSP headers; shairport-sync hands
# both over through the metadata pipe (`daid`, `acre`), with the sender's address (`clip`).
DACP_SERVICE_TYPE = "_dacp._tcp.local."
DACP_COMMANDS = {
    "play": "play",
    "pause": "pause",
    "playpause": "playpause",
    "next": "nextitem",
    "previous": "previtem",
    "stop": "stop",
}


def dacp_service_name(dacp_id: str) -> str:
    """Return the mDNS name of the DACP service of a sender."""
    return f"iTunes_Ctrl_{dacp_id.strip().upper()}.{DACP_SERVICE_TYPE}"


def normalize_client_ip(ip: str) -> str:
    """Return a sender address as given by shairport-sync, without an IPv4-mapped prefix."""
    ip = ip.strip().strip("[]")
    if ip.lower().startswith("::ffff:") and "." in ip:
        return ip[7:]
    return ip


def dacp_url(host: str, port: int, command: str) -> str:
    """
    Return the URL of a DACP control command.

    :param host: The sender's address (IPv4 or IPv6).
    :param port: The port of the sender's DACP service.
    :param command: The DACP command path, e.g. "nextitem".
    """
    host = normalize_client_ip(host)
    if ":" in host:
        host = f"[{host}]"
    return f"http://{host}:{int(port)}/ctrl-int/1/{command}"


def dacp_volume_command(volume: float) -> str:
    """Return the DACP command that sets the sender's volume (0-100)."""
    volume = max(0.0, min(100.0, float(volume)))
    return f"setproperty?dmcp.volume={volume:.6f}"


@dataclass(frozen=True)
class DacpSpeaker:
    """A speaker in a sender's speaker list (DACP getspeakers)."""

    speaker_id: int
    # volume relative to the sender's overall volume, in percent
    volume: int
    active: bool
    name: str = ""


def iter_dmap(data: bytes) -> Iterator[tuple[str, bytes]]:
    """
    Yield the (tag, payload) items of a DMAP buffer, one level deep.

    :param data: DMAP data: items of a 4 character tag, a 4 byte big endian length and the
        payload.
    """
    offset = 0
    while offset + 8 <= len(data):
        tag = data[offset : offset + 4].decode("latin-1")
        length = int.from_bytes(data[offset + 4 : offset + 8], "big")
        payload = data[offset + 8 : offset + 8 + length]
        if len(payload) < length:
            return  # truncated
        yield tag, payload
        offset += 8 + length


def _dmap_container(data: bytes, tag: str) -> bytes | None:
    """Return the payload of the top level container with the given tag, if any."""
    for item_tag, payload in iter_dmap(data):
        if item_tag == tag:
            return payload
    return None


def parse_dacp_volume(data: bytes) -> int | None:
    """
    Return the overall volume (0-100) of a getproperty?properties=dmcp.volume reply.

    :param data: The DMAP reply: a 'cmgt' container holding 'cmvo'.
    """
    if (container := _dmap_container(data, "cmgt")) is None:
        return None
    for tag, payload in iter_dmap(container):
        if tag == "cmvo" and len(payload) >= 4:
            return int.from_bytes(payload[:4], "big", signed=True)
    return None


def parse_dacp_speakers(data: bytes) -> list[DacpSpeaker] | None:
    """
    Return the speakers of a getspeakers reply.

    :param data: The DMAP reply: a 'casp' container of 'mdcl' dictionaries with the
        speaker's name ('minm'), relative volume ('cmvo'), id ('msma') and, if it plays,
        'caia'.
    """
    if (container := _dmap_container(data, "casp")) is None:
        return None
    speakers = []
    for tag, payload in iter_dmap(container):
        if tag != "mdcl":
            continue
        speaker_id, volume, active, name = 0, 0, False, ""
        for item_tag, value in iter_dmap(payload):
            if item_tag == "msma" and len(value) >= 8:
                speaker_id = int.from_bytes(value[:8], "big")
            elif item_tag == "cmvo" and len(value) >= 4:
                volume = int.from_bytes(value[:4], "big", signed=True)
            elif item_tag == "caia":
                active = True
            elif item_tag == "minm":
                name = value.decode("utf-8", "replace")
        speakers.append(DacpSpeaker(speaker_id, volume, active, name))
    return speakers


def speaker_id_from_raop_name(name: str) -> int | None:
    """
    Return a receiver's DACP speaker id from its RAOP service name.

    :param name: The _raop._tcp instance name, "<hex device id>@<name>".
    """
    prefix, at, _ = name.partition("@")
    if not at or not re.fullmatch(r"[0-9A-Fa-f]{1,16}", prefix):
        return None
    return int(prefix, 16)


def dacp_speaker_volume_commands(
    volume: float, overall: int, speakers: list[DacpSpeaker], speaker_id: int
) -> list[str]:
    """
    Return the DACP commands that set one speaker's volume in a sender's speaker group.

    With several speakers (AirPlay 2 multi-room, or iTunes with several speakers) the
    sender's volume is the master of all of them, each speaker has a volume relative to it.
    This follows shairport-sync's dacp_set_integer_percent_volume: raise the master when
    the speaker gets louder than all others, otherwise set the speaker relative to it.
    Without the speaker in the list, the sender's volume is set as a whole.

    :param volume: The speaker's new volume (0-100).
    :param overall: The sender's current overall volume (0-100).
    :param speakers: The sender's speakers.
    :param speaker_id: The id of the speaker to set.
    """
    volume = max(0, min(100, round(volume)))
    if not any(speaker.speaker_id == speaker_id for speaker in speakers):
        return [dacp_volume_command(volume)]

    def include(value: int) -> str:
        return f"setproperty?include-speaker-id={speaker_id}&dmcp.volume={value}"

    active = sum(1 for speaker in speakers if speaker.active)
    if active <= 1 or volume >= overall:
        return [include(volume)]
    highest_other = max(
        (
            speaker.volume
            for speaker in speakers
            if speaker.speaker_id != speaker_id and speaker.active
        ),
        default=0,
    )
    highest_other = (highest_other * overall + 50) // 100
    if highest_other <= volume:
        return [include(volume)]
    commands = []
    if overall > highest_other:
        # the master becomes the loudest other speaker's volume
        commands.append(include(highest_other))
    if highest_other:
        relative = (volume * 100 + highest_other // 2) // highest_other
        commands.append(f"setproperty?speaker-id={speaker_id}&dmcp.volume={relative}")
    return commands


# the kernel's TCP socket tables (Linux), and the state code of an established connection
TCP_TABLES = ("/proc/net/tcp", "/proc/net/tcp6")
TCP_ESTABLISHED = "01"


def has_established_connection(tables: list[str], port: int) -> bool:
    """
    Tell whether a TCP socket table has an established connection to a local port.

    An AirPlay sender keeps its RTSP connection to the receiver's port while the receiver
    is selected, also while it pauses; it closes it when it disconnects.

    :param tables: The contents of the socket tables (as /proc/net/tcp and tcp6).
    :param port: The local port (the receiver's RTSP port).
    """
    for table in tables:
        for line in table.splitlines()[1:]:
            fields = line.split()
            if len(fields) < 4 or fields[3] != TCP_ESTABLISHED:
                continue
            _, _, local_port = fields[1].rpartition(":")
            with suppress(ValueError):
                if int(local_port, 16) == port:
                    return True
    return False


def read_tcp_tables() -> list[str] | None:
    """Read the kernel's TCP socket tables; None where there are none (not Linux)."""
    tables = []
    for path in TCP_TABLES:
        with suppress(OSError), open(path, encoding="ascii") as table:
            tables.append(table.read())
    return tables or None
