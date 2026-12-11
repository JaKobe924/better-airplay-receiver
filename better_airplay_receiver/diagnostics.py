"""
Diagnostics of the audio path of a receiver, to find the cause of stuttering.

Pure logic without Music Assistant dependencies (unit-tested):

- the statistics shairport-sync prints with ``diagnostics.statistics`` (a heading line, then
  value lines: packets missing, late, too late, resend requests, buffer levels ...),
- its log lines that point at dropped or missing audio,
- the fill level of the audio pipe between shairport-sync and Music Assistant: a pipe that
  runs full means Music Assistant reads too slowly, and shairport-sync then blocks and has to
  drop audio,
- a summary per session.
"""

from __future__ import annotations

import re
import time
from collections import deque
from dataclasses import dataclass, field

# the capacity the audio pipe is enlarged to (the Linux default is 64 KiB, at 48 kHz/32 bit
# only about 170 ms of audio). 1 MiB is what an unprivileged process may set by default
# (/proc/sys/fs/pipe-max-size).
AUDIO_PIPE_SIZE = 1024 * 1024
# how often the audio pipe is checked (and enlarged), and how often its fill level is reported
PIPE_SAMPLE_INTERVAL = 0.5
PIPE_REPORT_INTERVAL = 10.0
# a pipe this full makes shairport-sync wait
PIPE_FULL_FRACTION = 0.9
# after a stream starts, shairport-sync writes faster than Music Assistant reads for a
# moment: a full pipe in this time is counted, but not warned about
STREAM_START_GRACE = 10.0

# Keeping the rooms in sync: audio waiting in the pipe plays that much later, and
# shairport-sync does not know about it. When even the lowest fill level over
# BACKLOG_WINDOW stays above BACKLOG_THRESHOLD, the backlog is discarded down to
# BACKLOG_KEEP (a short skip). Brief peaks, as Music Assistant reads in bursts, stay.
BACKLOG_WINDOW = 3.0
BACKLOG_THRESHOLD = 0.06
BACKLOG_KEEP = 0.02
# audio is only ever discarded in whole frames: 8 bytes (32 bit stereo) is a multiple of
# both pipe formats (AirPlay 2: 32 bit stereo, AirPlay 1: 16 bit stereo)
PIPE_FRAME_BYTES = 8


def align_frames(size: int) -> int:
    """Round a byte count down to whole audio frames."""
    return max(0, size - size % PIPE_FRAME_BYTES)


@dataclass
class BacklogTracker:
    """Find a lasting backlog in the audio pipe, from its fill levels over a few seconds."""

    bytes_per_second: int
    _samples: deque[tuple[float, int]] = field(default_factory=deque)
    _since: float | None = None

    def reset(self) -> None:
        """Start over, e.g. after a trim or while a stream starts."""
        self._samples.clear()
        self._since = None

    def add(self, now: float, filled: int) -> int:
        """
        Add a fill level of the pipe.

        :return: The bytes to discard to get back in sync, 0 for none.
        """
        if self._since is None:
            self._since = now
        self._samples.append((now, filled))
        while self._samples and self._samples[0][0] < now - BACKLOG_WINDOW:
            self._samples.popleft()
        if now - self._since < BACKLOG_WINDOW:
            return 0
        lowest = min(level for _, level in self._samples)
        if lowest <= BACKLOG_THRESHOLD * self.bytes_per_second:
            return 0
        return align_frames(lowest - int(BACKLOG_KEEP * self.bytes_per_second))


# the line shairport-sync prints with the first audio of a stream
# e.g. 'Connection 1: AirPlay 2 Realtime playback. Source: ...' (not "Playback stopped")
_STREAM_START = re.compile(r"^Connection \d+: .*\w playback\.")


def is_stream_start(message: str) -> bool:
    """Return whether a shairport-sync log message marks the first audio of a stream."""
    return bool(_STREAM_START.search(message))


# the counters of a statistics line that count up during a session
COUNTER_COLUMNS = ("Missing", "Late", "Too Late", "Resend Reqs")

# log lines of shairport-sync that point at dropped, missing or late audio
TROUBLE_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(p, re.IGNORECASE)
    for p in (
        r"dropping (a )?(packet|buffer)",
        r"bad packet dropped",
        r"inconsistent sequence numbers",
        r"aliasing of buffer index",
        r"with no data",
        r"no frames received in the last sampling interval",
        r"delay error",
        r"writing to the pipe",
        r"too late",
        r"underrun",
        r"overrun",
        r"discontinuity",
    )
)

