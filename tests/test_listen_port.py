"""A listening port the system won't open must not keep the app offline."""
import socket
from unittest.mock import AsyncMock

import pytest
from aioslsk.client import SoulSeekClient

from slsk_reborn import engine as engine_mod
from slsk_reborn.app import SlskApp
from slsk_reborn.config import Config
from slsk_reborn.engine import Bus, ListenPortError, SlskEngine


def _bound() -> socket.socket:
    s = socket.socket()
    s.bind(("0.0.0.0", 0))
    s.listen()
    return s


@pytest.fixture
def busy_port():
    while True:
        s = _bound()
        if s.getsockname()[1] < 65535:
            break
        s.close()
    yield s.getsockname()[1]
    s.close()


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setattr(SoulSeekClient, "start", AsyncMock())
    monkeypatch.setattr(SoulSeekClient, "login", AsyncMock())
    return Config(username="tester", password="x", path=tmp_path / "config.toml", upnp=False,
                  download_dir=str(tmp_path / "dl"), welcomed=True)


def _openable(monkeypatch, *ports):
    monkeypatch.setattr(engine_mod, "_can_listen", lambda port: port in ports)


def test_can_listen_sees_a_taken_port(busy_port):
    assert not engine_mod._can_listen(busy_port)
    s = _bound()
    free = s.getsockname()[1]
    s.close()
    assert engine_mod._can_listen(free)


async def test_blocked_port_falls_back_and_keeps_the_setting(cfg, monkeypatch):
    first, second = engine_mod.FALLBACK_PORTS[:2]
    _openable(monkeypatch, first, second, second + 1)  # first pair is only half free
    engine = SlskEngine(cfg, Bus())
    await engine.start()
    listening = engine.client.settings.network.listening
    assert engine.connected
    assert (listening.port, listening.obfuscated_port) == (second, second + 1)
    assert engine.listen_port == second
    assert cfg.listen_port == 61000


async def test_open_port_is_used_as_configured(cfg, monkeypatch):
    # the obfuscated port is optional: without it the configured port still stands
    _openable(monkeypatch, 61000, *range(2234, 2300))
    engine = SlskEngine(cfg, Bus())
    await engine.start()
    assert engine.listen_port == engine.client.settings.network.listening.port == 61000


async def test_no_port_at_all_says_what_to_do(cfg, monkeypatch):
    _openable(monkeypatch)
    with pytest.raises(ListenPortError, match="61000.*--port"):
        await SlskEngine(cfg, Bus()).start()


async def test_app_names_the_port_it_uses(cfg, monkeypatch):
    port = engine_mod.FALLBACK_PORTS[0]
    _openable(monkeypatch, port, port + 1)
    app = SlskApp(cfg)
    async with app.run_test(size=(140, 40)) as pilot:
        for _ in range(50):
            if app.engine.connected and app._notifications:
                break
            await pilot.pause(0.1)
        await pilot.pause(0.1)
        texts = " ".join(n.message for n in app._notifications)
    assert "61000" in texts and str(port) in texts
