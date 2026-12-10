"""Unit tests of the compatibility helpers against fakes of both player controller APIs."""

from __future__ import annotations

import importlib.util
import pathlib
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock

PROVIDER = pathlib.Path(__file__).resolve().parents[1] / "better_airplay_receiver"
_spec = importlib.util.spec_from_file_location("better_airplay_compat", PROVIDER / "compat.py")
assert _spec and _spec.loader
compat = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = compat
_spec.loader.exec_module(compat)


def mass_211() -> SimpleNamespace:
    """A fake of 2.11: the session API sits on mass.players itself."""
    players = MagicMock(
        spec=["get_audio_source_session", "update_source_metadata", "refresh_source"]
    )
    return SimpleNamespace(players=players)


def mass_dev() -> SimpleNamespace:
    """A fake of later releases: the session API sits on mass.players.audio_sources."""
    sessions = MagicMock(spec=["get", "update_metadata", "refresh"])
    return SimpleNamespace(players=SimpleNamespace(audio_sources=sessions))


class CompatTest(unittest.TestCase):
    """Each helper calls the API the running release has."""

    def test_211(self) -> None:
        mass = mass_211()
        compat.get_source_session(mass, "p1")
        compat.update_source_metadata(mass, "p1", "s", "inst", "meta")
        compat.refresh_source(mass, "p1", "source")
        mass.players.get_audio_source_session.assert_called_once_with("p1")
        mass.players.update_source_metadata.assert_called_once_with("p1", "s", "inst", "meta")
        mass.players.refresh_source.assert_called_once_with("p1", "source")

    def test_dev(self) -> None:
        mass = mass_dev()
        compat.get_source_session(mass, "p1")
        compat.update_source_metadata(mass, "p1", "s", "inst", "meta")
        compat.refresh_source(mass, "p1", "source")
        sessions = mass.players.audio_sources
        sessions.get.assert_called_once_with("p1")
        sessions.update_metadata.assert_called_once_with("p1", "s", "inst", "meta")
        sessions.refresh.assert_called_once_with("p1", "source")


if __name__ == "__main__":
    unittest.main()
