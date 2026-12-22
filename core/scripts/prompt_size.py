"""量「聊天受众下系统提示 + 工具 schema」的总字数（改提示词、改工具定义前后各跑一次对比）。
用法：cd core && PYTHONPATH=src python scripts/prompt_size.py [--json out.json]
临时数据目录里起一个 App（假 LLM、不连网、不碰线上库），只量包内默认的提示词和工具定义，不输出聊天内容。
口径：系统提示 = agent.prompt.build_prompt 的系统部分（每轮逐字节相同的前缀）；本轮上下文另列；工具 schema = openai_schemas(lazy=True) 序列化后的字数。"""
from __future__ import annotations

import json
import asyncio
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "tests"))
sys.path.insert(0, str(HERE.parent / "src"))

from conftest import FakeLLM  # noqa: E402

from pam.app import App  # noqa: E402
from pam.conf.config import load_config  # noqa: E402
from pam.base.tool_api import ToolContext, ALLOW_ALL, NO_TURN, Origin  # noqa: E402

KINDS = ("main", "side")  # 聊天受众：主聊天 / 旁聊


def size(s: str) -> int:
    return len(s)


async def measure() -> dict:
    out: dict = {}
    with tempfile.TemporaryDirectory() as td:
        cfg = load_config(Path(td) / "pam")
        cfg.include_machine_status = False
        cfg.relay_auto = False
        app = App(cfg, llm=FakeLLM())
        app.init()
        try:
            for kind in KINDS:
                sid = "main" if kind == "main" else app.session_store.new_session("side")
                try:
                    system, turn = app.agent.prompt.build_prompt(sid, "你好", None)
                except Exception as e:  # 旁聊建不起来就跳过，只量主聊天
                    out[kind] = {"error": repr(e)[:120]}
                    continue
                s = app.session_store.session(sid)
                ctx = ToolContext(sid, audience="chat" if kind == "main" else "side", depth=s.get("depth") or 0, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
                schemas = app.tools.openai_schemas(audience=ctx.audience, depth=ctx.depth, app=app, ctx=ctx, lazy=True)
                per_tool = {x["function"]["name"]: size(json.dumps(x, ensure_ascii=False)) for x in schemas}
                out[kind] = {"system": size(system), "turn_context": size(turn), "schemas": sum(per_tool.values()), "tools": len(schemas),
                             "total": size(system) + sum(per_tool.values()), "per_tool": per_tool}
            # 不带 ctx 的全量（懒加载关掉）：所有受众都用得着的工具定义一共多大，看哪几个工具说明最重
            full = app.tools.openai_schemas(audience="chat", depth=0)
            out["all_chat_tools_unloaded_total"] = sum(size(json.dumps(x, ensure_ascii=False)) for x in full)
        finally:
            await app.close()
    return out


def main() -> None:
    r = asyncio.run(measure())
    for k in KINDS:
        v = r.get(k, {})
        if "error" in v:
            print(f"{k}: {v['error']}")
            continue
        print(f"{k}: 系统提示 {v['system']} + 工具 schema {v['schemas']}（{v['tools']} 个）= {v['total']} 字；本轮上下文另 {v['turn_context']} 字")
        print("   工具：" + "，".join(f"{n} {c}" for n, c in sorted(v["per_tool"].items(), key=lambda kv: -kv[1])))
    print(f"聊天受众全部工具都加载时的 schema 总字数：{r['all_chat_tools_unloaded_total']}")
    if "--json" in sys.argv:
        Path(sys.argv[sys.argv.index("--json") + 1]).write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
