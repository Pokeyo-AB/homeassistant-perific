"""All calls to the Perific API go through one rate limiter."""
import asyncio
from unittest.mock import AsyncMock, MagicMock

from perific.client import Client, RateLimiter


class FakeClock:
    def __init__(self):
        self.now = 100.0
        self.sleeps = []

    def monotonic(self):
        return self.now

    async def sleep(self, seconds):
        self.sleeps.append(round(seconds, 6))
        self.now += seconds


def _limiter(clock, interval=1.0):
    return RateLimiter(interval, monotonic=clock.monotonic, sleep=clock.sleep)


def test_back_to_back_calls_are_spaced():
    clock = FakeClock()
    limiter = _limiter(clock)

    async def three_calls():
        for _ in range(3):
            async with limiter:
                pass

    asyncio.run(three_calls())
    assert clock.sleeps == [1.0, 1.0]


def test_calls_already_spaced_do_not_wait():
    clock = FakeClock()
    limiter = _limiter(clock)

    async def spaced():
        async with limiter:
            pass
        clock.now += 10
        async with limiter:
            pass

    asyncio.run(spaced())
    assert clock.sleeps == []


def test_concurrent_callers_share_the_limit():
    # The fake sleep yields, so callers really overlap; without the lock two of
    # them would start at the same moment.
    clock = FakeClock()

    async def yielding_sleep(seconds):
        clock.sleeps.append(round(seconds, 6))
        clock.now += seconds
        await asyncio.sleep(0)

    limiter = RateLimiter(1.0, monotonic=clock.monotonic, sleep=yielding_sleep)
    starts = []

    async def call():
        async with limiter:
            starts.append(clock.now)

    async def three():
        await asyncio.gather(call(), call(), call())

    asyncio.run(three())
    assert starts == [100.0, 101.0, 102.0]


def _session():
    response = MagicMock()
    response.status = 200
    response.json = AsyncMock(return_value=[])
    ctx = MagicMock()
    ctx.__aenter__ = AsyncMock(return_value=response)
    ctx.__aexit__ = AsyncMock(return_value=False)
    session = MagicMock()
    session.put = MagicMock(return_value=ctx)
    session.get = MagicMock(return_value=ctx)
    return session


def test_every_client_request_passes_the_limiter():
    clock = FakeClock()
    limiter = _limiter(clock)
    client = Client("https://api.enegic.com", session=_session(), rate_limiter=limiter)

    async def mixed():
        await client.getLatestPackets("tok")
        await client.getPhaseData("tok", 1, "s", "e", "Europe/Stockholm")
        # The fake response does not parse as these; only that the call happens matters.
        for call in (client.getAccountOverview("tok"), client.authenticate("user", "pw")):
            try:
                await call
            except Exception:  # noqa: BLE001
                pass

    asyncio.run(mixed())
    assert clock.sleeps == [1.0, 1.0, 1.0]


def test_default_spacing_is_a_quarter_second():
    from perific.client import API_CALL_INTERVAL

    assert API_CALL_INTERVAL == 0.25
    assert Client("https://api.enegic.com")._rate_limiter._interval == 0.25
