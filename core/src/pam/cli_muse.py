# 第二轮新增的 CLI 子命令：relationships / dream / studying / skills / connectors（逆向 H5–H7）。cli.py 只加注册点。
# 用法：pam relationships run|show；pam dream run|show；pam studying run [--force]；pam skills list|search|audit；pam connectors list|search|status <id>
from __future__ import annotations

import json

from .store.workspace import ALIGNMENT_SYNTHESIS, GROUPS_INDEX, PEOPLE_INDEX


def _j(v) -> None:
    print(json.dumps(v, ensure_ascii=False, indent=2, default=str), flush=True)


def _steps(app, run_id: str) -> None:
    for s in app.db.all("SELECT step, kind, status, model, substr(output,1,160) AS o, error FROM workflow_steps WHERE run_id=? ORDER BY id", (run_id,)):
        print(f"  {s['step']:<26} {s['kind']:<8} {s['status']:<9} {s['model'] or '-':<34} {(s['error'] or s['o'] or '')[:120]}", flush=True)


async def _run(app, coro, stream_any) -> dict:
    r = await stream_any(app, coro)
    print(f"run {r['run_id']} outcome={r['outcome']}  {r.get('summary', '')}", flush=True)
    _steps(app, r["run_id"])
    return r


async def cmd_relationships(app, a, stream_any) -> None:
    if a.op == "run":
        await _run(app, app.relationships.run(trigger="manual", force=a.force), stream_any)
    print("--- " + PEOPLE_INDEX + " ---\n" + (app.ws.read(PEOPLE_INDEX) or "（无）"))
    print("--- " + GROUPS_INDEX + " ---\n" + (app.ws.read(GROUPS_INDEX) or "（无）"))


async def cmd_dream(app, a, stream_any) -> None:
    if a.op == "run":
        r = await _run(app, app.alignment.run(trigger="manual", force=a.force), stream_any)
        for f in r.get("files") or []:
            print(f"  写入 {f}")
    print("--- " + ALIGNMENT_SYNTHESIS + " ---\n" + (app.ws.read(ALIGNMENT_SYNTHESIS) or "（无）"))


async def cmd_studying(app, a, stream_any) -> None:
    r = await _run(app, app.studying.run(trigger="manual", force=a.force), stream_any)
    for n in r.get("notes") or []:
        print(f"  笔记 {n}")
    for x in r.get("letters") or []:
        if x:
            print(f"  简报 {x['path']}（{x['artifact_id']}）")
    for x in r.get("leads") or []:
        print(f"  线索 {x['title']}：{x['why_durable']}")


async def cmd_skills(app, a, stream_any) -> None:
    if a.op == "list":
        for s in app.skills.list(include_retired=True):
            tag = "学到的" if s["learned"] else ("内置" if s["builtin"] else "自定义")
            print(f"{s['name']:<26} [{tag}/{s['status']}] {'常驻' if s['include_in_prompt'] else '检索'}  {s['description'][:80]}")
    elif a.op == "search":
        _j(app.skills.search(" ".join(a.query)))
    elif a.op == "audit":
        r = await _run(app, app.skill_audit.run(trigger="manual", force=a.force), stream_any)
        _j(r.get("installed"))


async def cmd_connectors(app, a, stream_any) -> None:
    if a.op == "list":
        for c in app.connectors.list():
            st = {"connected": "已连接", "disconnected": "已断开", "not_configured": "未配置"}.get(c["state"], c["state"])
            print(f"{c['id']:<18} {st}  {c['description'][:70]}  bin={' '.join(c['bins'])}")
        print(f"凭据配置文件：{app.connectors.config_path}")
    elif a.op == "search":
        _j(app.connectors.search(" ".join(a.query)))
    elif a.op == "status":
        c = app.connectors.get(a.id)
        if not c or not c["bins"]:
            raise KeyError(f"连接器不存在或没有命令行：{a.id}")
        r = await app.procs.run("cli", f"{c['bins'][0]} status")
        print(r.get("output", "").strip() or json.dumps(r, ensure_ascii=False))


def add_parsers(sub) -> None:
    for name in ("relationships", "dream"):
        x = sub.add_parser(name)
        xs = x.add_subparsers(dest="op", required=True)
        xs.add_parser("run").add_argument("--force", action="store_true")
        xs.add_parser("show")
    sub.add_parser("studying").add_argument("--force", action="store_true", help="不管到期与否，选活跃目标学一次")
    sk = sub.add_parser("skills")
    ss = sk.add_subparsers(dest="op", required=True)
    ss.add_parser("list")
    ss.add_parser("search").add_argument("query", nargs="+")
    ss.add_parser("audit").add_argument("--force", action="store_true")
    co = sub.add_parser("connectors")
    cs = co.add_subparsers(dest="op", required=True)
    cs.add_parser("list")
    cs.add_parser("search").add_argument("query", nargs="+")
    cs.add_parser("status").add_argument("id")


def handlers(stream_any) -> dict:
    def bind(fn):
        async def h(app, a):
            await fn(app, a, stream_any)
        return h
    return {k: bind(v) for k, v in {"relationships": cmd_relationships, "dream": cmd_dream, "studying": cmd_studying,
                                     "skills": cmd_skills, "connectors": cmd_connectors}.items()}


__all__ = ["add_parsers", "handlers"]