# the prefixes shairport-sync puts in front of a message: elapsed seconds, "file:line" and
# a severity marker
_PREFIX = re.compile(r'^\s*(?:\d+\.\d+\s+)*(?:"[^"]*:\d+"\s+)?(?:\*?(?:warning|fatal error):\s*)?')


def strip_log_prefix(line: str) -> str:
    """Return a shairport-sync log line without its time, source and severity prefixes."""
    return _PREFIX.sub("", line, count=1).strip()


def is_trouble_line(message: str) -> bool:
    """Return whether a shairport-sync log message points at dropped, missing or late audio."""
    return any(pattern.search(message) for pattern in TROUBLE_PATTERNS)


def parse_number(value: str) -> float | None:
    """
    Return the number of a statistics value, or None for "n/a".

    A trailing "k" (kibibytes, as in "Min Buffer Size") is multiplied out.
    """
    value = value.strip()
    factor = 1.0
    if value.endswith("k"):
        value, factor = value[:-1], 1024.0
    try:
        return float(value) * factor
    except ValueError:
        return None


class StatisticsParser:
    """
    Turn the statistics lines of shairport-sync into dictionaries.

    shairport-sync prints a heading line (column names separated by " | ") at the start of a
    session and then a value line per interval, its values right-aligned below the headings.
    """

    def __init__(self) -> None:
        """Initialize the parser without headings."""
        self.headings: list[str] | None = None

    def feed(self, message: str) -> dict[str, float | None] | None:
        """
        Read a log message of shairport-sync.

        :param message: The message without its prefixes (see strip_log_prefix).
        :return: The values by column name for a value line, otherwise None.
        """
        if " | " in message:
            headings = [h.strip() for h in message.split(" | ")]
            if all(headings) and not any(parse_number(h) is not None for h in headings):
                self.headings = headings
                return None
        if self.headings is None:
            return None
        values = message.split()
        if len(values) != len(self.headings):
            return None
        numbers = [parse_number(v) for v in values]
        if all(n is None for n in numbers):
            return None
        return dict(zip(self.headings, numbers, strict=True))


def format_statistics(values: dict[str, float | None]) -> str:
    """Return a compact one-line form of the values of a statistics line."""
    parts = []
    for name, value in values.items():
        if value is None:
            parts.append(f"{name}: n/a")
        elif name == "Min Buffer Size":
            parts.append(f"{name}: {value / 1024:.0f} KiB")
        elif value == int(value):
            parts.append(f"{name}: {int(value)}")
        else:
            parts.append(f"{name}: {value:.2f}")
    return ", ".join(parts)


@dataclass
class PipeFillWindow:
    """The fill levels of the audio pipe sampled during one report interval."""

    capacity: int = 0
    samples: int = 0
    minimum: int | None = None
    maximum: int = 0
    full_samples: int = 0
    # full samples in the first seconds of a stream (STREAM_START_GRACE): expected, no warning
    start_full_samples: int = 0
    started: float = field(default_factory=time.monotonic)

    def add(self, filled: int, capacity: int, *, stream_starting: bool = False) -> None:
        """
        Add a sample: the bytes in the pipe and its capacity.

        :param stream_starting: The sample falls in the first seconds of a stream.
        """
        self.capacity = capacity
        self.samples += 1
        self.minimum = filled if self.minimum is None else min(self.minimum, filled)
        self.maximum = max(self.maximum, filled)
        if capacity and filled >= capacity * PIPE_FULL_FRACTION:
            if stream_starting:
                self.start_full_samples += 1
            else:
                self.full_samples += 1

    @property
    def ran_full(self) -> bool:
        """Return whether the pipe was (nearly) full outside the start of a stream."""
        return self.full_samples > 0

    def describe(self, bytes_per_second: int) -> str:
        """
        Return the fill levels in KiB and in milliseconds of audio.

        :param bytes_per_second: The data rate of the pipe.
        """

        def _amount(size: int) -> str:
            ms = 1000.0 * size / bytes_per_second if bytes_per_second else 0.0
            return f"{size / 1024:.0f} KiB ({ms:.0f} ms)"

        text = (
            f"min {_amount(self.minimum or 0)}, max {_amount(self.maximum)} "
            f"of {_amount(self.capacity)}"
        )
        if self.ran_full:
            text += f", full in {self.full_samples} of {self.samples} samples"
        if self.start_full_samples:
            text += f", full at the stream start in {self.start_full_samples}"
        return text


