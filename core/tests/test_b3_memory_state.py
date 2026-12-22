# 块 3（记忆受控状态机与全写入面统一通道）：把审计反例 C3-03 / C3-04 / C3-06 / C3-07 / C3-08 / C3-09 / C3-10 / C3-11 钉成回归。
# 覆盖：
#   ① 撤回 / 忘掉是终点：更晚的写入不得把它翻回活跃态（只有 restore() 能）；
#   ② 取代链 A←B←C：撤回中间那跳之后，同一事实至多一条活跃（以前 A 被翻回来，跟 C 同时有效）；
#   ③ 整理是单事务：claims + memory_items 处置态 + memory.watermark 同成同败（中途炸掉一个都不留）；
#   ④ memory_items 的处置态是明确枚举，被 judge / 密钥丢掉的条目不再是「已整理」的谎话，也不再进整理窗口；
#   ⑤ 注入 prompt 的记忆面（alignment 的相处总结 / 梦）统一经 PromptSurface 通道，构造的密钥被拦、整份不落盘；
#   ⑥ 记忆页「改一条」保留整条依据链（basis / evidence / turn_ref）；
#   ⑦ 查重不再只有最近 300 条：第 301 条相同的记忆照样被认出并强化。
# 全部假模型 / 直接构造数据，不连网络。跑：cd core && .venv/bin/python -m pytest tests/test_b3_memory_state.py
from __future__ import annotations

from datetime import datetime

import pytest
from test_memory_infer import add_claim, add_item, mem_responder

from pam.entry.rpc import Rpc
from pam.mem import forget_block, forget_run
from pam.mem import memory_commit as mc
from pam.mem import memory_source
from pam.mem.memory import ITEM_STATES, ensure_sections
from pam.mem.memory_guard import SURFACES_BY_ID
from pam.store.db import dumps
from pam.store.workspace import ALIGNMENT_SYNTHESIS

STRIPE = "sk_live_51H8xYzAbCdEfGhIjKlMnOp"  # 构造样本，不是真 key
KEYS = ("posture", "boundaries", "moves", "shifts")


def st(app, cid: str) -> str:
    return app.db.one("SELECT status FROM memory_claims WHERE claim_id=?", (cid,))["status"]


def row(app, cid: str) -> dict:
    return app.db.one("SELECT * FROM memory_claims WHERE claim_id=?", (cid,))


def mem_md(app) -> None:
    app.ws.write("MEMORY.md", ensure_sections("# MEMORY\n", "zh"))


# ---------- ① 撤回 / 忘掉是终点 ----------
def test_state_machine_is_the_single_entry_and_terminal_states_are_one_way(app):
    """状态集合与合法转移只在一张表里；撤回之后任何普通路径（含 set_status / set_claim(status=…)）都改不回活跃态，
    只有 restore() 能。这条钉的是 C3-03 的「无前置条件 UPDATE 把 retracted 翻回 accepted + explicit=1」。"""
    assert set(memory_source.LEGAL_TRANSITIONS) == set(memory_source.STATUSES)
    add_claim(app, "clm_t", "他不吃香菜", kind="preference", status="accepted", explicit=1)
    assert memory_source.retract(app, ["clm_t"], "test") == 1 and st(app, "clm_t") == "retracted"
    for to in ("pending", "accepted", "queued", "retry", "stuck", "kept", "demoted"):
        assert memory_source.transition(app.db, "clm_t", to) == 0, to
        assert memory_source.set_status(app.db, "clm_t", to) == 0, to
        assert memory_source.set_claim(app.db, "clm_t", status=to) == 0, to
    assert st(app, "clm_t") == "retracted"
    # 终点之内可以继续往「忘掉」走（回忆删干净），但反方向没有
    assert memory_source.transition(app.db, "clm_t", "forgotten") == 1
    assert memory_source.transition(app.db, "clm_t", "accepted") == 0
    with pytest.raises(KeyError):  # 忘掉的不在「已撤回」里，恢复入口不收
        memory_source.restore(app, "clm_t")


