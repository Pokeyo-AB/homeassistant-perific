"""Hub login and polling paths."""
import asyncio

from perific_integration.hub import CannotConnect, Hub, InvalidAuth
from perific_integration.perific.client import AuthenticationError, Token


class _Client:
    def __init__(self, login=None, packets=None):
        self.login = login
        self.packets = packets or []
        self.calls = []

    async def authenticate(self, username, password):
        self.calls.append("login")
        if isinstance(self.login, Exception):
            raise self.login
        return self.login

    async def getLatestPackets(self, token):
        self.calls.append(f"packets:{token}")
        if token == "expired":
            raise AuthenticationError("Unauthorized access")
        return self.packets

    async def getAccountOverview(self, token):
        return type("O", (), {"items": ["item"]})()


def _hub(client):
    hub = Hub("https://api.enegic.com")
    hub.client = client
    return hub


def _run(coro):
    return asyncio.run(coro)


def test_login_success_stores_token_and_credentials():
    hub = _hub(_Client(login=Token(Token="t", Created="c", ValidTo="v")))
    _run(hub.async_login("me", "pw"))
    assert hub.token.token == "t" and (hub.username, hub.password) == ("me", "pw")
    assert _run(hub.fetch_devices()) == ["item"]


def test_login_errors_are_typed():
    for error, expected in ((AuthenticationError("401"), InvalidAuth),
                            (RuntimeError("timeout"), CannotConnect),
                            (None, CannotConnect)):
        try:
            _run(_hub(_Client(login=error)).async_login("me", "pw"))
        except expected:
            continue
        raise AssertionError(f"expected {expected.__name__} for {error!r}")


def test_authenticate_returns_false_instead_of_raising():
    assert _run(_hub(_Client(login=AuthenticationError("401"))).authenticate("me", "pw")) is False
    assert _run(_hub(_Client(login=Token(Token="t", Created="c", ValidTo="v"))).authenticate("me", "pw")) is True


def test_expired_token_logs_in_again_and_retries():
    client = _Client(login=Token(Token="fresh", Created="c", ValidTo="v"), packets=["p"])
    hub = _hub(client)
    hub.token = Token(Token="expired", Created="c", ValidTo="v")
    hub.username, hub.password = "me", "pw"
    assert _run(hub.get_sensor_data()) == ["p"]
    assert client.calls == ["packets:expired", "login", "packets:fresh"]
