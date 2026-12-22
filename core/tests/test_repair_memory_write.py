# 记忆写回的短提交段（pam.mem.memory_commit）：所有真实写者（整理写回、用户保存、人物页 / 画像 sidecar）在同一段里
# 核版本与用户代数并写完；后台直写与「hash 后 await 再整份覆写」的旧路径已删。
# 反例按 repair-memory-write.json 的 acceptance：后台快照取好后用户整份保存 / 遗忘，再恢复后台提交，后台必须拒绝且不上副作用。
from __future__ import annotations

import inspect
import threading
import time

import pytest

from conftest import finish, step_of
from test_memory_infer import rpc

from pam.mem import memory_commit as mc
from pam.mem.memory import OPEN

MD = "# MEMORY\n\n## 近况\n\n## 偏好\n\n## 长期事实\n- 住在上海\n\n## 进行中\n\n## 边界\n"


def add(app, cid, text, *, status="accepted", kind="fact", origin="chat", explicit=0, target="memory") -> None:
    t = time.time()
    with app.db.write() as c:
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,created_at,target,origin,confidence,hypothesis,explicit,first_seen)"
                  " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", (cid, kind, text, "x", "", status, t, target, origin, 0.8, 0, explicit, t))


def status(app, cid) -> str:
    return app.db.one("SELECT status FROM memory_claims WHERE claim_id=?", (cid,))["status"]


JOURNAL = lambda app: app.cfg.data_dir / mc.JOURNAL_DIR  # noqa: E731


# ---------- 正常路径：合法能力照旧 ----------
async def test_user_save_and_claim_derivation_are_one_commit(app, monkeypatch):
    """整份保存：文件写和 claim 派生在同一个提交段、同一个事务里；没有任何一次落盘发生在段外。"""
    app.ws.write("MEMORY.md", MD)
    add(app, "c1", "住在上海", status="kept")
    inside: list[tuple[str, bool]] = []
    real = app.ws.write

    def spy(rel, text, commit_msg=None):
        inside.append((rel, mc.in_section()))
        return real(rel, text, commit_msg)

    monkeypatch.setattr(app.ws, "write", spy)
    await rpc(app).call("memory.files.put", {"name": "MEMORY", "content": MD + "- 养了一只猫\n"}, None)
    assert inside and all(ok for _, ok in inside), inside  # 段外的直接写 = 0
    assert "养了一只猫" in app.ws.read("MEMORY.md")
    assert app.db.one("SELECT COUNT(*) AS n FROM memory_claims WHERE text='养了一只猫'")["n"] == 1  # 条目跟着文件走


async def test_force_overwrite_without_base_hash_is_still_accepted(app):
    """明确的强制覆盖（不带 base_hash）照旧接受：不为了让竞态过不去把这条产品意图删掉。"""
    app.ws.write("MEMORY.md", MD + "- 别人刚写的一行\n")
    await rpc(app).call("memory.files.put", {"name": "MEMORY", "content": MD + "- 我要的版本\n"}, None)
    txt = app.ws.read("MEMORY.md")
    assert "我要的版本" in txt and "别人刚写的一行" not in txt


async def test_line_delete_and_mute_go_through_the_same_section(app, monkeypatch):
    app.ws.write("MEMORY.md", MD + "- 不吃香菜\n- 在准备跳槽\n")
    add(app, "c1", "不吃香菜", status="kept")
    add(app, "c2", "在准备跳槽", kind="event", status="kept")
    inside: list[bool] = []
    real = app.ws.write

    def spy(rel, text, commit_msg=None):
        inside.append(mc.in_section())
        return real(rel, text, commit_msg)

    monkeypatch.setattr(app.ws, "write", spy)
    await rpc(app).call("memory.forget", {"file": "MEMORY", "line": 8, "text": "不吃香菜"}, None)
    assert "不吃香菜" not in app.ws.read("MEMORY.md")
    await rpc(app).call("memory.claims.mute", {"claim_id": "c2"}, None)
    assert status(app, "c2") == "superseded"
    assert inside and all(inside), inside


