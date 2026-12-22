# 块 3b（块 3 收尾）：把「记忆的状态只在存储层与迁移机里定型」「两处绕过通道的直写改回来」钉成回归。
# 覆盖：
#   ① memory_claims.status 的建表语句带 CHECK，枚举 == mem/memory_source.py 的 STATUSES；写一个状态机不认识的词在 SQL 层就被拒；
#   ② memory_items.consolidation_state 带 CHECK（枚举 == mem/memory.py 的 ITEM_STATES）、默认 pending；
#   ③ 老库迁移：补列 + 把 consolidated=1 回填 extracted（已整理的老条目不会因为新列默认 pending 再进一次整理窗口），重复打开不动；
#   ④ 触发器 memory_claims_afterlife：forgotten 是终点，任何回到活跃态的写法在 SQL 层 abort；
#      retracted → 活跃态只能走 restore()（SQL 层分不出路径，取舍写在 store/db.py 的 _migrate_memory_state 注释里）；
#   ⑤ chat/persona_changes.revert 删 SOUL 那一行走 memory_commit.write_prompt（PromptSurface 唯一写入口），写不成就整条不撤；
#   ⑥ mem/memory_review.apply 合并那条走 memory_source.transition（via="review"），已经撤回 / 忘掉的不再被覆盖成 superseded。
# 跑：cd core && .venv/bin/python -m pytest tests/test_b3b_constraints.py
from __future__ import annotations

import re
import sqlite3
import time

import pytest
from test_memory_infer import add_claim

from pam.base.rpc_base import RpcError
from pam.chat import persona_changes
from pam.mem import memory_commit as mc
from pam.mem import memory_source
from pam.mem.memory import ITEM_STATES
from pam.mem.memory_commit import Result
from pam.store.db import DB

OLD_ITEMS_DDL = """
CREATE TABLE memory_items (
  item_id TEXT PRIMARY KEY, text TEXT NOT NULL, source TEXT, created_at REAL NOT NULL,
  consolidated INTEGER NOT NULL DEFAULT 0, source_ref TEXT, observed_at REAL, kind TEXT);
"""

# 旧版写过、现在没有任何地方再写的历史状态词（memory_files.HIDDEN_STATUS / data_controls.CLAIM_STATUSES 还认得它）：
# CHECK 里留着，只为旧库 / 旧导出里这类行在新库里还能读、还能被清理（tests/test_memory_layers.py 的升级用例就造了这种行）。
LEGACY_CLAIM_STATUSES = ("rejected", "active")  # 历史遗留：旧库/旧导入行可能带这两个词，新写入不再产生


def _ddl(path, table: str) -> str:
    c = sqlite3.connect(path)
    try:
        row = c.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()
    finally:
        c.close()
    assert row and row[0], f"{table} 没建出来"
    return row[0]


def _enum(sql: str, column: str) -> tuple[str, ...]:
    """建表语句里 `CHECK (列 IN (…))` 的取值（字面量，按写的顺序）。"""
    m = re.search(rf"{column}\s+IN\s*\(([^)]*)\)", sql)
    assert m, f"建表语句里没有 {column} 的 IN (…) 检查：{sql}"
    return tuple(v.strip().strip("'\"") for v in m.group(1).split(","))


# ---------------------------------------------------------------- ① 状态枚举与迁移机同一份

def test_claim_status_enum_in_ddl_is_the_state_machine(app):
    """建表语句是字面量（SQLite 的 CHECK 不能引用 Python 常量）：两边必须逐项相同，改一边不改另一边这里就红。
    多出来的只许是历史遗留词（现在没有任何写入面会写它）。"""
    sql = _ddl(app.cfg.db_path, "memory_claims")
    enum = _enum(sql, "status")
    assert enum[:len(memory_source.STATUSES)] == memory_source.STATUSES
    assert set(enum) - set(memory_source.STATUSES) == set(LEGACY_CLAIM_STATUSES)
    assert "ck_memory_claims_status" in sql  # 老库认得出「这条约束加过了没」的名字
    # 旧行（旧库 / 旧导出里带 'rejected' 的）在新库里照样读得到、清得掉——兼容是这条枚举的唯一理由。
    # 状态机不认识它（不在 STATUSES 里），所以它是个死胡同：transition 不动它、它也不会进检索（不是活跃态）。
    with app.db.write() as c:
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,status,created_at) VALUES('c_legacy','fact','他以前养过一缸孔雀鱼','rejected',?)", (time.time(),))
    assert app.db.one("SELECT status FROM memory_claims WHERE claim_id='c_legacy'")["status"] == "rejected"
    assert memory_source.transition(app.db, "c_legacy", "forgotten", via="test") == 0
    with app.db.write() as c:  # 遗忘 / 清理清正文这条照旧（不碰 status）
        c.execute("UPDATE memory_claims SET text='', quote='' WHERE claim_id='c_legacy'")
    assert app.db.one("SELECT text, status FROM memory_claims WHERE claim_id='c_legacy'") == {"text": "", "status": "rejected"}


