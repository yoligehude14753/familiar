# 实测 compaction / memory flush 候选模型：同一段对话各跑 N 次，打印耗时与输出是否可用（有中文要点、无英文思考句）。
# 用法：uv run python scripts/probe_cheap_models.py [模型 ...]；环境变量 RELAY（默认 http://127.0.0.1:18790/v1）、ROUNDS（默认 2）
# 需要：~/.yoli/model-relay.token（只读取，不打印）
import asyncio
import json
import os
import pathlib
import re
import sys
import time

import httpx

RELAY = os.environ.get("RELAY", "http://127.0.0.1:18790/v1")
ROUNDS = int(os.environ.get("ROUNDS", "2"))
MODELS = sys.argv[1:] or ["grok-chat-fast", "Qwen3.5-397B-A17B", "gpt-oss-120b", "claude-opus-5.5"]
TRANSCRIPT = "\n".join([
    "user: 我下周三要去杭州出差，帮我记住我对海鲜过敏。",
    "assistant: 我记住了。要我帮你看看酒店吗？",
    "user: 先不用，周一早上提醒我买高铁票，二等座靠窗。",
    "assistant: 好，周一 9 点提醒你。",
    "user: 另外我在做 personal-ai-muse 项目，这周目标是把 agent core 跑通。",
    "assistant: 收到，我把它记成这周的目标。",
] * 4)
PROMPT = ("把下面的对话压缩成摘要，保留用户的目标、偏好、决定、待办和关键数字，丢掉寒暄。中文，不超过 200 字，"
          "然后另起一行输出 JSON：{\"flush\": [\"要长期记住的事实\", ...]}。\n\n" + TRANSCRIPT)


async def one(c: httpx.AsyncClient, tok: str, model: str) -> dict:
    t = time.monotonic()
    try:
        r = await c.post(f"{RELAY}/chat/completions", headers={"Authorization": f"Bearer {tok}"},
                         json={"model": model, "messages": [{"role": "user", "content": PROMPT}], "max_tokens": 1500})
        dt = round(time.monotonic() - t, 1)
        if r.status_code != 200:
            return {"model": model, "ok": False, "s": dt, "why": f"HTTP {r.status_code}"}
        text = ((r.json().get("choices") or [{}])[0].get("message") or {}).get("content") or ""
        usable = bool(re.search(r"[一-鿿]", text)) and "海鲜" in text and "flush" in text
        return {"model": model, "ok": usable, "s": dt, "chars": len(text), "head": text.strip()[:80]}
    except Exception as e:  # noqa: BLE001
        return {"model": model, "ok": False, "s": round(time.monotonic() - t, 1), "why": type(e).__name__}


async def main() -> None:
    tok = pathlib.Path("~/.yoli/model-relay.token").expanduser().read_text(encoding="utf-8").strip()
    async with httpx.AsyncClient(timeout=180, trust_env=False) as c:
        for m in MODELS:
            for _ in range(ROUNDS):
                print(json.dumps(await one(c, tok, m), ensure_ascii=False), flush=True)


asyncio.run(main())
