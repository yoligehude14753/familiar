# 巡检的搜索门槛（0.3.9.1）：heartbeat check 每个研究调用执行前过一遍，纯代码、不加模型调用。
# 线上 wf_c514a3be103c：冒烟对话被记成「他最近在读《冒烟测试 450226》」，巡检把它当"他在意的事"去 web_search 了四次，还 memory.search「冒烟测试-无人确认5 未建立」。
# - 查询像测试 / 冒烟内容（memory.looks_test）：web_search、web_fetch.open、memory.search 都拒；
# - 一次巡检联网（web_search + web_fetch.open）最多 heartbeat.max_searches 次；上限为 0 时，联网工具干脆不给。
# 搜什么、值不值得搜由模型按清单和他在意的事判断（steps/heartbeat_check）：代码不再拿查询去和目标 /「他在意的事」比字面（P-18）。
# 用法：gate = SearchGate.for_app(app, goals_text)；await wf.model(..., tools=gate.tools(HEARTBEAT_TOOLS), tool_gate=gate)
from __future__ import annotations

from typing import TYPE_CHECKING

from . import proactive_settings as ps
from ..mem.memory import looks_test

if TYPE_CHECKING:
    from ..app import App

WEB_TOOLS = ("web_search", "web_fetch.open")


class SearchGate:
    def __init__(self, max_searches: int):
        self.max = max(0, max_searches)
        self.used = 0
        self.refused: list[str] = []

    @classmethod
    def for_app(cls, app: "App", goals: str) -> "SearchGate":
        return cls(int(ps.pol().get("heartbeat.max_searches", 2)))

    def web_ok(self) -> bool:
        return self.max > 0

    def tools(self, tools: list[str]) -> list[str]:
        return tools if self.web_ok() else [t for t in tools if t not in WEB_TOOLS]

    def _refuse(self, why: str) -> str:
        self.refused.append(why)
        return why

    def __call__(self, name: str, args: dict) -> str | None:
        qs = args.get("queries") if isinstance(args.get("queries"), list) else []
        qs = [str(q) for q in [*qs, args.get("query"), args.get("url")] if q]
        if name in (*WEB_TOOLS, "memory.search") and looks_test(*qs):
            return self._refuse("这是测试 / 冒烟留下的内容，不是他在意的事：不查，这一项按没有可查的对象下结论。")
        if name not in WEB_TOOLS:
            return None
        if self.used >= self.max:
            return self._refuse(f"这次巡检的联网次数用完了（最多 {self.max} 次）：用已经查到的下结论。")
        self.used += 1
        return None

    def summary(self) -> dict:
        return {"web_calls": self.used, "refused": len(self.refused), "max_searches": self.max}