# ---------- 反例：后台按旧快照写回 ----------
async def test_background_result_is_refused_after_user_full_save(app):
    """后台取好快照和用户代数，用户整份保存之后再来提交：整笔作废，用户内容一字不丢，零副作用。"""
    app.ws.write("MEMORY.md", MD)
    h = mc.text_hash(app.ws.read("MEMORY.md"))
    await rpc(app).call("memory.files.put", {"name": "MEMORY", "content": MD + "- 用户刚写进去的\n"}, None)
    # 后台手里的这一笔：基于旧快照（base hash 就是它的版本号）
    res = mc.commit(app, mc.Change(why="reconcile", files=[mc.FileIntent("MEMORY.md", after=MD + "- 后台想插的\n", expect_hash=h)]))
    assert not res.ok and res.outcome == "snapshot_changed"
    txt = app.ws.read("MEMORY.md")
    assert "用户刚写进去的" in txt and "后台想插的" not in txt


async def test_background_result_is_refused_when_only_a_claim_changed(app):
    """只删 claim、目标文件一个字没变：后台结果同样作废（只看文件 hash 会放过这一笔）。"""
    app.ws.write("MEMORY.md", MD)
    add(app, "c1", "用户在北京上班", status="accepted")
    h = mc.text_hash(app.ws.read("MEMORY.md"))
    await rpc(app).call("memory.forget", {"claim_id": "c1"}, None)
    res = mc.commit(app, mc.Change(why="reconcile", files=[mc.FileIntent("MEMORY.md", after=MD + "- 北京上班\n", expect_hash=h)],
                                   claims={"c1": OPEN}))
    assert not res.ok and res.outcome == "claim_changed"
    assert "北京上班" not in app.ws.read("MEMORY.md") and status(app, "c1") == "forgotten"


async def test_reconcile_drops_its_whole_snapshot_when_the_user_saves_meanwhile(app, fake_llm):
    """真实整理路径：快照取好、模型跑完，用户在中间整份保存 → 提交段里 hash / 代数都不成立，整笔作废。"""
    app.ws.write("MEMORY.md", MD)
    add(app, "q1", "用户养了一只猫")
    edits = [{"op": "insert_after", "line": 4, "text": "- 用户养了一只猫"}]

    async def hook(m):
        if step_of(m) == "memory/review":
            await rpc(app).call("memory.files.put", {"name": "MEMORY", "content": MD + "- 用户自己写的猫\n"}, None)

    def r(m, role, t):
        s = step_of(m)
        if s == "memory/reconcile":
            return finish(edits=edits)
        if s == "memory/review":
            return finish(reviews=[{"index": 0, "approve": True}])
        return finish(outcome="no_change")

    fake_llm.hook, fake_llm.responder = hook, r
    res = await app.memory.consolidate()
    assert res["outcome"] == "snapshot_changed"
    txt = app.ws.read("MEMORY.md")
    assert "用户自己写的猫" in txt and "用户养了一只猫" not in txt


async def test_reconcile_no_longer_writes_back_from_a_stale_snapshot():
    """旧形态（hash 核过 → await 记版本 → 按旧快照整份写）已从整理里删掉，写回只剩提交段一处。"""
    src = inspect.getsource(__import__("pam.mem.memory", fromlist=["Memory"]).Memory._reconcile)
    assert "aflush" not in src
    assert "ws.write(rel" not in src
    assert "mc.acommit" in src


