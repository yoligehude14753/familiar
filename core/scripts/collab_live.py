# 干什么：协作类模块（docs/design/collab.md）真模型冒烟：跨会话通信、工作流、多 Bot 群聊各跑一条主路径，打印实际输出和自动判定。
# 怎么跑：cd core && uv run python scripts/collab_live.py   （COLLAB_GROUPS=comm,workflow,groups 只跑部分；COLLAB_KEEP=1 保留临时目录）
# 需要：~/.pam/config.toml 里的模型（默认 heyi Qwen 隧道 127.0.0.1:18792）；只复制模型配置到临时数据目录，不碰用户实例数据。
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import tempfile
import time
from pathlib import Path

from pam.app import App
from pam.entry.rpc import Rpc
from pam.base.tool_api import ToolContext

CONFIG = Path(os.environ.get("COLLAB_CONFIG", "~/.pam/config.toml")).expanduser()
KEEP = os.environ.get("COLLAB_KEEP") == "1"
GROUPS = [g for g in os.environ.get("COLLAB_GROUPS", "comm,workflow,groups").split(",") if g]
results: list[tuple[str, bool, str]] = []


def judge(cid: str, ok: bool, why: str) -> None:
    results.append((cid, bool(ok), why))
    print(f"    {'PASS' if ok else 'FAIL'} {cid}: {why}")


def new_app(tag: str, modules: list[str]) -> tuple[App, Path]:
    tmp = Path(tempfile.mkdtemp(prefix=f"pam-collab-{tag}-"))
    (tmp / "config.toml").write_text(CONFIG.read_text(encoding="utf-8"), encoding="utf-8")
    app = App.open(str(tmp))
    for m in modules:
        app.modules.set(m, True)
    return app, tmp


async def close(app: App, tmp: Path) -> None:
    await app.close()
    if not KEEP:
        shutil.rmtree(tmp, ignore_errors=True)


async def wait_for(cond, timeout: float, step: float = 0.5):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        v = cond()
        if asyncio.iscoroutine(v):
            v = await v
        if v:
            return v
        await asyncio.sleep(step)
    return None


def texts(app: App, sid: str, role: str = "assistant", since: float = 0) -> list[str]:
    return [r["content"] for r in app.db.all("SELECT content FROM messages WHERE session_id=? AND role=? AND created_at>=? AND TRIM(content)!='' ORDER BY created_at",
                                             (sid, role, since))]


def tools_used(app: App, sid: str, since: float) -> list[str]:
    rows = app.db.all("SELECT tool_calls FROM messages WHERE session_id=? AND tool_calls IS NOT NULL AND created_at>=?", (sid, since))
    return [c["function"]["name"] for r in rows for c in json.loads(r["tool_calls"] or "[]")]


async def turn(app: App, text: str, sid: str | None = None) -> dict:
    sid = sid or app.session_store.main_session_id()
    t0 = time.time()
    r = await app.agent.run_turn(text, session_id=sid)
    out = "\n".join(texts(app, sid, since=t0))
    print(f"  > {text}\n    回复（{time.time() - t0:.1f}s，{r.get('status')}）：{out[:300]}\n    工具：{tools_used(app, sid, t0)}")
    return {"text": out, "tools": tools_used(app, sid, t0), "t0": t0, "status": r.get("status")}


def canon(n: str) -> str:
    return n.replace("__", ".").lower()


async def auto_approve(app: App, stop: asyncio.Event, tools: tuple[str, ...]) -> None:
    """冒烟里扮演用户：只批准指定工具的审批（工作流 workflow.run），其余不动。"""
    while not stop.is_set():
        for r in app.db.all("SELECT approval_id, tool FROM approvals WHERE status='pending'"):
            if canon(r["tool"]) in tools:
                try:
                    app.sentinel.decide(r["approval_id"], "allow_once")
                    print(f"    （冒烟替用户批准 {r['tool']} {r['approval_id']}）")
                except Exception as e:  # noqa: BLE001
                    print(f"    批准失败 {r['approval_id']}: {e!r}")
        await asyncio.sleep(0.5)


# ---------------- 场景 ----------------
async def g_comm() -> None:
    print("\n== 跨会话通信 session_comm ==")
    app, tmp = new_app("comm", ["session_comm"])
    try:
        Rpc(app, background=asyncio.ensure_future)
        side = app.session_store.new_session("side", title="写周报")
        app.session_store.add_message(side, "user", "这个旁聊负责写第 44 周周报。")
        r = await turn(app, "让「写周报」那个旁聊在周报里加一段风险，说明下周 API 迁移可能延期。用跨会话消息发给它，发完告诉我。")
        judge("comm.工具", any(canon(n) == "comm.send" for n in r["tools"]), f"主聊天调了 {r['tools']}")
        d = app.db.one("SELECT * FROM comm_deliveries ORDER BY created_at DESC LIMIT 1")
        judge("comm.投递", bool(d) and d["to_session"] == side and d["status"] in ("delivered", "queued"), f"delivery={dict(d) if d else None}")
        got = await wait_for(lambda: app.db.one("SELECT 1 AS x FROM messages WHERE session_id=? AND role='user' AND json_extract(meta,'$.comm.delivery_id') IS NOT NULL", (side,)), 30)
        judge("comm.到达", bool(got), "旁聊收到带来源的消息")
        rep = await wait_for(lambda: texts(app, side, since=r["t0"]), 180)
        judge("comm.开轮", bool(rep), f"旁聊回复：{(rep or [''])[-1][:160]}")
        judge("comm.不重复", app.db.one("SELECT COUNT(*) AS n FROM comm_deliveries")["n"] == 1, "只投了一次")
    finally:
        await close(app, tmp)


