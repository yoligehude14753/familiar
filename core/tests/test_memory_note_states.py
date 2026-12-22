# memory.note 的三态（agent-execution-contract §2.4）：stored 才算记住；skipped 是明确没记（不是失败、也不是已存）；
# rejected 是判定不成立（算失败）。找不到依据时把「哪句原文能当 quote」一起交回去；ref 带方括号 / mem: 前缀都认，
# 编出来的编号给 warning 而不是静默当成不存在。全部假模型。
# 用法：cd core && uv run pytest tests/test_memory_note_states.py
from __future__ import annotations

import json
import re
from pathlib import Path

from conftest import tool_call

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext
from pam.turn import outcome

PAM = Path(__file__).resolve().parents[1] / "src/pam"
SAID = "打样费 3,500 我上周付了，8,000 的回款还没到"
SELF_TEXT = "Familiar 已确认打样费 3,500 付了，8,000 回款还没到"


def note_result(res, i=0) -> dict:
    return json.loads(res["tool_calls"][i]["content"])


async def call(app, name: str, args: dict, sid: str = "main") -> dict:
    tool = app.tools.get(name, args)
    return await tool.handler(app, ToolContext(sid, audience="chat", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), args)


def claims(app) -> list[dict]:
    return app.db.all("SELECT * FROM memory_claims ORDER BY created_at")


# ---------- skipped：明确没记，但也不是失败 ----------
async def test_skipped_is_not_stored_and_not_failed(app, fake_llm):
    """测试 / 冒烟会话（sessions.context.origin_kind）里的 note：stored=false、status=skipped、带理由码；
    一条都没进 claims；工具调用不算失败（failed() 不认 skipped），但谁也不能把它当成记下了。"""
    sid = app.session_store.new_session("side", context={"origin_kind": "test"})
    fake_llm.push(tool_call("memory.note", text="他喜欢喝美式", kind="preference", quote="我喜欢喝美式"), "好。")
    res = await app.agent.run_turn("我喜欢喝美式", session_id=sid)
    out = note_result(res)
    assert out["stored"] is False and out["note_status"] == "skipped" and out["status"] == "skipped"
    assert out["reason_code"] == "test_session" and out["reason"] and "claim_id" not in out
    assert "不要说" in out["hint"]  # 照实说没记
    assert outcome.failed(out) is False and res["tool_calls"][0]["status"] != "error"  # skipped 不是失败
    assert claims(app) == []


async def test_skipped_test_content_has_its_own_code(app, fake_llm):
    """换成内容本身像测试（词表打开）：同一个 skipped，理由码是 test_content——两种没记分得开。"""
    import os

    os.environ["PAM_DEV_TEST_FILTER"] = "1"
    try:
        fake_llm.push(tool_call("memory.note", text="他最近在读《冒烟测试 450226》", kind="fact"), "好。")
        res = await app.agent.run_turn("最近在读冒烟测试 450226", session_id="main")
    finally:
        os.environ.pop("PAM_DEV_TEST_FILTER", None)
    out = note_result(res)
    assert out["stored"] is False and out["reason_code"] == "test_content" and claims(app) == []


# ---------- rejected：没依据时把能用的原话交回去 ----------
async def test_unsourced_returns_usable_quote(app, fake_llm):
    """正文说 Familiar 做的结果、不带 quote：判定不改（不记），但把「他那句原文」当候选交回来；
    照着候选回填 quote 重试一次就记下——不用编 ref、也不用猜。"""
    seen: dict = {}

    def retry(m, r, t):
        last = json.loads([x for x in m if x["role"] == "tool"][-1]["content"])
        seen["claims_before_retry"] = len(claims(app))  # 被拒的那次一条都没写
        return tool_call("memory.note", text=SELF_TEXT, kind="action", quote=last["candidates"][0]["span"])

    fake_llm.push(tool_call("memory.note", text=SELF_TEXT, kind="action"), retry, "好")
    res = await app.agent.run_turn(SAID, session_id="main")
    first = note_result(res, 0)
    assert first["stored"] is False and first["note_status"] == "rejected" and outcome.failed(first) is True
    assert first["reason_code"] == "no_evidence" and first["why"] == "self_claim"
    span = first["candidates"][0]["span"]
    assert span in SAID and "3,500" in span and "8,000" in span  # 是他说的那句，金额原样带着（千分位也认）
    assert first["quote_suggestion"] == span and f'quote="{span}"' in first["error"]
    assert seen["claims_before_retry"] == 0 and len(claims(app)) == 1  # 被拒的那次确实没记，重试那次记了
    second = note_result(res, 1)
    assert second["stored"] is True and second["status"] == "pending" and second["claim_id"]  # 回填原话后记下
    assert [c["basis"] for c in claims(app)] == ["user"]


