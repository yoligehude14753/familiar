# 数据层审查（M25 / M17 / M63 / X19）的回归：忘掉 / 删会话 / 删消息 / 重置之后，磁盘上（库文件、WAL、上送日志）不再有用户原文；
# 登记表覆盖到每一列存原文的列；线上库里的旧表（proactive_offers）打开时删掉；工作单收尾行遗忘不撞 NOT NULL。
# 跑：走 ops/release/tools/remote_test.sh（本机别跑 pytest）
from __future__ import annotations

import sqlite3
from pathlib import Path

from test_forget_run import CANARY, _insert, _left

from pam.datalife import data_controls as dc
from pam.mem import forget_run
from pam.store import tables as T
from pam.store.db import DB

RAW = "rawcanaryzq"


def _disk_has(app, needle: str) -> list[str]:
    """库文件和 WAL 的原始字节里还有没有 needle（返回有的文件名）。"""
    p = Path(app.cfg.db_path)
    out = []
    for f in (p, p.with_name(p.name + "-wal")):
        if f.exists() and needle.encode() in f.read_bytes():
            out.append(f.name)
    return out


def _chat(app, sid: str, text: str) -> None:
    db = app.db
    with db.write() as c:
        c.execute("INSERT INTO sessions(session_id,kind,title,created_at,updated_at) VALUES(?,?,?,?,?)", (sid, "main", "t", 1.0, 1.0))
        c.execute("INSERT INTO messages(message_id,session_id,role,content,created_at) VALUES(?,?,?,?,?)", ("m_" + sid, sid, "user", text, 1.0))


def test_finished_work_row_is_blanked_without_integrity_error(app):
    """已结案的工作单（succeeded）命中遗忘：error 清成空串（列是 NOT NULL DEFAULT ''），不能写 NULL 让整张表的清理回滚。"""
    db = app.db
    assert _insert(db, "proactive_work", status="succeeded", brief=f"关于{CANARY}的简报", summary=f"{CANARY}摘要", error=f"{CANARY}错误")
    reports = forget_run.run(app, forget_run.make_scope(app, app.forget._terms([CANARY])))
    assert not forget_run.failed(reports), forget_run.failed(reports)
    assert "proactive_work" not in _left(db, CANARY)
    assert db.one("SELECT error FROM proactive_work")["error"] == ""


def test_columns_that_hold_derived_text_are_forgotten(app):
    """units / gen_cards / harvest_items / outbox / wf_steps / approvals 里不叫 title / body 的原文列也要清；harvest_items.url 有唯一约束，清完不能撞键。"""
    db = app.db
    mark = f"关于{CANARY}的内容"
    assert _insert(db, "units", unit_id="u1", kicker=mark, sources=f'["{CANARY}"]', why_did_i_see_this=mark, verify_hint=mark, attachment=mark, review=mark)
    assert _insert(db, "gen_cards", card_id="g1", card=mark, refs=f'["{CANARY}"]', chart=mark)
    assert _insert(db, "harvest_items", item_id="h1", url=f"https://x/{CANARY}/1", title=mark, tags=mark, use=mark)
    assert _insert(db, "harvest_items", item_id="h2", url=f"https://x/{CANARY}/2", title=mark)
    assert _insert(db, "outbox", outbox_id="o1", recipient=mark, meta=mark, body=mark)
    assert _insert(db, "wf_steps", step_id="w1", label=mark, output=mark)
    assert _insert(db, "approvals", approval_id="a1", scope=f'{{"x":"{CANARY}"}}', outcome=mark, payload=mark)
    reports = forget_run.run(app, forget_run.make_scope(app, app.forget._terms([CANARY])))
    assert not forget_run.failed(reports), forget_run.failed(reports)
    left = _left(db, CANARY)
    assert not left, left
    assert db.one("SELECT COUNT(DISTINCT url) AS n FROM harvest_items")["n"] == 2


def test_forgetting_a_session_leaves_no_plaintext_on_disk(app):
    """删会话之后库文件和 WAL 里都搜不到消息原文（secure_delete 清空闲页、forget_run 收尾截断 WAL、合并全文索引段）。"""
    _chat(app, "ses_raw1", f"这是{RAW}的聊天原文")
    app.db.scrub()
    assert _disk_has(app, RAW), "前置：原文应该先落到库文件里"
    forget_run.run(app, forget_run.ForgetScope(sessions=("ses_raw1",)))
    assert not _disk_has(app, RAW)


def test_forgetting_a_phrase_leaves_no_plaintext_on_disk(app):
    _chat(app, "ses_raw2", f"另一段{RAW}")
    app.db.scrub()
    reports = forget_run.run(app, forget_run.make_scope(app, app.forget._terms([RAW])))
    assert not forget_run.failed(reports)
    forget_run.run(app, forget_run.ForgetScope(sessions=("ses_raw2",)))
    assert not _disk_has(app, RAW)


