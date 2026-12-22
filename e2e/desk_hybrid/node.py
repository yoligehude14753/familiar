# 桌面混合执行验证用的 Core 启动器：真实的 `pam serve`（同一份入口、网关、调度器），只换三样——模型换成回放桩、
# 登记三个测试工具、关掉回复发出前的核对（vet，多一次模型调用）。数据目录、端口都由调用方给，不碰任何线上 / 日常数据。
# 用法：python node.py --data-dir <新建的测试数据目录> --port <端口>      （两台机器上各起一个：一个 [desktop] runtime=local，一个 cloud）
# 依赖：在 core/ 的虚拟环境里跑（uv run --project core python e2e/desk_hybrid/node.py …）；不含产品代码改动。
#
# 登记的测试工具（两边同名；placement 都是 cloud，Mac 本机真的执行就记一行 LOCAL_EXEC，验证脚本据此判错）：
#   test.cloud      approval=never   记一行 exec.jsonl，返回 {ok, value}
#   test.cloud_ask  approval=ask     同上，但要先过审批卡（竞态 2 用）
#   test.slow       approval=never   睡 args.seconds 秒（默认 30），被取消记 cancelled（M16 用）
# 每次真正执行都追加到 <数据目录>/exec.jsonl：{ts, tool, session, args, node, event}。
from __future__ import annotations

import asyncio
import json
import sys
import time
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from stub_llm import ScriptedLLM  # noqa: E402


def _args(argv: list[str]) -> Path:
    for i, a in enumerate(argv):
        if a == "--data-dir":
            return Path(argv[i + 1]).expanduser()
    raise SystemExit("缺 --data-dir")


def install_tools(app, node: str) -> None:
    from pam.base.tool_api import Tool

    log = app.cfg.data_dir / "exec.jsonl"

    def note(tool, ctx, args, event):
        with log.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": time.time(), "tool": tool, "session": ctx.session_id, "args": args, "node": node, "event": event}, ensure_ascii=False) + "\n")

    params = {"type": "object", "properties": {"value": {"type": "string"}, "seconds": {"type": "number"}}}

    def make(name, approval, run):
        async def handler(app_, ctx, args):
            note(name, ctx, args, "exec" if app_.cfg.core_role != "hybrid" else "LOCAL_EXEC")
            return await run(ctx, args)
        t = Tool(name, "验证用工具", params, handler, approval=approval)
        t.placement = "cloud"
        app.tools.register(t)

    async def plain(ctx, args):
        return {"ok": True, "value": args.get("value")}

    async def slow(ctx, args):
        try:
            await asyncio.sleep(float(args.get("seconds") or 30))
        except asyncio.CancelledError:
            note("test.slow", ctx, args, "cancelled")
            raise
        note("test.slow", ctx, args, "end")
        return {"ok": True}

    async def artifact(ctx, args):
        rel = f"artifacts/{uuid.uuid4().hex[:8]}/{args.get('value')}"
        app.ws.write(rel, "内容 line1\r\nline2 ✓\n")
        row = app.artifacts.register(rel, session_id=ctx.session_id)
        return {"ok": True, "artifact_id": row["artifact_id"]}

    make("test.cloud", "never", plain)
    make("test.artifact", "never", artifact)
    make("test.cloud_ask", "ask", plain)
    make("test.slow", "never", slow)


def main() -> int:
    import os

    os.environ["PAM__ENGINES__AUTOSETUP"] = "false"  # 禁用本机引擎发现（Strata / llama.cpp / ollama 的端口探测与自动接入）：测试 Core 绝不接管真实引擎
    os.environ["PAM_BROWSER_AUTOINSTALL"] = "0"
    data_dir = _args(sys.argv[1:])
    data_dir.mkdir(parents=True, exist_ok=True)
    from pam import app as app_mod
    from pam import cli
    from pam.turn import vet

    vet.DEFAULTS["enabled"] = False
    node = data_dir.name
    orig = app_mod.App.open.__func__

    def opened(cls, data_dir=None, llm=None, recover=True):
        stub = ScriptedLLM(Path(data_dir))
        app = orig(cls, data_dir, llm=stub, recover=recover)
        stub.ledger = app.ledger
        app.cfg.approval_timeout_s = max(float(app.cfg.approval_timeout_s), 120.0)
        install_tools(app, node)
        return app

    app_mod.App.open = classmethod(opened)
    return cli.main()


if __name__ == "__main__":
    raise SystemExit(main())