async def test_later_note_cannot_revive_a_retracted_row(app, monkeypatch):
    """C3-03 的竞态原样重放：note() 在 await nearest() 之前看到这条还是 pending，await 期间他在记忆页撤回了。
    修复前那条 UPDATE 没有状态前置条件，于是 retracted 被改回 accepted、explicit 被置 1（撤回等于没撤，而且再也撤不掉）。"""
    mem_md(app)
    add_claim(app, "clm_x", "他不吃香菜", kind="preference", status="accepted", explicit=0)
    stale = {**row(app, "clm_x"), "status": "pending"}  # await 之前手里的快照
    assert memory_source.retract(app, ["clm_x"], "user_retracted") == 1

    async def fake_nearest(text, target=None, kinds=None):
        return stale, 0.99

    monkeypatch.setattr(app.memory, "nearest", fake_nearest)
    res = await app.memory.note("他不吃香菜", kind="preference", quote="我不吃香菜", explicit=True)
    got = row(app, "clm_x")
    assert (got["status"], got["explicit"]) == ("retracted", 0)  # 那行没被翻回来、也没被偷偷标成「他明说要记的」
    assert res["note_status"] == "stored"  # 他这次说的照记（新的一条），只是不动被撤回的那条
    assert sum(1 for r in app.db.all("SELECT status FROM memory_claims") if r["status"] in ("accepted", "queued")) == 1


# ---------- ② 取代链不变量 ----------
def test_retracting_the_middle_of_a_three_hop_chain_leaves_one_active(app):
    """A←B←C（B 取代 A，C 取代 B）撤回 B：修复前把 A 从 superseded 翻回活跃，A 与 C 同一条事实两条有效（C3-04）。
    现在只在前驱「之后任何一跳都没有有效记忆」时才翻回来——C 还压着 A，所以 A 不动。"""
    for cid, text, sup in (("clm_a", "他住在上海", None), ("clm_b", "他搬到杭州了", "clm_a"), ("clm_c", "他又搬回上海了", "clm_b")):
        add_claim(app, cid, text, status="accepted", explicit=1)
        with app.db.write() as c:
            c.execute("UPDATE memory_claims SET supersedes_claim_id=? WHERE claim_id=?", (sup, cid))
    with app.db.write() as c:
        c.execute("UPDATE memory_claims SET status='superseded' WHERE claim_id IN ('clm_a','clm_b')")
    assert memory_source.retract(app, ["clm_b"], "fabricated") == 1
    active = [r["claim_id"] for r in app.db.all("SELECT claim_id FROM memory_claims WHERE status IN ('pending','accepted','queued','retry','stuck','kept','demoted')")]
    assert active == ["clm_c"] and st(app, "clm_a") == "superseded" and st(app, "clm_b") == "retracted"
    # 把 C 也撤掉：前驱（B）本身是撤回态、不是「被取代」，没有翻回来的路径；A 也保持 superseded——
    # 撤链时宁可少翻（旧事实继续压着），也不做连环复活（复活只会让已作废的说法重新参与检索）
    assert memory_source.retract(app, ["clm_c"], "fabricated") == 1
    assert (st(app, "clm_a"), st(app, "clm_c")) == ("superseded", "retracted")


def test_restore_keeps_the_layer_consistent_with_the_file(app):
    """C3-10：撤回再恢复不是无损往返——kept 的含义是「文件里有这一行」，撤回时那行删了，恢复后不能还自称 kept。
    文件里那行还在（那次没删成）就照原样回 kept。"""
    mem_md(app)
    add_claim(app, "clm_k", "他喜欢喝美式", kind="preference", status="kept", explicit=1)
    with app.db.write() as c:
        c.execute("UPDATE memory_claims SET merged_at=1.0 WHERE claim_id='clm_k'")
    memory_source.retract(app, ["clm_k"], "test")  # 文件里那行跟着删掉
    got = memory_source.restore(app, "clm_k")
    assert got == {"claim_id": "clm_k", "status": "queued", "in_file": False}
    assert row(app, "clm_k")["merged_at"] is None  # 「待并入」与「曾并入」不能同时真：下一轮整理重新并一次
    # 文件里那行还在的另一条：恢复回 kept，不重复并入
    add_claim(app, "clm_k2", "他喜欢喝手冲", kind="preference", status="kept", explicit=1)
    memory_source.retract(app, ["clm_k2"], "test")
    app.ws.write("MEMORY.md", ensure_sections("# MEMORY\n", "zh").replace("## 偏好\n", "## 偏好\n- 他喜欢喝手冲\n"))
    got2 = memory_source.restore(app, "clm_k2")
    assert got2["status"] == "kept" and got2["in_file"] is True and st(app, "clm_k2") == "kept"


