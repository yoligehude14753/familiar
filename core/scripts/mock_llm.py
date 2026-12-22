#!/usr/bin/env python3
# 干什么：本地 OpenAI 兼容假模型（/v1/chat/completions SSE + /v1/models），压测与 bug 测试用，不调任何真模型。
# 怎么跑：uv run python scripts/mock_llm.py --port 18860 [--ttft-ms 300 --token-ms 15 --tokens 60]；也可 import 后 MockLLM(...).start()。
# 需要什么：aiohttp。行为：response_format=json_schema / tool_choice 指名工具 → 按 schema 生成最小合法 JSON；
#   用户消息含 [[invoke:<node>:<cmd>]] → 先回 device.invoke 工具调用，拿到工具结果后回文本；compaction / flush 请求回短摘要。
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import time

from aiohttp import web

TTFT_MS = float(os.environ.get("MOCK_TTFT_MS", 300))
TOKEN_MS = float(os.environ.get("MOCK_TOKEN_MS", 15))
TOKENS = int(os.environ.get("MOCK_TOKENS", 60))
INVOKE = re.compile(r"\[\[invoke:([\w.-]+):([\w.-]+)\]\]")


def instance(schema: dict, depth: int = 0):
    """按 JSON Schema 子集生成一个最小合法实例。"""
    if "anyOf" in schema:
        return instance(schema["anyOf"][0], depth)
    t = schema.get("type")
    if isinstance(t, list):
        t = next((x for x in t if x != "null"), t[0])
    if "enum" in schema:
        return schema["enum"][0]
    if t == "object" or (t is None and "properties" in schema):
        props = schema.get("properties") or {}
        keys = list(schema.get("required") or []) or ([] if depth > 2 else list(props))
        return {k: instance(props.get(k) or {"type": "string"}, depth + 1) for k in keys if k != "next_step_handoff"}
    if t == "array":
        n = max(1, int(schema.get("minItems") or 0)) if depth < 3 else int(schema.get("minItems") or 0)
        return [instance(schema.get("items") or {"type": "string"}, depth + 1) for _ in range(n)]
    if t in ("integer", "number"):
        return int(schema.get("minimum") or 1) if "minimum" in schema else 3
    if t == "boolean":
        return True
    return "压测占位内容"


class MockLLM:
    def __init__(self, port: int = 0, ttft_ms: float = TTFT_MS, token_ms: float = TOKEN_MS, tokens: int = TOKENS):
        self.port, self.ttft, self.tok_s, self.tokens = port, ttft_ms / 1000, token_ms / 1000, tokens
        self.calls = 0
        self.prompt_chars: list[int] = []  # 每次 chat 请求的消息总字符（看上下文长度）
        self.inflight = 0
        self.max_inflight = 0
        self.runner: web.AppRunner | None = None

    def make(self) -> web.Application:
        a = web.Application(client_max_size=64 * 1024 * 1024)
        a.router.add_post("/v1/chat/completions", self.h_chat)
        a.router.add_get("/v1/models", lambda r: web.json_response({"data": [{"id": "mock-model"}]}))
        a.router.add_get("/stats", lambda r: web.json_response({"calls": self.calls, "max_inflight": self.max_inflight,
                                                                "prompt_chars": self.prompt_chars[-1000:]}))
        return a

    async def start(self) -> "MockLLM":
        self.runner = web.AppRunner(self.make(), access_log=None)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", self.port)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]
        return self

    async def stop(self) -> None:
        if self.runner:
            await self.runner.cleanup()

    def _plan(self, body: dict) -> dict:
        msgs = body.get("messages") or []
        sys_text = str(msgs[0].get("content") if msgs else "")
        rf, tc = body.get("response_format"), body.get("tool_choice")
        if rf and rf.get("type") == "json_schema":
            return {"text": json.dumps(instance(rf["json_schema"]["schema"]), ensure_ascii=False)}
        tools = {t["function"]["name"]: t["function"] for t in body.get("tools") or []}
        if isinstance(tc, dict) and tc.get("function", {}).get("name") in tools:
            name = tc["function"]["name"]
            return {"call": (name, instance(tools[name].get("parameters") or {}))}
        if tc == "required":
            fin = next((n for n in tools if n.endswith("finish_step")), None)
            if fin:
                return {"call": (fin, instance(tools[fin].get("parameters") or {}))}
        if msgs and msgs[-1].get("content") == "输出摘要。":  # compaction 请求
            return {"text": "早前对话摘要：用户在做压测。", "n": 1}
        last_user = next((m for m in reversed(msgs) if m.get("role") == "user"), {})
        m = INVOKE.search(str(last_user.get("content") or ""))
        if m and msgs[-1].get("role") == "user":
            dev = next((n for n in tools if n.replace("__", ".") == "device.invoke"), None)
            if dev:
                return {"call": (dev, {"node_id": m.group(1), "command": m.group(2), "params": {}})}
        return {"text": None}

    async def h_chat(self, req: web.Request) -> web.StreamResponse:
        body = await req.json()
        self.calls += 1
        self.prompt_chars.append(sum(len(str(m.get("content") or "")) for m in body.get("messages") or []))
        self.inflight += 1
        self.max_inflight = max(self.max_inflight, self.inflight)
        try:
            plan = self._plan(body)
            resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await resp.prepare(req)
            await asyncio.sleep(self.ttft if body.get("max_tokens") != 8 else 0.01)

            async def send(delta: dict, finish=None):
                ch = {"index": 0, "delta": delta, **({"finish_reason": finish} if finish else {})}
                await resp.write(f"data: {json.dumps({'model': 'mock-model', 'choices': [ch]}, ensure_ascii=False)}\n\n".encode())

            if "call" in plan:
                name, args = plan["call"]
                await send({"tool_calls": [{"index": 0, "id": f"call_{self.calls}", "type": "function",
                                            "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}]}, "tool_calls")
            elif plan.get("text") is not None and "n" not in plan:
                await send({"content": plan["text"]}, "stop")
            else:
                n = plan.get("n") or self.tokens
                text = plan.get("text")
                for i in range(n):
                    await send({"content": text if text else "测" + chr(0x4E00 + i % 2000)})
                    if self.tok_s:
                        await asyncio.sleep(self.tok_s)
                await send({}, "stop")
            usage = {"prompt_tokens": self.prompt_chars[-1] // 2, "completion_tokens": self.tokens}
            await resp.write(f"data: {json.dumps({'choices': [], 'usage': usage})}\n\ndata: [DONE]\n\n".encode())
            return resp
        except (ConnectionResetError, ConnectionError):  # Core 取消了这次请求（chat.cancel / 关停）
            return web.Response(status=499)
        finally:
            self.inflight -= 1


async def _main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=18860)
    ap.add_argument("--ttft-ms", type=float, default=TTFT_MS)
    ap.add_argument("--token-ms", type=float, default=TOKEN_MS)
    ap.add_argument("--tokens", type=int, default=TOKENS)
    a = ap.parse_args()
    m = await MockLLM(a.port, a.ttft_ms, a.token_ms, a.tokens).start()
    print(f"mock llm http://127.0.0.1:{m.port}/v1  ttft={a.ttft_ms}ms token={a.token_ms}ms x{a.tokens}", flush=True)
    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(_main())