async def g_workflow() -> None:
    print("\n== 工作流 workflows ==")
    app, tmp = new_app("wf", ["workflows", "session_comm"])
    stop = asyncio.Event()
    ap = asyncio.ensure_future(auto_approve(app, stop, ("workflow.run",)))
    try:
        Rpc(app, background=asyncio.ensure_future)
        r = await turn(app, "用工作流并行派两个 agent：一个用三句话解释 TCP，一个用三句话解释 UDP，最后汇总成一张对比。直接跑。")
        judge("wf.工具", any(canon(n) == "workflow.run" for n in r["tools"]), f"调了 {r['tools']}")
        run = await wait_for(lambda: app.db.one("SELECT * FROM wf_runs ORDER BY created_at DESC LIMIT 1"), 10)
        judge("wf.建运行", bool(run), f"run={run['run_id'] if run else None}")
        if run:
            done = await wait_for(lambda: (x := app.db.one("SELECT * FROM wf_runs WHERE run_id=?", (run["run_id"],))) and x["status"] not in ("pending", "running") and x, 600, 2)
            judge("wf.跑完", bool(done) and done["status"] == "done", f"status={done['status'] if done else 'timeout'} agents={done['agents_done'] if done else '?'} err={(done or {}).get('error')}")
            steps = app.db.all("SELECT label, status FROM wf_steps WHERE run_id=?", (run["run_id"],))
            judge("wf.步骤", len([s for s in steps if s["status"] == "done"]) >= 2, f"steps={[(s['label'], s['status']) for s in steps]}")
            note = await wait_for(lambda: app.db.one("SELECT content FROM messages WHERE session_id='main' AND json_extract(meta,'$.comm.origin')='workflow_done' OR (session_id='main' AND content LIKE '%[工作流更新]%')"), 60)
            judge("wf.完成通知", bool(note), "主聊天收到完成通知")
            reply = await wait_for(lambda: [t for t in texts(app, "main", since=(done or run)["ended_at"] or 0)], 180)
            judge("wf.回复用户", bool(reply), f"{(reply or [''])[-1][:200]}")
    finally:
        stop.set()
        await asyncio.gather(ap, return_exceptions=True)
        await close(app, tmp)


async def g_groups() -> None:
    print("\n== 多 Bot 与群聊 bots / groups ==")
    app, tmp = new_app("groups", ["bots", "groups", "session_comm"])
    try:
        rpc = Rpc(app, background=asyncio.ensure_future)
        g = await rpc.call("groups.create", {"name": "周报小组", "new_bots": [{"name": "研究员", "purpose": "查资料、给数据和出处"},
                                                                             {"name": "文案", "purpose": "把材料写成通顺的中文段落"}]})
        g = g["group"]
        sid = g["session_id"]
        ids = {b["name"]: b["bot_id"] for b in (await rpc.call("bots.list", {}))["bots"]}
        judge("groups.建群", {"研究员", "文案"} <= set(ids), f"group={g['group_id']} bots={list(ids)}")

        def posts(since: float) -> list[tuple[str, str]]:
            return [(r["b"], r["content"]) for r in app.db.all(
                "SELECT json_extract(meta,'$.bot_id') AS b, content FROM messages WHERE session_id=? AND role='assistant' AND created_at>=? ORDER BY created_at", (sid, since))]

        async def settle(since: float, timeout: float = 240) -> list[tuple[str, str]]:
            await wait_for(lambda: posts(since), timeout, 2)
            await wait_for(lambda: not app.groups.typing.get(g["group_id"]), timeout, 2)  # 所有成员这一轮都处理完
            return posts(since)

        t0 = time.time()
        await rpc.call("chat.stream", {"session_id": sid, "text": "@研究员 HTTP/3 用的是什么传输协议？一句话。"})
        p1 = await settle(t0)
        print(f"    @研究员 → {[(b, c[:80]) for b, c in p1]}")
        judge("groups.@路由", bool(p1) and {b for b, _ in p1} == {ids["研究员"]}, "只有被 @ 的研究员发言")

        t1 = time.time()
        await rpc.call("chat.stream", {"session_id": sid, "text": "大家各说一句：周报开头该写什么？"})
        p2 = await settle(t1)
        print(f"    没 @ → {[(b, c[:80]) for b, c in p2]}")
        who = {b for b, _ in p2}
        judge("groups.全员处理", len(who) >= 1, f"发言的 Bot {who}（可以有人 pass）")
        per = {b: sum(1 for x, _ in p2 if x == b) for b in who}
        judge("groups.每轮上限", all(n <= 2 for n in per.values()), f"每个 Bot 条数 {per}")
        judge("groups.不进群会话的工具噪音", not [c for _, c in p2 if "groups.post" in c or "groups__post" in c], "群里只有最终发言")
    finally:
        await close(app, tmp)


async def main() -> None:
    for g in GROUPS:
        try:
            await {"comm": g_comm, "workflow": g_workflow, "groups": g_groups}[g]()
        except Exception as e:  # noqa: BLE001  一组崩了照样跑下一组
            judge(f"{g}.异常", False, repr(e)[:300])
    ok = sum(1 for _, k, _ in results if k)
    print(f"\n== 汇总 {ok}/{len(results)} 通过 ==")
    for cid, k, why in results:
        if not k:
            print(f"  FAIL {cid}: {why}")


if __name__ == "__main__":
    asyncio.run(main())
