from __future__ import annotations

import logging

import aiohttp

from .perific import Client, Item, LatestItemPackets, PhaseDataPoint, Token
from .perific.client import AuthenticationError

_LOGGER = logging.getLogger(__name__)


class InvalidAuth(Exception):
    """Perific rejected the username or password."""


class CannotConnect(Exception):
    """The Perific cloud could not be reached or answered with an error."""


class Hub:

    def __init__(self, host: str, session: aiohttp.ClientSession | None = None) -> None:
        """Initialize."""
        self.host = host
        self.client = Client(host, session)
        self.token: Token = None  # type: ignore[assignment]  # set by async_login
        self.username: str = None  # type: ignore[assignment]  # set by async_login
        self.password: str = None  # type: ignore[assignment]  # set by async_login
        

    async def async_login(self, username: str, password: str) -> None:
        """Log in; raises InvalidAuth (wrong credentials) or CannotConnect."""
        try:
            token = await self.client.authenticate(username, password)
        except AuthenticationError as err:
            raise InvalidAuth(str(err)) from err
        except Exception as err:  # noqa: BLE001 - network errors, 5xx, bad payload
            raise CannotConnect(str(err)) from err
        if not token:
            raise CannotConnect("No token in the login response")
        self.token = token
        self.username = username
        self.password = password

    async def authenticate(self, username: str, password: str) -> bool:
        """Log in again (token expired); False instead of raising."""
        try:
            await self.async_login(username, password)
        except (InvalidAuth, CannotConnect) as err:
            _LOGGER.debug("Perific login failed: %s", err)
            return False
        return True
    
    async def fetch_devices(self) -> list[Item]:
        """The account's devices; logs in again once when the token has expired."""
        try:
            overview = await self.client.getAccountOverview(self.token.token)
        except AuthenticationError:
            await self.async_login(self.username, self.password)
            overview = await self.client.getAccountOverview(self.token.token)
        return overview.items

    async def get_sensor_data(self) -> list[LatestItemPackets]:
        """Latest packets; logs in again once when the token has expired.

        Raises InvalidAuth when the stored password is rejected, other errors
        as they are; the coordinator decides what to report.
        """
        try:
            return await self.client.getLatestPackets(self.token.token)
        except AuthenticationError:
            await self.async_login(self.username, self.password)
            return await self.client.getLatestPackets(self.token.token)

    async def get_phase_data(
        self, item_id: int, start: str, end: str, time_zone: str
    ) -> list[PhaseDataPoint]:
        """Hourly phase data; re-authenticates once on an expired token.

        Other errors propagate so the caller can stop and retry later.
        """
        try:
            return await self.client.getPhaseData(self.token.token, item_id, start, end, time_zone)
        except AuthenticationError:
            await self.async_login(self.username, self.password)
            return await self.client.getPhaseData(self.token.token, item_id, start, end, time_zone)
