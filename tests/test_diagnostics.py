"""Unit tests of the diagnostics of the audio path (no Music Assistant needed)."""

from __future__ import annotations

import importlib.util
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
PROVIDER = ROOT / "better_airplay_receiver"

_spec = importlib.util.spec_from_file_location(
    "better_airplay_diagnostics", PROVIDER / "diagnostics.py"
)
assert _spec and _spec.loader
diag = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = diag
_spec.loader.exec_module(diag)

# as shairport-sync 5.6.3 prints them for an AirPlay 2 realtime stream to the pipe backend
HEADING = "Missing |   Late | Too Late | Resend Reqs | Min Buffers | Max Buffers | Received FPS"
VALUES_1 = "      0        0          0             0             38            41       47998.12"
VALUES_2 = "      4        1          2             3             12            40       48001.50"


class StripPrefixTest(unittest.TestCase):
    def test_prefixes(self) -> None:
        self.assertEqual(
            diag.strip_log_prefix(
                '         0.125683479 "remote/remote_pipe.c:96" *warning: remote pipe: x.'
            ),
            "remote pipe: x.",
        )
        self.assertEqual(diag.strip_log_prefix("  plain message "), "plain message")
        self.assertEqual(diag.strip_log_prefix(HEADING), HEADING)


class StatisticsParserTest(unittest.TestCase):
    def test_heading_then_values(self) -> None:
        parser = diag.StatisticsParser()
        self.assertIsNone(parser.feed(HEADING))
        values = parser.feed(VALUES_1)
        assert values is not None
        self.assertEqual(values["Missing"], 0)
        self.assertEqual(values["Min Buffers"], 38)
        self.assertAlmostEqual(values["Received FPS"] or 0, 47998.12)

    def test_values_without_heading_and_other_lines(self) -> None:
        parser = diag.StatisticsParser()
        self.assertIsNone(parser.feed(VALUES_1))
        parser.feed(HEADING)
        self.assertIsNone(parser.feed("Connection 1: AirPlay 2 Realtime playback."))
        self.assertIsNone(parser.feed("1 2"))

    def test_kib_and_na(self) -> None:
        parser = diag.StatisticsParser()
        parser.feed("Min Buffer Size | Min DAC Queue")
        values = parser.feed("   512k            n/a")
        self.assertEqual(values, {"Min Buffer Size": 512 * 1024, "Min DAC Queue": None})
        self.assertIn("512 KiB", diag.format_statistics(values or {}))


class TroubleLineTest(unittest.TestCase):
    def test_trouble(self) -> None:
        for message in (
            "dropping buffer that should have played before the last actually played.",
            "Realtime Audio Receiver -- bad packet dropped.",
            "No frames received in the last sampling interval.",
            'error 32 writing to the pipe named "/tmp/x": "Broken pipe".',
        ):
            self.assertTrue(diag.is_trouble_line(message), message)
        self.assertFalse(diag.is_trouble_line("Connection 1: AirPlay 2 Buffered playback."))


class SessionDiagnosticsTest(unittest.TestCase):
    def test_counters_and_summary(self) -> None:
        parser = diag.StatisticsParser()
        parser.feed(HEADING)
        session = diag.SessionDiagnostics(started=0.0, stream_type="Realtime")
        self.assertEqual(session.add_statistics(parser.feed(VALUES_1) or {}), {})
        increased = session.add_statistics(parser.feed(VALUES_2) or {})
        self.assertEqual(increased, {"Missing": 4, "Late": 1, "Too Late": 2, "Resend Reqs": 3})
        # shairport-sync restarts its counters with a new play session
        session.add_statistics({"Missing": 1.0})
        self.assertEqual(session.counters["Missing"], 5)
        self.assertTrue(session.add_message("bad packet dropped."))
        self.assertFalse(session.add_message("Connection 2: something else."))
        summary = session.summary(384000, now=125.0)
        for part in (
            "2:05 min",
            "Realtime",
            "missing: 5",
            "too late: 2",
            "min buffers: 12",
            "audio warnings: 1",
        ):
            self.assertIn(part, summary)


