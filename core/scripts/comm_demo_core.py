#!/usr/bin/env python3
# 干什么：本机起一个临时 Core（假模型，不调任何真模型），打开 session_comm，造几条跨会话消息，给端上截图对照 Figma「7 跨会话通信」用。
# 怎么跑：cd core && uv run python scripts/comm_demo_core.py [--data /tmp/pam-comm-demo] [--port 18810] [--off] [--gone]
#   --off 模块关着（看退化样子）；--gone 造完后删掉「查资料」会话（看点来源条时的已删除提示）。Ctrl-C 退出；数据目录自己删。
# 需要什么：uv 环境；只监听 127.0.0.1（Android 模拟器用 10.0.2.2 访问），配合 debug 包 -PpamCoreUrl=http://10.0.2.2:18810。
from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from pathlib import Path

from pam.app import App
from pam.conf.config import load_config
from pam.entry.gateway import serve
from pam.model.llm import LLMResult

# 关键词 -> 回复；空串 = 这一轮不说话（连续几条跨会话消息之间没有助理回复，界面上才会折叠成一组）
REPLIES = {"让写周报和查资料": "好，我分别跟它们说了。", "周报写好了": "周报好了，在产物里，风险那段已经补上。",
           "已完成，现在空闲": "三处都齐了：数据、风险、下周计划。周报在产物里。", "周报再加一段风险": "好，风险那段加上了。",
           "数据查完了": "", "数据和风险": ""}


class DemoLLM:
    """按用户最后一句里的关键词回固定短句；记忆整理等后台调用回空。"""

    async def chat(self, messages, *, role="chat", tools=None, on_text=None, **kw):
        last = next((str(m.get("content") or "") for m in reversed(messages) if m.get("role") == "user"), "")
        # 找最近一条真正的用户 / 跨会话输入（跳过空回复补一步时追加的隐藏指令）
        ins = [str(m.get("content") or "") for m in messages if m.get("role") == "user"]
        last = next((x for x in reversed(ins) if any(k in x for k in REPLIES)), last)
        hit = [v for k, v in REPLIES.items() if k in last]
        text = (hit[0] if hit else "收到。") if role in ("chat", "subagent") else ""
        if text and on_text:
            r = on_text(text)
            if hasattr(r, "__await__"):
                await r
        return LLMResult(text=text, model="demo", usage={"prompt_tokens": 1, "completion_tokens": 1})

    async def chat_json(self, messages, *, role, model=None):
        return {}


async def settle(app: App) -> None:
    for _ in range(500):
        await asyncio.sleep(0.02)
        if not app.agent.turns.tasks() and not app.comm._bg:
            return


async def seed(app: App, gone: bool) -> None:
    ag = app.agent
    report = ag.app.session_store.new_session("side", title="写周报")
    data = ag.app.session_store.new_session("side", title="查资料")
    ag.app.session_store.add_message(report, "user", "写第 44 周的周报")
    ag.app.session_store.add_message(data, "user", "查一下第 44 周的数据")
    await ag.run_turn("让写周报和查资料那边一起把周报补完", session_id="main")
    await settle(app)
    app.comm.deliver(data, "main", "第 44 周的数据查完了：活跃用户 +6%，留存持平。", {"hop": 1})
    await settle(app)
    app.comm.deliver(report, "main", "数据和风险都写进去了，下周计划还空着。", {"hop": 1})
    await settle(app)
    app.comm.deliver("main", report, "周报再加一段风险", {"hop": 0, "notify_when_idle": True})  # 写周报这轮结束 → 主聊天收到「已完成」
    await settle(app)
    app.comm.deliver(report, "main", "周报写好了，放在产物「第 44 周周报」。风险那段按你说的加上了。", {"hop": 1})
    await settle(app)
    if gone:
        ag.app.session_store.delete_session(data)


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default="/tmp/pam-comm-demo")
    ap.add_argument("--port", type=int, default=18810)
    ap.add_argument("--off", action="store_true")
    ap.add_argument("--gone", action="store_true")
    a = ap.parse_args()
    if not a.data.startswith("/tmp/"):
        sys.exit("数据目录只能在 /tmp 下（临时 Core，不碰 ~/.pam）")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    cfg = load_config(a.data)
    cfg.include_machine_status = False
    app = App(cfg, llm=DemoLLM())
    app.init()
    fresh = not app.db.one("SELECT 1 AS x FROM comm_deliveries LIMIT 1")
    app.modules.set("session_comm", True)
    if fresh:
        await seed(app, a.gone)
    if a.off:
        app.modules.set("session_comm", False)
    web_dir = Path(__file__).resolve().parents[2] / "web" / "dist"
    await serve(app, ["127.0.0.1"], a.port, web_dir, scheduler=False)


if __name__ == "__main__":
    asyncio.run(main())
