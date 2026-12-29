# 恢复 / 重置的安全（account-data.md「恢复与重置」）：全部在临时目录（app 夹具）、假模型，不碰 ~/.pam。
#   T-088 冻结：期间新消息排着、换完照常送进聊天；调度器不认领；后台总闸关着，半路停着的那一步换库后让路。
#   T-089 回退：换库后某一步失败 → 用开始时的备份回到之前、回 rolled_back、主聊天说明；被杀后下次启动照样回退。
#   T-090 重置清干净：raw/、promises.jsonl、browser/ 等用户目录和日志，指向已删东西的授权。
#   T-091 恢复后：用户建的定时任务和目标推进照跑，Familiar 自建的跟进和系统预设推进先暂停，包里的待批卡作废。
#   T-092 「用这份恢复」；数据库坏了自动抢救、主聊天说丢了多少，抢救不了指去备份。
import asyncio
import json
import sqlite3

import pytest

import pam.datalife.data_controls as dc
from conftest import mk
from pam.store import db_salvage
from pam.app import App
from pam.conf.switches import Yielded
from pam.store.db import now
from test_data_controls import req_while_busy, rpc, seed, up
from test_gateway import client, connect, login  # noqa: F401  （client 是夹具）
from conftest import close_app

pytestmark = pytest.mark.cfg(modules={"data_controls": True})


@pytest.fixture(autouse=True)
def _module_on(app):
    app.modules.set("data_controls", True)


def mains(app) -> list[str]:
    return [m["content"] for m in app.session_store.history(app.session_store.main_session_id(), limit=200)]


def test_english_rollback_notice_is_the_chat_message(app):
    app.cfg.language = "en"
    backup = dc.make_backup(app, "reset")
    text = dc._rollback_note(app, "reset", backup["backup_id"], "超时")
    assert text in mains(app) and "The reset timed out." in text and "automatic backup from " in text
    assert "Settings › Backup & reset › Automatic backups" in text and "超时" not in text
    assert json.loads(app.db.kv_get(dc.ROLLBACK_KV))["backup_id"] == backup["backup_id"]


async def until(pred, n: int = 200):
    for _ in range(n):
        if pred():
            return True
        await asyncio.sleep(0.02)
    return pred()


# ---------- T-088 冻结 ----------

async def test_freeze_queues_chat_stops_scheduler_and_background(client, app, fake_llm):  # noqa: F811
    tok, w = await rpc(client, app)
    fake_llm.push("收到。")
    async with app.freeze.hold("import") as h:
        r = (await w.req("chat.stream", {"text": "冻结时发的", "client_message_id": "cm_freeze"}))["result"]
        assert r["queued"] is True and r["message_id"] == "cm_freeze"
        assert "冻结时发的" not in mains(app)  # 不入库：库马上要被整份换掉
        from pam.tasking.tasks import Scheduler

        assert await mk(app, Scheduler).tick() == 0  # 这一拍什么都不认领
        assert app.background.paused()  # 后台总闸关着
        assert not app.db.kv_get("background.paused")  # 不是用户的总暂停：解冻后不留
        h.swapped = True
    assert not app.background.paused() and app.freeze.epoch == 1
    assert await until(lambda: "冻结时发的" in mains(app))  # 换完照常送进聊天
    assert await until(lambda: not app.agent.busy(app.session_store.main_session_id()))


async def test_freeze_turn_waits_and_background_step_yields_after_swap(app, monkeypatch):
    import pam.tasking.background as bg

    monkeypatch.setattr(bg, "pol", lambda k, d=None: 0.01 if k == "step_poll_s" else d)
    hold = app.freeze.hold("reset")
    await hold.__aenter__()
    step = asyncio.ensure_future(app.background.step_yield())
    turn_gate = asyncio.ensure_future(app.freeze.wait())
    await asyncio.sleep(0.05)
    assert not step.done() and not turn_gate.done()  # 都在等
    hold.swapped = True
    await hold.__aexit__(None, None, None)
    await asyncio.wait_for(turn_gate, 2)
    with pytest.raises(Yielded):  # 停着的时候库被换了：手里是旧数据，这一圈收工
        await asyncio.wait_for(step, 2)


# ---------- T-089 回退 ----------

