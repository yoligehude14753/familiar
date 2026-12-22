# 交付物存在性闸的**计数口径**（CORE-063 / 207 的 063 那半）：
# 闸问的是「这一件事有没有新增能交付给他的东西」，旧实现用全库 COUNT(*)（artifacts 行数 / 研究整理目录里的文件数 /
# proactive_exits 行数）在「开工前 vs 现在」之间取差值——并发跑批时别的工单产出的东西会把差值顶起来，本工单一件没做也被放行
# （要交付的事静悄悄 cancelled / skipped，用户手上 0 文件 0 卡，正是 D21 要拦的那件事）。
# 现在默认只数**本工单**的产出：产物按归属（meta.work_id 指回它，或登记在它派出的会话里）、出口卡按 work_id、
# 工作区文件只认本工单产物指过去、现在真能打开的那些。灰度 [work] deliver_gate_scope（默认 true）；关掉 = 旧的全库差值口径。
# 跑：cd core && PYTHONPATH=src pytest tests/test_deliver_gate_scope.py -q
from __future__ import annotations

import json
import os
import time
from datetime import datetime

import pytest
from conftest import finish, step_of

from pam.initiative import proactive_settings as ps
from pam.initiative import proactive_triggers as pt
from pam.initiative import proactive_work as pw
from pam.store.db import now

# 与 test_proactive_deliver_gate.py 同一套夹具形状：交付类工单（触发 kind=material）+ make 交 no_change 的实况理由
SKIP_WHY = "研究结果本身就是一份 15 分钟录音的文字版框架，已经足够完整…不再另做一份重复的文件"
REPORT = "一句话结论：三段录音都转完了，逐页框架见下。\n正文……"
TRIGGER = {"kind": "material", "ref": "file:Downloads/发布会录音-01.m4a", "summary": "三段发布会录音转成了文字",
           "material": [{"ref": "file:Downloads/发布会录音-01.m4a", "title": "发布会录音", "excerpt": "……"}]}
BRIEF = {"ask": "把三段录音整理成一份八页框架，今天下午发给主办方对齐", "reason": "他说今天要发给主办方", "title": "发布会八页框架"}
OTHER_WID = "pwk_otherpar00001"  # 同时开工的另一张工单（并发的那个）
OTHER_FILE = "研究/整理/别的工单的研究.md"


def set_work_policy(app, **kv) -> None:
    """运行时覆盖 proactive.toml [work]（只写要改的键，其余按包内默认深合并）；mtime 往后挪，下一次取参数一定重读。"""
    f = app.cfg.data_dir / "design" / "policies" / "proactive.toml"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("[work]\n" + "".join(f"{k} = {json.dumps(v)}\n" for k, v in kv.items()))
    st = f.stat()
    os.utime(f, (st.st_atime, st.st_mtime + 5 + time.time() % 1))


@pytest.fixture(autouse=True)
def quiet_front(monkeypatch):
    """默认没有前台活动（测试里的建库消息不算）。"""
    monkeypatch.setattr(pw.ProactiveWork, "foreground", lambda self: False)


@pytest.fixture(autouse=True)
def daytime(monkeypatch):
    """出口卡要过通知节制，默认 23:00–08:00 的安静时段里先存着；这里固定成白天（并发的另一张工单也要真出卡）。"""
    monkeypatch.setattr("pam.initiative.quiet_hours.now_local",
                        lambda app: datetime.now(ps.tz(app)).replace(hour=15, minute=0, second=0, microsecond=0))


def claim(app, text="可能在准备发布会") -> str:
    cid = f"claim_{int(time.time() * 1e6) % 10**12:012d}"
    with app.db.write() as c:
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,status,created_at) VALUES(?,?,?,?,?,?)", (cid, "fact", text, "file", "kept", now()))
    return cid


def other_work_session(app, wid: str = OTHER_WID) -> str:
    """另一张工单派出的会话（context.proactive_work 指回它）：它产出的产物按会话归属算它的。"""
    return app.session_store.new_session("task", title="另一张工单", context={"proactive_work": wid})


