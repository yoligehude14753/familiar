# 按脚本回答的假模型：OpenAI 兼容的 /v1/chat/completions（非流式整包回），临时 Core 把它当唯一的 provider。
# 每个请求按系统提示认出是哪一步（管线步骤「后台管线里的一个内部步骤（workflow / step）」，或者对话 / 核实 / 交回回合），
# 交给当前用例设的 responder 回答；responder 返回字符串（正文）或 {"tool_calls": [(名字, 参数)], "text": ""}，可以是协程（用来拖住某一类回合）。
# 每次调用记一笔（时间、步骤、类别），用例拿它量「消息到了多久判上、判完多久开工」。
from __future__ import annotations

import asyncio
import inspect
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from aiohttp import web

STEP = re.compile(r"后台管线里的一个内部步骤（(\w+) / (\w+)）")


def tool_call(name: str, **args) -> dict:
    return {"text": "", "tool_calls": [(name, args)]}


def finish(**data) -> dict:
    """管线步骤交结果：pam.finish_step（线上名 pam__finish_step）。"""
    return tool_call("pam__finish_step", **data)


def text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(str(x.get("text") or "") for x in content if isinstance(x, dict))
    return ""


@dataclass
class Req:
    """一次模型调用：messages / tools 原样，加上认出来的步骤。"""
    messages: list[dict]
    tools: list[dict]
    at: float
    step: str = ""
    wall: float = field(default_factory=time.time)

    @property
    def system(self) -> str:
        return text_of(self.messages[0].get("content")) if self.messages else ""

    @property
    def context(self) -> str:
        """本轮上下文那条（「# 本轮上下文」开头的 user 消息），没有就空。"""
        for m in reversed(self.messages):
            c = text_of(m.get("content"))
            if m.get("role") == "user" and c.startswith("# 本轮上下文"):
                return c
        return ""

    @property
    def prompt(self) -> str:
        return self.system + ("\n\n" + self.context if self.context else "")

    @property
    def everything(self) -> str:
        return "\n".join(text_of(m.get("content")) for m in self.messages)

    @property
    def last_user(self) -> str:
        for m in reversed(self.messages):
            c = text_of(m.get("content"))
            if m.get("role") == "user" and not c.startswith("# 本轮上下文"):
                return c
        return ""

    @property
    def signal(self) -> str:
        """judge 提示里「信号（…）：」之后那段（触发正文 + 来源）。"""
        return self.prompt.split("信号（")[-1]

    def tool_names(self) -> list[str]:
        return [str((t.get("function") or {}).get("name") or "") for t in self.tools]

    def finish_props(self) -> dict:
        for t in self.tools:
            fn = t.get("function") or {}
            if fn.get("name") == "pam__finish_step":
                return (fn.get("parameters") or {}).get("properties") or {}
        return {}


def default_responder(r: Req) -> Any:
    if r.step:
        return finish(outcome="no_change", reason="查过")
    return "好的。"


@dataclass
class FakeModel:
    responder: Callable[[Req], Any] = default_responder
    calls: list[Req] = field(default_factory=list)
    port: int = 0
    _runner: web.AppRunner | None = None

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def reset(self, responder: Callable[[Req], Any] | None = None) -> None:
        self.responder = responder or default_responder
        self.calls = []

    def steps(self, name: str) -> list[Req]:
        return [c for c in self.calls if c.step == name]

    async def wait_for(self, pred: Callable[[Req], bool], timeout: float, after: float = 0.0) -> Req:
        end = time.monotonic() + timeout
        while True:
            for c in self.calls:
                if c.at >= after and pred(c):
                    return c
            if time.monotonic() > end:
                raise TimeoutError(f"{timeout:.0f}s 内假模型没收到要等的调用；收到过：{[c.step or 'turn' for c in self.calls[-12:]]}")
            await asyncio.sleep(0.2)

    async def start(self) -> None:
        app = web.Application(client_max_size=64 * 1024 * 1024)
        app.router.add_post("/v1/chat/completions", self._chat)
        app.router.add_post("/v1/embeddings", self._embed)
        app.router.add_get("/v1/models", self._models)
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]

    async def stop(self) -> None:
        if self._runner:
            await self._runner.cleanup()

    async def _models(self, request: web.Request) -> web.Response:
        return web.json_response({"object": "list", "data": [{"id": "fake-model", "object": "model"}]})

    async def _embed(self, request: web.Request) -> web.Response:
        body = await request.json()
        inp = body.get("input")
        n = len(inp) if isinstance(inp, list) else 1
        return web.json_response({"object": "list", "data": [{"object": "embedding", "index": i, "embedding": [0.0] * 8} for i in range(n)],
                                  "model": body.get("model") or "fake-model"})

    async def _chat(self, request: web.Request) -> web.Response:
        body = await request.json()
        msgs = body.get("messages") or []
        sysp = text_of(msgs[0].get("content")) if msgs else ""
        m = STEP.search(sysp)
        r = Req(msgs, body.get("tools") or [], time.monotonic(), f"{m.group(1)}/{m.group(2)}" if m else "")
        self.calls.append(r)
        try:
            out = self.responder(r)
            if inspect.isawaitable(out):
                out = await out
        except Exception as e:  # noqa: BLE001  脚本自己出错：回 500，Core 那边按模型出错处理，用例从结果上看得出来
            return web.json_response({"error": {"message": f"fake responder error: {type(e).__name__}: {e}"}}, status=500)
        return web.json_response(self._completion(out, body.get("model") or "fake-model"))

    @staticmethod
    def _completion(out: Any, model: str) -> dict:
        if isinstance(out, str):
            out = {"text": out}
        msg: dict = {"role": "assistant", "content": out.get("text") or ""}
        calls = out.get("tool_calls") or []
        if calls:
            msg["tool_calls"] = [{"id": f"call_{i}_{int(time.time() * 1000) % 10**8}", "type": "function",
                                  "function": {"name": n, "arguments": json.dumps(a, ensure_ascii=False)}} for i, (n, a) in enumerate(calls)]
        return {"id": f"chatcmpl-{int(time.time() * 1000)}", "object": "chat.completion", "created": int(time.time()), "model": model,
                "choices": [{"index": 0, "message": msg, "finish_reason": "tool_calls" if calls else "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20}}
