# M-07 重试与僵死：并入失败的重试次数按 pipeline.retry_max 给足（以前差一，retry_max=3 只重试 2 次），
# 「待整理」（stuck）有明确回流——他重说、在记忆页改、放久了（pipeline.stuck_retry_hours）都解回待并入并记下原因；
# 启动恢复（memory_commit.recover）遇到没落全的写回不再只写日志：在既有的 memory.updated 通道上发一条用户可见的状态。
# 全部假模型 / 直接构造数据，不连网络。
# 跑：cd core && uv run pytest tests/test_memory_stuck_reflow.py
from __future__ import annotations

import json

import pytest

from conftest import finish, step_of
from pam.jobs.pipeline import StepError
from pam.mem import memory as mem
from pam.mem import memory_commit as mc
from pam.mem.memory import ensure_sections
from test_memory_infer import add_claim

from pam.base.rpc_base import RpcError
from pam.entry.rpc import Rpc


def rpc_of(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


def row(app, cid: str) -> dict:
    return app.db.one("SELECT * FROM memory_claims WHERE claim_id=?", (cid,))


def mem_md(app, *lines: str) -> None:
    app.ws.write("MEMORY.md", ensure_sections("# MEMORY\n", "zh"))


# ---------- ① 重试边界：retry_max 次尝试就是 retry_max 次 ----------
@pytest.mark.parametrize("mx", [1, 2, 3, 5])
def test_fail_gives_exactly_retry_max_retries(app, monkeypatch, mx):
    """retry_max = N：这条 claim 被排进重试正好 N 次（第 N 次失败仍标 retry），第 N+1 次才收口成 stuck / demoted。
    修复前是 r < retry_max，N=3 只给 2 次（清单测逐个断言次数，不再靠读代码数）。"""
    monkeypatch.setattr(mem, "pol", lambda key, default: mx if key == "pipeline.retry_max" else default)
    add_claim(app, "clm_pref", "他不吃香菜", kind="preference", status="accepted", explicit=1)
    seen = []
    for i in range(1, mx + 1):  # 前 mx 次都是 retry
        left = app.memory._fail([row(app, "clm_pref")], "edits_rejected")
        seen.append((app.db.one("SELECT status, retries FROM memory_claims WHERE claim_id='clm_pref'")["status"],
                     app.db.one("SELECT retries FROM memory_claims WHERE claim_id='clm_pref'")["retries"], left, i))
    assert [s for s, *_ in seen] == ["retry"] * mx and [left for _, _, left, _ in seen] == [1] * mx
    assert [r for _, r, _, _ in seen] == list(range(1, mx + 1))
    app.memory._fail([row(app, "clm_pref")], "edits_rejected")  # 第 mx+1 次：不再重试
    got = app.db.one("SELECT status, retries FROM memory_claims WHERE claim_id='clm_pref'")
    assert (got["status"], got["retries"]) == ("stuck", mx + 1)  # 非写不可的进“待整理”
    assert app.memory._fail([row(app, "clm_pref")], "edits_rejected") == 0  # 已经不是 OPEN 状态，不再动


def test_fail_settles_material_claims_in_the_library(app, monkeypatch):
    """材料看来的（不是非写不可）：重试用完留在条目库里（demoted，照样查得到），不进“待整理”。"""
    monkeypatch.setattr(mem, "pol", lambda key, default: 1 if key == "pipeline.retry_max" else default)
    add_claim(app, "clm_fact", "他养了一只叫团子的橘猫", status="accepted")
    app.memory._fail([row(app, "clm_fact")], "snapshot_changed")
    assert row(app, "clm_fact")["status"] == "retry"
    app.memory._fail([row(app, "clm_fact")], "snapshot_changed")
    assert row(app, "clm_fact")["status"] == "demoted"


def test_insertions_use_snapshot_positions_without_consuming_the_line():
    lines = ["# MEMORY", "原行", "下一行"]
    edits, problems = mem.check_edits(lines, [
        {"op": "insert_after", "line": 2, "text": "第一条"},
        {"op": "replace", "line": 2, "text": "改写一\n改写二"},
        {"op": "insert_after", "line": 2, "text": "第二条"},
        {"op": "delete", "line": 2},
    ], 1000)
    assert [e["index"] for e in edits] == [0, 1, 2]
    assert len(problems) == 1 and "edit 3" in problems[0]
    assert mem.apply_edits(lines, edits) == "# MEMORY\n改写一\n改写二\n第一条\n第二条\n下一行\n"
    assert mem.apply_edits(lines, edits[1:]) == "# MEMORY\n改写一\n改写二\n第二条\n下一行\n"
    assert not mem.check_edits(lines, edits, len("# MEMORY\n改写一\n改写二\n第一条\n下一行\n".encode()))[0]


async def test_independent_insertions_reach_review_without_noop_replacement(app, fake_llm):
    mem_md(app)
    texts = ["偏好靠窗的座位", "不安排周末会议"]
    for i, text in enumerate(texts):
        add_claim(app, f"clm_{i}", text, kind="preference", status="accepted", explicit=1, origin="user_said")
    lines = app.ws.read("MEMORY.md").splitlines()
    at = lines.index("## 偏好") + 1

    def answer(m, role, t):
        if step_of(m) == "memory/reconcile":
            return finish(edits=[{"op": "replace", "line": at, "text": lines[at - 1]},
                                 *[{"op": "insert_after", "line": at, "text": f"- {text}"} for text in texts]])
        assert step_of(m) == "memory/review"
        assert "0. replace" not in m[0]["content"]
        return finish(reviews=[{"index": 1, "approve": False}, {"index": 2, "approve": True}])

    fake_llm.responder = answer
    result = await app.memory.consolidate()
    assert result["outcome"] == "applied"
    assert texts[0] not in app.ws.read("MEMORY.md") and texts[1] in app.ws.read("MEMORY.md")
    assert row(app, "clm_0")["status"] == "retry" and row(app, "clm_1")["status"] == "kept"


async def test_reconcile_step_failure_counts_once_and_does_not_block_other_batches(app, monkeypatch):
    mem_md(app)
    add_claim(app, "clm_first", "每周都去打羽毛球", kind="preference", status="accepted", explicit=1, origin="user_said")
    add_claim(app, "clm_second", "乘火车时偏好靠窗", kind="preference", status="accepted", explicit=1, origin="user_said")
    original_policy = mem.pol
    monkeypatch.setattr(mem, "pol", lambda k, d: 1 if k == "pipeline.reconcile_batch" else original_policy(k, d))

    async def answer(wf, step, **kwargs):
        if step == "reconcile":
            if "每周都去打羽毛球" in kwargs["task"]:
                raise StepError("模型步骤未交出有效编辑")
            return {"edits": [{"op": "insert_after", "line": 3, "text": "- 乘火车时偏好靠窗"}]}
        assert step == "review"
        return {"reviews": [{"index": 0, "approve": True}]}

    monkeypatch.setattr(mem.Workflow, "model", answer)
    for i in range(1, 5):
        res = await app.memory.consolidate()
        failed = row(app, "clm_first")
        assert (failed["retries"], failed["status"]) == (i, "retry" if i < 4 else "stuck")
        assert row(app, "clm_second")["status"] == "kept"
        assert app.db.one("SELECT status FROM workflow_runs WHERE run_id=?", (res["run_id"],))["status"] == "failed"


# ---------- ② stuck 的三条回流 ----------
async def test_stuck_claim_reopens_when_he_says_it_again(app):
    """他重说一遍：不再只刷 reinforced_at（以前停在 stuck 里永远出不来），解回 pending 并记下原因。"""
    mem_md(app)
    add_claim(app, "clm_pref", "他不吃香菜", kind="preference", status="stuck", explicit=1, origin="user_said")
    with app.db.write() as c:
        c.execute("UPDATE memory_claims SET last_error='edits_rejected', retries=3, reinforced_at=0 WHERE claim_id='clm_pref'")
    before = row(app, "clm_pref")["reinforced_at"]
    res = await app.memory.note("他不吃香菜", kind="preference", quote="我不吃香菜", explicit=True)
    assert res["note_status"] == "stored" and res["reason_code"] == "reinforced"
    got = row(app, "clm_pref")
    # 解回 pending，明说的这句照 note 原来的口径顺手升成 accepted（下一轮整理直接并）：两条路都回到流水线里
    assert got["status"] == "accepted" and got["retries"] == 0 and got["last_error"] == "unstuck:said_again"
    assert got["reinforced_at"] > before  # 原来那句“又提到一次”照旧记着
    assert app.memory.pending_review() == []  # 不再挂在“待整理”里


async def test_stuck_claim_from_material_reopens_into_the_queue(app):
    """材料看来的「待整理」回 queued（不回 pending）：这类回 pending 会被再核一次，核不过就 dropped，等于把记住的条丢掉。"""
    mem_md(app)
    add_claim(app, "clm_mat", "他养了一只叫团子的橘猫", status="stuck")
    with app.db.write() as c:
        c.execute("UPDATE memory_claims SET created_at=created_at-30*3600 WHERE claim_id='clm_mat'")
    assert app.memory.unstick_stale() == ["clm_mat"]
    got = row(app, "clm_mat")
    assert (got["status"], got["last_error"], got["retries"]) == ("queued", "unstuck:timed_out", 0)


async def test_saying_a_material_claim_again_supersedes_it_instead_of_leaving_it_stuck(app):
    """材料看来的那条，他又说了一遍：新条取代它（新条进流水线），旧条留 unstuck 的原因，不会两条都挂着。"""
    mem_md(app)
    add_claim(app, "clm_mat", "他养了一只叫团子的橘猫", status="stuck")
    res = await app.memory.note("他养了一只叫团子的橘猫", kind="fact", explicit=True)
    old = row(app, "clm_mat")
    assert old["status"] == "superseded" and old["last_error"] == "unstuck:said_again"
    assert row(app, res["claim_id"])["status"] == "accepted" and app.memory.pending_review() == []


async def test_stuck_claim_reopens_when_edited_on_the_memory_page(app):
    """记忆页改一条「待整理」：新条是 accepted（下一轮整理重并），旧条标 superseded 并记下 unstuck:edited。"""
    mem_md(app)
    add_claim(app, "clm_pref", "他不吃香菜", kind="preference", status="stuck", explicit=1)
    with app.db.write() as c:
        c.execute("UPDATE memory_claims SET last_error='edits_rejected', retries=3 WHERE claim_id='clm_pref'")
    new = (await rpc_of(app).call("memory.claims.update", {"claim_id": "clm_pref", "text": "他不吃香菜和葱"}, None))["claim_id"]
    old = row(app, "clm_pref")
    assert (old["status"], old["last_error"]) == ("superseded", "unstuck:edited")
    assert row(app, new)["status"] == "accepted" and row(app, new)["retries"] == 0
    assert app.memory.pending_review() == []


def test_stuck_claim_reopens_after_it_sits_too_long(app, monkeypatch):
    """放久了（stuck_retry_hours）：解回待并入再并一轮；刚进去的不动，他这会儿正在忙的也不会被翻出来。"""
    monkeypatch.setattr(mem, "pol", lambda key, default: 24 if key == "pipeline.stuck_retry_hours" else default)
    mem_md(app)
    add_claim(app, "clm_old", "他以前在杭州出差", status="stuck", explicit=1)
    add_claim(app, "clm_new", "他这周在杭州出差", kind="preference", status="stuck", explicit=1)
    with app.db.write() as c:
        c.execute("UPDATE memory_claims SET created_at=created_at-30*3600 WHERE claim_id='clm_old'")
    assert app.memory.unstick_stale() == ["clm_old"]
    old, new = row(app, "clm_old"), row(app, "clm_new")
    assert (old["status"], old["last_error"]) == ("pending", "unstuck:timed_out")
    assert new["status"] == "stuck" and new["last_error"] is None
    assert [c["claim_id"] for c in app.memory.pending_review()] == ["clm_new"]


async def test_consolidate_runs_the_timeout_reflow(app, monkeypatch):
    """整理一开始就把放久了的「待整理」放回来：不用等人再开口。"""
    calls = []
    monkeypatch.setattr(app.memory, "unstick_stale", lambda hours=None: calls.append(hours) or [])
    res = await app.memory.consolidate()
    assert calls == [None] and res["outcome"] == "no_new_signal"


# ---------- ③ 启动恢复：没落全的那一笔用户看得见 ----------
def _journal(app, op_id: str, rel: str, before: str, after: str) -> None:
    d = mc._journal_dir(app)
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{op_id}.json").write_text(json.dumps({"op_id": op_id, "why": f"claims.update {rel}", "created_at": 0, "recoverable": True,
                                                 "files": [{"rel": rel, "before_hash": mc.text_hash(before), "remove": False,
                                                            "after_hash": mc.text_hash(after), "after": after}]}, ensure_ascii=False), encoding="utf-8")


