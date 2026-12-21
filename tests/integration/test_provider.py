"""
Integration tests against a real Music Assistant server.

Needs a Music Assistant server checkout installed in the active virtual environment
(see the README, "Entwicklung"):

    pytest tests/integration
"""

from __future__ import annotations

import os
import pathlib
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from music_assistant.mass import MusicAssistant

DOMAIN = "better_airplay_receiver"


async def test_manifest_is_registered(mass: MusicAssistant) -> None:
    """The provider of this repository is registered as a community provider."""
    domains = {manifest.domain for manifest in mass.get_provider_manifests()}
    assert DOMAIN in domains


async def test_latency_config_entries() -> None:
    """The latency settings are offered in the settings of the plugin."""
    from music_assistant.providers.better_airplay_receiver.provider import (  # noqa: PLC0415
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


@pytest.mark.skipif(
    not (os.environ.get("MA_AIRPLAY2_BUNDLE") or os.environ.get("MA_AIRPLAY2_TEST_DOWNLOAD")),
    reason="needs an AirPlay 2 bundle, or MA_AIRPLAY2_TEST_DOWNLOAD=1 to download the release",
)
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
    # NQPTP holds the PTP ports on IPv4, where senders send their timing
    assert {"udp 00000000:319", "udp 00000000:320"} <= set(_udp_sockets({319, 320}))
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
async def test_airplay2_mode_reports_taken_ptp_ports(mass: MusicAssistant) -> None:
    """With the AirPlay player provider holding UDP 319/320, the plugin says why it fails."""
    airplay = await mass.config._create_provider_instance("airplay", {})
    airplay_provider = mass.get_provider(airplay.instance_id)
    assert airplay_provider is not None
    if not await airplay_provider.wait_ptp_daemon_ready(10):
        pytest.skip("the AirPlay provider's PTP daemon did not start here")
    with pytest.raises(Exception, match="UDP port") as err:
        await mass.config._create_provider_instance(DOMAIN, {"airplay_mode": "airplay2"})
    print(f"error shown to the user: {err.value}")


async def test_airplay_mode_options_store_their_values() -> None:
    """The GUI stores the option values the plugin checks, not their titles."""
    from music_assistant.providers.better_airplay_receiver.provider import (  # noqa: PLC0415
        airplay_mode_config_entry,
    )

    entry = airplay_mode_config_entry()
    assert {option.value for option in entry.options} == {"airplay1", "airplay2"}
    assert entry.default_value in {option.value for option in entry.options}


async def test_airplay2_pause_and_resume_items() -> None:
    """AirPlay 2 clients pause/resume with 'paus'/'pres', handled like 'pfls'/'prsm'."""
    import logging  # noqa: PLC0415

    from music_assistant.providers.better_airplay_receiver.metadata import (  # noqa: PLC0415
        MetadataReader,
    )

    states: list[str] = []
    reader = MetadataReader(
        "/nonexistent", logging.getLogger(__name__), lambda m: states.append(m["play_state"])
    )
    for code in ("paus", "pres", "pfls", "prsm", "pend", "pbeg"):
        await reader._process_metadata_item("ssnc", code, None)
    assert states == ["paused", "unpaused", "flushed", "resumed", "ended", "began"]


async def test_stream_type_item() -> None:
    """The stream type tells AirPlay 2 sessions ("Realtime", "Buffered") from classic ones."""
    import logging  # noqa: PLC0415

    from music_assistant.providers.better_airplay_receiver.metadata import (  # noqa: PLC0415
        MetadataReader,
    )

    items: list[dict[str, str]] = []
    reader = MetadataReader("/nonexistent", logging.getLogger(__name__), items.append)
    await reader._process_metadata_item("ssnc", "styp", "Buffered")
    assert items == [{"stream_type": "Buffered"}]


async def test_check_audio_pipe(tmp_path: pathlib.Path) -> None:
    """The pipe is enlarged and its fill level read, without waking a waiting reader."""
    import threading  # noqa: PLC0415

    from music_assistant.providers.better_airplay_receiver.diagnostics import (  # noqa: PLC0415
        AUDIO_PIPE_SIZE,
    )
    from music_assistant.providers.better_airplay_receiver.provider import (  # noqa: PLC0415
        check_audio_pipe,
    )

    fifo = str(tmp_path / "audio")
    os.mkfifo(fifo)
    assert check_audio_pipe(str(tmp_path / "missing"), AUDIO_PIPE_SIZE) is None

    # Music Assistant's ffmpeg opens the pipe for reading and waits for shairport-sync to
    # open it for writing: checking the pipe must not end that wait (it would read EOF)
    opened = threading.Event()

    def _reader() -> None:
        fd = os.open(fifo, os.O_RDONLY)
        opened.set()
        os.close(fd)

    thread = threading.Thread(target=_reader, daemon=True)
    thread.start()
    samples = [check_audio_pipe(fifo, AUDIO_PIPE_SIZE) for _ in range(3)]
    # the pipe is enlarged already while the reader waits, and keeps its size
    assert all(sample is not None and sample[1] == AUDIO_PIPE_SIZE for sample in samples)
    assert any(sample is not None and sample[2] == 65536 for sample in samples)
    thread.join(0.3)
    assert not opened.is_set(), "checking the pipe woke the waiting reader"

    writer = os.open(fifo, os.O_WRONLY)  # shairport-sync opens the pipe
    thread.join(2)
    assert opened.is_set()
    reader = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
    try:
        # the stream opens the same, already enlarged pipe
        assert check_audio_pipe(fifo, AUDIO_PIPE_SIZE) == (0, AUDIO_PIPE_SIZE, 0)
        # more than the default capacity now fits without blocking
        os.set_blocking(writer, False)
        assert os.write(writer, b"\0" * 200_000) == 200_000
        assert check_audio_pipe(fifo, AUDIO_PIPE_SIZE) == (200_000, AUDIO_PIPE_SIZE, 0)
    finally:
        os.close(writer)
        os.close(reader)


async def test_discard_from_pipe(tmp_path: pathlib.Path) -> None:
    """Audio is discarded from the front of the pipe, in whole frames only."""
    import threading  # noqa: PLC0415

    from music_assistant.providers.better_airplay_receiver.provider import (  # noqa: PLC0415
        discard_from_pipe,
    )

    fifo = str(tmp_path / "audio")
    os.mkfifo(fifo)
    assert discard_from_pipe(str(tmp_path / "missing"), 800) == 0
    reader = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)  # Music Assistant's reader
    writer = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)  # shairport-sync
    try:
        os.write(writer, bytes(range(256)) * 100)  # 25600 bytes
        # 1003 bytes are asked for, 1000 (whole frames) discarded
        assert discard_from_pipe(fifo, 1003) == 1000
        rest = os.read(reader, 100000)
        assert len(rest) == 24600
        assert rest[:3] == bytes([1000 % 256, 1001 % 256, 1002 % 256])
        # an empty pipe: nothing to discard, no waiting
        assert discard_from_pipe(fifo, 800, timeout=0.2) == 0
        # 16 bytes asked for, the pipe runs empty after 12, mid-frame: the discard waits for
        # shairport-sync to write the rest of it, and keeps the stream aligned
        os.write(writer, b"\1" * 12)
        later = threading.Timer(0.1, os.write, (writer, b"\2" * 4 + b"\3" * 8))
        later.start()
        assert discard_from_pipe(fifo, 16, timeout=2.0) == 16
        later.join()
        assert os.read(reader, 100) == b"\3" * 8
    finally:
        os.close(writer)
        os.close(reader)


async def test_diagnostics_entry() -> None:
    """The diagnostics setting is offered, advanced and off by default."""
    from music_assistant.providers.better_airplay_receiver.provider import (  # noqa: PLC0415
        latency_config_entries,
    )

    entry = next(e for e in latency_config_entries() if e.key == "diagnostics")
    assert entry.default_value is False
    assert entry.advanced
