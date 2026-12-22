# 桌面混合执行真机验证用的回放模型桩：判定只看确定性的东西，不看模型回复内容，也不连任何真实模型。
# 用法：由 node.py 在启动 Core 时注入（App.open(llm=ScriptedLLM(...))）；不进 Core pytest。
# 依赖：只用标准库 + pam（ToolCall / LLMResult）。
#
# 模型桩的「脚本」写在用户消息里（测试驱动自己发的话，不是产品去理解自然语言）：
#   #CALL <工具名> <JSON 参数>     这一轮先调这个工具，工具返回后回一句「完成」
#   #SLEEP <秒>                   回复前先等这么久（把一轮拖长，造并发窗口）
#   #FORGET <词>                  先调 forget.plan(queries=[词])，再调 forget.confirm
# 点审批卡之后（approval.decide 返回已批准）：把会话里最近一条 #CALL 的工具重调一次（真模型按提示也这么做）。
# 点审批卡：消息里出现「审批卡 apr_xxx」（M65 点卡那一轮的隐藏说明）就调 approval.decide（决定以点的那一下的 ref 为准，这里只填占位）。
# 其他角色（出选项、读页等）：approval.options 返回每个选项一个固定标签，其余返回 {"need": false}。
# 每次调用记到 <数据目录>/llm-calls.jsonl（role、有无工具、条数），用来证明 0 次真实模型调用。
from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path

from pam.model.llm import LLMResult, ToolCall

CARD = re.compile(r"审批卡 (apr_[A-Za-z0-9]+)")
CALL = re.compile(r"#CALL (\S+) (\{.*\})")
SLEEP = re.compile(r"#SLEEP ([0-9.]+)")
FORGET = re.compile(r"#FORGET (\S+)")
CONFIRM = re.compile(r"#CONFIRM\b")
SLOT = re.compile(r'"id":\s*"([^"]+)"')


def _text(m: dict) -> str:
    c = m.get("content")
    if isinstance(c, list):
        return "".join(str(p.get("text", "")) for p in c if isinstance(p, dict))
    return str(c or "")


class ScriptedLLM:
    def __init__(self, data_dir: Path):
        self.log = Path(data_dir) / "llm-calls.jsonl"
        self.ledger = None
        self.n = 0

    def _note(self, role, messages, tools):
        with self.log.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": time.time(), "role": role, "tools": bool(tools), "messages": len(messages)}, ensure_ascii=False) + "\n")

    async def chat(self, messages, *, role="chat", tools=None, on_text=None, model=None, temperature=None, max_tokens=None, **kw):
        self.n += 1
        self._note(role, messages, tools)
        text, calls = "好的。", []
        if role in ("chat", "tasks"):
            tail = []  # 上一条助手回复之后的全部消息（本轮的输入）
            for m in reversed(messages):
                if m.get("role") == "assistant":
                    break
                tail.append(m)
            tail.reverse()
            joined = "\n".join(_text(m) for m in tail)
            last_tool = tail[-1].get("role") == "tool" if tail else False
            if m := SLEEP.search(joined):
                await asyncio.sleep(float(m.group(1)))
            if last_tool:
                text = "完成。"
                # 点卡 / 说话批准之后（approval.decide 返回已批准）：和真模型一样把刚才被拦下的那个工具重调一次（参数不变，取会话里最近一条 #CALL）
                if '"status": "approved"' in _text(tail[-1]) and "approval_id" in _text(tail[-1]):
                    for x in reversed(messages):
                        mm = CALL.search(_text(x)) if x.get("role") == "user" else None
                        if mm:
                            text, calls = "", [(mm.group(1), json.loads(mm.group(2)))]
                            break
                # #FORGET：plan 之后接着 confirm
                if FORGET.search(joined) and not any("forget.confirm" in json.dumps(x.get("tool_calls") or "") for x in tail):
                    pid = ""
                    for x in reversed(tail):
                        mm = re.search(r'"plan_id"\s*:\s*"([^"]+)"', _text(x))
                        if mm:
                            pid = mm.group(1)
                            break
                    if pid:
                        text, calls = "", [("forget.confirm", {"plan_id": pid})]
            elif card := CARD.search(joined):
                text, calls = "", [("approval.decide", {"approval_id": card.group(1), "decision": "allow_once"})]
            elif CONFIRM.search(joined):  # 他又发一句同意：取会话里最近一个遗忘计划的 plan_id 去确认
                pid = ""
                for x in reversed(messages):
                    mm = re.search(r'"plan_id"\s*:\s*"([^"]+)"', _text(x))
                    if mm:
                        pid = mm.group(1)
                        break
                text, calls = ("", [("forget.confirm", {"plan_id": pid})]) if pid else ("没找到计划。", [])
            elif m := CALL.search(joined):
                text, calls = "", [(m.group(1), json.loads(m.group(2)))]
            elif m := FORGET.search(joined):
                text, calls = "", [("forget.plan", {"queries": [m.group(1)]})]
            else:
                text = "收到。"
        elif role == "subagent":
            system = _text(messages[0]) if messages else ""
            if "approval_options" in json.dumps(kw.get("response_format") or {}) or "slots" in system:
                ids = list(dict.fromkeys(SLOT.findall(system.split("slots", 1)[-1])))
                text = json.dumps({"options": [{"id": i, "label": f"选项 {k + 1}"} for k, i in enumerate(ids)]}, ensure_ascii=False)
            else:
                text = json.dumps({"need": False})
        else:
            text = "{}"
        if text and on_text:
            for i in range(0, len(text), 8):
                r = on_text(text[i:i + 8])
                if hasattr(r, "__await__"):
                    await r
        out = [ToolCall(id=f"call_{self.n}_{i}", name=n, arguments=json.dumps(a, ensure_ascii=False)) for i, (n, a) in enumerate(calls)]
        if self.ledger is not None:
            self.ledger.record(role=role, model="stub-model", prompt=10, completion=5)
        return LLMResult(text=text, tool_calls=out, model="stub-model", usage={"prompt_tokens": 10, "completion_tokens": 5})

    async def chat_json(self, messages, *, role, model=None, kind=None):
        from pam.model import llm_json

        r = await self.chat(messages, role=role, model=model)
        v = llm_json.extract(r.text)
        if v is None:
            return json.loads((r.text or "").strip())
        return v