def test_recover_reports_unfinished_through_the_event_channel(app):
    """文件既不是前像也不是后像（有人在他之外动过）：不覆盖、意图留着，并在 memory.updated 上报出来——
    以前只 log.error，用户看不到自己的记忆有一笔没落全。payload 只带 op_id / why / 原因 / 文件名，不带正文。"""
    app.ws.write("MEMORY.md", "# MEMORY\n他后来自己改的样子\n")
    _journal(app, "mop_lost", "MEMORY.md", "# MEMORY\n旧的样子\n", "# MEMORY\n本该写成这样\n")
    out = mc.recover(app)
    assert out == {"completed": 0, "discarded": 0, "unfinished": 1}  # 返回值形状不变（别处按这个读）
    assert mc._journal_dir(app).joinpath("mop_lost.json").exists()  # 恢复材料不扔
    assert app.ws.read("MEMORY.md") == "# MEMORY\n他后来自己改的样子\n"  # 不覆盖他改的
    ev = app.db.one("SELECT payload FROM events WHERE type='memory.updated' ORDER BY seq DESC")
    assert ev is not None
    payload = json.loads(ev["payload"])
    assert payload["unfinished"] == 1
    assert payload["ops"] == [{"op_id": "mop_lost", "why": "claims.update MEMORY.md", "reason": "file_changed", "files": ["MEMORY.md"]}]
    assert "本该写成这样" not in ev["payload"] and "后来自己改" not in ev["payload"]  # 正文不进事件


