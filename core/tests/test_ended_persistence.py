# 「已收尾（infeasible）的那一件不再原地重派」这一层要扛住 Core 重启（17 轮审计 P2）。
#
# 病灶（9M 之后仍在）：query_cache._ENDED 是纯内存态 —— 同一个 goal + 同一屏 + 同一屏签名 → 不重派，这条闸只活在一个进程里。
# Core 一重启它清空，同一个 goal 又被派一轮、白跑（真机上 Core 重启很常见）；接回任务（rerun_key 为空）时也一样。
# 现在这份账落盘在 store.db 的 phone_ended（屏号 / 屏签名只存 sha1），读回时「屏签名变了必须放行」的口径不变。
#
# 回包里区分「谁拦的」：query_cache.ended() 回来的 dict 带 suppressed_by（"memory" / "db"）与 restored（比的是不是
# 上个进程落盘的最后一屏）。phone.use 的 no_rerun 回包要把它透出去，还差 phone_use._ended_dup 里一行
# （"rerun_suppressed_by": str(hit.get("suppressed_by") or "memory")，见 phone_use.py:4110 那个 out = {**out, …}）——
# 那两行在 phone/phone_use.py 里，属另一工的文件，这一轮只把数据层备好、在下面钉住它。
#
# 用法：core/.venv/bin/python -m pytest tests/test_ended_persistence.py -q
from __future__ import annotations

import time
from pathlib import Path

import pytest

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext
from pam.phone import phone_use, query_cache
from pam.phone import session_state as nav
from pam.store.db import DB

SESSION = "s_persist"
GOAL = "把张三那条未读回掉"
PAGE = "chat/list"
LIST = [{"ref": "@e1", "label": "张三", "action": "tap", "next": "chat/thread"}]
DETAIL = [{"ref": "@e9", "label": "发送", "action": "tap"}]


@pytest.fixture
def db(app):
    """落盘用的库 = 这个 App 的 store.db。生产里 store() 自己顺着 phone_use._APP 找到它（见 nav.store）；
    测试里 phone_use._APP 被 conftest 置空，所以显式 bind，用例结束解绑（不给后面的用例留一份死库）。"""
    nav.bind_store(app.db)
    try:
        yield app.db
    finally:
        nav.bind_store(None)


@pytest.fixture
def restart(app):
    """模拟一次 Core 重启：内存全丢（模块级账 + 导航历史 + 在跑的任务表），库还是同一个数据目录里的那一份。
    新开一个 DB 实例 = 新连接（同一份 store.db），和真机重启后新进程打开旧库是同一个形状。"""
    made: list[DB] = []

    def go() -> DB:
        fresh = DB(app.db.path)
        made.append(fresh)
        nav.bind_store(fresh)
        query_cache._SESSIONS.clear()
        query_cache._ENDED.clear()
        query_cache._BLIND.clear()
        query_cache._DB_HITS.clear()
        nav._STATES.clear()
        phone_use.RUNS.clear()   # 任务表也在内存里：重启后那件 run 已经不在了
        return fresh

    try:
        yield go
    finally:
        nav.bind_store(None)
        for one in made:
            one.close()


def _observe(screen: str = PAGE, controls: list | None = None) -> str:
    """这一屏被看一眼（签名这才有），回这一屏的签名。"""
    nav.observe(SESSION, screen, controls=LIST if controls is None else controls)
    return nav.signature(SESSION, screen)


def _note(run_id: str = "prun_p1", *, key: str = "", screen: str = PAGE, signature: str = "", goal: str = GOAL) -> str:
    k = key or query_cache.key_of("phone.use", {"goal": goal})
    query_cache.note_end(SESSION, k, outcome="infeasible", screen=screen,
                         signature=signature or _observe(screen), run_id=run_id)
    return k


