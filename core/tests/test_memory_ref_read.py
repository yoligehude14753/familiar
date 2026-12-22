# 检索结果的 ref 原样交给 memory.get 能读回那一块；ref 的含义由记忆模块解释（分块走索引，行区间按文件行）。
# 用法：cd core && uv run pytest tests/test_memory_ref_read.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext


async def _memory_get(app, ref: str) -> dict:
    args = {"ref": ref}
    tool = app.tools.get("memory.get", args)
    return await tool.handler(app, ToolContext("main", audience="chat", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), args)


async def test_search_hit_ref_reads_back_the_hit_chunk(app):
    app.ws.path("MEMORY.md").write_text("# 近况\n- 最近在练习手冲咖啡\n\n# 长期事实\n- 养了一只叫团子的橘猫\n", encoding="utf-8")
    app.memory.reindex()
    hits = [hit for hit in app.memory.search_many(["团子"], top_k=5) if hit["ref"].startswith("MEMORY.md#")]
    assert hits, "MEMORY.md 的分块应该能被检索到"
    result = await _memory_get(app, hits[0]["ref"])
    assert result["text"] == hits[0]["text"]
    assert "团子" in result["text"] and "手冲咖啡" not in result["text"]


async def test_line_range_ref_reads_only_requested_lines(app):
    app.ws.path("memory").mkdir(exist_ok=True)
    app.ws.path("memory/2026-11-03.md").write_text("\n".join(f"第 {number} 行" for number in range(1, 11)) + "\n", encoding="utf-8")
    result = await _memory_get(app, "memory/2026-11-03.md#L3-L4")
    assert result["text"].split("\n\n", 1)[0].splitlines() == ["第 3 行", "第 4 行"]
    assert app.memory.get("memory/2026-11-03.md#L3").splitlines()[0] == "1| 第 1 行"


async def test_unindexed_chunk_ref_is_not_found_instead_of_whole_file(app):
    app.ws.path("MEMORY.md").write_text("# 近况\n- 只有这一块\n", encoding="utf-8")
    app.memory.reindex()
    result = await _memory_get(app, "MEMORY.md#99")
    assert "error" in result
