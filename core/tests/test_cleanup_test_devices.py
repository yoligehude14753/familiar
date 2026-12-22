# ops/cleanup_test_devices.py：对着本地临时 Core（test_gateway 的 client 夹具）跑 —— dry-run 只列不删；--yes 只删匹配的、跳过在线的；脚本以普通设备登录（移除设备 internal 令牌做不了），自己那一行不删、结束时把自己移除。
import importlib.util
import json
from pathlib import Path

import pytest

from test_gateway import client, connect, login  # noqa: F401  夹具

SCRIPT = Path(__file__).resolve().parents[2] / "ops" / "cleanup_test_devices.py"
# ops/cleanup_test_devices.py 不进开源仓；本文件全部用例都在跑这个脚本，缺席即整模块跳过。
if not SCRIPT.is_file():
    pytest.skip("ops 私有清理脚本不在开源仓（私有覆盖层注入）", allow_module_level=True)

spec = importlib.util.spec_from_file_location("cleanup_test_devices", SCRIPT)
cleanup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cleanup)


def test_plan_filters():
    now = 10 * 86400_000
    devs = [{"node_id": "xxhhai-ops", "name": "", "online": False, "last_seen_at": now - 3 * 86400_000},
            {"node_id": "pix", "name": "smoke 手机", "online": True, "last_seen_at": now},
            {"node_id": "qa-test-k20-admin", "name": "", "online": False, "last_seen_at": None},
            {"node_id": "mac1", "name": "工作电脑", "online": False, "last_seen_at": now - 30 * 86400_000},
            {"node_id": "e2e-x", "name": "", "online": False, "last_seen_at": None}]
    by = {r["node_id"]: r for r in cleanup.plan(devs, cleanup.DEFAULT_TARGETS, None, False, now_ms=now)}
    assert [k for k, r in by.items() if r["will_remove"]] == ["xxhhai-ops"]  # 默认只命中精确名单，e2e-x / smoke 手机 / test 字样都不碰
    assert not by["qa-test-k20-admin"]["will_remove"]
    by = {r["node_id"]: r for r in cleanup.plan(devs, ["pix", "qa-test-k20-admin"], None, True, now_ms=now)}
    assert by["pix"]["will_remove"]  # --include-online + 精确项
    assert not by["qa-test-k20-admin"]["will_remove"] and "受保护" in by["qa-test-k20-admin"]["reason"]  # 点名也不删
    by = {r["node_id"]: r for r in cleanup.plan(devs, [], None, True, now_ms=now, pattern=r"e2e-.*|test")}
    assert [k for k, r in by.items() if r["will_remove"]] == ["e2e-x"]  # 显式正则 fullmatch：test 不再匹配 qa-test-k20-admin
    by = {r["node_id"]: r for r in cleanup.plan(devs, ["xxhhai-ops", "e2e-x"], 7, True, now_ms=now)}
    assert not by["xxhhai-ops"]["will_remove"] and by["e2e-x"]["will_remove"]  # --older-than-days 7
    assert "xxhhai-ops" in cleanup.render(list(by.values()))


async def test_cleanup_against_local_core(client, app, tmp_path):
    url = str(client.make_url("")).rstrip("/")
    (tmp_path / "core.json").write_text(json.dumps({"role": "serve", "ready": True, "port": client.port, "token": app.local_token}))
    await login(client, app)
    for nid, plat, name in (("xxhhai-ops", "web", "ops"), ("mac-e2e", "macos", "我的 Mac"), ("mac1", "macos", "工作电脑"), ("qa-test-k20-admin", "android", "K20")):
        r = await client.post("/v1/auth/login", json={"node_id": nid, "platform": plat, "display_name": name})
        assert r.status == 200
    real = ["mac-e2e", "mac1", "qa-test-k20-admin"]
    ids = lambda: sorted(d["node_id"] for d in app.auth.devices())  # noqa: E731
    lines: list[str] = []
    D = cleanup.DEFAULT_TARGETS
    # dry-run（默认）：一台不删，脚本自己也不留在表里（净增 0）
    rows, removed = await cleanup.run(url, D, None, False, False, out=lines.append, data_dir=tmp_path)
    assert removed == [] and [r["node_id"] for r in rows if r["will_remove"]] == ["xxhhai-ops"]
    me = next(r for r in rows if r["node_id"] == cleanup.NODE)
    assert not me["will_remove"] and "自己" in me["reason"], rows
    assert any("dry-run" in x for x in lines)
    assert ids() == sorted(real + ["xxhhai-ops"])
    # 点名受保护设备：不删
    rows, removed = await cleanup.run(url, ["qa-test-k20-admin"], None, True, True, out=lines.append, data_dir=tmp_path)
    assert removed == [] and ids() == sorted(real + ["xxhhai-ops"])
    # xxhhai-ops 连着 WS：默认跳过在线
    tok = await (await client.post("/v1/auth/login", json={"node_id": "xxhhai-ops", "platform": "web"})).json()
    w, ok = await connect(client, tok["access_token"], node_id="xxhhai-ops")
    assert ok["type"] == "hello_ok"
    rows, removed = await cleanup.run(url, D, None, True, False, out=lines.append, data_dir=tmp_path)
    assert removed == [] and ids() == sorted(real + ["xxhhai-ops"])
    # --apply --include-online：只删 xxhhai-ops，WS 收到 device_removed；真实设备都在，设备表净增 0
    rows, removed = await cleanup.run(url, D, None, True, True, out=lines.append, data_dir=tmp_path)
    assert removed == ["xxhhai-ops"]
    assert (await w.until(lambda f: f.get("type") == "error"))["error"]["code"] == "device_removed"
    assert ids() == sorted(real)
    # 再跑一遍（rejoin 路径）仍能用，仍净增 0
    rows, removed = await cleanup.run(url, D, None, True, True, out=lines.append, data_dir=tmp_path)
    assert removed == [] and ids() == sorted(real)
    assert not app.db.one("SELECT 1 FROM auth_tokens WHERE node_id=? AND revoked=0", (cleanup.NODE,)), "\n".join(lines)


@pytest.mark.parametrize("url", ["http://192.0.2.1:1234", "http://127.0.0.1:4321", "http://127.0.0.1:1234/proxy"])
def test_cleanup_rejects_nonlocal_or_mismatched_endpoint(tmp_path, url):
    (tmp_path / "core.json").write_text(json.dumps({"role": "serve", "ready": True, "port": 1234, "token": "fixture-only"}))
    with pytest.raises(ValueError):
        cleanup.local_login_headers(url, tmp_path)