async def test_fabricated_quote_is_still_rejected(app, fake_llm):
    """判定一个字不放宽：编造的 quote、只有标点的 quote 照样 rejected（no_evidence / quote_not_found）。"""
    fake_llm.push(tool_call("memory.note", text="Familiar 已经帮他订好 G7591", kind="fact", quote="从北京走，坐飞机"),
                  tool_call("memory.note", text="Familiar 已经帮他订好 G7591", kind="fact", quote="……"), "好")
    res = await app.agent.run_turn(SAID, session_id="main")
    outs = [note_result(res, i) for i in (0, 1)]
    assert [o["reason_code"] for o in outs] == ["no_evidence", "no_evidence"]
    assert [o["why"] for o in outs] == ["quote_not_found", "quote_not_found"]
    assert all(o["stored"] is False for o in outs) and claims(app) == []


# ---------- supersedes / ref ----------
async def test_bogus_supersedes_warns_not_silent(app, fake_llm):
    """supersedes 给了个不存在的编号：新条照存（stored=true），但回包带 warning——旧实现静默吞掉，
    模型以为纠正完成，实际是两条互相矛盾的记忆并存、都进检索。"""
    with app.db.write() as c:
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,created_at,target) VALUES(?,?,?,?,?,?,?,?)",
                  ("clm_old1", "event", "他下周三飞杭州", "x", "", "kept", 1, "memory"))
    fake_llm.push(tool_call("memory.note", text="杭州那趟取消了", kind="correction", quote="杭州那趟取消了", supersedes="clm_doesnotexist"), "好")
    res = await app.agent.run_turn("杭州那趟取消了", session_id="main")
    out = note_result(res)
    assert out["stored"] is True and out["claim_id"]
    assert out["warnings"][0]["code"] == "ref_not_found" and out["warnings"][0]["ref"] == "clm_doesnotexist"
    assert app.db.one("SELECT status FROM memory_claims WHERE claim_id='clm_old1'") == {"status": "kept"}  # 旧条没被动过
    assert len(claims(app)) == 2  # 两条并存是事实，但模型这次知道没串上


async def test_supersedes_with_brackets_replaces_old_claim(app, fake_llm):
    """supersedes 写成注入行里的样子 [clm_x]：归一后仍能取代旧条（旧实现要求裸 clm_，带括号就静默丢掉）。"""
    with app.db.write() as c:
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,created_at,target) VALUES(?,?,?,?,?,?,?,?)",
                  ("clm_old2", "event", "他下周三飞杭州", "x", "", "kept", 1, "memory"))
    fake_llm.push(tool_call("memory.note", text="杭州那趟取消了", kind="correction", quote="杭州那趟取消了", supersedes="[clm_old2]"), "好")
    res = await app.agent.run_turn("杭州那趟取消了", session_id="main")
    out = note_result(res)
    assert out["stored"] is True and "warnings" not in out
    assert app.db.one("SELECT status FROM memory_claims WHERE claim_id='clm_old2'") == {"status": "superseded"}


async def test_bracketed_and_prefixed_refs_resolve(app):
    """每轮注入的记忆行是「- [clm_x] …」：模型照抄带方括号、或写成 mem:clm_x，都要读得到同一条。"""
    with app.db.write() as c:
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,created_at,target) VALUES(?,?,?,?,?,?,?,?)",
                  ("clm_ref01", "preference", "他喜欢喝美式", "x", "", "kept", 1, "memory"))
    got = [await call(app, "memory.get", {"ref": ref}) for ref in ("clm_ref01", "[clm_ref01]", "[[clm_ref01]]", "mem:clm_ref01", "claim:clm_ref01")]
    assert len({g["text"] for g in got}) == 1 and all(g["text"].startswith("他喜欢喝美式") for g in got), got  # 同一个 ref 全文一致
    ex = await call(app, "memory.explain", {"ref": "[clm_ref01]"})
    assert ex["claim_id"] == "clm_ref01" and ex["kind"] == "preference"