def test_reset_leaves_no_plaintext_on_disk_or_in_host_tables(app):
    """重置：本机设置表（HOST_TABLES）整张保留，但上送日志整行删、远程调用 / 待发帧 / 审批快照的文本列清空；库文件和 WAL 里没有原文。"""
    from pam.hybrid.sessions import SessionLog

    SessionLog(app).ensure_schema()
    _chat(app, "ses_raw3", f"重置前的{RAW}")
    with app.db.write() as c:
        c.execute("INSERT INTO session_local_owner(session_id,epoch,lease_until) VALUES('ses_raw3',1,9e9)")
        c.execute("UPDATE messages SET content=? WHERE session_id='ses_raw3'", (f"改过的{RAW}",))
    assert app.db.one("SELECT COUNT(*) AS n FROM session_log")["n"] >= 1
    assert _insert(app.db, "remote_calls", rc_id="rc1", result_json=f'{{"r":"{RAW}"}}')
    assert _insert(app.db, "remote_outbox", rc_id="rc1", payload=f'{{"p":"{RAW}"}}')
    assert _insert(app.db, "remote_approvals", approval_id="ra1", row_json=f'{{"p":"{RAW}"}}', edited_payload=RAW, grant_json=RAW)
    assert _insert(app.db, "pending_remote_calls", rc_id="rc2", args=f'{{"a":"{RAW}"}}', result_json=RAW)
    dc.wipe(app)
    assert not _left(app.db, RAW)
    assert app.db.one("SELECT COUNT(*) AS n FROM remote_calls")["n"] == 1  # 幂等去重靠这些行：只清文本、不删行
    assert app.db.one("SELECT COUNT(*) AS n FROM remote_approvals")["n"] == 1
    assert not _disk_has(app, RAW)


def test_session_log_delete_entries_carry_only_the_key(app):
    """删消息记进上送日志的 delete 只带主键和会话号（云端删行只认这两样），不带正文；还没上送的 upsert 随消息一起删。"""
    import json

    from pam.hybrid.sessions import SessionLog

    SessionLog(app).ensure_schema()
    _chat(app, "ses_raw4", f"待删的{RAW}")
    with app.db.write() as c:
        c.execute("INSERT INTO session_local_owner(session_id,epoch,lease_until) VALUES('ses_raw4',1,9e9)")
        c.execute("UPDATE messages SET content=? WHERE session_id='ses_raw4'", (f"改后的{RAW}",))
    with app.db.write() as c:
        c.execute("DELETE FROM messages WHERE message_id='m_ses_raw4'")
    rows = app.db.all("SELECT op,row_json FROM session_log WHERE tbl='messages'")
    dels = [json.loads(r["row_json"]) for r in rows if r["op"] == "delete"]
    assert dels and all(set(d["old"]) <= {"message_id", "session_id"} for d in dels)
    forget_run.run(app, forget_run.ForgetScope(messages=("m_ses_raw4",), request_session="ses_raw4"))
    assert not _left(app.db, RAW)
    assert not [r for r in app.db.all("SELECT op FROM session_log WHERE tbl='messages'") if r["op"] == "upsert"]


def test_acked_session_log_rows_do_not_keep_message_text(app):
    from pam.hybrid.sessions import SessionLog

    log = SessionLog(app)
    log.ensure_schema()
    _chat(app, "ses_raw5", f"上送前的{RAW}")
    with app.db.write() as c:
        c.execute("INSERT INTO session_local_owner(session_id,epoch,lease_until) VALUES('ses_raw5',1,9e9)")
        c.execute("UPDATE messages SET content=? WHERE session_id='ses_raw5'", (f"第二版{RAW}",))
    top = app.db.one("SELECT MAX(lseq) AS n FROM session_log WHERE session_id='ses_raw5'")["n"]
    assert top and RAW in "".join(r["row_json"] for r in app.db.all("SELECT row_json FROM session_log"))
    log.ack("ses_raw5", top)
    assert RAW not in "".join(r["row_json"] for r in app.db.all("SELECT row_json FROM session_log"))
    assert app.db.one("SELECT MAX(lseq) AS n FROM session_log WHERE session_id='ses_raw5'")["n"] == top  # 确认位置的上界还在


def test_live_structure_drops_dead_offer_table(tmp_path):
    """线上库带着 proactive_offers（提议原文），登记表不认、遗忘也清不到：打开时连索引删掉。其余表都已登记。"""
    fixture = Path(__file__).parent / "fixtures" / "live_schema_20261117.sql"
    live = tmp_path / "live.db"
    c = sqlite3.connect(live)
    c.executescript(fixture.read_text(encoding="utf-8"))
    c.execute("PRAGMA user_version=1")
    c.commit()
    c.close()
    d = DB(live)
    names = {r["name"] for r in d.all("SELECT name FROM sqlite_master WHERE type='table'")}
    fts = {n for n in names if "fts" in n}
    assert "proactive_offers" not in names
    assert not d.all("SELECT name FROM sqlite_master WHERE name LIKE '%proactive_offers%'")
    unregistered = {n for n in names - set(T.all_tables()) if not n.startswith("sqlite_") and not any(n.startswith(f + "_") for f in fts)}
    assert not unregistered, f"线上库打开后还有登记表不认的表（里面可能有用户原文）：{sorted(unregistered)}"
    d.close()


def test_forget_and_reset_drop_pre_upgrade_copies(app):
    """升级前的整库副本（backups/pre-upgrade-v*.db）是升级那一刻全部聊天原文的整库拷贝：忘掉有命中、重置之后都要删。"""
    d = Path(app.cfg.db_path).parent / "backups"
    d.mkdir(parents=True, exist_ok=True)
    keep = d / "bak_20261118-000000.zip"  # 备份包不重写，这里不碰
    keep.write_bytes(b"zip")
    cp = d / "pre-upgrade-v1-20261118-000000.db"
    cp.write_bytes(RAW.encode())
    forget_run.run(app, forget_run.make_scope(app, app.forget._terms([RAW])))  # 没命中：副本不动
    assert cp.exists()
    assert _insert(app.db, "proactive_work", status="succeeded", brief=f"有{RAW}的话")  # 命中会真正清掉行的表（聊天原话按设计保留，不算）
    forget_run.run(app, forget_run.make_scope(app, app.forget._terms([RAW])))
    assert not cp.exists() and keep.exists()
    cp.write_bytes(RAW.encode())
    dc.wipe(app)
    assert not cp.exists()
