#!/usr/bin/env python3
# 干什么：本机临时 Core（假模型、/tmp 数据、随包真实灵感目录），给 Android 灵感弹层截图用；预先添加一项，让列表 / 详情能看到「已添加」。
# 怎么跑：cd core && uv run python ../android/scripts/inspiration_sheet_core.py --data /tmp/<全新目录> --port 18877
# 需要：core 的 uv 环境；只监听 127.0.0.1，不读 ~/.pam、不调上游模型。
from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from pam.app import App
from pam.conf.config import load_config
from pam.entry.gateway import serve
from pam.model.llm import LLMResult

PRE_ADDED = "a-099"  # 截图里展示「已添加」的那一项（随包 showcase）


class FakeLLM:
    async def chat(self, messages, *, role="chat", tools=None, on_text=None, **kw):
        text = "收到。" if role in ("chat", "subagent") else ""
        if text and on_text:
            r = on_text(text)
            if hasattr(r, "__await__"):
                await r
        return LLMResult(text=text, model="fake", usage={"prompt_tokens": 1, "completion_tokens": 1})

    async def chat_json(self, messages, *, role, model=None):
        return {}


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--port", type=int, default=18877)
    a = ap.parse_args()
    data = Path(a.data)
    if not str(data).startswith("/tmp/") or data.exists():
        sys.exit("数据目录必须是 /tmp 下全新的目录")
    cfg = load_config(str(data))
    cfg.include_machine_status = False
    app = App(cfg, llm=FakeLLM())
    app.init()
    app.modules.set("inspiration", True)
    ids = [e["id"] for e in app.inspiration.list()["entries"]]
    print(f"inspiration entries={len(ids)}", flush=True)
    if PRE_ADDED in ids:
        app.inspiration.add(PRE_ADDED)
    empty_web = data / "web"
    empty_web.mkdir()
    await serve(app, ["127.0.0.1"], a.port, empty_web, scheduler=False)


if __name__ == "__main__":
    asyncio.run(main())