class BacklogTrackerTest(unittest.TestCase):
    BPS = 384000  # AirPlay 2: 48 kHz, 32 bit stereo

    def feed(self, tracker: diag.BacklogTracker, levels: list[int]) -> list[int]:
        return [tracker.add(i * 0.5, level) for i, level in enumerate(levels)]

    def test_lasting_backlog_is_trimmed(self) -> None:
        tracker = diag.BacklogTracker(self.BPS)
        # Music Assistant reads in bursts: 90 to 150 KiB, never below 90 KiB (240 ms)
        results = self.feed(tracker, [150 * 1024, 90 * 1024] * 4)
        self.assertEqual(results[:6], [0] * 6)  # not before 3 s
        excess = results[6]
        keep = int(diag.BACKLOG_KEEP * self.BPS)
        self.assertEqual(excess, diag.align_frames(90 * 1024 - keep))
        self.assertEqual(excess % diag.PIPE_FRAME_BYTES, 0)

    def test_bursts_that_drain_are_kept(self) -> None:
        tracker = diag.BacklogTracker(self.BPS)
        # peaks up to 400 ms, but the pipe runs empty in between: no lasting backlog
        self.assertEqual(set(self.feed(tracker, [150 * 1024, 0] * 6)), {0})

    def test_small_backlog_is_kept(self) -> None:
        tracker = diag.BacklogTracker(self.BPS)
        level = int(0.05 * self.BPS)  # 50 ms, below the threshold
        self.assertEqual(set(self.feed(tracker, [level] * 12)), {0})

    def test_reset(self) -> None:
        tracker = diag.BacklogTracker(self.BPS)
        self.feed(tracker, [100 * 1024] * 6)
        tracker.reset()
        self.assertEqual(tracker.add(10.0, 100 * 1024), 0)

    def test_summary_lists_discarded_audio(self) -> None:
        session = diag.SessionDiagnostics(started=0.0)
        session.trims, session.trimmed_bytes, session.stale_bytes = 2, 96000, 384000
        summary = session.summary(self.BPS, now=1.0)
        self.assertIn("2 backlog trims (250 ms), stale audio 1000 ms", summary)


class StreamStartTest(unittest.TestCase):
    def test_stream_start(self) -> None:
        self.assertTrue(
            diag.is_stream_start(
                'Connection 1: AirPlay 2 Realtime playback. Source: "Test". Input format: x.'
            )
        )
        self.assertTrue(diag.is_stream_start("Connection 2: AirPlay 2 Buffered playback."))
        self.assertFalse(diag.is_stream_start("Connection 1: Playback stopped."))
        self.assertFalse(diag.is_stream_start('password is "(null)".'))

    def test_full_pipe_wording(self) -> None:
        self.assertIn("had to wait", diag.describe_full_pipe(0))
        self.assertNotIn("dropped", diag.describe_full_pipe(0))
        self.assertIn("dropped audio (too late +3)", diag.describe_full_pipe(3))

    def test_too_late_since_pipe_report(self) -> None:
        session = diag.SessionDiagnostics(started=0.0)
        session.add_statistics({"Too Late": 2.0, "Missing": 1.0})
        self.assertEqual(session.too_late_since_pipe_report, 2)


class PipeFillWindowTest(unittest.TestCase):
    def test_full_pipe(self) -> None:
        window = diag.PipeFillWindow()
        window.add(1024, 65536)
        self.assertFalse(window.ran_full)
        window.add(65536, 65536)
        self.assertTrue(window.ran_full)
        text = window.describe(384000)
        self.assertIn("min 1 KiB (3 ms)", text)
        self.assertIn("max 64 KiB (171 ms) of 64 KiB (171 ms)", text)
        self.assertIn("full in 1 of 2 samples", text)
        session = diag.SessionDiagnostics(started=0.0)
        session.add_pipe_window(window)
        self.assertIn("full in 1 of 2 samples", session.summary(384000, now=1.0))

    def test_stream_start_is_no_warning(self) -> None:
        window = diag.PipeFillWindow()
        window.add(65536, 65536, stream_starting=True)
        self.assertFalse(window.ran_full)
        self.assertIn("full at the stream start in 1", window.describe(384000))
        session = diag.SessionDiagnostics(started=0.0)
        session.add_pipe_window(window)
        self.assertIn(
            "full in 0 of 1 samples (+1 at stream starts)", session.summary(384000, now=1.0)
        )


if __name__ == "__main__":
    unittest.main()
