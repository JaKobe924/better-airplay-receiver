"""
DACP client: remote control of the AirPlay sender that streams to a receiver.

Classic AirPlay senders (Music app on iOS / macOS, iTunes, many third-party apps) can be
controlled back by the receiver over DACP: plain HTTP requests to the sender's DACP
service, authorized with the Active-Remote token of the session. This is how play/pause,
next/previous and the volume slider of Music Assistant reach the sending device.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from aiohttp import ClientError, ClientTimeout
from zeroconf import Error as ZeroconfError
from zeroconf.asyncio import AsyncServiceInfo

from .shairport import (
    DACP_SERVICE_TYPE,
    dacp_service_name,
    dacp_speaker_volume_commands,
    dacp_url,
    dacp_volume_command,
    normalize_client_ip,
    parse_dacp_speakers,
    parse_dacp_volume,
)

if TYPE_CHECKING:
    from logging import Logger

    from music_assistant.mass import MusicAssistant

# how long to wait for the sender's DACP service to answer on mDNS
DACP_RESOLVE_TIMEOUT_MS = 3000
DACP_REQUEST_TIMEOUT = ClientTimeout(total=5)


class DacpError(Exception):
    """A command could not be sent to the AirPlay sender."""


class DacpRemote:
    """The remote control of the sender of one AirPlay session."""

    def __init__(self, mass: MusicAssistant, logger: Logger) -> None:
        """
        Initialize an (empty) remote; the session values arrive through the metadata pipe.

        :param mass: The Music Assistant instance (http session, zeroconf).
        :param logger: The logger of the provider.
        """
        self.mass = mass
        self.logger = logger
        self.dacp_id: str | None = None
        self.active_remote: str | None = None
        self.client_ip: str | None = None
        self.sender_name: str | None = None
        self._port: int | None = None
        self._lock = asyncio.Lock()

    @property
    def available(self) -> bool:
        """Return whether the session handed over what a command needs."""
        return bool(self.dacp_id and self.active_remote and self.client_ip)

    def update(
        self,
        dacp_id: str | None = None,
        active_remote: str | None = None,
        client_ip: str | None = None,
        sender_name: str | None = None,
    ) -> bool:
        """
        Store session values from the metadata pipe; return whether availability changed.

        :param dacp_id: The sender's DACP-ID (`daid`).
        :param active_remote: The Active-Remote token of the session (`acre`).
        :param client_ip: The sender's address (`clip`).
        :param sender_name: The sender's device name (`snam`).
        """
        was_available = self.available
        if dacp_id and dacp_id != self.dacp_id:
            self.dacp_id = dacp_id.strip()
            self._port = None
        if active_remote:
            self.active_remote = active_remote.strip()
        if client_ip:
            ip = normalize_client_ip(client_ip)
            if ip != self.client_ip:
                self.client_ip = ip
                self._port = None
        if sender_name:
            self.sender_name = sender_name.strip()
        return was_available != self.available

    def clear(self) -> bool:
        """Forget the session (it ended); return whether availability changed."""
        was_available = self.available
        self.dacp_id = self.active_remote = self.client_ip = self.sender_name = None
        self._port = None
        return was_available

    async def send(self, command: str) -> bytes:
        """
        Send a DACP command (e.g. "nextitem") to the sender and return its reply.

        :raises DacpError: When the sender can not be reached or refuses the command.
        """
        if not self.available:
            raise DacpError("The AirPlay sender offers no remote control for this session")
        try:
            return await self._send(command, await self._get_port())
        except DacpError:
            # the sender may have moved its DACP service to another port: resolve again once
            self._port = None
            return await self._send(command, await self._get_port())

    async def set_volume(self, volume: int, speaker_id: int | None) -> None:
        """
        Set the volume of this receiver's speaker at the sender.

        With several speakers in the sender's group (AirPlay 2 multi-room) only this
        speaker's volume changes. When the sender has no speaker list (or the receiver's
        speaker is not in it), the sender's volume is set as a whole.

        :param volume: The new volume (0-100).
        :param speaker_id: The receiver's DACP speaker id, if known.
        :raises DacpError: When the sender can not be reached or refuses the command.
        """
        commands = [dacp_volume_command(volume)]
        if speaker_id is not None:
            try:
                overall = parse_dacp_volume(await self.send("getproperty?properties=dmcp.volume"))
                speakers = parse_dacp_speakers(await self.send("getspeakers"))
            except DacpError as err:
                self.logger.debug("No speaker list from the AirPlay sender: %s", err)
            else:
                if overall is not None and speakers is not None:
                    self.logger.debug(
                        "AirPlay sender volume %s, speakers: %s",
                        overall,
                        ", ".join(
                            f"{s.name or s.speaker_id}{'*' if s.active else ''}={s.volume}%"
                            for s in speakers
                        ),
                    )
                    commands = dacp_speaker_volume_commands(volume, overall, speakers, speaker_id)
        for command in commands:
            await self.send(command)

    async def _send(self, command: str, port: int) -> bytes:
        assert self.client_ip and self.active_remote
        url = dacp_url(self.client_ip, port, command)
        self.logger.debug("DACP request to %s: %s", self.sender_name or self.client_ip, url)
        try:
            async with self.mass.http_session.get(
                url,
                headers={"Active-Remote": self.active_remote},
                timeout=DACP_REQUEST_TIMEOUT,
            ) as response:
                if response.status >= 400:
                    msg = f"the AirPlay sender refused '{command}' (HTTP {response.status})"
                    raise DacpError(msg)
                return await response.read()
        except (ClientError, TimeoutError, OSError) as err:
            msg = f"the AirPlay sender could not be reached: {err}"
            raise DacpError(msg) from err

    async def _get_port(self) -> int:
        """Return the port of the sender's DACP service, looked up on mDNS when not known."""
        async with self._lock:
            if self._port is not None:
                return self._port
            assert self.dacp_id
            info = AsyncServiceInfo(DACP_SERVICE_TYPE, dacp_service_name(self.dacp_id))
            try:
                found = await info.async_request(
                    self.mass.discovery.aiozc.zeroconf, DACP_RESOLVE_TIMEOUT_MS
                )
            except (ZeroconfError, OSError) as err:
                raise DacpError(f"mDNS lookup of the AirPlay sender failed: {err}") from err
            if not found or not info.port:
                msg = (
                    "the AirPlay sender announces no remote control service "
                    f"({dacp_service_name(self.dacp_id)})"
                )
                raise DacpError(msg)
            self._port = info.port
            return info.port