def _run(i: int = 1, *, goal: str = GOAL) -> phone_use.Run:
    """一次收成 infeasible 的 phone.use（照 test_nav_gate_fixes._run 的最小形状）。"""
    run = phone_use.Run(
        token="t_ended", run_id=f"prun_p{i}", node_id="phone-1", goal=goal,
        ctx=ToolContext(session_id=SESSION, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL),
        message_id=None, params={})
    phone_use.note_screen(run, app_name="消息", page=PAGE, controls=LIST)
    run.progress.append({"step": 1, "text": "点了张三", "page": PAGE})
    run.phase = phone_use.ENDED
    run.result = {"ok": False, "outcome": "infeasible", "message": "步数用尽", "engine": "s1", "steps": 2}
    return run


# ---------- 1. 同进程抑制（回归：内存那一条一个字都没改） ----------
def test_same_process_still_suppressed_by_memory(db):
    """原来的口径照旧：同一个键 + 同一屏 + 同一签名 → 回那一件的结局，suppressed_by 说的是「内存」。"""
    key = _note()
    hit = query_cache.ended(SESSION, key, screen=PAGE, signature=nav.signature(SESSION, PAGE))
    assert hit is not None
    assert hit["suppressed_by"] == "memory"
    assert hit["run_id"] == "prun_p1" and hit["outcome"] == "infeasible"
    assert query_cache.ended_stats(SESSION) == {"memory": 1, "db": 1, "blind": 0}


# ---------- 2. 模拟重启：新实例、新连接、同一个 data-dir，仍然抑制 ----------
def test_restart_still_suppressed_from_db(db, restart):
    """Core 重启（内存全丢、库还在）：同一个 goal 再派一次仍然不重派，suppressed_by 说的是「库」。
    重启后导航状态是空的（这一眼还没有屏事实），比的是上一个进程落盘的最后一屏。"""
    key = _note()
    restart()   # 进程"重启"
    assert query_cache._ENDED == {} and nav.current_screen(SESSION) == ""

    hit = query_cache.ended(SESSION, key, screen="", signature="")
    assert hit is not None, "重启后同一个 goal 又被放行了：这一层就没起作用"
    assert hit["suppressed_by"] == "db"
    assert hit["restored"] is True          # 比的是落盘的最后一屏，不是这一眼看到的
    assert hit["run_id"] == "prun_p1" and hit["outcome"] == "infeasible"


def test_after_restart_strict_match_uses_current_screen(db, restart):
    """重启后又看了同一屏（屏事实回来了）：还是从库里认出这一条，且是严格比对（restored=False）。"""
    key = _note()
    restart()
    sig = _observe()                        # 新进程里重新观察到同一屏（控件 / 角色一字未变）
    hit = query_cache.ended(SESSION, key, screen=PAGE, signature=sig)
    assert hit is not None and hit["suppressed_by"] == "db" and hit["restored"] is False


def test_restart_blind_only_once_then_released(db, restart):
    """重启后「还没有屏事实」时只拦一次：模型收到 no_rerun 还要派，就让它真跑（世界可能真变了）。"""
    key = _note()
    restart()
    assert query_cache.ended(SESSION, key, screen="", signature="") is not None
    assert query_cache.ended(SESSION, key, screen="", signature="") is None


def test_ended_dup_suppresses_after_restart(db, restart):
    """真闸那一层（phone_use._ended_dup）在重启后照样回 no_rerun：回的是那一件的结局，不是重新派一单。"""
    first = _run(1)
    phone_use._view_body(first)              # 这一屏被观察一次（签名有了）
    first.rerun_key = phone_use._rerun_key_of({"action": "run", "goal": GOAL})
    assert first.rerun_key
    phone_use._note_ended(first)
    a = {"action": "run", "goal": GOAL}
    assert phone_use._ended_dup(None, first.ctx, a) is not None   # 同进程：内存那条

    restart()                                 # 进程"重启"：内存那本账 + 任务表都没了
    assert phone_use._by_id(first.run_id) is None
    dup = phone_use._ended_dup(None, first.ctx, a)
    assert dup is not None, "重启后 _ended_dup 放行了：同一个 goal 会被重新派一轮"
    assert dup["no_rerun"] is True and dup["cached"] is True and dup["run_id"] == "prun_p1"
    assert dup["status"] == "finished"
    assert "phone.use reply" in dup["hint"]


