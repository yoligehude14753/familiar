# 审批卡测试的公共函数（M65：点卡和打字一条路）：点按钮不再直接改审批状态，而是发一条点击消息、交给主模型，由主模型调 approval.decide。
# 用例里要的「点一下、等这一轮跑完、再断言卡的状态」都走这里，不各写一套。
from __future__ import annotations

import asyncio
import json
import time

from pam.entry.rpc import Rpc

# 建卡时模型会给每个选项写文字（M30），手工插进库里的测试卡没有：补上，点卡那条消息的正文取它
LABELS = {"allow_once": "允许这一次", "deny": "不允许", "allow_session": "这件事里都允许", "deny_session": "这件事里都不允许",
          "allow_always:recipient": "以后都允许", "allow_always:channel": "以后这个渠道都允许", "allow_always:domain": "以后这个网站都允许",
          "allow_always:connector": "以后这个连接器都允许", "allow_always:batch": "这件事里同类的都允许", "allow_always:app": "这个应用里都允许",
          "allow_always:kind": "所有应用里这类都允许", "allow_always:danger_class": "这几类以后都不用问",
          "deny_always:recipient": "以后都不允许", "deny_always:domain": "以后这个网站都不允许"}


def label_card(app, aid: str) -> None:
    row = app.db.one("SELECT card FROM approvals WHERE approval_id=?", (aid,))
    card = json.loads(row["card"] or "{}") if row else {}
    if card.get("option_labels"):
        return
    with app.db.write() as c:
        c.execute("UPDATE approvals SET card=? WHERE approval_id=?", (json.dumps({**card, "option_labels": LABELS}, ensure_ascii=False), aid))


async def idle(app, sid="main", timeout=15.0) -> None:
    end = time.monotonic() + timeout
    while app.agent.busy(sid) or app.db.one("SELECT 1 AS x FROM hybrid_inputs WHERE session_id=? AND status IN ('pending','running')", (sid,)):
        assert time.monotonic() < end, "等不到会话空闲"
        await asyncio.sleep(0.02)
    await asyncio.sleep(0.05)


def decide_script(fake_llm, p: dict, others: list | None = None, after: list | None = None):
    """假模型：点卡的那一轮（输入里有这张卡的点击说明）调一次 approval.decide（参数原样），再回一句话；别的聊天调用（接着做的任务等）按 others 顺序给。"""
    n = {"i": 0}
    left = list(others or [])
    then = list(after or [])  # 点卡那一轮里调完 approval.decide 之后模型接着做的（比如重新调原来的工具）
    mark = f"审批卡 {p['approval_id']}"
    prev = fake_llm.responder  # 点卡那一轮以外的调用（读页、接着做的任务…）仍照原来的假模型

    def responder(messages, role, tools):
        if role not in ("chat", "tasks"):
            return prev(messages, role, tools) if prev else "好的。"
        if mark in json.dumps(messages, ensure_ascii=False):
            n["i"] += 1
            if n["i"] == 1:
                args = {k: p[k] for k in ("approval_id", "decision", "scope", "lifetime") if p.get(k) is not None}
                return {"text": "", "tool_calls": [("approval.decide", args)]}
            return then.pop(0) if then else "好的。"
        return left.pop(0) if left else (prev(messages, role, tools) if prev else "好的。")

    fake_llm.responder = responder


async def click(app, fake_llm, p: dict, conn=None, rpc: Rpc | None = None, sid: str | None = None, others: list | None = None, after: list | None = None) -> dict:
    """点按钮的完整路径：接口当场落库（approval_decide.apply，卡已决定）→ 点击消息 → 主模型回一句 → 等这一轮跑完。返回接口的回执（里面的卡已是决定后的状态）。假模型那句 approval.decide 调用会拿到 not_pending，无害。"""
    label_card(app, p["approval_id"])
    decide_script(fake_llm, p, others, after)
    rpc = rpc or Rpc(app, background=lambda c: asyncio.ensure_future(c))
    out = await rpc.call("approval.decide", p, conn)
    await idle(app, sid or out.get("session_id") or "main")
    return out


async def confirm_rule(app, approval_id: str, option_id: str, rpc: Rpc | None = None, sid: str = "main") -> dict:
    """点「以后都允许 / 以后都不做」那张确认卡（permissions.grant 只出这张卡，不再直接写授权）：
    授权只产生在这条路上——卡上实际下发的那个选项（allow_always:recipient / deny_always:channel / allow_always:danger_class …）。"""
    label_card(app, approval_id)
    rpc = rpc or Rpc(app, background=lambda c: asyncio.ensure_future(c))
    out = await rpc.call("approval.decide", {"approval_id": approval_id, "decision": option_id.split(":", 1)[0], "option_id": option_id})
    await idle(app, sid or out.get("session_id") or "main")
    return out


def row(app, aid: str) -> dict:
    return app.db.one("SELECT * FROM approvals WHERE approval_id=?", (aid,))
