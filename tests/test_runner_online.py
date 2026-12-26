"""La vuelta espera a que haya internet antes de empezar (al prender el computador la red tarda en llegar)."""

import argparse

import pytest

from runner import __main__ as cli
from runner import config as cfg


class _Clock:
    def __init__(self):
        self.now = 0.0
        self.sleeps = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class _Conn:
    def close(self):
        pass


def _connect(failures, seen=None):
    """Falla `failures` veces (como sin red: OSError) y después conecta."""
    left = [failures]

    def connect(address, timeout):
        if seen is not None:
            seen.append((address, timeout))
        if left[0] > 0:
            left[0] -= 1
            raise OSError("Temporary failure in name resolution")
        return _Conn()

    return connect


def test_with_internet_it_goes_on_at_once(capsys):
    clock, seen = _Clock(), []
    assert cli._wait_online("https://app.run.app/api", connect=_connect(0, seen), sleep=clock.sleep, clock=clock)
    assert clock.sleeps == [] and seen == [(("app.run.app", 443), 5)]
    assert capsys.readouterr().out == ""


def test_it_waits_until_the_network_comes_back(capsys):
    clock = _Clock()
    assert cli._wait_online("https://app.run.app/api", wait=600, step=15, connect=_connect(3), sleep=clock.sleep,
                            clock=clock)
    assert clock.sleeps == [15, 15, 15]
    out = capsys.readouterr().out
    assert "Sin internet todavía: espero hasta 10 minutos" in out and "Volvió el internet" in out
    assert out.count("Sin internet todavía") == 1  # avisa una vez, no en cada intento


def test_it_gives_up_after_the_wait():
    clock = _Clock()
    assert not cli._wait_online("https://app.run.app/api", wait=60, step=15, connect=_connect(10**6),
                                sleep=clock.sleep, clock=clock)
    assert sum(clock.sleeps) == 60


@pytest.mark.parametrize(("url", "address"), [
    ("http://127.0.0.1:8000/api", ("127.0.0.1", 8000)),
    ("http://app.example.co/api", ("app.example.co", 80)),
])
def test_it_probes_the_app_host_and_port(url, address):
    seen = []
    assert cli._wait_online(url, connect=_connect(0, seen), sleep=pytest.fail, clock=lambda: 0.0)
    assert seen[0][0] == address


def test_without_an_address_there_is_nothing_to_wait_for():
    assert cli._wait_online("", connect=lambda *a, **k: pytest.fail("no debía conectar"))


@pytest.fixture
def offline_round(tmp_path, monkeypatch):
    monkeypatch.setattr(cfg, "DATA_DIR", tmp_path)
    monkeypatch.setattr(cli, "_notify", lambda text: None)
    monkeypatch.setattr(cli.cfg, "load", lambda: argparse.Namespace(api="https://app.run.app/api", token="t",
                                                                     mode="auto", mentions=[], post_searches=[]))
    from runner import telegram

    monkeypatch.setattr(telegram, "paused_until", lambda: None)
    monkeypatch.setattr(cli, "cmd_buscar", lambda _args: pytest.fail("sin internet no se busca"))
    monkeypatch.setattr(cli, "cmd_postular", lambda _args: pytest.fail("sin internet no se postula"))


def test_a_round_without_internet_stops_cleanly(offline_round, monkeypatch, capsys):
    asked = []
    monkeypatch.setattr(cli, "_wait_online", lambda url, **k: asked.append(url) or False)
    assert cli.cmd_diario(None) == 1
    assert asked == ["https://app.run.app/api"]
    captured = capsys.readouterr()
    assert "Sin internet después de 10 minutos: no corro esta vuelta" in captured.out
    assert "Traceback" not in captured.err


def test_a_round_goes_on_once_the_network_is_back(offline_round, monkeypatch):
    order = []
    monkeypatch.setattr(cli, "_wait_online", lambda url, **k: order.append("red") or True)
    monkeypatch.setattr(cli, "cmd_buscar", lambda _args: order.append("buscar") or 0)
    monkeypatch.setattr(cli, "cmd_postular", lambda _args: order.append("postular") or 0)
    monkeypatch.setattr(cli, "_auto_apply_watched", lambda *a, **k: None)
    monkeypatch.setattr(cli, "_watch_sites", lambda: [])
    monkeypatch.setattr(cli, "_follow_up", lambda api, state: "")
    from runner import telegram

    monkeypatch.setattr(telegram, "pending_questions", lambda state: [])
    cli.cmd_diario(None)
    assert order[:3] == ["red", "buscar", "postular"]
