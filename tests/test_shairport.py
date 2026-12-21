"""
Unit tests of the pure shairport-sync helpers (latency, config rendering, ports, versions).

They need nothing but the standard library:

    python3 -m unittest discover -s tests -p "test_shairport.py"
"""

from __future__ import annotations

import importlib.util
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
PROVIDER = ROOT / "better_airplay_receiver"

# load shairport.py on its own: importing the package would need Music Assistant
_spec = importlib.util.spec_from_file_location(
    "better_airplay_shairport", PROVIDER / "shairport.py"
)
assert _spec and _spec.loader
sps = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = sps
_spec.loader.exec_module(sps)

TEMPLATE = (PROVIDER / "bin" / "shairport-sync.conf").read_text(encoding="utf-8")


def render(latency: object, **kwargs: object) -> str:
    """Render the real template with test values."""
    values: dict[str, object] = {
        "name": "Kitchen | Music Assistant",
        "port": 7123,
        "metadata_pipe": "/tmp/meta",
        "audio_pipe": "/tmp/audio",
        "default_volume": -12.0,
        "latency": latency,
    }
    values.update(kwargs)
    return sps.render_shairport_config(TEMPLATE, **values)


class LatencySettingsTest(unittest.TestCase):
    """Validation of the latency values from the GUI."""

    def test_defaults(self) -> None:
        latency = sps.LatencySettings.from_values()
        self.assertEqual(latency.offset_ms, 0)
        self.assertEqual(latency.fixed_ms, 0)
        self.assertIsNone(latency.fixed_frames)
        self.assertEqual(latency.warnings, ())

    def test_offset_is_used_and_converted(self) -> None:
        latency = sps.LatencySettings.from_values(offset_ms=-850)
        self.assertEqual(latency.offset_ms, -850)
        self.assertAlmostEqual(latency.offset_seconds, -0.85)

    def test_offset_accepts_strings_and_floats(self) -> None:
        self.assertEqual(sps.LatencySettings.from_values(offset_ms="-300").offset_ms, -300)
        self.assertEqual(sps.LatencySettings.from_values(offset_ms=120.4).offset_ms, 120)
        self.assertEqual(sps.LatencySettings.from_values(offset_ms="garbage").offset_ms, 0)

    def test_offset_is_clamped(self) -> None:
        low = sps.LatencySettings.from_values(offset_ms=-5000)
        high = sps.LatencySettings.from_values(offset_ms=9000)
        self.assertEqual(low.offset_ms, sps.LATENCY_OFFSET_MIN_MS)
        self.assertEqual(high.offset_ms, sps.LATENCY_OFFSET_MAX_MS)
        self.assertTrue(low.warnings)
        self.assertTrue(high.warnings)

    def test_player_offset_replaces_global_offset(self) -> None:
        latency = sps.LatencySettings.from_values(offset_ms=-500, player_offset_ms=-1200)
        self.assertEqual(latency.offset_ms, -1200)

    def test_fixed_latency_in_frames(self) -> None:
        latency = sps.LatencySettings.from_values(fixed_ms=2000)
        self.assertEqual(latency.fixed_frames, 88200)

    def test_fixed_latency_is_clamped(self) -> None:
        self.assertEqual(sps.LatencySettings.from_values(fixed_ms=20).fixed_ms, 100)
        self.assertEqual(sps.LatencySettings.from_values(fixed_ms=99999).fixed_ms, 7600)
        self.assertEqual(sps.LatencySettings.from_values(fixed_ms=-3).fixed_ms, 0)
        frames = sps.LatencySettings.from_values(fixed_ms=7600).fixed_frames
        self.assertLessEqual(frames, sps.FIXED_LATENCY_MAX_FRAMES)

    def test_fixed_latency_keeps_minimum_total(self) -> None:
        latency = sps.LatencySettings.from_values(offset_ms=-900, fixed_ms=500)
        self.assertEqual(latency.fixed_ms + latency.offset_ms, sps.MIN_EFFECTIVE_LATENCY_MS)
        self.assertTrue(latency.warnings)

    def test_equality_ignores_warnings(self) -> None:
        self.assertEqual(
            sps.LatencySettings.from_values(offset_ms=-5000),
            sps.LatencySettings(offset_ms=sps.LATENCY_OFFSET_MIN_MS),
        )


