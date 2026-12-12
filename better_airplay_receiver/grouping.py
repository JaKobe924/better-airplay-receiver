"""
Grouping the rooms an AirPlay sender plays to (setting "group_rooms").

An iPhone that streams to these receivers (Diele and Wohnzimmer, or one of them) gets a
temporary group player in Music Assistant, named after the device ("Jakobs iPhone AirPlay").
The audio of one receiver, the leader, plays on that group, and Music Assistant keeps its
speakers in sync; the other receivers' audio is not used. A sender with one room gets a group
too, so adding a room only changes the group's members. Each sender has its own group, so
several people can listen to different rooms at the same time.

This module holds the logic that needs no Music Assistant: names, the choice of the leader,
member changes and the record of the groups the plugin created (to remove leftovers).
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field

# how long to wait after a room starts or stops before the rooms of its sender are settled:
# the receivers an iPhone picks start within a few milliseconds of each other
GROUP_SETTLE = 1.0
# the suffix of the name of a sender's group
GROUP_SUFFIX = "AirPlay"
# a recorded group that never showed up again is forgotten after this many seconds
STORE_MAX_AGE = 30 * 24 * 3600


def sender_key(client_ip: str | None, dacp_id: str | None, receiver_id: str) -> str:
    """
    Return what identifies the sender of a receiver's stream.

    The receivers one iPhone streams to see the same client address. Without one, the
    receiver stays on its own.
    """
    if client_ip:
        return f"ip:{client_ip}"
    if dacp_id:
        return f"dacp:{dacp_id}"
    return f"receiver:{receiver_id}"


def group_name(sender_name: str | None, taken: set[str]) -> str:
    """
    Return the name of a sender's group, unique among the names of the players.

    :param sender_name: The device name of the sender ("Jakobs iPhone").
    :param taken: The names of the existing players.
    """
    base = f"{sender_name or 'iPhone'} {GROUP_SUFFIX}"
    if base not in taken:
        return base
    number = 2
    while f"{base} {number}" in taken:
        number += 1
    return f"{base} {number}"


def choose_leader(rooms: list[str], current: str | None) -> str | None:
    """
    Return the receiver whose audio plays for a sender.

    The current leader stays while it streams (changing it is a gap), otherwise the room
    that started first takes over.

    :param rooms: The receivers the sender streams to, in the order they started.
    :param current: The current leader.
    """
    if current in rooms:
        return current
    return rooms[0] if rooms else None


def member_changes(current: list[str], wanted: list[str]) -> tuple[list[str], list[str]]:
    """Return the players to add to and to remove from a group, to get the wanted members."""
    add = [player_id for player_id in wanted if player_id not in current]
    remove = [player_id for player_id in current if player_id not in wanted]
    return add, remove


def unique(player_ids: list[str]) -> list[str]:
    """Return the player ids without repeats, in their order."""
    return list(dict.fromkeys(player_ids))


@dataclass
class SenderRooms:
    """The rooms an AirPlay sender streams to, and where their audio plays."""

    key: str
    name: str | None = None
    # the receivers (their ids) the sender streams to, in the order they started
    rooms: list[str] = field(default_factory=list)
    # the receiver whose audio plays, and the player it plays on (a room or the group)
    leader: str | None = None
    target: str | None = None
    # the sender's temporary group player, while it streams
    group_player_id: str | None = None
    group_members: list[str] = field(default_factory=list)

    def add_room(self, receiver_id: str) -> None:
        """Record that the sender streams to a receiver."""
        if receiver_id not in self.rooms:
            self.rooms.append(receiver_id)

    def remove_room(self, receiver_id: str) -> None:
        """Record that the sender stopped streaming to a receiver."""
        if receiver_id in self.rooms:
            self.rooms.remove(receiver_id)


class GroupStore:
    """
    The record of the group players the plugin created, in a file.

    Music Assistant stores group players for good: a group left over from a crash or a
    restart in the middle of a session is removed at the next start, and only those.
    """

    def __init__(self, path: str) -> None:
        """Initialize the store at a file path."""
        self.path = path

    def load(self) -> dict[str, float]:
        """Return the recorded group player ids, with the time each was created."""
        try:
            with open(self.path, encoding="utf-8") as file:
                data = json.load(file)
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        return {str(key): float(value) for key, value in data.items() if _is_number(value)}

    def save(self, groups: dict[str, float]) -> None:
        """Write the recorded group player ids."""
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        temp = f"{self.path}.tmp"
        with open(temp, "w", encoding="utf-8") as file:
            json.dump(groups, file)
        os.replace(temp, self.path)

    def add(self, player_id: str, now: float | None = None) -> None:
        """Record a created group player."""
        groups = self.load()
        groups[player_id] = time.time() if now is None else now
        self.save(groups)

    def remove(self, player_id: str) -> None:
        """Forget a group player that was removed."""
        groups = self.load()
        if groups.pop(player_id, None) is not None:
            self.save(groups)

    def prune(self, now: float | None = None) -> None:
        """Forget groups recorded long ago that never showed up again."""
        now = time.time() if now is None else now
        groups = self.load()
        kept = {key: value for key, value in groups.items() if now - value < STORE_MAX_AGE}
        if kept != groups:
            self.save(kept)


def _is_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)