def test_item_state_enum_in_ddl_is_the_memory_module(app):
    sql = _ddl(app.cfg.db_path, "memory_items")
    assert _enum(sql, "consolidation_state") == ITEM_STATES
    assert "ck_memory_items_state" in sql
    trig = app.db.one("SELECT sql FROM sqlite_master WHERE type='trigger' AND name='memory_claims_afterlife'")
    assert trig, "forgotten 是终点：触发器没建"
    # 触发器里那份「活跃态」也得和 memory_source.ACTIVE_STATUSES 同一份（否则挡多 / 挡少一个都是洞）
    assert set(_enum(trig["sql"], "NEW.status")) == set(memory_source.ACTIVE_STATUSES)


# ---------------------------------------------------------------- ② CHECK 在 SQL 层真的拦

def test_sql_layer_rejects_a_status_or_state_the_code_does_not_know(app):
    with pytest.raises(sqlite3.IntegrityError):
        with app.db.write() as c:
            c.execute("INSERT INTO memory_claims(claim_id,kind,text,status,created_at) VALUES('c_bogus','fact','他养了一只橘猫','unmerged',?)", (time.time(),))
    assert app.db.one("SELECT COUNT(*) AS n FROM memory_claims WHERE claim_id='c_bogus'")["n"] == 0
    add_claim(app, "c_ok", "他养了一只橘猫", kind="fact", status="kept")
    with pytest.raises(sqlite3.IntegrityError):
        with app.db.write() as c:
            c.execute("UPDATE memory_claims SET status='unmerged' WHERE claim_id='c_ok'")
    assert app.db.one("SELECT status FROM memory_claims WHERE claim_id='c_ok'")["status"] == "kept"

    with app.db.write() as c:
        c.execute("INSERT INTO memory_items(item_id,text,created_at) VALUES('it_ok','下载目录里有一份文件',?)", (time.time(),))
    assert app.db.one("SELECT consolidation_state FROM memory_items WHERE item_id='it_ok'")["consolidation_state"] == "pending"  # 默认值
    with pytest.raises(sqlite3.IntegrityError):
        with app.db.write() as c:
            c.execute("UPDATE memory_items SET consolidation_state='consolidating' WHERE item_id='it_ok'")


# ---------------------------------------------------------------- ③ 老库：补列 + 回填（一次）

def test_old_db_gets_the_state_column_and_backfills_once(tmp_path):
    """线上结构的 memory_items 没有 consolidation_state：打开库补列，consolidated=1 的老条目记成 extracted（它当时确实抽取过），
    没整理的还是 pending。补列只在缺列那一次做，之后各轮整理自己写这一列。"""
    p = tmp_path / "old.db"
    c = sqlite3.connect(p)
    c.executescript(OLD_ITEMS_DDL)
    c.executemany("INSERT INTO memory_items(item_id,text,created_at,consolidated) VALUES(?,?,?,?)",
                  [("it1", "线上记忆条目甲甲甲", 1.0, 0), ("it2", "已整理的条目乙乙乙", 2.0, 1), ("it3", "线上记忆条目丙丙丙", 3.0, 0)])
    c.commit()
    c.close()

    d = DB(p)
    assert "consolidation_state" in {r["name"] for r in d.all("PRAGMA table_info(memory_items)")}
    got = {r["item_id"]: (r["consolidation_state"], r["consolidated"]) for r in d.all("SELECT * FROM memory_items")}
    assert got == {"it1": ("pending", 0), "it2": ("extracted", 1), "it3": ("pending", 0)}
    with d.write() as cx:  # 这一条后来被 judge 丢掉：处置态是它自己的事实，不该被下一次打开改回去
        cx.execute("UPDATE memory_items SET consolidation_state='dropped_judge' WHERE item_id='it2'")
    d.close()

    d = DB(p)
    assert {r["item_id"]: r["consolidation_state"] for r in d.all("SELECT * FROM memory_items")} == {
        "it1": "pending", "it2": "dropped_judge", "it3": "pending"}
    d.close()


