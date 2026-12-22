# 备份、恢复、重置第二批（one-core-p2）：全部在临时目录（app 夹具）、假模型，不碰 ~/.pam。
#   T-282 重置清云浏览器登录态（开着的窗口先关、不写回档案）、导出不带登录态，导入不覆盖本机的登录。
#   T-284 恢复 / 重置换完库推 data.replaced，其他在线设备据此重拉。
#   T-292 导出包里在途手机任务的凭证置空，恢复后包里在途的一律记中断；手机任务账结束 30 天后删行。
#   T-293 导出带上仍被观察引用的原图（受上限），恢复后看原图能找到。
import asyncio
import io
import json
import os
import sqlite3
import zipfile
from types import SimpleNamespace

import pytest

import pam.datalife.data_controls as dc
from conftest import mk
from pam.phone import phone_tasks
from pam.store.db import now
from test_data_controls import req_while_busy, rpc, up
from test_gateway import client, connect, login  # noqa: F401  （client 是夹具）

pytestmark = pytest.mark.cfg(modules={"data_controls": True})


@pytest.fixture(autouse=True)
def _module_on(app):
    app.modules.set("data_controls", True)


def export(app, tmp_path) -> zipfile.ZipFile:
    out = tmp_path / "exp.zip"
    dc.build_archive(app, out)
    return zipfile.ZipFile(out)


def packed_db(z: zipfile.ZipFile, tmp_path) -> sqlite3.Connection:
    p = tmp_path / "packed.db"
    p.write_bytes(z.read("pam.db"))
    return sqlite3.connect(p)


def creds(app):
    with app.db.write() as c:  # 旧版云浏览器存网站登录的表（库里可能还留着）
        c.execute("CREATE TABLE IF NOT EXISTS browser_credentials (profile TEXT PRIMARY KEY, encrypted_data TEXT NOT NULL, updated_at REAL NOT NULL)")
        c.execute("INSERT OR REPLACE INTO browser_credentials(profile, encrypted_data, updated_at) VALUES('default','enc-login',1)")