async def test_restore_failure_after_swap_rolls_back(client, app, monkeypatch):  # noqa: F811
    seed(app)
    tok, w = await rpc(client, app)
    ex = dc.make_export(app)
    data = (app.cfg.data_dir / "exports" / f"{ex['export_id']}.zip").read_bytes()
    with app.db.write() as c:  # 导出之后的新内容：回退后应当还在
        c.execute("INSERT INTO messages(message_id,session_id,role,content,created_at) VALUES('msg_after','main','user','导出之后说的',2)")
    app.ws.write("USER.md", "称呼：后来改的\n")
    fid = await up(client, tok, data)
    real = dc._rebuild_ws
    calls = []

    def flaky(a, msg):
        calls.append(msg)
        if len(calls) == 1:
            raise OSError("disk full")
        return real(a, msg)

    monkeypatch.setattr(dc, "_rebuild_ws", flaky)
    r = await req_while_busy(w, "data.import", {"verify": {"device": True}, "file_id": fid, "confirm": True})
    assert r["error"]["code"] == "rolled_back"
    assert "回到恢复之前" in r["error"]["message"] and "自动备份" in r["error"]["message"]
    assert app.db.one("SELECT 1 AS x FROM messages WHERE message_id='msg_after'")  # 回到恢复前
    assert "后来改的" in app.ws.read("USER.md")
    assert not (app.cfg.data_dir / dc.MARK).exists()
    rb = json.loads(app.db.kv_get(dc.ROLLBACK_KV))
    assert rb["op"] == "import" and rb["backup_id"].startswith("bak_")
    assert any("没有做完" in m for m in mains(app))  # 主聊天说明
    lst = (await w.req("data.backups.list", {}))["result"]
    assert lst["rolled_back"]["backup_id"] == rb["backup_id"] and rb["backup_id"] in [b["backup_id"] for b in lst["backups"]]
    assert not app.freeze.on()


async def test_reset_failure_after_swap_puts_user_dirs_back(client, app, monkeypatch):  # noqa: F811
    seed(app)
    (app.cfg.data_dir / "raw").mkdir(exist_ok=True)
    (app.cfg.data_dir / "raw" / "shot.png").write_bytes(b"png")
    tok, w = await rpc(client, app)

    def boom(a, msg):
        raise RuntimeError("git broke")

    real = dc._rebuild_ws
    n = []

    def first_fails(a, msg):
        n.append(msg)
        return boom(a, msg) if len(n) == 1 else real(a, msg)

    monkeypatch.setattr(dc, "_rebuild_ws", first_fails)
    r = await req_while_busy(w, "data.reset", {"verify": {"device": True}, "confirm_name": dc.agent_name(app)})
    assert r["error"]["code"] == "rolled_back" and "回到重置之前" in r["error"]["message"]
    assert app.db.one("SELECT 1 AS x FROM messages WHERE message_id='msg_old'")
    assert (app.cfg.data_dir / "raw" / "shot.png").read_bytes() == b"png"  # 挪走的放回来了
    assert not (app.cfg.data_dir / dc.TRASH).exists()


def test_killed_mid_swap_with_legacy_mark_never_rolls_back(app):
    """旧版本残留的 data-op.json 没有格式版本，证明不了方向（repair-data-operations · unit 3）：
    升级后不自动回退、也不当成成功——当前数据和原备份都不动，呈待决状态，相关写入口继续关着。
    以前这里的「有 MARK 就回退一次」会把取消之后又收下的新消息一起盖掉，那条路径已删。"""
    seed(app)
    bak = dc.make_backup(app, "import")
    (app.cfg.data_dir / dc.MARK).write_text(json.dumps({"op": "import", "backup_id": bak["backup_id"], "started_at": 1}), encoding="utf-8")
    with app.db.write() as c:  # 换到一半：旧消息已被删；请求取消之后又收下了新消息
        c.execute("DELETE FROM messages")
        c.execute("INSERT INTO messages(message_id,session_id,role,content,created_at) VALUES('msg_after','main','user','取消之后说的',2)")
    data_dir = app.cfg.data_dir
    close_app(app)
    a2 = App.open(data_dir, llm=app.llm, recover=False)  # 命令行（没拿 Core 锁）不碰它
    assert not a2.db.one("SELECT 1 AS x FROM messages WHERE message_id='msg_old'") and (data_dir / dc.MARK).exists()
    close_app(a2)
    a3 = App.open(data_dir, llm=app.llm, recover=True)
    try:
        from pam.datalife import data_operations
        from pam.store import admission

        assert a3.db.one("SELECT 1 AS x FROM messages WHERE message_id='msg_after'")  # 取消之后说的话还在
        assert not a3.db.one("SELECT 1 AS x FROM messages WHERE message_id='msg_old'")  # 也没假装恢复成功
        assert (data_dir / dc.MARK).exists()  # 线索留着，等操作者选
        assert (data_dir / "backups" / f"{bak['backup_id']}.zip").is_file()  # 原备份不动
        st = data_operations.of(a3).pending
        assert st and st["legacy"] is True and st["why"] == "legacy_ambiguous"
        assert admission.GATE.busy(admission.WORKSPACE)  # 换到一半的工作区不放行新写入
    finally:
        close_app(a3)