# ---------- 3. 屏签名变了必须放行（沿用现口径） ----------
def test_signature_change_releases(db, restart):
    """这一屏刷新过 / 换了一页（屏签名变了）→ 放行：那是另一件事，不是原地重来。"""
    key = _note()
    assert query_cache.ended(SESSION, key, screen=PAGE, signature=_observe(PAGE, DETAIL)) is None

    restart()
    _observe(PAGE, DETAIL)                   # 重启后看到的是换过内容的同一屏
    assert query_cache.ended(SESSION, key, screen=PAGE, signature=nav.signature(SESSION, PAGE)) is None


def test_screen_change_releases(db, restart):
    """屏号变了（走进详情页）→ 放行（内存这条和库里那条都放行）。"""
    key = _note()
    assert query_cache.ended(SESSION, key, screen="chat/thread", signature=_observe("chat/thread", DETAIL)) is None
    restart()
    _observe("chat/thread", DETAIL)
    assert query_cache.ended(SESSION, key, screen="chat/thread", signature=nav.signature(SESSION, "chat/thread")) is None


# ---------- 4. TTL 过期 → 放行 ----------
def test_ttl_expiry_releases(db, monkeypatch):
    """TTL 到了就当没记过（默认 24h，可配）：拿旧事实挡新的一轮不是这条闸的本意。
    内存那份同一个口径（两处过期的时间必须一样，不然重启前拦住、重启后放行就说不通了）。"""
    key = _note()
    assert query_cache.ttl_hours() == 24.0
    assert query_cache.ended(SESSION, key, screen=PAGE, signature=nav.signature(SESSION, PAGE)) is not None
    monkeypatch.setenv("PAM_PHONE_ENDED_TTL_HOURS", "0")
    assert query_cache.ttl_hours() == 0.0
    time.sleep(0.002)                        # TTL 0 → 只要不是同一微秒就算过期
    assert query_cache.ended(SESSION, key, screen=PAGE, signature=nav.signature(SESSION, PAGE)) is None


def test_ttl_expiry_releases_from_db(db, restart, monkeypatch):
    """库里的那一条同样按 TTL 过期：Core 重启后隔了太久（默认 24h 之外）就不再拿它拦人。"""
    key = _note()
    restart()
    assert query_cache.ended(SESSION, key, screen="", signature="") is not None
    query_cache._BLIND.clear()               # 只测 TTL，不测「无屏事实只拦一次」那条
    monkeypatch.setenv("PAM_PHONE_ENDED_TTL_HOURS", "0")
    time.sleep(0.002)
    assert query_cache.ended(SESSION, key, screen="", signature="") is None


def test_ttl_configurable_by_policy_file(db, monkeypatch):
    """配置写坏 / 不写都回默认 24h；env 优先于 policy（和 budget 的两档上限同一个口径）。"""
    from pam.base import design

    monkeypatch.setenv("PAM_PHONE_ENDED_TTL_HOURS", "2.5")
    assert query_cache.ttl_hours() == 2.5
    monkeypatch.delenv("PAM_PHONE_ENDED_TTL_HOURS")
    monkeypatch.setattr(design, "policy", lambda name: {"phone.ended_ttl_hours": "48"} if name == "runs" else {})
    assert query_cache.ttl_hours() == 48.0
    monkeypatch.setattr(design, "policy", lambda name: {"phone.ended_ttl_hours": "坏字"} if name == "runs" else {})
    assert query_cache.ttl_hours() == 24.0