def other_work_row(app, wid: str = OTHER_WID) -> None:
    """另一张工单真有一行、还在做：并发跑批时它是另一个任务里正在跑的工单（它自己上下文里的 IN_WORK 指回它）。"""
    with app.db.write() as c:
        c.execute("INSERT INTO proactive_work(work_id,trigger_id,kind,origin,topic,fp,claim_ids,brief,commitment,status,artifact_ids,"
                  "summary,error,attempts,created_at,updated_at,reason_code) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (wid, f"trg_{wid}", "material", "", "另一张工单", "", "[]", "{}", "normal", "running", "[]", "", "", 1, now(), now(), None))


def other_work_output(app) -> dict:
    """另一张工单同时在产：研究整理目录里一份文件 + 登记成龙产物 + 一张出口卡。返回三种计数各加了几。"""
    other_work_row(app)
    tok = pt.IN_WORK.set(OTHER_WID)  # 并发那张单的上下文：产物按「正在做的工单」挂到它身上，不挂到我们头上
    try:
        app.ws.write(OTHER_FILE, "# 别的工单的研究\n\n正文。\n")
        art = app.artifacts.register(OTHER_FILE, session_id=other_work_session(app), title="别的工单的研究")
    finally:
        pt.IN_WORK.reset(tok)
    card = app.proactive_exits.post(exit="done", seen="别的工单做完了", did="别的工单：做好了", button=("查看", "open"),
                                    work_id=OTHER_WID, topic="别的工单", kind="material")
    return {"artifact": art, "card": card}


async def run(app, trigger=TRIGGER, brief=BRIEF) -> dict:
    r = app.proactive_work.enqueue(trigger, [claim(app)], brief)
    await app.proactive_work.wait_idle()
    return app.proactive_work.get(r["work_id"])


def make_responder(app, seen: list[str], inject=None):
    """make 步骤按顺序回 no_change（每次记下拿到的提示词）；inject 在第一次 make 时执行（模拟「另一张工单同时在产」）。"""

    def r(messages, role, tools):
        if step_of(messages) == "proactive_work/make":
            seen.append(messages)
            if inject is not None and len(seen) == 1:
                inject(app)
            return finish(outcome="no_change", reason=SKIP_WHY)
        return REPORT

    return r


# ---------- ① 并发：另一张工单在产（文件 + 产物 + 出口卡），本工单空手 —— 闸必须仍然拦下 ----------
async def test_other_work_output_does_not_open_the_gate(app, fake_llm, monkeypatch):
    """旧实现（全库差值）在这里会误放行：别的工单刚写的文件 / 登记的产物 / 出的卡把三个计数都顶起来，
    「这一轮有新增」成立，本工单 no_change 就静悄悄 cancelled 收尾。按本工单口径数，闸照旧逼一次 make、逼不出按缺件收尾。"""
    set_work_policy(app, deliver_gate_material_fallback=False)  # 只验闸本身：兜底落盘关掉（那一步会把闸变成「落一份文件」）
    done_outputs: list[dict] = []
    r = make_responder(app, seen=[], inject=lambda a: done_outputs.append(other_work_output(a)))
    fake_llm.responder = r
    w = await run(app)
    assert done_outputs and done_outputs[0]["artifact"] and done_outputs[0]["card"], "另一张工单得真产出东西，否则这条用例测不到并发"
    assert app.db.one("SELECT COUNT(*) AS n FROM proactive_exits WHERE work_id=?", (OTHER_WID,))["n"] == 1
    assert app.ws.path(OTHER_FILE).is_file()
    # 本工单：一件自己的东西都没有 → 先被逼一次 make（两次调用），仍没有 → needs_user，不许 cancelled / skipped
    assert w["status"] == "failed" and w["reason_code"] == "needs_user", w
    assert w["artifact_ids"] == [] and w["error"].startswith("要交付的东西没做出来：缺")
    assert app.db.one("SELECT COUNT(*) AS n FROM proactive_work WHERE work_id=? AND reason_code='needs_user'", (w["work_id"],))["n"] == 1


async def test_other_work_output_opens_the_gate_when_scope_is_off(app, fake_llm):
    """灰度关掉 = 旧的全库差值口径（逐字节回到改之前）：同样的并发产出会误放行这张单——这条用例把它钉住，
    证明 deliver_gate_scope 才是判别那一处行为差异的键（不是为了证明旧口径对）。"""
    set_work_policy(app, deliver_gate_material_fallback=False, deliver_gate_scope=False)
    fake_llm.responder = make_responder(app, seen=[], inject=other_work_output)
    w = await run(app)
    assert w["status"] == "cancelled" and w["reason_code"] == "skipped", w  # 误放行：静悄悄收尾
    assert app.db.one("SELECT COUNT(*) AS n FROM proactive_exits WHERE kind='deliver_blocked'")["n"] == 0


# ---------- ② 本工单自己的产出照旧算数：认得出归属，闸不误拦 ----------
async def test_own_artifact_registered_in_its_session_still_counts(app, fake_llm):
    """归属认得出来就不拦：本工单派出的会话里登记的产物算「这一轮有东西」，闸放行（照旧 skipped，不逼 make、不报缺件）。"""
    set_work_policy(app, deliver_gate_material_fallback=False)
    box: dict = {}

    def inject(a) -> None:
        wid = a.db.one("SELECT work_id FROM proactive_work WHERE status='running'")["work_id"]
        # 本工单派出去的 worker 会话（和 _act / _check 建的那种一样：context.proactive_work 指回它）
        sid = a.session_store.new_session("task", title="本工单的 worker", context={"proactive_work": wid})
        box["wid"], box["sid"] = wid, sid
        a.ws.write("研究/整理/本工单的成果.md", "# 本工单的成果\n\n正文。\n")
        box["artifact"] = a.artifacts.register("研究/整理/本工单的成果.md", session_id=sid, title="本工单的成果")

    fake_llm.responder = make_responder(app, seen=[], inject=inject)
    w = await run(app)
    assert box and box["artifact"], "本工单得真在自己会话里登记一份产物，否则这条用例测不到归属"
    assert box["wid"] == w["work_id"]
    assert app.proactive_work._goods(w)["artifacts"] == 1 and app.proactive_work._goods(w)["files"] == 1
    assert w["status"] == "cancelled" and w["reason_code"] == "skipped"  # 有东西：闸放行，照旧「没做 / 不做」
    assert app.db.one("SELECT COUNT(*) AS n FROM proactive_exits WHERE kind='deliver_blocked'")["n"] == 0


# ---------- ③ 口径本身（不起工单，直接看 _goods / _new_goods 数的是谁的东西） ----------
def test_goods_counts_only_this_work_items_output(app):
    """_goods(w) 的两条归属判据与「别的工单不算」：别的工单的产物 / 卡 / 共享目录里的文件一条都不进本工单的计数。"""
    wid = "pwk_scopeown00001"
    own_sid = app.session_store.new_session("task", title="本工单", context={"proactive_work": wid})
    muts = other_work_output(app)  # 另一张工单：文件 + 会话里的产物 + 卡
    app.ws.write("研究/整理/本工单.md", "# 本工单\n")
    own = app.artifacts.register("研究/整理/本工单.md", session_id=own_sid, title="本工单的")
    app.artifacts.patch(own["artifact_id"], meta=json.dumps({"origin": "proactive_work", "work_id": wid}))
    mine = app.proactive_exits.post(exit="done", seen="本工单做完了", did="本工单：做好了", button=("查看", "open"),
                                    work_id=wid, topic="本工单", kind="material")
    goods = app.proactive_work._goods({"work_id": wid})
    assert goods == {"artifacts": 1, "files": 1, "cards": 1}, goods  # 别的工单的 1 产物 / 1 文件 / 1 卡全不算
    assert muts["artifact"]["artifact_id"] and mine["item_id"]
    assert app.db.one("SELECT work_id FROM proactive_exits WHERE item_id=?", (mine["item_id"],))["work_id"] == wid
    assert app.db.one("SELECT json_extract(artifact_ids,'$[0]') AS a FROM proactive_work WHERE work_id=?", (OTHER_WID,))["a"] == muts["artifact"]["artifact_id"]
    # 基线就是在开工前取的这一份：别的工单之后又产出，本工单的差值仍是 0（旧口径在这里会是 3 项都涨）
    base = dict(goods)
    other_file = "研究/整理/别的工单又一份.md"
    app.ws.write(other_file, "# 又一份\n")
    app.artifacts.register(other_file, session_id=other_work_session(app, "pwk_otherpar00002"), title="别的工单又一份")
    app.proactive_exits.post(exit="done", seen="别的工单又做完了", did="别的工单：又做好了", button=("查看", "open"),
                             work_id="pwk_otherpar00002", topic="别的工单二", kind="event")
    assert app.proactive_work._new_goods(base, {"work_id": wid}) is False
    # 本工单自己再产一份：差值才是 True（正例，免得太窄把自家产出也拦了）
    app.ws.write("研究/整理/本工单第二份.md", "# 第二份\n")
    more = app.artifacts.register("研究/整理/本工单第二份.md", session_id=own_sid, title="本工单的第二份")
    assert more["artifact_id"] and app.proactive_work._new_goods(base, {"work_id": wid}) is True
    # ③ 派单路径的第三条归属：派单时「正在做的工单」（IN_WORK）期间建的产物由 triggers 记进这张单的 artifact_ids，并集里也认
    third_wid = "pwk_scopeown00002"
    other_work_row(app, third_wid)  # 表里有这一行才记得上（真实的单都在表里）
    app.ws.write("研究/整理/派单路径.md", "# 派单\n")
    tok = pt.IN_WORK.set(third_wid)
    try:
        third = app.artifacts.register("研究/整理/派单路径.md", session_id=None, title="派单路径的产物")
    finally:
        pt.IN_WORK.reset(tok)
    assert app.db.one("SELECT json_extract(artifact_ids,'$[0]') AS a FROM proactive_work WHERE work_id=?", (third_wid,))["a"] == third["artifact_id"]
    assert app.proactive_work._goods({"work_id": third_wid}) == {"artifacts": 1, "files": 1, "cards": 0}


def test_goods_scope_off_falls_back_to_whole_db_counts(app):
    """灰度关掉：_goods() 回到旧口径（全库 artifacts / 研究整理目录文件 / 全部出口卡），且不认 w。"""
    set_work_policy(app, deliver_gate_scope=False)
    app.ws.write("研究/整理/别人的.md", "# 别人的\n")
    app.artifacts.register("研究/整理/别人的.md", session_id=other_work_session(app), title="别人的")
    app.proactive_exits.post(exit="done", seen="别人做完了", did="别人：做好了", button=("查看", "open"),
                             work_id=OTHER_WID, topic="别人", kind="material")
    goods = app.proactive_work._goods({"work_id": "pwk_neverran00001"})
    assert goods == {"artifacts": 1, "files": 1, "cards": 1}, goods
    # 别人的东西顶起来的差值，在旧口径下就是「这一轮有新增」——CORE-063 说的误放行
    assert app.proactive_work._new_goods({"artifacts": 0, "files": 0, "cards": 0}, {"work_id": "pwk_neverran00001"}) is True
