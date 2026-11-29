"""The client can use Home Assistant's shared aiohttp session."""
import asyncio
from unittest.mock import AsyncMock, MagicMock

from perific.client import Client


def _session(status, payload=None, text=""):
    response = MagicMock()
    response.status = status
    response.json = AsyncMock(return_value=payload)
    response.text = AsyncMock(return_value=text)
    ctx = MagicMock()
    ctx.__aenter__ = AsyncMock(return_value=response)
    ctx.__aexit__ = AsyncMock(return_value=False)
    session = MagicMock()
    session.put = MagicMock(return_value=ctx)
    session.get = MagicMock(return_value=ctx)
    session.close = AsyncMock()
    return session


def test_uses_given_session_and_keeps_it_open():
    session = _session(200, [])
    client = Client("https://api.enegic.com", session=session)
    asyncio.run(client.getLatestPackets("tok"))
    session.put.assert_called_once()
    session.close.assert_not_called()


def test_error_message_contains_response_body():
    session = _session(500, text="backend exploded")
    client = Client("https://api.enegic.com", session=session)
    try:
        asyncio.run(client.getPhaseData("tok", 1, "s", "e", "Europe/Stockholm"))
    except Exception as err:  # noqa: BLE001
        assert "500" in str(err) and "backend exploded" in str(err)
        return
    raise AssertionError("expected an exception")
