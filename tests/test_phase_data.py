"""Tests for Client.getPhaseData and Hub.get_phase_data.

Plain functions so they run without pytest:
    venv/bin/python tests/test_phase_data.py
They are pytest-compatible too (pytest + pytest-asyncio collect them).
"""
import asyncio
import os
import sys
from unittest.mock import AsyncMock, patch

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from perific.client import AuthenticationError, Client, PhaseDataPoint  # noqa: E402

HOUR_RESPONSE = [
    {
        "dt": "2026-10-15T00:00:00",
        "data": [
            {"ts": "2026-10-15T00:00:00", "data": {"dv": 2, "hiavg": [0.95, 2.51, 3.79],
             "huavg": [239.4, 239.7, 239], "hwpi": [0.166, 0.353, 0.893],
             "hwpo": [0, 0, 0], "hwi": 123082.014, "hwo": 0}},
            {"ts": "2026-10-15T01:00:00", "data": {"dv": 2, "hwi": 123083.155, "hwo": 0}},
        ],
    },
    {
        "dt": "2026-10-16T00:00:00",
        "data": [{"ts": "2026-10-16T00:00:00", "data": {"dv": 2, "hwi": 123100.5}}],
    },
]


def _mock_put(status, payload=None):
    patcher = patch("aiohttp.ClientSession.put")
    mock_put = patcher.start()
    mock_put.return_value.__aenter__.return_value.status = status
    mock_put.return_value.__aenter__.return_value.json = AsyncMock(return_value=payload)
    return patcher, mock_put


async def test_get_phase_data_flattens_groups():
    patcher, mock_put = _mock_put(200, HOUR_RESPONSE)
    try:
        points = await Client("https://api.enegic.com").getPhaseData(
            "tok", 1743090273405, "2026-10-15T00:00:00+02:00",
            "2026-10-17T00:00:00+02:00", "Europe/Stockholm")
    finally:
        patcher.stop()
    assert len(points) == 3
    assert all(isinstance(p, PhaseDataPoint) for p in points)
    assert points[0].ts == "2026-10-15T00:00:00"
    assert points[0].data.hwi == 123082.014
    assert points[0].data.hwpi == [0.166, 0.353, 0.893]
    assert points[2].ts == "2026-10-16T00:00:00"
    body = mock_put.call_args.kwargs["json"]
    assert body == {"ItemId": 1743090273405, "StartTime": "2026-10-15T00:00:00+02:00",
                    "EndTime": "2026-10-17T00:00:00+02:00", "Resolution": "Hour",
                    "GroupBy": "Day", "TimeZone": "Europe/Stockholm"}


async def test_get_phase_data_unauthorized():
    patcher, _ = _mock_put(401)
    try:
        await Client("https://api.enegic.com").getPhaseData(
            "bad", 1, "2026-10-15T00:00:00+02:00", "2026-10-16T00:00:00+02:00",
            "Europe/Stockholm")
    except AuthenticationError:
        return
    finally:
        patcher.stop()
    raise AssertionError("expected AuthenticationError")


class _FakeClient:
    def __init__(self):
        self.calls = []

    async def getPhaseData(self, token, item_id, start, end, time_zone, resolution="Hour"):
        self.calls.append(token)
        if token == "expired":
            from perific_integration.perific.client import AuthenticationError as HubAuthError
            raise HubAuthError("Unauthorized access")
        return ["row"]

    async def authenticate(self, username, password):
        from perific_integration.perific.client import Token
        return Token(Token="fresh", Created="c", ValidTo="v")


async def test_hub_get_phase_data_reauthenticates_once():
    # The hub catches the integration's own exception class, so use its modules.
    from perific_integration.hub import Hub
    from perific_integration.perific.client import Token

    hub = Hub("https://api.enegic.com")
    hub.client = _FakeClient()
    hub.token = Token(Token="expired", Created="c", ValidTo="v")
    hub.username, hub.password = "u", "p"

    rows = await hub.get_phase_data(1, "s", "e", "Europe/Stockholm")

    assert rows == ["row"]
    assert hub.client.calls == ["expired", "fresh"]


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for t in tests:
        try:
            asyncio.run(t())
            print(f"PASS {t.__name__}")
        except Exception as e:  # noqa: BLE001
            failed += 1
            print(f"FAIL {t.__name__}: {type(e).__name__}: {e}")
    print(f"{len(tests) - failed}/{len(tests)} passed")
    sys.exit(1 if failed else 0)


def test_login_403_is_not_a_wrong_password():
    # Only 401 means rejected credentials; 400/403 can be a block or maintenance page.
    patcher, _ = _mock_put(403)
    try:
        asyncio.run(Client("https://api.enegic.com").authenticate("u", "p"))
    except AuthenticationError:
        raise AssertionError("403 must not be treated as a wrong password")
    except Exception:  # noqa: BLE001
        pass
    finally:
        patcher.stop()


def test_hub_relogin_failure_propagates_and_does_not_log_errors(caplog):
    from perific_integration.hub import Hub, InvalidAuth
    from perific_integration.perific.client import AuthenticationError as HubAuthError

    class Client401:
        async def getLatestPackets(self, token):
            raise HubAuthError("Unauthorized access")

        async def authenticate(self, username, password):
            raise HubAuthError("Login rejected: 401")

    hub = Hub("https://api.enegic.com")
    hub.client = Client401()
    hub.token = type("T", (), {"token": "expired"})()
    hub.username, hub.password = "me@example.se", "old"
    with caplog.at_level("WARNING"):
        try:
            asyncio.run(hub.get_sensor_data())
        except InvalidAuth:
            pass
        else:
            raise AssertionError("expected InvalidAuth")
    assert "me@example.se" not in caplog.text
    assert not [r for r in caplog.records if r.levelname in ("ERROR", "CRITICAL")]
