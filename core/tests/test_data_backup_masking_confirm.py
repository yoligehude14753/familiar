# 备份、恢复、重置第二批第 7 块（主会话 11-12 对第 6 块七个问题的答复）：全部在临时目录（app 夹具）、假模型，不碰 ~/.pam。
#   第 3 条：自动备份本身只遮已知值（回退要原文），用户点「下载」时和导出一样全面遮。
#   第 4 条：网页没设登录口令时，恢复、导入、重置要确认：有别的已登录设备在那台上允许；没有就输入「删除全部数据」并等满 10 秒。
#   第 7 条（混合模式的表归本机）见 test_data_classify.py。
import json
import sqlite3
import zipfile

import pytest

import pam.datalife.data_confirm as dcf
import pam.datalife.data_controls as dc
from test_data_controls import req_while_busy, rpc
from test_data_export_secret_masking import CLIENT, PASTED, PEM
from test_gateway import client, connect, login  # noqa: F401  （client 是夹具）

pytestmark = pytest.mark.cfg(modules={"data_controls": True})


# ---------- 第 3 条：下载备份时全面遮 ----------

def seed_secrets(app):
    app.session_store.main_session_id()
    with app.db.write() as c:
        c.execute("INSERT INTO messages(message_id,session_id,role,content,created_at) VALUES('m1','main','user',?,1)", (f"帮我看看 {PASTED}",))
        c.execute("INSERT INTO messages(message_id,session_id,role,content,created_at) VALUES('m2','main','user','今天学了吉他',2)")
    app.ws.write("notes/id_rsa", PEM + "\n")
    app.ws.write("notes/credentials.json", json.dumps({"installed": {"client_id": "123.apps", "client_secret": CLIENT}}))
    (app.ws.root / "notes" / "pic.bin").write_bytes(b"\x89PNG\0" + PASTED.encode())


def check_scrubbed(data: bytes, tmp_path) -> None:
    import io

    z = zipfile.ZipFile(io.BytesIO(data))
    assert json.loads(z.read("manifest.json"))["format"] == dc.FORMAT
    text = b"".join(z.read(n) for n in z.namelist() if not n.endswith("pic.bin"))
    for s in (PASTED, CLIENT, "b3BlbnNzaC1rZXktdjEAAAAABG5vbmUAAAAEbm9uZQ"):
        assert s.encode() not in text
    p = tmp_path / "dl.db"
    p.write_bytes(z.read("pam.db"))
    c = sqlite3.connect(p)
    try:
        assert c.execute("SELECT content FROM messages WHERE message_id='m2'").fetchone()[0] == "今天学了吉他"
        assert "帮我看看" in c.execute("SELECT content FROM messages WHERE message_id='m1'").fetchone()[0]
    finally:
        c.close()
    assert json.loads(z.read("workspace/notes/credentials.json"))["installed"]["client_id"] == "123.apps"
    assert z.read("workspace/notes/pic.bin") == b"\x89PNG\0" + PASTED.encode()  # 不是文本的原样带


async def test_backup_download_is_scrubbed_like_export(client, app, tmp_path):  # noqa: F811
    seed_secrets(app)
    tok, w = await rpc(client, app)
    b = dc.make_backup(app, "test")
    src = app.cfg.data_dir / "backups" / f"{b['backup_id']}.zip"
    with zipfile.ZipFile(src) as z:
        assert PASTED.encode() in z.read("pam.db")  # 备份原件留原文：回退用
    r = (await w.req("data.backups.download", {"backup_id": b["backup_id"]}))["result"]
    assert r["url"] == f"/v1/exports/{b['backup_id']}" and r["name"] == b["name"]
    resp = await client.get(r["url"], headers={"Authorization": f"Bearer {tok}"})
    assert resp.status == 200
    check_scrubbed(await resp.read(), tmp_path)
    with zipfile.ZipFile(src) as z:
        assert PASTED.encode() in z.read("pam.db")  # 原件没被改
    assert (await w.req("data.backups.download", {"backup_id": "bak_000000000000"}))["error"]["code"] == "not_found"
    await w.req("data.backups.delete", {"backup_id": b["backup_id"]})
    assert not (app.cfg.data_dir / "exports" / src.name).exists()  # 备份删了，下载副本一起删