async def test_explain_respects_visibility_in_both_directions(app):
    with app.db.write() as c:
        c.executemany(
            "INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,created_at,supersedes_claim_id)"
            " VALUES(?,'fact',?,'user','',?,1,?)",
            [("clm_prev", "已撤回的旧说法", "retracted", None),
             ("clm_visible", "当前说法", "kept", "clm_prev"),
             ("clm_next", "已忘掉的后续说法", "forgotten", "clm_visible")])
    for ref in ("clm_prev", "clm_next"):
        result = await call(app, "memory.explain", {"ref": ref})
        assert result["reason_code"] == "ref_not_found" and "text" not in result
    result = await call(app, "memory.explain", {"ref": "clm_visible"})
    assert result["text"] == "当前说法"
    assert result["replaces"] == result["replaced_by"] == []


async def test_bogus_ref_is_rejected_with_hint(app, fake_llm):
    """编出来的编号：rejected + reason_code=ref_not_found + 怎么拿到对的 ref 的 hint，不静默、也不说成找到了。"""
    fake_llm.push(tool_call("memory.note", text="他喜欢喝美式", kind="preference", quote="我喜欢喝美式"), "好")
    res = await app.agent.run_turn("我喜欢喝美式", session_id="main")
    assert note_result(res)["stored"] is True
    fake = await call(app, "memory.get", {"ref": "[clm_missing000]"})
    assert fake["ok"] is False and fake["status"] == "rejected" and fake["reason_code"] == "ref_not_found"
    assert fake["ref"] == "clm_missing000" and fake["hint"] and "error" in fake
    ex = await call(app, "memory.explain", {"ref": "clm_missing000"})
    assert ex["reason_code"] == "ref_not_found" and ex["hint"]


# ---------- 全局守护 ----------
def test_failed_never_mixes_skipped_with_stored():
    """skipped 不是失败也不是已存：failed() 只看 ok/error，stored 是另一件事，两个键同时在场也不打架。"""
    assert outcome.failed({"ok": True, "stored": False, "status": "skipped"}) is False
    assert outcome.failed({"ok": True, "stored": True, "status": "accepted"}) is False
    assert outcome.failed({"ok": False, "stored": False, "status": "rejected", "error": "没记"}) is True


def test_skipped_is_never_in_the_failure_bucket():
    """反向守护：skipped 只有一种合法形状——ok=True（不是失败）+ stored=False（不是已存）。
    谁把它改成 ok=False 或给它加 error，都会顺手把它推进失败桶（`failed()` 只认这两个）；谁把 stored 写成 True，就变成「记下了」。
    两种改法这里都钉住。"""
    from pam.mem.memory import REJECTED, SKIPPED, note_result

    out = note_result(SKIPPED, "test_session", reason="测试 / 冒烟对话：不进长期记忆", hint="照实说没记")
    assert out["ok"] is True and out["stored"] is False and outcome.failed(out) is False
    assert out["note_status"] == "skipped" and out["status"] == "skipped" and "error" not in out
    assert outcome.failed({**out, "ok": False}) is True  # 写成失败：不行，skipped 不是失败
    assert outcome.failed({**out, "error": "没记"}) is True  # 带 error：也不行，同上
    rej = note_result(REJECTED, "secret", reason="像密码", error="像是密码：这类不记")
    assert rej["stored"] is False and rej["ok"] is False and outcome.failed(rej) is True  # 判定不成立的才进失败桶


def test_only_memory_returns_the_stored_key():
    """stored 是 memory.note 的契约键（全站成败只读 failed()）：别的工具再写一个 stored 会顺手改掉成败判定。"""
    hits = {str(p.relative_to(PAM)) for p in PAM.rglob("*.py") if re.search(r'["\']stored["\']\s*:', p.read_text(encoding="utf-8"))}
    assert hits == {"mem/memory.py"}, f"别的模块也写了 stored 键：{sorted(hits)}"
