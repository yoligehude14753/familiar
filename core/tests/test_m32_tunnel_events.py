# M32：隧道排除名单由 Core 下发（三端不留名单）、名册不再读 app.ha、进程内事件（data.freeze 这一档）只在 Core 内传。
from pathlib import Path

from test_gateway import client, connect, login  # noqa: F401  夹具

from pam.conf import client_config
from pam.store import events
from pam.mesh import tunnel

ROOT = Path(__file__).resolve().parents[2]


async def test_hello_ok_tunnel_deny_equals_core_deny(client, app):
    tok = (await login(client, app))["access_token"]
    w, ok = await connect(client, tok)
    assert ok["client_config"]["values"]["tunnel"]["deny"] == list(tunnel.DENY)
    assert "/v1/health" in tunnel.DENY  # 选路探测：端上不走隧道，名单随握手下发
    await w.ws.close()


def test_roster_ignores_app_ha(app):
    before = app.auth.roster("android")

    class _Hc:
        def others(self):
            raise AssertionError("名册不该再读主备")

    app.ha = type("Ha", (), {"hc": _Hc()})()
    try:
        assert app.auth.roster("android") == before
    finally:
        del app.ha


def test_internal_events_not_stored(app):
    assert "hooks.fired" not in events.INTERNAL  # 0.6.1 删了那条 emit：hook 跑完只落 hook_runs，不再发事件
    assert "data.freeze" in events.INTERNAL
    ev = app.bus.emit("data.freeze", {"x": 1})
    assert ev.get("internal") and ev.get("seq") is None
    assert not [e for e in app.bus.since(0, limit=5000) if e["event"] == "data.freeze"]


async def test_internal_events_not_pushed_to_clients(client, app):
    tok = (await login(client, app))["access_token"]
    w, ok = await connect(client, tok)
    app.bus.emit("data.freeze", {"frozen": True, "reason": "t"})
    app.bus.emit("feed.updated", {"marker": 1})
    got = []
    await w.until(lambda f: got.append(f.get("event")) or f.get("event") == "feed.updated")
    assert "data.freeze" not in got
    await w.ws.close()


def test_internal_event_observers_still_hear_them(app):
    seen = []
    app.bus.observe(lambda ev: seen.append(ev["event"]))
    app.bus.emit("data.freeze", {})
    assert seen == ["data.freeze"]  # 进程内观察者（按事件名挂的钩子）照收


def test_client_config_tunnel_not_from_override():
    assert client_config.SCHEMA["tunnel"] == {"deny": list}


def test_no_ha_branch_left_in_auth():
    src = (ROOT / "core/src/pam/identity/auth.py").read_text(encoding="utf-8")
    assert 'getattr(self.app, "ha"' not in src and "primary_units" not in src