def test_live_fixture_memory_items_gets_the_column(tmp_path):
    """线上结构夹具（tests/fixtures/live_schema_20261117.sql）里的 memory_items 打开后也有这一列（夹具故意不写它：补列这条路要一直被走到）。"""
    live = tmp_path / "live.db"
    c = sqlite3.connect(live)
    c.executescript((__import__("pathlib").Path(__file__).parent / "fixtures" / "live_schema_20261117.sql").read_text(encoding="utf-8"))
    c.execute("INSERT INTO memory_items(item_id,text,created_at,consolidated) VALUES('it1','线上记忆条目甲甲甲',1.0,1)")
    c.execute("PRAGMA user_version=1")
    c.commit()
    c.close()
    assert "consolidation_state" not in {r[1] for r in sqlite3.connect(live).execute("PRAGMA table_info(memory_items)")}
    d = DB(live)
    assert d.one("SELECT consolidation_state FROM memory_items WHERE item_id='it1'")["consolidation_state"] == "extracted"
    d.close()


# ---------------------------------------------------------------- ④ forgotten 是终点

def test_forgotten_cannot_go_back_to_active_at_the_sql_layer(app):
    add_claim(app, "c_f", "他养了一只橘猫", kind="fact", status="kept")
    assert memory_source.transition(app.db, "c_f", "forgotten", via="test") == 1
    for to in ("kept", "accepted", "queued", "pending", "stuck", "demoted", "retry"):
        with pytest.raises(sqlite3.IntegrityError):
            with app.db.write() as c:
                c.execute("UPDATE memory_claims SET status=? WHERE claim_id='c_f'", (to,))
    assert app.db.one("SELECT status FROM memory_claims WHERE claim_id='c_f'")["status"] == "forgotten"
    with app.db.write() as c:  # 不碰 status 的更新照旧（遗忘时清正文走的就是这条）
        c.execute("UPDATE memory_claims SET text='', quote='' WHERE claim_id='c_f'")
    with app.db.write() as c:  # 终点内部可以继续（幂等 / 终点之间）
        c.execute("UPDATE memory_claims SET status='forgotten' WHERE claim_id='c_f'")


def test_retracted_comes_back_only_through_restore(app):
    """retracted → 活跃态只有 restore() 一条路。SQL 层分不出「谁在写」（触发器看不到 via），所以 DB 只挡 forgotten；
    retracted 由 transition 的 CAS 守：不带 restore 的迁移一律 0 行，restore() 自己那条照样通。"""
    add_claim(app, "c_r", "他喜欢下雨天", kind="preference", status="accepted")
    assert memory_source.retract(app, ["c_r"], "user_retracted") == 1
    assert app.db.one("SELECT status FROM memory_claims WHERE claim_id='c_r'")["status"] == "retracted"
    for to in ("kept", "accepted", "queued", "pending"):
        assert memory_source.transition(app.db, "c_r", to) == 0, to
    assert memory_source.transition(app.db, "c_r", "queued", via=memory_source.RESTORE_VIA,
                                    frm=("retracted",)) == 1
    assert app.db.one("SELECT status FROM memory_claims WHERE claim_id='c_r'")["status"] == "queued"


# ---------------------------------------------------------------- ⑤ SOUL.md 走 PromptSurface

def _soul_change(app, text: str = "先给结论") -> dict:
    day = "2026-12-07"
    line = f"- {text}（{day}）"
    app.ws.write("SOUL.md", f"# SOUL\n\n## 说话方式\n{line}\n")
    persona_changes.record(app, day, "run_b3b", [], [{"section": "speech", "text": text}], {text: line})
    x = persona_changes.load(app)[-1]
    assert x["kind"] == "soul" and x["line"] == line
    return x