def test_expired_rows_pruned_on_next_write(db, monkeypatch):
    """过期的行在写库时顺手删掉（不让库里越攒越多）。"""
    _note("prun_old", key=query_cache.key_of("phone.use", {"goal": "旧的一件"}))
    monkeypatch.setattr(query_cache, "ttl_hours", lambda: 0.0)
    time.sleep(0.002)
    _note("prun_new", key=query_cache.key_of("phone.use", {"goal": "新的一件"}))
    rows = db.all(f"SELECT key, run_id FROM {query_cache.ENDED_TABLE}")
    assert [r["run_id"] for r in rows] == ["prun_new"]


# ---------- 5. 超过上限 → 先来先出、不崩 ----------
def test_over_cap_drops_oldest_first(db, restart, monkeypatch):
    """每个会话最多留 MAX_KEYS 条（和内存那份同一个数），超了先来先出：不崩、不涨。
    上限是**落盘**这一层的（内存那份有自己的 MAX_KEYS，进程内本来就只活一个会话），所以重启后再看。"""
    monkeypatch.setattr(query_cache, "ENDED_MAX", 3)
    keys = [query_cache.key_of("phone.use", {"goal": f"第{n}件"}) for n in range(5)]
    sig = _observe()
    for n, k in enumerate(keys):
        query_cache.note_end(SESSION, k, outcome="infeasible", screen=PAGE, signature=sig, run_id=f"prun_{n}")
    assert query_cache.ended_stats(SESSION)["db"] == 3
    assert query_cache._count_ended(SESSION) == 3
    kept = [r["key"] for r in db.all(f"SELECT key FROM {query_cache.ENDED_TABLE} ORDER BY at")]
    assert kept == keys[2:]                  # 最早的先出
    restart()
    assert query_cache.ended(SESSION, keys[0], screen="", signature="") is None    # 被挤掉的那条不再拦
    assert query_cache.ended(SESSION, keys[4], screen="", signature="") is not None


def test_global_cap_keeps_latest(db, monkeypatch):
    """全库上限（会话一多不能跟着无限涨）：按 at 先来先出，一次只删溢出的那几行。"""
    monkeypatch.setattr(query_cache, "ENDED_ROWS_MAX", 2)
    sig = _observe()
    for n, sid in enumerate(("s_a", "s_b", "s_c")):
        query_cache.note_end(sid, query_cache.key_of("phone.use", {"goal": f"第{n}件"}), outcome="infeasible",
                             screen=PAGE, signature=sig, run_id=f"prun_{n}")
    assert query_cache.ended_stats()["db"] == 2
    assert query_cache._count_ended("s_a") == 0 and query_cache._count_ended("s_c") == 1


# ---------- 6. rerun_key 为空 → 不写库（保持旧行为，不拿空键污染） ----------
def test_empty_rerun_key_never_reaches_db(db):
    """rerun_key 为空（接回的任务认不出原参数）→ 一个字节都不写库：空键进库就是把后面所有认不出的派单都堵死。"""
    sig = _observe()
    query_cache.note_end(SESSION, "", outcome="infeasible", screen=PAGE, signature=sig, run_id="prun_x")
    query_cache.note_end("", query_cache.key_of("phone.use", {"goal": GOAL}), outcome="infeasible",
                         screen=PAGE, signature=sig, run_id="prun_x")
    assert query_cache.ended_stats(SESSION)["db"] == 0
    assert query_cache._ENDED == {}


def test_note_ended_skips_db_when_key_missing(db):
    """真路径也守这一条：_note_ended 对 rerun_key 为空的派单直接返回（旧行为不变，库也没动）。"""
    run = _run(1)
    phone_use._view_body(run)
    run.rerun_key = ""
    phone_use._note_ended(run)
    assert query_cache.ended_stats(SESSION)["db"] == 0


def test_no_screen_facts_not_persisted(db):
    """屏号或签名读不到 → 不写库（判不出「是不是同一屏」，落盘就成了永久拦单）：内存照旧。"""
    query_cache.note_end(SESSION, query_cache.key_of("phone.use", {"goal": GOAL}), outcome="infeasible",
                         screen="", signature="", run_id="prun_x")
    assert query_cache.ended_stats(SESSION) == {"memory": 1, "db": 0, "blind": 0}