# ---------- T-090 重置清干净 ----------

async def test_reset_clears_user_dirs_logs_and_orphan_grants(client, app):  # noqa: F811
    seed(app)
    d = app.cfg.data_dir
    for name in ("raw/2026/11/shot.png", "browser/profile/Cookies", "wf_runs/r1/out.txt", "replica/x.json",
                 "agent-hooks/claude.sh", "app_knowledge/learned.json", "reports/rep_1/report.json"):
        (d / name).parent.mkdir(parents=True, exist_ok=True)
        (d / name).write_text("用户内容")
    (d / "promises.jsonl").write_text('{"text":"明天提醒你"}\n')
    (d / "logs").mkdir(exist_ok=True)
    (d / "logs" / "engine-install.log").write_text("STEP 安装\n")
    (d / "logs" / "core.log").write_text("聊到了团子\n")
    t = now()
    sid = app.session_store.new_session("side", title="旁聊")
    with app.db.write() as c:
        for gid, sess, st, si in (("g_side", sid, None, None), ("g_turn", None, "turn", "t1"), ("g_sched", None, "schedule", "job_x"),
                                  ("g_global", None, None, None)):
            c.execute("INSERT INTO grants(grant_id,tool,effect,scope_kind,lifetime,session_id,scope_type,scope_id,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                      (gid, "web.fetch", "allow", "tool", "always", sess, st, si, t))
    tok, w = await rpc(client, app)
    r = await req_while_busy(w, "data.reset", {"verify": {"device": True}, "confirm_name": dc.agent_name(app)})
    assert r["ok"], r
    for name in ("raw", "browser", "wf_runs", "replica", "app_knowledge", "reports", "promises.jsonl"):
        assert not (d / name).exists(), name
    assert not (d / "agent-hooks" / "claude.sh").exists()
    assert (d / "logs" / "engine-install.log").read_text() == "" and (d / "logs" / "core.log").read_text() == ""
    assert {g["grant_id"] for g in app.db.all("SELECT grant_id FROM grants")} == {"g_global"}  # 不指向具体东西的常设授权留着
    assert not (d / dc.TRASH).exists()
    bak = d / "backups" / f"{r['result']['backup']['backup_id']}.zip"
    assert bak.is_file()  # 自动备份不删


# ---------- T-091 恢复后哪些自动跑 ----------

def test_settle_restored_pauses_everything_for_the_user_to_reopen(app):
    user_task = app.tasks.create("每天看天气", "看天气", "daily@08:00", created_by="user")
    familiar_task = app.tasks.create("跟进报销", "问报销进度", "daily@09:00", created_by="assistant")
    t = now()
    with app.db.write() as c:
        for gid, title, src, cfg in (("g_user", "学吉他", "user_goal", "{}"), ("g_took", "接手的项目", "user_goal", '{"origin":"history"}'),
                                     ("g_track", "跟踪的事", "assistant_tracking", "{}"), ("g_sys", "跟上你在做的事", "system", "{}")):
            c.execute("INSERT INTO goals(goal_id,title,source,created_at,updated_at,loop,loop_cfg,loop_next_at) VALUES(?,?,?,?,?,'active',?,?)",
                      (gid, title, src, t, t, cfg, t + 3600))
        c.execute("INSERT INTO approvals(approval_id,tool,payload,created_at) VALUES('ap_old','mail.send','{}',?)", (t,))
    out = dc.settle_restored(app)
    assert out["auto"] == []  # 用户决定 D-PRO-34：恢复后一律先暂停，逐个开启（含用户自己建的）
    assert {(x["kind"], x["id"]) for x in out["paused"]} == {("task", user_task["job_id"]), ("task", familiar_task["job_id"]), ("goal", "g_user"), ("goal", "g_took"), ("goal", "g_track"), ("goal", "g_sys")}
    assert app.db.one("SELECT enabled, paused_reason FROM tasks WHERE job_id=?", (familiar_task["job_id"],)) == {"enabled": 0, "paused_reason": "restored"}
    assert app.db.one("SELECT enabled, paused_reason FROM tasks WHERE job_id=?", (user_task["job_id"],)) == {"enabled": 0, "paused_reason": "restored"}
    loops = {g["goal_id"]: g["loop"] for g in app.db.all("SELECT goal_id, loop FROM goals")}
    assert loops == {"g_user": "paused", "g_took": "paused", "g_track": "paused", "g_sys": "paused"}
    assert app.db.one("SELECT status FROM approvals WHERE approval_id='ap_old'")["status"] == "timed_out"
    assert out["approvals_voided"] == 1 and json.loads(app.db.kv_get(dc.RESTORED_KV))["paused"]


# ---------- T-092 用这份恢复、坏库抢救 ----------

async def test_restore_from_backup_row(client, app):  # noqa: F811
    seed(app)
    tok, w = await rpc(client, app)
    bak = dc.make_backup(app, "import")  # 有 msg_old 的那一刻
    for _ in range(dc.BACKUPS_KEPT - 1):  # 它成了最旧的一份：恢复前的新备份会把它挤掉，先拷出来再用照样能恢复
        dc.make_backup(app, "test")
    with app.db.write() as c:
        c.execute("DELETE FROM messages")
    assert (await w.req("data.backups.restore", {"verify": {"device": True}, "backup_id": bak["backup_id"]}))["error"]["code"] == "bad_request"
    assert (await w.req("data.backups.restore", {"verify": {"device": True}, "backup_id": "bak_000000000000", "confirm": True}))["error"]["code"] == "not_found"
    r = await req_while_busy(w, "data.backups.restore", {"verify": {"device": True}, "backup_id": bak["backup_id"], "confirm": True})
    assert r["ok"], r
    assert r["result"]["backup"]["backup_id"] != bak["backup_id"] and "auto" in r["result"]["restored"]
    assert app.db.one("SELECT 1 AS x FROM messages WHERE message_id='msg_old'")
    assert not (app.cfg.data_dir / "backups" / f"{bak['backup_id']}.zip").exists()  # 确实被挤掉了
    assert any(b["reason"] == "restore" for b in (await w.req("data.backups.list", {}))["result"]["backups"])


def _corrupt_header(p):
    b = bytearray(p.read_bytes())
    b[:16] = b"\0" * 16
    p.write_bytes(bytes(b))


def test_salvage_copies_readable_rows_and_announces(tmp_path, fake_llm):
    from pam.conf.config import load_config

    d = tmp_path / "pam"
    a = App(load_config(d), llm=fake_llm)
    a.init()
    a.session_store.main_session_id()
    with a.db.write() as c:
        for i in range(5):
            c.execute("INSERT INTO messages(message_id,session_id,role,content,created_at) VALUES(?,?,?,?,?)", (f"m{i}", "main", "user", f"第{i}条", i))
    a.db.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    close_app(a)
    bad = d / "pam.db.copy"
    bad.write_bytes((d / "pam.db").read_bytes())
    fresh = db_salvage.DB(tmp_path / "fresh.db")
    res = db_salvage.salvage(bad, fresh)
    assert res["copied"] >= 5 and res["lost"] == 0 and not res["unreadable"]
    assert fresh.one("SELECT count(*) AS n FROM messages WHERE message_id LIKE 'm%'")["n"] == 5
    fresh.close()
    text = db_salvage.note_text({**res, "ok": True, "lost": 3, "tables": {"messages": 3}, "file": "pam.db.corrupt-x"}, True)
    assert "救回" in text and "聊天消息 3 条" in text and "用这份恢复" in text


def test_unsalvageable_db_starts_empty_and_points_to_backups(tmp_path, fake_llm):
    from pam.conf.config import load_config

    d = tmp_path / "pam_unsalvageable"
    a = App(load_config(d), llm=fake_llm)
    a.init()
    a.db.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    close_app(a)
    _corrupt_header(d / "pam.db")
    a2 = App.open(d, llm=fake_llm, recover=True)
    try:
        assert a2.salvaged and a2.salvaged["ok"] is False
        assert list(d.glob("pam.db.corrupt-*"))  # 坏文件留着
        s = json.loads(a2.db.kv_get(db_salvage.SALVAGE_KV))
        assert s["file"].startswith("pam.db.corrupt-")
        notes = [m["content"] for m in a2.session_store.history(a2.session_store.main_session_id(), limit=20)]
        assert any("没能抢救" in m and "设置 › 备份与重置" in m and "数据控制" not in m for m in notes)
    finally:
        close_app(a2)


def test_healthy_db_is_not_touched(tmp_path, fake_llm):
    p = tmp_path / "ok.db"
    sqlite3.connect(p).close()
    db, res = db_salvage.open_db(p)
    db.close()
    assert res is None and not list(tmp_path.glob("ok.db.corrupt-*"))