async def test_old_client_get_backup_also_scrubbed(client, app, tmp_path):  # noqa: F811
    seed_secrets(app)
    tok, w = await rpc(client, app)
    b = dc.make_backup(app, "test")
    resp = await client.get(f"/v1/exports/{b['backup_id']}", headers={"Authorization": f"Bearer {tok}"})  # 不先调 data.backups.download
    assert resp.status == 200
    check_scrubbed(await resp.read(), tmp_path)


def test_only_latest_download_copy_kept_and_expiry_drops_it(app):
    seed_secrets(app)
    a = dc.make_backup(app, "test")
    b = dc.make_backup(app, "test")
    exports = app.cfg.data_dir / "exports"
    dc.backup_download(app, a["backup_id"])
    dc.backup_download(app, b["backup_id"])
    assert sorted(p.name for p in exports.glob("bak_*")) == [f"{b['backup_id']}.zip"]
    dc.expire_backups(app, delete=True)
    assert not list(exports.glob("bak_*"))


def test_backup_download_checks_space(app, monkeypatch):
    from collections import namedtuple

    seed_secrets(app)
    b = dc.make_backup(app, "test")
    monkeypatch.setattr(dc.shutil, "disk_usage", lambda p: namedtuple("U", "total used free")(10, 10, 0))
    with pytest.raises(dc.NoSpace):
        dc.backup_download(app, b["backup_id"])
    assert not list((app.cfg.data_dir / "exports").glob("bak_*"))


# ---------- 第 4 条：恢复 / 重置前的确认（登录口令这一层已经删掉，只剩 confirm 一条路） ----------

class Clock:
    def __init__(self, monkeypatch):
        self.t = 1000.0
        monkeypatch.setattr(dcf, "_clock", lambda: self.t)


def no_passphrase(app):
    """口令这一层已经删掉：确认恒走 data.confirm（有别的已登录设备就在那台上允许，没有就输字 + 等满 10 秒）。
    夹具可能还种着老键 owner.passphrase，这里照旧清掉——库里有它也不该再改变任何确认行为。"""
    with app.db.write() as c:
        c.execute("DELETE FROM kv WHERE key='owner.passphrase'")


async def test_typed_confirm_needs_phrase_and_10_seconds(client, app, monkeypatch):  # noqa: F811
    clock = Clock(monkeypatch)
    tok, w = await rpc(client, app)
    no_passphrase(app)
    assert (await w.req("data.reset_info", {}))["result"]["verify"] == "confirm"
    name = dc.agent_name(app)
    assert (await w.req("data.reset", {"confirm_name": name}))["error"]["code"] == "verify_required"
    assert (await w.req("data.reset", {"confirm_name": name, "verify": {"passphrase": "随便填"}}))["error"]["code"] == "verify_required"
    r = (await w.req("data.confirm.request", {"op": "reset"}))["result"]
    assert r["mode"] == "typed" and r["phrase"] == "删除全部数据" and r["wait_s"] == 10
    cid = r["confirm_id"]
    v = lambda phrase: {"confirm_name": name, "verify": {"confirm_id": cid, "phrase": phrase}}  # noqa: E731
    assert (await w.req("data.reset", v("删除数据")))["error"]["code"] == "verify_failed"
    clock.t += 9
    assert (await w.req("data.reset", v("删除全部数据")))["error"]["code"] == "confirm_wait"
    clock.t += 1.5
    assert "result" in await req_while_busy(w, "data.reset", v(" 删除全部数据 "))
    assert (await w.req("data.reset", v("删除全部数据")))["error"]["code"] == "verify_required"  # 只认一次


async def test_confirm_is_bound_to_op_and_expires(client, app, monkeypatch):  # noqa: F811
    clock = Clock(monkeypatch)
    tok, w = await rpc(client, app)
    no_passphrase(app)
    b = dc.make_backup(app, "test")
    cid = (await w.req("data.confirm.request", {"op": "reset"}))["result"]["confirm_id"]
    clock.t += 11
    restore = {"backup_id": b["backup_id"], "confirm": True, "verify": {"confirm_id": cid, "phrase": "删除全部数据"}}
    assert (await w.req("data.backups.restore", restore))["error"]["code"] == "verify_required"  # 发起的是重置，不能拿去恢复
    clock.t += dcf.TTL_S
    assert (await w.req("data.reset", {"confirm_name": dc.agent_name(app), "verify": {"confirm_id": cid, "phrase": "删除全部数据"}}))["error"]["code"] == "verify_required"
    assert (await w.req("data.confirm.request", {"op": "bogus"}))["error"]["code"] == "bad_request"