# ---------- ③ 整理单事务 ----------
async def test_consolidate_commits_claims_items_and_watermark_together(app, fake_llm, monkeypatch):
    """C3-07：claims 在一个事务、水位在事务外另写一次——中间死掉，下一轮把同一段对话再整理一遍（claims 没有唯一键）。
    现在 claims + 条目处置态 + watermark 在同一个 db.write() 里：中途炸掉一个都不留，重放也只记一次。"""
    iid = add_item(app, "下载目录里有一份文件，标题是「在看一款折叠自行车」")

    def material(m):
        return [{"kind": "fact", "text": "他在看一款折叠自行车", "source": "n1", "quote": "在看一款折叠自行车", "topic": "折叠自行车"}]

    fake_llm.responder, _ = mem_responder(material=material)
    wm_before = app.db.kv_get("memory.watermark")
    real = type(app.memory)._write_item_states
    calls = {"n": 0}

    def boom(self, cx, items, disp):
        calls["n"] += 1
        if calls["n"] == 1:  # 事务最末尾炸：claims 已经 INSERT、水位也写了，同一个事务必须一起回滚
            raise RuntimeError("boom")
        return real(self, cx, items, disp)

    monkeypatch.setattr(type(app.memory), "_write_item_states", boom)
    with pytest.raises(RuntimeError):
        await app.memory.consolidate()
    assert app.db.all("SELECT claim_id FROM memory_claims") == [], "claims 跟着回滚"
    assert app.db.kv_get("memory.watermark") == wm_before, "水位没推进 = 下一轮会重放这段窗口"
    assert app.db.one("SELECT consolidation_state FROM memory_items WHERE item_id=?", (iid,))["consolidation_state"] == "pending"

    await app.memory.consolidate()  # 重放：正常一轮，claim 只落一条
    rows = app.db.all("SELECT text, source_ref FROM memory_claims")
    assert [r["text"] for r in rows] == ["他在看一款折叠自行车"]
    assert rows[0]["source_ref"] in (iid, "obs_1")  # 抽出自哪个条目（观测量 / 条目 id）
    assert app.db.kv_get("memory.watermark") not in (None, wm_before)


# ---------- ④ memory_items 的显式处置态 ----------
async def test_items_dropped_by_judge_or_secret_get_an_explicit_state(app, fake_llm):
    """C3-06：整理一轮之后整批 consolidated=1。被 judge 丢掉、被密钥兜底拦下、没原话可用的条目一条 claim 都没落地，
    却都标成「已整理」，而窗口只读 consolidated=0——那些事实从此静默消失。现在每条都有明确处置态，窗口只取 pending。"""
    good = add_item(app, "下载目录里有一份文件，标题是「在看一款折叠自行车」")
    judged = add_item(app, "下载目录里有一份文件，标题是「在看去青岛的机票」")
    secret = add_item(app, f"下载目录里有一份文件，标题是「记一下 {STRIPE}」")

    def material(m):
        assert "[n1 file:fs" in m[0]["content"]
        claims = []
        for n, q in (("n1", "在看一款折叠自行车"), ("n2", "在看去青岛的机票"), ("n3", f"记一下 {STRIPE}")):
            claims.append({"kind": "fact", "text": f"他{q}", "source": n, "quote": q, "topic": q})
        return claims

    fake_llm.responder, _ = mem_responder(material=material, verify_drop={1})  # 序号 1（去青岛的机票）被 judge 丢掉
    await app.memory.consolidate()
    got = {r["item_id"]: r for r in app.db.all("SELECT item_id, consolidation_state, consolidated FROM memory_items")}
    assert got[good]["consolidation_state"] == "extracted" and got[good]["consolidated"] == 1
    assert got[judged]["consolidation_state"] == "dropped_judge" and got[judged]["consolidated"] == 1
    assert got[secret]["consolidation_state"] == "blocked_secret" and got[secret]["consolidated"] == 1
    assert all(r["consolidation_state"] in ITEM_STATES for r in got.values())
    # 处置过的不再进整理（以前丢掉的条目靠 consolidated=1 挡住，但那句「已整理」是谎话；现在按处置态挡）
    assert app.memory.window()[1] == []
    assert app.db.one("SELECT count(*) AS n FROM memory_items WHERE consolidation_state='pending'")["n"] == 0
    texts = [r["text"] for r in app.db.all("SELECT text FROM memory_claims")]
    assert texts == ["他在看一款折叠自行车"]  # 只有真的落地的才是 extracted，被丢的一条 claim 都没有


# ---------- ⑤ PromptSurface：alignment 写入过 secret_sweep ----------
def test_prompt_surfaces_are_registered(app):
    for sid in ("memory.prompt.soul", "memory.prompt.identity", "memory.prompt.alignment", "memory.prompt.portrait", "memory.prompt.dreams"):
        assert SURFACES_BY_ID[sid].guard == "deny"
    assert mc.prompt_surface("SOUL.md") == "memory.prompt.soul" and mc.prompt_surface(ALIGNMENT_SYNTHESIS) == "memory.prompt.alignment"
    assert mc.prompt_surface("dreams/2026-12-07.md") == "memory.prompt.dreams" and mc.prompt_surface("memory/people/x.md") is None