class PlayerOffsetsTest(unittest.TestCase):
    """Parsing of the per-player offsets text field."""

    def test_parse(self) -> None:
        offsets = sps.parse_player_latency_offsets(
            "Küche = -800; Wohnzimmer: -1200ms\n# comment\nbroken line; media_player.bad=+150"
        )
        self.assertEqual(offsets, {"küche": -800, "wohnzimmer": -1200, "media_player.bad": 150})

    def test_empty(self) -> None:
        self.assertEqual(sps.parse_player_latency_offsets(None), {})
        self.assertEqual(sps.parse_player_latency_offsets(""), {})

    def test_list_value(self) -> None:
        self.assertEqual(sps.parse_player_latency_offsets(["a=1", "b=-2"]), {"a": 1, "b": -2})

    def test_lookup_by_id_then_name(self) -> None:
        offsets = sps.parse_player_latency_offsets("player_1 = -100; Kitchen = -200")
        self.assertEqual(sps.player_offset_for(offsets, "player_1", "Kitchen"), -100)
        self.assertEqual(sps.player_offset_for(offsets, "player_2", "kitchen"), -200)
        self.assertIsNone(sps.player_offset_for(offsets, "player_3", "Bath"))


class RenderConfigTest(unittest.TestCase):
    """The rendered shairport-sync configuration."""

    def test_no_placeholders_left(self) -> None:
        content = render(sps.LatencySettings.from_values(offset_ms=-750, fixed_ms=1500))
        self.assertNotRegex(content, r"\{[A-Z_]+\}")

    def test_latency_offset(self) -> None:
        content = render(sps.LatencySettings.from_values(offset_ms=-750))
        self.assertIn("audio_backend_latency_offset_in_seconds = -0.750;", content)
        self.assertNotIn("latencies =", content)

    def test_fixed_latency_block(self) -> None:
        content = render(sps.LatencySettings.from_values(fixed_ms=1000))
        self.assertIn("latencies =\n{\n\tdefault = 44100;\n};", content)

    def test_values(self) -> None:
        content = render(sps.LatencySettings(), active_state_timeout=99)
        self.assertIn('name = "Kitchen | Music Assistant";', content)
        self.assertIn("port = 7123;", content)
        self.assertIn("default_airplay_volume = -12.0;", content)
        self.assertIn('pipe_name = "/tmp/meta";', content)
        self.assertIn('name = "/tmp/audio";', content)
        self.assertIn("active_state_timeout = 60.0;", content)

    def test_name_is_escaped(self) -> None:
        content = render(sps.LatencySettings(), name='Bad "name" \\ here')
        self.assertIn('name = "Bad \\"name\\" \\\\ here";', content)

    def test_braces_balanced(self) -> None:
        content = render(sps.LatencySettings.from_values(fixed_ms=800))
        self.assertEqual(content.count("{"), content.count("}"))


class ConnectionTest(unittest.TestCase):
    """The sender's connection, from the kernel's TCP socket tables."""

    HEADER = "  sl  local_address rem_address   st tx_queue rx_queue\n"

    def test_established_connection_to_the_port(self) -> None:
        # 192.168.50.235:7544 (0x1D78) from 192.168.50.20:52001, established
        table = self.HEADER + "   0: EB32A8C0:1D78 1432A8C0:CB21 01 00000000:00000000\n"
        self.assertTrue(sps.has_established_connection([table], 7544))
        self.assertFalse(sps.has_established_connection([table], 7545))

    def test_listening_socket_is_no_connection(self) -> None:
        table = self.HEADER + "   0: 00000000:1D78 00000000:0000 0A 00000000:00000000\n"
        self.assertFalse(sps.has_established_connection([table], 7544))

    def test_ipv6_table(self) -> None:
        tcp6 = (
            self.HEADER
            + "   0: 0000000000000000FFFF0000EB32A8C0:1D78 "
            + "0000000000000000FFFF00001432A8C0:CB21 01 00000000:00000000\n"
        )
        self.assertTrue(sps.has_established_connection([self.HEADER, tcp6], 7544))


