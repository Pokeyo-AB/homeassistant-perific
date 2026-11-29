from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from types import TracebackType
from typing import Any, Literal, Optional, List

import aiohttp
from pydantic import BaseModel, Field

class Token(BaseModel):
    token: str = Field(alias="Token")
    created: str = Field(alias="Created")
    valid_to: str = Field(alias="ValidTo")
    
class Item(BaseModel):
    id: int = Field(alias="ItemId")
    name: str = Field(alias="Name")
    system_name: str|None = Field(alias="SystemName")
    item_category: str = Field(alias="ItemCategory")
    item_type: str = Field(alias="ItemType")
    item_sub_type: str = Field(alias="ItemSubType")
    mac_address: str = Field(alias="MacAddress")
    time_zone: str = Field(alias="TimeZone")
    creation_time: str = Field(alias="CreationTime")
    # Device settings from the Perific app (a dict, or a JSON string); on
    # first-generation devices: phase.voltage and phase.nodelist[].multiplyfactor.
    # Any shape is accepted here (coordinator keeps only a dict) so one odd value
    # cannot fail the whole account overview.
    user_settings: Any = Field(default=None, alias="UserSettings")
    
class AccountOverviewResponse(BaseModel):
    items: list[Item] = Field(alias="Items")

class ItemPacketData(BaseModel):
    dv: Optional[int] = Field(default=None, alias="dv")
    # Current
    hiavg: Optional[List[float]] = Field(default=None, alias="hiavg")
    iavg: Optional[List[float]]  = Field(default=None, alias="iavg")
    # Voltage
    huavg: Optional[List[float]] = Field(default=None, alias="huavg")
    uavg: Optional[List[float]]  = Field(default=None, alias="uavg")
    hwi: Optional[float] = Field(default=None, alias="hwi")
    hwo: Optional[float] = Field(default=None, alias="hwo")
    # Energy per phase for the packet's period (kWh): import / export
    hwpi: Optional[List[float]] = Field(default=None, alias="hwpi")
    hwpo: Optional[List[float]] = Field(default=None, alias="hwpo")
    # First-generation optical sensor on the meter's LED: energy counter in
    # watt-seconds (min/max over the period) and power in W.
    eyeemin: Optional[List[Optional[float]]] = Field(default=None, alias="eyeemin")
    eyeemax: Optional[List[Optional[float]]] = Field(default=None, alias="eyeemax")
    eyepavg: Optional[List[Optional[float]]] = Field(default=None, alias="eyepavg")
    # himin: Optional[List[float]] = Field(alias="himin")
    # himax: Optional[List[float]] = Field(alias="himax")


class PhaseDataPoint(BaseModel):
    """One row from /getphasedata. `ts` is local time without offset."""
    ts: str = Field(alias="ts")
    data: ItemPacketData = Field(alias="data")

class ItemPacket(BaseModel):
    hdr: int = Field(alias="hdr")
    iid: int = Field(alias="iid")
    ts: int = Field(alias="ts")
    seqno: int = Field(alias="seqno")
    it: str = Field(alias="it")
    pv: int = Field(alias="pv")
    fw: str = Field(alias="fw")
    rssi: int = Field(alias="rssi")
    data: ItemPacketData = Field(alias="data")

class LatestPackets(BaseModel):
    phase_day: Optional[ItemPacket] = Field(default=None, alias="PhaseDay")
    phase_hour: Optional[ItemPacket] = Field(default=None, alias="PhaseHour")
    phase_minute: Optional[ItemPacket] = Field(default=None, alias="PhaseMinute")
    phase_real_time: Optional[ItemPacket] = Field(default=None, alias="PhaseRealTime")

class LatestItemPackets(BaseModel):
    item_id: int = Field(alias="ItemId")
    latest_packets: LatestPackets = Field(alias="LatestPackets")
        

class RateLimiter:
    """Spaces the start of API calls at least `interval` seconds apart.

    One limiter is shared by every call a client makes (login, account
    overview, live packets, history), so concurrent callers queue up instead
    of hitting the Perific API back to back.
    """

    def __init__(
        self,
        interval: float,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    ) -> None:
        self._interval = interval
        self._monotonic = monotonic
        self._sleep = sleep
        self._lock = asyncio.Lock()
        self._last_start: float | None = None

    async def __aenter__(self) -> RateLimiter:
        async with self._lock:
            if self._last_start is not None:
                wait = self._interval - (self._monotonic() - self._last_start)
                if wait > 0:
                    await self._sleep(wait)
            self._last_start = self._monotonic()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> Literal[False]:
        return False


def _timeout(seconds: int) -> aiohttp.ClientTimeout:
    """Total time a request may take."""
    return aiohttp.ClientTimeout(total=seconds)


# Minimum time between the start of two calls to the Perific API.
API_CALL_INTERVAL = 0.25