def phone_run(app, run_id, status, token=None, ended_at=None, told=1):
    status, code = {"interrupted": ("failed", "interrupted"), "done": ("succeeded", None)}.get(status, (status, None))  # 老词 → 统一词
    with app.db.write() as c:
        c.execute("INSERT INTO phone_runs(run_id,node_id,session_id,goal,status,reason_code,started_at,updated_at,ended_at,token,told) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                  (run_id, "phone-1", "main", "订外卖", status, code, 1, 1, ended_at, token, told))


def obs(app, oid, ref):
    with app.db.write() as c:
        c.execute("INSERT INTO observations(id,source,kind,observed_at,raw_ref,content_hash,created_at) VALUES(?,?,?,?,?,?,?)",
                  (oid, "android.screenshots", "image", 1, ref, "h_" + oid, 1))
        c.execute("INSERT INTO observation_bodies(obs_id, text) VALUES(?,?)", (oid, "截图"))


def raw_file(app, rel, data=b"\xff\xd8\xffjpeg"):
    p = app.cfg.data_dir / "raw" / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p


# ---------- T-282 ----------

def test_export_has_no_login_state(app, tmp_path):
    creds(app)
    (app.cfg.data_dir / "browser" / "profiles").mkdir(parents=True)
    (app.cfg.data_dir / "browser" / "profiles" / "default.json").write_text('{"cookies":[1]}')
    z = export(app, tmp_path)
    assert not any(n.startswith("browser") or "profiles" in n for n in z.namelist())
    assert packed_db(z, tmp_path).execute("SELECT count(*) FROM browser_credentials").fetchone()[0] == 0


async def test_import_keeps_local_login_and_reset_clears_it(client, app, tmp_path):  # noqa: F811
    tok, w = await rpc(client, app)
    creds(app)
    z = tmp_path / "pkg.zip"
    dc.build_archive(app, z)
    fid = await up(client, tok, z.read_bytes())
    r = await req_while_busy(w, "data.import", {"verify": {"device": True}, "file_id": fid, "confirm": True})
    assert r.get("ok"), r
    assert app.db.one("SELECT encrypted_data FROM browser_credentials WHERE profile='default'")["encrypted_data"] == "enc-login"

    class Mgr:  # 云浏览器管理器：重置前要先把开着的窗口关掉、不写回档案
        discarding, calls = False, []

        async def discard_all(self):
            self.discarding = True
            self.calls.append("discard")
            (app.cfg.data_dir / "browser" / "profiles").mkdir(parents=True, exist_ok=True)
            (app.cfg.data_dir / "browser" / "profiles" / "default.json").write_text("{}")

    app._browser_manager = m = Mgr()
    r = await req_while_busy(w, "data.reset", {"verify": {"device": True}, "confirm_name": dc.agent_name(app)})
    assert r.get("ok"), r
    assert m.calls == ["discard"] and m.discarding is False
    assert not (app.cfg.data_dir / "browser").exists()
    assert app.db.one("SELECT count(*) AS n FROM browser_credentials")["n"] == 0
    assert app.db.one("SELECT count(*) AS n FROM browser_windows")["n"] == 0


async def test_discard_all_closes_windows_without_saving_login(app):
    from pam.browser.manager import BrowserManager

    class RT:
        saved = closed = 0

        async def save_state(self, path):
            RT.saved += 1

        async def close(self):
            RT.closed += 1

    m = mk(app, BrowserManager)
    for tid in ("a", "b"):
        m.entries[tid] = SimpleNamespace(run=None, runtime=RT(), profile="default", task=SimpleNamespace(clipboard_supported=True), lock=asyncio.Lock(), closing=False)
    await m.discard_all()
    assert RT.closed == 2 and RT.saved == 0 and m.entries == {} and m.discarding is True
    m.discarding = False
    e = SimpleNamespace(run=None, runtime=RT(), profile="default", task=SimpleNamespace(clipboard_supported=True), lock=asyncio.Lock(), closing=False)
    await m.close_runtime(e)
    assert RT.saved == 1  # 平常关窗口照旧写回登录态


# ---------- T-284 ----------

async def test_reset_and_restore_push_data_replaced(client, app, tmp_path):  # noqa: F811
    tok, w = await rpc(client, app)
    w2, _ = await connect(client, tok)  # 另一台在线设备
    r = await req_while_busy(w, "data.reset", {"verify": {"device": True}, "confirm_name": dc.agent_name(app)})
    assert r.get("ok"), r
    f = await w2.until(lambda f: f.get("type") == "event" and f.get("event") == "data.replaced", 10.0)
    assert f["payload"] == {"op": "reset", "epoch": app.epoch}
    bid = r["result"]["backup"]["backup_id"]
    r = await req_while_busy(w, "data.backups.restore", {"verify": {"device": True}, "backup_id": bid, "confirm": True})
    assert r.get("ok"), r
    f = await w2.until(lambda f: f.get("type") == "event" and f.get("event") == "data.replaced" and f["payload"]["op"] == "restore", 10.0)
    assert f["payload"]["epoch"] == app.epoch


# ---------- T-292 ----------

async def test_phone_token_not_exported_and_restore_interrupts_live_runs(client, app, tmp_path):  # noqa: F811
    tok, w = await rpc(client, app)
    phone_run(app, "pr_live", "running", token="rt_secret")
    phone_run(app, "pr_q", "queued", token="rt_q")
    phone_run(app, "pr_done", "done", ended_at=now())
    z = tmp_path / "pkg.zip"
    dc.build_archive(app, z)
    with zipfile.ZipFile(z) as zz:
        assert packed_db(zz, tmp_path).execute("SELECT count(*) FROM phone_runs WHERE token IS NOT NULL").fetchone()[0] == 0
    fid = await up(client, tok, z.read_bytes())
    r = await req_while_busy(w, "data.import", {"verify": {"device": True}, "file_id": fid, "confirm": True})
    assert r.get("ok"), r
    rows = {x["run_id"]: x for x in app.db.all("SELECT * FROM phone_runs")}
    assert rows["pr_live"]["status"] == rows["pr_q"]["status"] == "failed" and rows["pr_live"]["reason_code"] == "interrupted"
    assert rows["pr_live"]["token"] is None and rows["pr_live"]["told"] == 1  # 不接回、不再去告诉发起的对话
    assert rows["pr_done"]["status"] == "succeeded"
    assert phone_tasks.live(app) == []


def test_phone_runs_pruned_30_days_after_end(app):
    old = now() - 31 * 86400
    phone_run(app, "pr_old", "done", ended_at=old)
    phone_run(app, "pr_recent", "failed", ended_at=now() - 86400)
    phone_run(app, "pr_untold", "interrupted", ended_at=old, told=0)  # 还没告诉发起的对话：留着
    phone_run(app, "pr_live", "running", token="rt")
    phone_tasks.record(app, "pr_new", "phone-1", "main", "chat", "看天气", None)  # 派新任务时顺手清
    assert {r["run_id"] for r in app.db.all("SELECT run_id FROM phone_runs")} == {"pr_recent", "pr_untold", "pr_live", "pr_new"}


def test_interrupted_run_token_is_cleared_only_after_the_late_reclaim_window(app):
    """M-08：中断那条留着凭证只为手机晚连回来能接回（restart_interrupted 只认 MAX_RUN_S 内发起的）；过了这个窗口置空，窗口内的不动。"""
    from pam.phone import phone_use

    assert phone_tasks.TOKEN_KEEP_S == phone_use.MAX_RUN_S  # 两边同一口径：清掉的一定是接回也不会再认的
    t = now()
    for rid, status, started in (("pr_int_old", "interrupted", t - phone_tasks.TOKEN_KEEP_S - 60), ("pr_int_new", "interrupted", t - 600),
                                 ("pr_live_old", "running", t - phone_tasks.TOKEN_KEEP_S - 60)):
        phone_run(app, rid, status, token="tok_" + rid, ended_at=t - 5)
        with app.db.write() as c:
            c.execute("UPDATE phone_runs SET started_at=?, message=? WHERE run_id=?", (started, phone_tasks.RESTART, rid))
    phone_tasks.prune(app)
    tokens = {r["run_id"]: r["token"] for r in app.db.all("SELECT run_id, token FROM phone_runs")}
    assert tokens == {"pr_int_old": None, "pr_int_new": "tok_pr_int_new", "pr_live_old": "tok_pr_live_old"}
    assert [r["run_id"] for r in phone_tasks.restart_interrupted(app, "phone-1", t - phone_use.MAX_RUN_S)] == ["pr_int_new"]


# ---------- T-293 ----------

def test_export_carries_referenced_raw_only(app, tmp_path):
    raw_file(app, "android.screenshots/a.jpg")
    raw_file(app, "android.screenshots/unused.jpg")
    outside = tmp_path / "secret.jpg"
    outside.write_bytes(b"\xff\xd8\xffsecret")
    os.symlink(outside, app.cfg.data_dir / "raw" / "android.screenshots" / "link.jpg")
    obs(app, "o1", "raw:android.screenshots/a.jpg")
    obs(app, "o2", "raw:android.screenshots/link.jpg")
    obs(app, "o3", "raw:android.screenshots/gone.jpg")
    obs(app, "o4", "raw:../../etc/passwd")
    z = export(app, tmp_path)
    raw = {n for n in z.namelist() if n.startswith("raw/")}
    assert raw == {"raw/android.screenshots/a.jpg"}
    m = json.loads(z.read("manifest.json"))
    assert m["raw"]["files"] == 1 and m["raw"]["skipped_files"] == 0 and m["contents"]["raw"] == "raw/"


def test_export_raw_over_limit_newest_first_and_reported(app, tmp_path, monkeypatch):
    monkeypatch.setattr(dc, "RAW_MAX", 15)
    old = raw_file(app, "android.screenshots/old.jpg", b"x" * 10)
    raw_file(app, "android.screenshots/new.jpg", b"y" * 10)
    os.utime(old, (1, 1))
    obs(app, "o1", "raw:android.screenshots/old.jpg")
    obs(app, "o2", "raw:android.screenshots/new.jpg")
    z = export(app, tmp_path)
    assert {n for n in z.namelist() if n.startswith("raw/")} == {"raw/android.screenshots/new.jpg"}
    r = dc.make_export(app)["raw"]
    assert r["skipped_files"] == 1 and r["skipped_bytes"] == 10 and r["limit"] == 15


async def test_restore_brings_back_original_image(client, app, tmp_path):  # noqa: F811
    tok, w = await rpc(client, app)
    raw_file(app, "android.screenshots/a.jpg", b"\xff\xd8\xffcat")
    obs(app, "o1", "raw:android.screenshots/a.jpg")
    z = tmp_path / "pkg.zip"
    dc.build_archive(app, z)
    (app.cfg.data_dir / "raw" / "android.screenshots" / "a.jpg").unlink()  # 换一台 Core：原图不在
    fid = await up(client, tok, z.read_bytes())
    r = await req_while_busy(w, "data.import", {"verify": {"device": True}, "file_id": fid, "confirm": True})
    assert r.get("ok"), r
    assert (app.cfg.data_dir / "raw" / "android.screenshots" / "a.jpg").read_bytes() == b"\xff\xd8\xffcat"


def test_validate_accepts_raw_but_not_escapes(tmp_path):
    def pkg(extra):
        b = io.BytesIO()
        db = tmp_path / "v.db"
        db.unlink(missing_ok=True)
        c = sqlite3.connect(db)
        c.executescript("CREATE TABLE sessions(x); CREATE TABLE messages(x); CREATE TABLE kv(key, value);")
        c.close()
        with zipfile.ZipFile(b, "w") as z:
            z.writestr("manifest.json", json.dumps({"format": dc.FORMAT, "version": dc.VERSION}))
            z.write(db, "pam.db")
            for k, v in extra.items():
                z.writestr(k, v)
        p = tmp_path / "v.zip"
        p.write_bytes(b.getvalue())
        return p

    dc.validate(pkg({"raw/android.screenshots/a.jpg": b"x"}))
    with pytest.raises(dc.Unsupported):
        dc.validate(pkg({"raw/../../x": b"x"}))