def test_soul_revert_writes_through_the_prompt_surface(app, monkeypatch):
    """C3-11：SOUL.md 每轮注入 prompt，写它必须和整理 / 记忆页走同一个入口（过密钥判定 + 同一个短提交段），不是 ws.write 直落。"""
    calls = []
    real = mc.write_prompt

    def spy(a, rel, text, **kw):
        calls.append((rel, kw.get("why")))
        return real(a, rel, text, **kw)

    monkeypatch.setattr(mc, "write_prompt", spy)
    x = _soul_change(app)
    out = persona_changes.revert(app, x["change_id"])
    assert out["status"] == "reverted"
    assert calls and calls[0][0] == "SOUL.md" and "先给结论" not in app.ws.read("SOUL.md")
    assert "先给结论" not in app.ws.read("SOUL.md") and "说话方式" in app.ws.read("SOUL.md")  # 只删这一行


def test_soul_revert_is_not_recorded_when_the_prompt_write_is_refused(app, monkeypatch):
    """写不成（数据操作正整份替换 / 留不下持久意图）就整条不撤：不能记成已撤销却把那一行留在 SOUL.md 里。"""
    x = _soul_change(app, "别催我")
    before = app.ws.read("SOUL.md")
    monkeypatch.setattr(mc, "write_prompt", lambda *a, **kw: Result(False, "replaced"))
    with pytest.raises(RpcError) as e:
        persona_changes.revert(app, x["change_id"])
    assert e.value.code == "conflict"
    assert app.ws.read("SOUL.md") == before
    assert not any(i["change_id"] == x["change_id"] and i.get("reverted_at") for i in persona_changes.load(app))


# ---------------------------------------------------------------- ⑥ 复核合并走状态机

def _rows(app, *ids):
    return [app.db.one("SELECT * FROM memory_claims WHERE claim_id=?", (i,)) for i in ids]


def _spy_transition(monkeypatch):
    seen, real = [], memory_source.transition

    def spy(db, claim_id, to, **kw):
        seen.append((claim_id, to, kw.get("via")))
        return real(db, claim_id, to, **kw)

    monkeypatch.setattr(memory_source, "transition", spy)
    return seen


def test_review_merge_goes_through_the_state_machine(app, monkeypatch):
    """memory_review 以前自己拼 UPDATE … SET status='superseded'（没有合法转移表、没有前态条件）：这里要求它走 transition(via="review")。"""
    add_claim(app, "c_keep", "用户在北京海淀上班", kind="fact", status="kept", conf=0.8, hyp=0, created=1000.0)
    add_claim(app, "c_drop", "用户的公司在北京海淀区", kind="fact", status="kept", conf=0.8, hyp=0, created=2000.0)
    keep, drop = _rows(app, "c_keep", "c_drop")
    seen = _spy_transition(monkeypatch)
    done = app.memory_review.apply([(keep, [drop])], [{"claim": 1, "other": "a", "relation": "same"}])
    assert done["merged"] == 1
    assert ("c_drop", "superseded", "review") in seen
    assert app.db.one("SELECT status FROM memory_claims WHERE claim_id='c_drop'")["status"] == "superseded"


def test_review_merge_does_not_rewrite_a_status_outside_the_legal_table(app, monkeypatch):
    """那条已经过期 / 丢弃：合并这条路径原来无条件 UPDATE，会把它改成 superseded（越过合法转移表）；
    现在 transition 不改，状态留原样（两边都检索不到，用户看到的是「过期」而不是「被取代」）。"""
    add_claim(app, "c_keep2", "用户在北京海淀上班", kind="fact", status="kept", conf=0.8, hyp=0, created=1000.0)
    add_claim(app, "c_old", "用户的公司在北京海淀区", kind="fact", status="kept", conf=0.8, hyp=0, created=2000.0)
    assert memory_source.transition(app.db, "c_old", "expired", via="test") == 1
    keep, old = _rows(app, "c_keep2", "c_old")
    _spy_transition(monkeypatch)
    app.memory_review.apply([(keep, [old])], [{"claim": 1, "other": "a", "relation": "same"}])
    assert app.db.one("SELECT status FROM memory_claims WHERE claim_id='c_old'")["status"] == "expired"
    # 对照：同一个入口在合法转移里照样改（kept → superseded 是有的），不是「什么都不做」
    add_claim(app, "c_drop2", "用户在北京海淀区上班", kind="fact", status="kept", conf=0.8, hyp=0, created=3000.0)
    keep, drop = _rows(app, "c_keep2", "c_drop2")
    app.memory_review.apply([(keep, [drop])], [{"claim": 1, "other": "a", "relation": "same"}])
    assert app.db.one("SELECT status FROM memory_claims WHERE claim_id='c_drop2'")["status"] == "superseded"