@dataclass
class SessionDiagnostics:
    """What the diagnostics saw during one AirPlay session of a receiver."""

    started: float = field(default_factory=time.monotonic)
    stream_type: str | None = None
    # totals over the session, and the last value shairport-sync printed for each
    counters: dict[str, float] = field(default_factory=dict)
    _last: dict[str, float] = field(default_factory=dict)
    min_buffer_size: float | None = None
    min_buffers: float | None = None
    trouble_lines: int = 0
    empty_intervals: int = 0
    pipe_full_samples: int = 0
    pipe_start_full_samples: int = 0
    pipe_samples: int = 0
    # audio dropped as too late since the last pipe report, which consumes it
    too_late_since_pipe_report: float = 0.0
    pipe_max: int = 0
    pipe_capacity: int = 0
    # audio discarded to keep the rooms in sync: backlog trims, and stale audio at starts
    trims: int = 0
    trimmed_bytes: int = 0
    stale_bytes: int = 0

    def add_statistics(self, values: dict[str, float | None]) -> dict[str, float]:
        """
        Take the values of a statistics line.

        :return: The counters that went up since the previous line, with their increase.
        """
        increased: dict[str, float] = {}
        for name in COUNTER_COLUMNS:
            value = values.get(name)
            if value is None:
                continue
            # the counters of shairport-sync restart with each of its play sessions
            last = self._last.get(name, 0.0)
            increase = value - last if value >= last else value
            self._last[name] = value
            self.counters[name] = self.counters.get(name, 0.0) + increase
            if increase > 0:
                increased[name] = increase
                if name == "Too Late":
                    self.too_late_since_pipe_report += increase
        for name, attribute in (
            ("Min Buffer Size", "min_buffer_size"),
            ("Min Buffers", "min_buffers"),
        ):
            value = values.get(name)
            if value is not None:
                current = getattr(self, attribute)
                setattr(self, attribute, value if current is None else min(current, value))
        return increased

    def add_message(self, message: str) -> bool:
        """
        Take a log message of shairport-sync.

        :return: Whether it points at dropped, missing or late audio.
        """
        if "no frames received in the last sampling interval" in message.lower():
            self.empty_intervals += 1
        if is_trouble_line(message):
            self.trouble_lines += 1
            return True
        return False

    def add_pipe_window(self, window: PipeFillWindow) -> None:
        """Take the fill levels of the audio pipe of a report interval."""
        self.pipe_samples += window.samples
        self.pipe_full_samples += window.full_samples
        self.pipe_start_full_samples += window.start_full_samples
        self.pipe_max = max(self.pipe_max, window.maximum)
        self.pipe_capacity = window.capacity or self.pipe_capacity

    def summary(self, bytes_per_second: int, now: float | None = None) -> str:
        """Return a one-line summary of the session."""
        seconds = (now if now is not None else time.monotonic()) - self.started
        parts = [f"{int(seconds // 60)}:{int(seconds % 60):02d} min"]
        if self.stream_type:
            parts.append(self.stream_type)
        for name in COUNTER_COLUMNS:
            if name in self.counters:
                parts.append(f"{name.lower()}: {int(self.counters[name])}")
        if self.min_buffer_size is not None:
            parts.append(f"min buffer size: {self.min_buffer_size / 1024:.0f} KiB")
        if self.min_buffers is not None:
            parts.append(f"min buffers: {int(self.min_buffers)}")
        parts.append(f"audio warnings: {self.trouble_lines}")
        if self.empty_intervals:
            parts.append(f"intervals without audio: {self.empty_intervals}")
        if self.pipe_samples:
            ms = 1000.0 * self.pipe_max / bytes_per_second if bytes_per_second else 0.0
            parts.append(
                f"pipe max {self.pipe_max / 1024:.0f} of {self.pipe_capacity / 1024:.0f} KiB "
                f"({ms:.0f} ms), full in {self.pipe_full_samples} of {self.pipe_samples} samples"
            )
            if self.pipe_start_full_samples:
                parts[-1] += f" (+{self.pipe_start_full_samples} at stream starts)"
        if bytes_per_second and (self.trims or self.stale_bytes):
            parts.append(
                f"discarded for sync: {self.trims} backlog trims "
                f"({1000.0 * self.trimmed_bytes / bytes_per_second:.0f} ms), "
                f"stale audio {1000.0 * self.stale_bytes / bytes_per_second:.0f} ms"
            )
        return ", ".join(parts)


def describe_full_pipe(too_late: float) -> str:
    """
    Return what a full audio pipe meant, for the warning.

    :param too_late: How much audio shairport-sync dropped as too late meanwhile.
    """
    text = "audio pipe ran full: Music Assistant fell behind, shairport-sync had to wait"
    if too_late > 0:
        text += f" and dropped audio (too late +{int(too_late)})"
    return text
