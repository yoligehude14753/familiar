# C-13 desk_hybrid 整体删除的第一步：14 张混合模式的表先挪进 PENDING_DROP_TABLES，下个版本才 DROP。
# 本版要保证的三件事：① 登记在待删清单、不在正式清单，写明是哪个包删、为什么；② 导出 / 导入 / 重置 / 忘掉 的归类和挪之前完全一样；
# ③ 表和线上已有数据都还在——新库照样建这些表，重开库不丢行，源码里没有任何地方提前 DROP 它们。
from __future__ import annotations

import re
import sqlite3
from pathlib import Path

import pam.datalife.data_controls as dc
from pam.store import tables as tb
from pam.store.db import DB

HOST = {"hybrid_turns", "remote_calls", "remote_outbox", "remote_approvals", "remote_approval_links", "pending_remote_calls", "session_owner",
        "session_push_receipts", "session_log", "session_local_owner", "session_log_ack", "session_log_control"}
HYBRID = HOST | {"hybrid_tokens", "session_conflicts"}
SRC = Path(__file__).resolve().parents[1] / "src" / "pam"


def test_hybrid_tables_are_pending_drop_not_registered():
    assert set(tb.PENDING_DROP_TABLES) == HYBRID
    assert not HYBRID & set(tb.TABLES) and HYBRID <= set(tb.all_tables())
    for n, t in tb.PENDING_DROP_TABLES.items():
        assert re.match(r"N\d\d：", t.why) and "desk_hybrid" in t.why and "下个版本" in t.why, n
    assert "hybrid_inputs" in tb.TABLES  # 名字像、其实是回合排队表，不属混合模式，不跟着删


def test_classification_is_unchanged_by_the_move():
    """挪进待删清单后，每张表还按原来的类处理：12 张本机同步状态仍是 keep+host（重置不删、导出不带、导入不动），令牌 keep，冲突表 login。"""
    all_t = tb.all_tables()
    assert all(all_t[n].data == "keep" and all_t[n].host for n in HOST)
    assert all_t["hybrid_tokens"].data == "keep" and not all_t["hybrid_tokens"].host
    assert all_t["session_conflicts"].data == "login"
    assert HOST <= dc.HOST_TABLES and dc.HOST_TABLES >= HOST
    assert HYBRID <= set(tb.tables_where("keep", "login"))
    # 忘掉 X / 删会话的规则原样：会话列还在、删会话时删行
    for n in ("session_log", "session_owner", "remote_calls", "session_conflicts"):
        assert all_t[n].on_session == "delete" and all_t[n].session_col == "session_id", n
    assert all_t["session_log"].hook == "pam.hybrid.sessions:forget"


def test_tables_still_created_and_rows_survive_reopen(app):
    """新库照样有这些表（这一版不 DROP）；线上已有的行重开库后还在。"""
    p = app.cfg.db_path
    c = sqlite3.connect(p)
    have = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    c.close()
    present = HYBRID & have
    assert {"hybrid_tokens", "remote_outbox", "session_conflicts"} <= present, sorted(HYBRID - have)
    with app.db.write() as cx:
        cx.execute("INSERT INTO hybrid_tokens(token_hash,node_id,noise_pub,expires_at) VALUES('h','n','p',9e12)")
        cx.execute("INSERT INTO remote_outbox(origin_core,rc_id,seq,kind,payload,created_at) VALUES('c','r',1,'k','{}',1)")
        cx.execute("INSERT INTO session_conflicts(origin_core,session_id,lseq,epoch,tbl,op,row_json,ts) VALUES('c','s',1,1,'messages','i','{}',1)")
    app.db.close()
    DB(p).close()  # 再开一次（升级路径）：不丢表、不丢行
    c = sqlite3.connect(p)
    try:
        assert c.execute("SELECT COUNT(*) FROM hybrid_tokens").fetchone()[0] == 1
        assert c.execute("SELECT COUNT(*) FROM remote_outbox").fetchone()[0] == 1
        assert c.execute("SELECT COUNT(*) FROM session_conflicts").fetchone()[0] == 1
    finally:
        c.close()


def test_nothing_in_source_drops_the_hybrid_tables_yet():
    """DROP 留到下个版本：这一版源码里不能有任何 DROP TABLE 指向这些表（想提前删的人先改这个用例并写迁移）。"""
    hits = []
    for f in SRC.rglob("*.py"):
        for i, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
            m = re.search(r"DROP\s+TABLE\s+(?:IF\s+EXISTS\s+)?(\w+)", line, re.I)
            if m and m.group(1) in HYBRID:
                hits.append(f"{f.relative_to(SRC)}:{i}")
    assert not hits, hits