async def test_other_device_must_allow(client, app, monkeypatch):  # noqa: F811
    Clock(monkeypatch)
    tok, w = await rpc(client, app)
    ptok = (await login(client, app, node_id="phone1", platform="android"))["access_token"]
    pw, _ = await connect(client, ptok, node_id="phone1")
    no_passphrase(app)
    b = dc.make_backup(app, "test")
    r = (await w.req("data.confirm.request", {"op": "restore"}))["result"]
    assert r["mode"] == "device" and len(r["devices"]) == 1 and "phrase" not in r
    cid = r["confirm_id"]
    f = await pw.until(lambda f: f.get("type") == "event" and f.get("event") == "data.confirm.requested", 5.0)
    assert f["payload"]["confirm_id"] == cid and f["payload"]["op"] == "restore" and f["payload"]["from"] == "我的 Mac"
    assert [x["confirm_id"] for x in (await pw.req("data.confirm.list", {}))["result"]["requests"]] == [cid]
    assert (await w.req("data.confirm.list", {}))["result"]["requests"] == []  # 发起的这台不弹
    assert (await w.req("data.confirm.decide", {"confirm_id": cid, "allow": True}))["error"]["code"] == "forbidden"  # 不能自己批自己
    restore = {"backup_id": b["backup_id"], "confirm": True, "verify": {"confirm_id": cid, "phrase": "删除全部数据"}}
    assert (await w.req("data.backups.restore", restore))["error"]["code"] == "confirm_pending"  # 有别的设备时输字不算
    assert (await pw.req("data.confirm.decide", {"confirm_id": cid, "allow": True}))["result"]["status"] == "approved"
    await w.until(lambda f: f.get("type") == "event" and f.get("event") == "data.confirm.decided" and f["payload"]["status"] == "approved", 5.0)
    assert "result" in await req_while_busy(w, "data.backups.restore", restore)


async def test_other_device_can_deny_and_requester_can_cancel(client, app, monkeypatch):  # noqa: F811
    Clock(monkeypatch)
    tok, w = await rpc(client, app)
    ptok = (await login(client, app, node_id="phone1", platform="android"))["access_token"]
    pw, _ = await connect(client, ptok, node_id="phone1")
    no_passphrase(app)
    cid = (await w.req("data.confirm.request", {"op": "reset"}))["result"]["confirm_id"]
    await pw.req("data.confirm.decide", {"confirm_id": cid, "allow": False})
    assert (await w.req("data.reset", {"confirm_name": dc.agent_name(app), "verify": {"confirm_id": cid}}))["error"]["code"] == "confirm_denied"
    cid2 = (await w.req("data.confirm.request", {"op": "reset"}))["result"]["confirm_id"]
    await w.req("data.confirm.cancel", {"confirm_id": cid2})
    assert (await pw.req("data.confirm.list", {}))["result"]["requests"] == []
    assert (await pw.req("data.confirm.decide", {"confirm_id": cid2, "allow": True}))["error"]["code"] == "not_found"


async def test_removed_device_does_not_count(client, app, monkeypatch):  # noqa: F811
    Clock(monkeypatch)
    tok, w = await rpc(client, app)
    await login(client, app, node_id="phone1", platform="android")
    app.auth.remove_device("phone1")
    no_passphrase(app)
    assert (await w.req("data.confirm.request", {"op": "import"}))["result"]["mode"] == "typed"


async def test_no_passphrase_rule_left_reset_info_is_always_confirm(client, app):  # noqa: F811
    """口令规则整条删掉之后：data.reset_info 恒为 confirm，data.confirm.request 永远不再因为「已设口令」被拒。"""
    tok, w = await rpc(client, app)
    assert (await w.req("data.reset_info", {}))["result"]["verify"] == "confirm"
    assert "result" in await w.req("data.confirm.request", {"op": "reset"})
