"""Unit tests of the grouping of a sender's rooms (no Music Assistant needed)."""

from __future__ import annotations

import importlib.util
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]

_spec = importlib.util.spec_from_file_location(
    "better_airplay_grouping", ROOT / "better_airplay_receiver" / "grouping.py"
)
assert _spec and _spec.loader
grouping = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = grouping
_spec.loader.exec_module(grouping)


class GroupingTest(unittest.TestCase):
    def test_sender_key(self) -> None:
        self.assertEqual(grouping.sender_key("10.0.0.1", "ABC", "diele"), "ip:10.0.0.1")
        self.assertEqual(grouping.sender_key(None, "ABC", "diele"), "dacp:ABC")
        self.assertEqual(grouping.sender_key(None, None, "diele"), "receiver:diele")

    def test_group_name(self) -> None:
        self.assertEqual(grouping.group_name("Jakobs iPhone", set()), "Jakobs iPhone AirPlay")
        self.assertEqual(
            grouping.group_name("Test", {"Test AirPlay", "Test AirPlay 2"}), "Test AirPlay 3"
        )
        self.assertEqual(grouping.group_name(None, set()), "iPhone AirPlay")

    def test_choose_leader(self) -> None:
        self.assertEqual(grouping.choose_leader(["a", "b"], None), "a")
        self.assertEqual(grouping.choose_leader(["a", "b"], "b"), "b")
        self.assertEqual(grouping.choose_leader(["b", "c"], "a"), "b")
        self.assertIsNone(grouping.choose_leader([], "a"))

    def test_member_changes(self) -> None:
        self.assertEqual(grouping.member_changes(["a", "b"], ["b", "c"]), (["c"], ["a"]))
        self.assertEqual(grouping.member_changes(["a"], ["a"]), ([], []))
        self.assertEqual(grouping.unique(["a", "b", "a"]), ["a", "b"])

    def test_store(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            store = grouping.GroupStore(str(pathlib.Path(folder) / "sub" / "groups.json"))
            self.assertEqual(store.load(), {})
            store.add("g1", now=100.0)
            store.add("g2", now=200.0)
            self.assertEqual(store.load(), {"g1": 100.0, "g2": 200.0})
            store.remove("g1")
            self.assertEqual(store.load(), {"g2": 200.0})
            store.prune(now=200.0 + grouping.STORE_MAX_AGE + 1)
            self.assertEqual(store.load(), {})

    def test_store_ignores_a_broken_file(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = pathlib.Path(folder) / "groups.json"
            path.write_text("not json")
            self.assertEqual(grouping.GroupStore(str(path)).load(), {})


if __name__ == "__main__":
    unittest.main()