# ---------- 7. 清理：reset 只清对应的那一份 ----------
def test_reset_clears_session_rows_only(db):
    """reset(会话) 清这个会话的（内存 + 库里那几行），别人的不动；reset() 不传 = 全部清（换评测用例的钩子）。"""
    sig = _observe()
    for sid in (SESSION, "s_other"):
        query_cache.note_end(sid, query_cache.key_of("phone.use", {"goal": GOAL}), outcome="infeasible",
                             screen=PAGE, signature=sig, run_id="prun_1")
    assert query_cache._count_ended(SESSION) == 1 and query_cache._count_ended("s_other") == 1
    query_cache.reset(SESSION)
    assert query_cache._count_ended(SESSION) == 0 and query_cache._count_ended("s_other") == 1
    query_cache.reset()
    assert query_cache.ended_stats()["db"] == 0


def test_nav_reset_clears_last_screen(db):
    """phone_nav.reset() 清「最后看到的那一屏」（导航状态的一部分）；重启（不调 reset）不清它。"""
    _observe()
    assert nav.base_of(SESSION) is not None
    nav.reset(SESSION)
    assert nav.base_of(SESSION) is None


# ---------- 8. 隐私：库里不出现用户原文 ----------
def test_db_holds_hashes_only(db, app):
    """屏号、屏签名（签名里带这一屏的控件名）、goal 原文都只以哈希进库：库文件和 WAL 里搜不到原文。"""
    mark = "XJ9MARK"
    goal = f"把张三那条未读回掉{mark}"
    screen = f"张三的聊天{mark}"
    controls = [{"ref": "@e1", "label": f"张三{mark}", "action": "tap", "next": "chat/thread"}]
    sig = _observe(screen, controls)
    key = query_cache.key_of("phone.use", {"goal": goal})
    query_cache.note_end(SESSION, key, outcome="infeasible", screen=screen, signature=sig, run_id="prun_1")
    assert query_cache._count_ended(SESSION) == 1

    raw = Path(app.db.path).read_bytes()
    wal = Path(str(app.db.path) + "-wal")
    blob = raw + (wal.read_bytes() if wal.exists() else b"")
    assert mark.encode() not in blob, "库文件里出现了用户原文：这一层只该留哈希"
    assert screen.encode() not in blob
    # 存的确实是哈希，而且按键能读回来
    row = app.db.one(f"SELECT screen_h, sig_h FROM {query_cache.ENDED_TABLE} WHERE session_id=?", (SESSION,))
    assert row["screen_h"] == nav.digest(screen) and row["sig_h"] == nav.digest(sig)


# ---------- 9. 没有库的时候退化成内存态（行为与落盘前一致） ----------
def test_without_db_degrades_to_memory():
    """拿不到库（单测 / 装配不全 / 库没开）就只记内存：抑制照旧，一个字节都不落盘、也不炸。"""
    nav.bind_store(None)
    sig = _observe()
    key = query_cache.key_of("phone.use", {"goal": GOAL})
    query_cache.note_end(SESSION, key, outcome="infeasible", screen=PAGE, signature=sig, run_id="prun_1")
    hit = query_cache.ended(SESSION, key, screen=PAGE, signature=sig)
    assert hit is not None and hit["suppressed_by"] == "memory"
    assert query_cache.ended_stats(SESSION) == {"memory": 1, "db": 0, "blind": 0}


# ---------- 10. 导航最后一屏只在换屏时写一行 ----------
def test_last_screen_written_once_per_screen(db, app):
    """同一屏的重复一看不写库（写库只在换屏 / 这一屏刷新时发生一次）。"""
    for _ in range(3):
        _observe()
    rows = app.db.all(f"SELECT screen_h FROM {nav.SCREEN_TABLE} WHERE session_id=?", (SESSION,))
    assert len(rows) == 1