def test_recover_says_nothing_when_everything_completed(app):
    """都恢复 / 都确认作废的时候不打扰：照旧清理，不发事件。"""
    app.ws.write("MEMORY.md", "# MEMORY\n旧的样子\n")
    _journal(app, "mop_ok", "MEMORY.md", "# MEMORY\n旧的样子\n", "# MEMORY\n新的\n")
    with app.db.write() as c:  # 派生已提交 + 文件还是前像：按意图滚到后像
        app.db.commit_marker_set_tx(c, "mop_ok", "1")
    out = mc.recover(app)
    assert out == {"completed": 1, "discarded": 0, "unfinished": 0}
    assert app.ws.read("MEMORY.md") == "# MEMORY\n新的\n"
    assert app.db.one("SELECT COUNT(*) AS n FROM events WHERE type='memory.updated'")["n"] == 0


async def test_secret_rejected_edit_keeps_the_claim_as_it_was(app):
    """记忆页改一条失败（这里是被密钥兜底拦下）时条目原样不动：新条不写、旧条也不标 superseded。"""
    mem_md(app)
    add_claim(app, "clm_fact", "他养了一只叫团子的橘猫", status="kept")
    with pytest.raises(RpcError):
        await rpc_of(app).call("memory.claims.update", {"claim_id": "clm_fact", "text": "他的 key 是 sk_live_51H8xYzAbCdEfGhIjKlMn"}, None)
    assert row(app, "clm_fact")["status"] == "kept"
    assert app.db.one("SELECT COUNT(*) AS n FROM memory_claims")["n"] == 1