# ---------- 一段之内不许穿插 ----------
def test_a_second_writer_cannot_enter_the_section(app):
    """段内起的第二个写者（用户保存在另一条线程）必须等这一段做完才进得来：不存在「核对完、还没写完」的窗口。"""
    order: list[str] = []
    started, done = threading.Event(), threading.Event()

    def other():
        started.set()
        mc.commit(app, mc.Change(why="other writer", files=[mc.FileIntent("memory/other.md", after="x\n")]))
        order.append("other")
        done.set()

    def derive(cx, section):
        threading.Thread(target=other, daemon=True).start()
        assert started.wait(5)
        time.sleep(0.2)  # 给另一条线程足够时间试着进段
        order.append("derive-done")
        assert order == ["derive-done"], f"第二个写者插进来了：{order}"
        assert not done.is_set()

    res = mc.commit(app, mc.Change(why="outer", files=[mc.FileIntent("memory/outer.md", after="o\n")], derive=derive))
    assert res.ok
    assert done.wait(10)
    assert order == ["derive-done", "other"]


def test_two_diary_appends_do_not_overwrite_each_other(app):
    """日记是 read-modify-write 的老弱点：两条追加同时来，后一条把前一条盖掉。现在在段内对最新内容追加。"""

    def write(i: int) -> None:
        app.memory.append_diary([f"- 第{i}条"], app.memory.header("noted"))

    ts = [threading.Thread(target=write, args=(i,), daemon=True) for i in (1, 2, 3)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(20)
    txt = app.ws.read(f"memory/{app.memory.today()}.md")
    assert all(f"第{i}条" in txt for i in (1, 2, 3)), txt


# ---------- 崩在两个持久写之间 ----------
async def test_crash_between_claim_commit_and_file_write_rolls_forward(app, monkeypatch):
    """派生（claim）已提交、文件还没写完就断了：启动恢复按意图里记的后像把文件滚上去，不重跑、不多记一次日记。"""
    app.ws.write("MEMORY.md", MD)
    add(app, "c1", "用户在崩溃测试里")
    real = app.ws.write

    def boom(rel, text, commit_msg=None):
        if rel == "MEMORY.md" and "崩溃那一行" in text:
            raise OSError("模拟写到一半进程没了")
        return real(rel, text, commit_msg)

    monkeypatch.setattr(app.ws, "write", boom)
    with pytest.raises(OSError):
        mc.commit(app, mc.Change(why="crash test", files=[mc.FileIntent("MEMORY.md", after=MD + "- 崩溃那一行\n")],
                                 derive=lambda cx, s: cx.execute("UPDATE memory_claims SET status='kept' WHERE claim_id='c1'")))

    monkeypatch.setattr(app.ws, "write", real)
    assert status(app, "c1") == "kept"  # 派生已提交
    assert "崩溃那一行" not in app.ws.read("MEMORY.md")  # 文件还是前像
    assert list(JOURNAL(app).glob("*.json"))
    out = mc.recover(app)
    assert out["completed"] == 1
    assert "崩溃那一行" in app.ws.read("MEMORY.md")  # 按记下的后像滚上去
    assert not list(JOURNAL(app).glob("*.json"))
    assert not app.db.kv_scan(mc.MARKER)


async def test_recover_reports_unfinished_instead_of_overwriting_an_unknown_change(app, monkeypatch):
    """文件既不是记下的前像也不是后像（有人在我之外动过）：不覆盖，报未恢复，不宣告完成。"""
    app.ws.write("MEMORY.md", MD)
    real = app.ws.write

    def boom(rel, text, commit_msg=None):
        if rel == "MEMORY.md" and "崩溃那一行" in text:
            raise OSError("模拟写到一半进程没了")
        return real(rel, text, commit_msg)

    monkeypatch.setattr(app.ws, "write", boom)
    with pytest.raises(OSError):
        mc.commit(app, mc.Change(why="crash test", files=[mc.FileIntent("MEMORY.md", after=MD + "- 崩溃那一行\n")]))
    monkeypatch.setattr(app.ws, "write", real)
    app.ws.write("MEMORY.md", MD + "- 外部编辑器写进来的\n")
    out = mc.recover(app)
    assert out == {"completed": 0, "discarded": 0, "unfinished": 1}
    txt = app.ws.read("MEMORY.md")
    assert "外部编辑器写进来的" in txt and "崩溃那一行" not in txt