class MiscTest(unittest.TestCase):
    """Ports, volume and version checks."""

    def test_ports_stable_and_unique(self) -> None:
        ids = [f"player_{i}" for i in range(50)]
        ports = sps.airplay_receiver_ports("inst", ids)
        self.assertEqual(ports, sps.airplay_receiver_ports("inst", reversed(ids)))
        self.assertEqual(len(set(ports.values())), 50)
        self.assertTrue(all(7000 <= port <= 7999 for port in ports.values()))

    def test_volume(self) -> None:
        self.assertEqual(sps.airplay_volume_from_percent(100), 0.0)
        self.assertEqual(sps.airplay_volume_from_percent(0), -30.0)
        self.assertEqual(sps.airplay_volume_from_percent(None), 0.0)
        self.assertEqual(sps.airplay_volume_from_percent(150), 0.0)

    def test_versions(self) -> None:
        good = "5.6.3-FFmpeg-OpenSSL-stdout-pipe-metadata-sysconfdir:/etc"
        self.assertTrue(sps.is_supported_version(good))
        self.assertTrue(sps.is_supported_version("5.7-OpenSSL-pipe-metadata"))
        self.assertFalse(sps.is_supported_version("5.6.2-OpenSSL-pipe-metadata"))
        self.assertFalse(sps.is_supported_version("5.6.3-AirPlay2-OpenSSL-pipe-metadata"))
        self.assertFalse(sps.is_supported_version("5.6.3-OpenSSL-alsa-metadata"))
        self.assertFalse(sps.is_supported_version("nonsense"))

    def test_airplay2_versions(self) -> None:
        ap2 = "5.6.3-AirPlay2-smi11-OpenSSL-stdout-pipe-metadata-sysconfdir:/etc"
        self.assertTrue(sps.is_supported_version(ap2, airplay2=True))
        self.assertFalse(sps.is_supported_version(ap2))
        self.assertFalse(sps.is_supported_version("5.6.3-OpenSSL-pipe-metadata", airplay2=True))
        self.assertFalse(sps.is_supported_version("5.6.3-AirPlay2-OpenSSL-metadata", airplay2=True))