def test_alignment_prompt_writes_are_intercepted_by_the_secret_sweep(app):
    """C3-11：alignment 的相处总结每轮注入主聊天，修复前直接 ws.write，一道密钥判定都没过——模型把聊天里的 key 抄进总结，
    它就以「不是记忆、但每轮都在上下文里」的身份长期存在。现在这些面统一走 PromptSurface 通道，命中的整份不写。"""
    al = app.alignment
    day = datetime.now(al.app.tasks.tz).strftime("%Y-%m-%d")
    clean = {"sections": {k: [] for k in KEYS}, "dream": f"今晚的梦：他把一把密钥 {STRIPE} 放在桌上"}
    written = al._persist(clean, [], {}, 1.0, "run_clean", {})
    assert ALIGNMENT_SYNTHESIS in written  # 总结本身没有命中：照写
    assert not app.ws.path(f"dreams/{day}.md").exists(), "dream 里有构造的密钥：整份不落盘"
    before = app.ws.read(ALIGNMENT_SYNTHESIS)
    dirty = {"sections": {**{k: [] for k in KEYS}, "posture": [{"text": f"他给过一把 key {STRIPE}", "evidence": ["msg:1"]}]}, "dream": ""}
    al._persist(dirty, [], {}, 2.0, "run_dirty", {})
    assert app.ws.read(ALIGNMENT_SYNTHESIS) == before, "总结里有构造的密钥：整份不写，旧的那份留着"
    # 通道本身：守卫拒绝 → secret_rejected，文件一个字节都没动
    res = mc.write_prompt(app, "SOUL.md", f"# SOUL\n- 他常用 {STRIPE}\n", why="test soul")
    assert (res.ok, res.outcome) == (False, "secret_rejected") and app.ws.read("SOUL.md").find(STRIPE) < 0


# ---------- ⑥ 记忆页改一条保留依据链 ----------
async def test_claim_update_keeps_basis_evidence_and_turn_ref(app):
    """C3-09：改一条时抄旧条只抄了 source / quote 这类，basis / evidence / turn_ref 三列丢掉——
    他改过的记忆从此失去「工具确认过」与截图出处。现在新条整条继承依据链。"""
    add_claim(app, "clm_e", "他搬到杭州了", kind="fact", status="kept", origin="file:fs", topic="居住地")
    with app.db.write() as c:
        c.execute("UPDATE memory_claims SET basis='tool', evidence=?, turn_ref='msg_t' WHERE claim_id='clm_e'",
                  (dumps([{"kind": "tool", "tool": "web_search", "message_id": "msg_t"}]),))
    old = row(app, "clm_e")
    out = await Rpc(app, background=lambda c: None).call("memory.claims.update", {"claim_id": "clm_e", "text": "他搬到杭州西湖区了"}, None)
    new = row(app, out["claim_id"])
    assert new["claim_id"] != "clm_e" and new["supersedes_claim_id"] == "clm_e" and st(app, "clm_e") == "superseded"
    assert (new["basis"], new["turn_ref"]) == ("tool", "msg_t")
    assert "web_search" in (new["evidence"] or "")
    assert new["source"] == old["source"] and new["quote"] == old["quote"] and new["topic"] == "居住地"


async def test_whole_page_save_records_a_real_source(app):
    """C3-08：记忆页「整份编辑保存」新加的一行原来没有任何来源字段（出处 None：None，按轮撤回也收不到它）。
    现在走统一的 ClaimRecord：来源是那份文件本身、依据是他亲手写的、证据指向文件和时间。"""
    app.ws.write("MEMORY.md", ensure_sections("# MEMORY\n", "zh"))
    rpc = Rpc(app, background=lambda c: None)
    snap = await rpc.call("memory.files.get", {"name": "MEMORY"}, None)
    text = snap["content"].replace("## 长期事实\n", "## 长期事实\n- 他搬到杭州了\n")
    await rpc.call("memory.files.put", {"name": "MEMORY", "content": text, "base_hash": snap["hash"]}, None)
    new = app.db.one("SELECT * FROM memory_claims WHERE text='他搬到杭州了'")
    assert new and new["source_ref"] == "file:MEMORY.md" and new["source"].startswith("MEMORY.md ")
    assert new["basis"] == "user" and "memory_page" in (new["evidence"] or "")