class Client:
    
    def __init__(
        self,
        host: str,
        session: aiohttp.ClientSession | None = None,
        rate_limiter: RateLimiter | None = None,
    ) -> None:
        """`session`: a shared session (Home Assistant's); it is never closed here.

        Without one, each request opens and closes its own session.
        """
        self.host = host
        self._shared_session = session
        self._rate_limiter = rate_limiter or RateLimiter(API_CALL_INTERVAL)

    @asynccontextmanager
    async def _session(self) -> AsyncIterator[aiohttp.ClientSession]:
        if self._shared_session is not None:
            yield self._shared_session
        else:
            async with aiohttp.ClientSession() as session:
                yield session

    @staticmethod
    async def _body(response: aiohttp.ClientResponse) -> str:
        try:
            return str((await response.text())[:500])
        except Exception:  # noqa: BLE001 - only used for error messages
            return ""
        
    async def authenticate(self, username: str, password: str) -> Token:
        # PUT https://api.enegic.com/createtoken
        # Payload: {"username": "your_username", "password": "your_password"}
        # Example response:
        # "TokenInfo": {
        #     "Token": "<token>",
        #     "Created": "2025-04-21T07:04:40.8966467Z",
        #     "ValidTo": "2026-04-21T07:04:40.8966468Z"
        # },
        url = f"{self.host}/createtoken"
        async with self._rate_limiter, self._session() as session:
            async with session.put(
                url,
                json={"username": username, "password": password},
                headers={"Content-Type": "application/json"},
                timeout=_timeout(10),
            ) as response:
                if response.status == 200:
                    data = await response.json()
                    token_info = data.get("TokenInfo")
                    if token_info:
                        token_instance = Token(**token_info)
                        return token_instance
                    else:
                        raise Exception("Invalid response: TokenInfo not found")
                elif response.status == 401:
                    raise AuthenticationError(
                        f"Login rejected: {response.status} {await self._body(response)}"
                    )
                else:
                    raise Exception(f"Authentication failed: {response.status} {await self._body(response)}")        
    
    async def getLatestPackets(self, token: str) -> list[LatestItemPackets]:
        # GET https://api.enegic.com/getlatestpackets
        # Headers
        # Authorization
        url = f"{self.host}/getlatestpackets"
        headers = {
            "X-Authorization": token,
            "Content-Type": "application/json",
        }
        
        async with self._rate_limiter, self._session() as session:
            async with session.put(url, headers=headers, timeout=_timeout(10)) as response:
                if response.status == 200:
                    data = await response.json()
                    latest_packets = [LatestItemPackets(**item) for item in data]
                    return latest_packets
                elif response.status == 401:
                    raise AuthenticationError("Unauthorized access")
                else:
                    raise Exception(f"Failed to get latest packets: {response.status} {await self._body(response)}")
    
    async def getAccountOverview(self, token: str) -> AccountOverviewResponse:
        # GET https://api.enegic.com/getaccountoverview
        # Headers
        # Authorization: <token>
        url = f"{self.host}/getaccountoverview"
        headers = {
            "X-Authorization": token,
            "Content-Type": "application/json",
        }
        
        async with self._rate_limiter, self._session() as session:
            async with session.get(url, headers=headers, timeout=_timeout(10)) as response:
                if response.status == 200:
                    data = await response.json()
                    account_overview = AccountOverviewResponse(**data)
                    return account_overview
                elif response.status == 401:
                    raise AuthenticationError("Unauthorized access")
                else:
                    raise Exception(f"Failed to get account overview: {response.status} {await self._body(response)}")

    async def getPhaseData(
        self,
        token: str,
        item_id: int,
        start: str,
        end: str,
        time_zone: str,
        resolution: str = "Hour",
    ) -> list[PhaseDataPoint]:
        """Historic phase data between start and end (ISO strings with offset).

        The API groups rows per day ([{"dt": ..., "data": [rows]}]); the groups
        are flattened in order.
        """
        url = f"{self.host}/getphasedata"
        headers = {
            "X-Authorization": token,
            "Content-Type": "application/json",
        }
        body = {
            "ItemId": item_id,
            "StartTime": start,
            "EndTime": end,
            "Resolution": resolution,
            "GroupBy": "Day",
            "TimeZone": time_zone,
        }
        async with self._rate_limiter, self._session() as session:
            async with session.put(url, headers=headers, json=body, timeout=_timeout(30)) as response:
                if response.status == 200:
                    groups = await response.json()
                    return [
                        PhaseDataPoint(**row)
                        for group in groups or []
                        for row in group.get("data") or []
                    ]
                elif response.status == 401:
                    raise AuthenticationError("Unauthorized access")
                else:
                    raise Exception(f"Failed to get phase data: {response.status} {await self._body(response)}")

class AuthenticationError(Exception):
    """Custom exception for authentication errors."""
    pass