class AirPlay2Test(unittest.TestCase):
    """AirPlay 2 mode: bundle, pipe format."""

    def test_remote_pipe_lines(self) -> None:
        self.assertEqual(sps.remote_pipe_line("pause"), b"pause\n")
        self.assertEqual(sps.remote_pipe_line("nextitem"), b"nextitem\n")
        self.assertEqual(sps.remote_pipe_line("volume", 41.6), b"volume 42\n")
        self.assertEqual(sps.remote_pipe_line("volume", 150), b"volume 100\n")
        with self.assertRaises(ValueError):
            sps.remote_pipe_line("volume")
        with self.assertRaises(ValueError):
            sps.remote_pipe_line("rm -rf /")
        # every DACP command the plugin sends has a remote pipe counterpart
        self.assertLessEqual(set(sps.DACP_COMMANDS.values()), sps.REMOTE_PIPE_COMMANDS)

    def test_diagnostics_in_config(self) -> None:
        latency = sps.LatencySettings.from_values()
        self.assertNotIn("diagnostics", render(latency))
        config = render(latency, diagnostics=True)
        self.assertIn('statistics = "yes";', config)
        self.assertIn("log_verbosity = 1;", config)
        self.assertNotIn("{DIAGNOSTICS_BLOCK}", config)

    def test_remote_pipe_in_config(self) -> None:
        latency = sps.LatencySettings.from_values()
        self.assertNotIn("remote_pipe_name", render(latency))
        config = render(latency, airplay2=True, remote_pipe="/tmp/remote")
        self.assertIn('remote_pipe_name = "/tmp/remote";', config)
        # in the metadata section, next to the metadata pipe
        metadata = config.split("metadata =", 1)[1].split("};", 1)[0]
        self.assertIn("remote_pipe_name", metadata)

    def test_mode(self) -> None:
        self.assertTrue(sps.is_airplay2_mode("airplay2"))
        self.assertTrue(sps.is_airplay2_mode("AirPlay 2 (multi-room)"))
        self.assertFalse(sps.is_airplay2_mode("airplay1"))
        self.assertFalse(sps.is_airplay2_mode("AirPlay 1 (classic)"))
        self.assertFalse(sps.is_airplay2_mode(None))

    def test_bundle_arch(self) -> None:
        self.assertEqual(sps.airplay2_bundle_arch("x86_64"), "x86_64")
        self.assertEqual(sps.airplay2_bundle_arch("AMD64"), "x86_64")
        self.assertEqual(sps.airplay2_bundle_arch("aarch64"), "aarch64")
        self.assertEqual(sps.airplay2_bundle_arch("arm64"), "aarch64")
        self.assertIsNone(sps.airplay2_bundle_arch("armv7l"))

    def test_bundle_url(self) -> None:
        url = sps.airplay2_bundle_url("aarch64", release="airplay2-v9")
        self.assertTrue(url.endswith("/releases/download/airplay2-v9/ma-airplay2-aarch64.tar.gz"))

    def test_pinned_checksums(self) -> None:
        for arch, digest in sps.AIRPLAY2_BUNDLE_SHA256.items():
            self.assertIn(arch, set(sps.AIRPLAY2_BUNDLE_ARCHES.values()))
            self.assertRegex(digest, r"^[0-9a-f]{64}$")

    def test_pipe_bytes(self) -> None:
        self.assertEqual(sps.pipe_bytes_per_second(False), 176400)
        self.assertEqual(sps.pipe_bytes_per_second(True), 384000)

    def test_pipe_format_in_config(self) -> None:
        latency = sps.LatencySettings.from_values()
        classic = render(latency)
        self.assertNotIn("output_format", classic)
        self.assertNotIn("{PIPE_FORMAT_BLOCK}", classic)
        ap2 = render(latency, airplay2=True)
        self.assertIn('output_format = "S32_LE";', ap2)
        self.assertIn("output_rate = 48000;", ap2)
        self.assertNotIn("{PIPE_FORMAT_BLOCK}", ap2)


class DacpTest(unittest.TestCase):
    """Helpers of the remote control of the sender."""

    def test_service_name(self) -> None:
        self.assertEqual(
            sps.dacp_service_name("a1b2c3d4e5f60718"),
            "iTunes_Ctrl_A1B2C3D4E5F60718._dacp._tcp.local.",
        )

    def test_client_ip(self) -> None:
        self.assertEqual(sps.normalize_client_ip("::ffff:192.168.1.20"), "192.168.1.20")
        self.assertEqual(sps.normalize_client_ip(" 192.168.1.20 "), "192.168.1.20")
        self.assertEqual(sps.normalize_client_ip("fe80::1"), "fe80::1")

    def test_url(self) -> None:
        self.assertEqual(
            sps.dacp_url("::ffff:10.0.0.5", 3689, "nextitem"),
            "http://10.0.0.5:3689/ctrl-int/1/nextitem",
        )
        self.assertEqual(
            sps.dacp_url("fe80::1", 50000, "pause"), "http://[fe80::1]:50000/ctrl-int/1/pause"
        )

    def test_volume_command(self) -> None:
        self.assertEqual(sps.dacp_volume_command(42), "setproperty?dmcp.volume=42.000000")
        self.assertEqual(sps.dacp_volume_command(150), "setproperty?dmcp.volume=100.000000")

    def test_commands(self) -> None:
        self.assertEqual(sps.DACP_COMMANDS["next"], "nextitem")
        self.assertEqual(sps.DACP_COMMANDS["previous"], "previtem")


if __name__ == "__main__":
    unittest.main()


def dmap(tag: str, payload: bytes) -> bytes:
    """Encode one DMAP item."""
    return tag.encode() + len(payload).to_bytes(4, "big") + payload


def speaker(speaker_id: int, volume: int, active: bool, name: str) -> bytes:
    """Encode one speaker dictionary of a getspeakers reply."""
    items = dmap("minm", name.encode()) + dmap("cmvo", volume.to_bytes(4, "big"))
    items += dmap("msma", speaker_id.to_bytes(8, "big"))
    if active:
        items += dmap("caia", b"\x01")
    return dmap("mdcl", items)