# ---------- ⑦ 查重不再只有最近 300 条 ----------
async def test_the_301st_identical_memory_is_still_deduped(app):
    """C3-05：nearest() 原来 dedup.scan(300) 硬截断又按 target 过滤：跟最近 300 条比，更早的同一条记忆看不见。
    现在对全部有效记忆求最大值（target 不参与过滤）；第 301 条相同的记忆照样被认出并强化，不新增一行。"""
    add_claim(app, "clm_old", "他养了一只叫团子的橘猫", kind="fact", status="kept", origin="user_said", explicit=1, created=1.0)
    for i in range(300):  # 300 条更新的、不相关的记忆把它挤到窗口外
        add_claim(app, f"clm_{i:03d}", f"他有一条备忘内容第{i:03d}号", kind="fact", status="kept", origin="user_said", created=100.0 + i)
    same, sim = await app.memory.nearest("他养了一只叫团子的橘猫")
    assert same is not None and same["claim_id"] == "clm_old" and sim >= 0.88
    mem_md(app)
    res = await app.memory.note("他养了一只叫团子的橘猫", kind="fact", explicit=True)
    assert res["reason_code"] == "reinforced" and res["claim_id"] == "clm_old"
    assert app.db.one("SELECT count(*) AS n FROM memory_claims")["n"] == 301
    # 跨 target：同一件事写在 user 那侧，memory 这侧再写一次也算同一条
    add_claim(app, "clm_u", "他希望被叫小林", kind="fact", status="kept", origin="user_said", explicit=1, created=500.0)
    with app.db.write() as c:
        c.execute("UPDATE memory_claims SET target='user' WHERE claim_id='clm_u'")
    same2, sim2 = await app.memory.nearest("他希望被叫小林", "memory")
    assert same2["claim_id"] == "clm_u" and sim2 >= 0.88


# ---------- ⑧ 裸 search 也过读侧围栏（块 4 墓碑 / 禁用表，跨块缺口） ----------
def test_bare_search_respects_the_forget_fence_and_tombstones(app):
    """`Memory.search()` 直读 FTS，修复前只有 `search_many`（工具入口）在出口过围栏：
    遗忘之后（尤其文件清理没跑完、或重建索引用旧源又写回来的那种），记忆页 / CLI / 内部调用走裸 search 仍能把它检索出来。
    现在裸 search 与 search_many 读同一份口径：禁用表 + 墓碑说法 + 按编号的 claim 墓碑，命中整条不带（数据一行不删）。"""
    day = app.memory.today()
    # 围栏的粒度是「检索命中的那一条」（文件按节切块）：三条不相干的事分放在三节，才好验证「只挡命中的、别的照常」
    page = ensure_sections("# MEMORY\n", "zh")
    page = page.replace("## 近况\n", "## 近况\n- 这周在杭州出差\n")
    page = page.replace("## 长期事实\n", "## 长期事实\n- 他的猫叫团子\n")
    page = page.replace("## 进行中\n", "## 进行中\n- 周末去学了潜水证\n")
    app.ws.write("MEMORY.md", page)
    app.ws.write(f"memory/{day}.md", f"# {day}\n- 团子今天打疫苗\n")
    add_claim(app, "clm_pot", "他周末去考潜水证", kind="event", status="kept", origin="user_said", explicit=1)
    app.memory.reindex()
    assert app.memory.search("团子") and app.memory.search("潜水证")  # 围栏之前：都检索得到

    # ① 禁用表（他在记忆页说过别再记这件事）：文件那几行还在、索引也还在，出口不放过
    with app.db.write() as c:
        forget_block.add(c, ["团子"], label="猫的事")
    app.memory.reindex()  # 重建索引也算：围栏在出口，不靠「删干净了」
    assert app.memory.search("团子") == []
    assert app.memory.search("出差"), "围栏只管命中的那几条，别的照常检索"

    # ② 墓碑说法（删过一次的说法）：重建索引 / 旧备份把行带回来也挡
    with app.db.write() as c:
        forget_run.ready(app.db)
        forget_run.tombstone(c, terms=["潜水证"])
    assert app.memory.search("潜水证") == []

    # ③ 按编号的 claim 墓碑：行还在、状态还是有效（换库 / 恢复旧备份带回来的形态），只看 status 挡不住
    assert any(h["ref"] == "clm_pot" for h in app.memory.search("潜水证")) is False  # 先被 ② 的说法挡住
    with app.db.write() as c:
        forget_run.tombstone(c, claims=["clm_pot"])
    assert [h for h in app.memory.search("潜水") if h["ref"] == "clm_pot"] == []