class DacpVolumeTest(unittest.TestCase):
    """Per-speaker volume at the sender (AirPlay 2 multi-room)."""

    OWN = 0x72F891122688
    OTHER = 0x112233445566

    def test_parse_volume(self) -> None:
        reply = dmap("cmgt", dmap("mstt", (200).to_bytes(4, "big")) + dmap("cmvo", b"\0\0\0\x3c"))
        self.assertEqual(sps.parse_dacp_volume(reply), 60)
        self.assertIsNone(sps.parse_dacp_volume(b"garbage"))
        self.assertIsNone(sps.parse_dacp_volume(dmap("cmgt", b"")))

    def test_parse_speakers(self) -> None:
        reply = dmap(
            "casp",
            dmap("mstt", (200).to_bytes(4, "big"))
            + speaker(self.OWN, 100, True, "Diele")
            + speaker(self.OTHER, 50, False, "Küche"),
        )
        speakers = sps.parse_dacp_speakers(reply)
        self.assertEqual(
            speakers,
            [
                sps.DacpSpeaker(self.OWN, 100, True, "Diele"),
                sps.DacpSpeaker(self.OTHER, 50, False, "Küche"),
            ],
        )
        self.assertIsNone(sps.parse_dacp_speakers(dmap("cmgt", b"")))
        # a truncated reply is no speaker list (the master volume is set instead)
        self.assertIsNone(sps.parse_dacp_speakers(reply[:-3]))

    def test_speaker_id_from_raop_name(self) -> None:
        self.assertEqual(sps.speaker_id_from_raop_name("72F891122688@Diele"), self.OWN)
        self.assertIsNone(sps.speaker_id_from_raop_name("Diele"))
        self.assertIsNone(sps.speaker_id_from_raop_name("xyz@Diele"))

    def test_single_speaker_sets_master(self) -> None:
        speakers = [sps.DacpSpeaker(self.OWN, 100, True)]
        self.assertEqual(
            sps.dacp_speaker_volume_commands(30, 80, speakers, self.OWN),
            [f"setproperty?include-speaker-id={self.OWN}&dmcp.volume=30"],
        )

    def test_unknown_speaker_falls_back_to_master(self) -> None:
        speakers = [sps.DacpSpeaker(self.OTHER, 100, True)]
        self.assertEqual(
            sps.dacp_speaker_volume_commands(30, 80, speakers, self.OWN),
            ["setproperty?dmcp.volume=30.000000"],
        )

    def test_group_louder_than_all_raises_master(self) -> None:
        speakers = [sps.DacpSpeaker(self.OWN, 50, True), sps.DacpSpeaker(self.OTHER, 100, True)]
        self.assertEqual(
            sps.dacp_speaker_volume_commands(90, 60, speakers, self.OWN),
            [f"setproperty?include-speaker-id={self.OWN}&dmcp.volume=90"],
        )

    def test_group_quieter_sets_relative_volume(self) -> None:
        # master 60, the other speaker at 100% of it: ours goes to 30 = 50% of 60
        speakers = [sps.DacpSpeaker(self.OWN, 100, True), sps.DacpSpeaker(self.OTHER, 100, True)]
        self.assertEqual(
            sps.dacp_speaker_volume_commands(30, 60, speakers, self.OWN),
            [f"setproperty?speaker-id={self.OWN}&dmcp.volume=50"],
        )

    def test_group_lowers_master_to_loudest_other(self) -> None:
        # master 80 (from our speaker), the other at 50% = 40: master drops to 40, ours 30/40
        speakers = [sps.DacpSpeaker(self.OWN, 100, True), sps.DacpSpeaker(self.OTHER, 50, True)]
        self.assertEqual(
            sps.dacp_speaker_volume_commands(30, 80, speakers, self.OWN),
            [
                f"setproperty?include-speaker-id={self.OWN}&dmcp.volume=40",
                f"setproperty?speaker-id={self.OWN}&dmcp.volume=75",
            ],
        )
