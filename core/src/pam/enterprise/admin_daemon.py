# 独立管理进程 familiar-admin（WP-09 / WP-12）。
#
# 这台电脑上只有 1 份：由专用 OS 管理账号运行，跟每个同事自己的标准用户实例完全分开。
# 起来的第一个动作就是校验监听地址（net_guard.assert_bind_allowed）：配成 0.0.0.0、:: 或公网地址 → exit 78，
# 端口都还没 bind 就退。允许的只有回环与 Tailnet。
#
# 对外只有治理视图（Admin Console 专用）：
#   GET /v1/admin/health     活着的证据（不需要管理员模式）
#   GET /v1/admin/overview   实例数、策略快照、管理员模式状态（需要管理员模式）
#   GET /v1/admin/instances  本机各标准用户实例与设备总览（需要管理员模式）
#   POST /v1/admin/devices/{id}/revoke  紧急撤销（需要管理员模式，写策略文件，标准用户下一次请求 401）
#
# 命令：pam-admin serve | pam-admin audit verify | pam-admin instances list | pam-admin policy show
#       pam-admin break-glass enter|status|exit
# import 时只定义常量与函数；不读文件、不开 socket、不注册方法（aiohttp 的 import 本身无副作用）。
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Sequence

from aiohttp import web

from . import audit_chain, break_glass, discovery, net_guard, policy_loader, readonly_proxy
from .errors import GovError

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 18860  # 管理面自己的端口；不碰 18810/18811/18840（那些是标准用户实例与网关的）
HOST_ENV = "FAMILIAR_ADMIN_HOST"
PORT_ENV = "FAMILIAR_ADMIN_PORT"
EDITION_NAME = "enterprise"


# ---------------------------------------------------------------- 数据面（纯函数，HTTP 与 RPC 共用）
def overview(*, instances_root: Path | str | None = None, policy_path: Path | str | None = None,  # default-ok: None = 走默认策略路径 / FAMILIAR_ENTERPRISE_POLICY（不是「没有策略文件」）
             clock: break_glass.Clock | None = None) -> dict[str, Any]:
    """治理总览：只有计数和策略快照，不含任何人的项目内容。

    用户名是跨用户信息（instances() 那条「要管理员模式」的规矩同样管这里）：没有管理员模式时只给计数，
    名单留空并标 users_redacted —— 否则 Tailnet 上任何一台设备 curl 一下就能把全机用户名列走。
    """
    policy = policy_loader.load(policy_path)
    rows = discovery.list_instances(instances_root, clock=None if clock is None else clock())
    active = break_glass.STATE.current() is not None
    return {
        "edition": EDITION_NAME,
        "bind_policy": {"loopback": ["127.0.0.0/8", "::1"], "tailnet": ["100.64.0.0/10", "fd7a:115c:a1e0::/48"]},
        "break_glass": break_glass.STATE.status(),
        "policy": policy.to_dict(),
        "instances": {"count": len(rows), "users": [row["user"] for row in rows] if active else [],
                      "users_redacted": not active},
        "views": ["instances", "handover", "cross_user_readonly", "policy_and_audit"],
    }


def instances(*, instances_root: Path | str | None = None, clock: break_glass.Clock | None = None) -> dict[str, Any]:
    """实例与设备总览：先要管理员模式（跨用户信息，不是公开面板）。"""
    break_glass.require_active(clock=clock)
    return discovery.summary(instances_root, clock=None if clock is None else clock())


def _json_error(error: GovError) -> web.Response:
    return web.json_response(error.body(), status=error.status)


def build_app(*, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT,
              instances_root: Path | str | None = None,
              policy_path: Path | str | None = None,  # default-ok: None = 走默认策略路径 / FAMILIAR_ENTERPRISE_POLICY（不是「没有策略文件」）
              audit_path: Path | str | None = None) -> web.Application:
    """最小 HTTP 面。每一步都先过 net_guard：build 时不 bind，但地址已经定死了。"""
    net_guard.assert_bind_allowed(host)
    audit_file = Path(audit_path) if audit_path else break_glass.audit_log_path()

    async def health(request: web.Request) -> web.Response:
        return web.json_response({"ok": True, "edition": EDITION_NAME, "bind_host": host, "port": port,
                                  "active": break_glass.STATE.status()["active"]})

    async def admin_overview(request: web.Request) -> web.Response:
        try:
            return web.json_response(overview(instances_root=instances_root, policy_path=policy_path))
        except GovError as error:
            return _json_error(error)

    async def admin_instances(request: web.Request) -> web.Response:
        try:
            rows = instances(instances_root=instances_root)
        except GovError as error:
            return _json_error(error)
        rows["audit_path"] = str(audit_file)
        return web.json_response(rows)

    async def revoke_device(request: web.Request) -> web.Response:
        device_id = str(request.match_info.get("device_id") or "")
        try:
            token = break_glass.require_active()
            # 撤销设备是治理动作：先落审计（写不进去就 503，策略文件不动），再改策略
            audit_chain.append(break_glass.audit_entry_for(token, kind="device_revoke", device_id=device_id),
                               path=audit_file)
            updated = policy_loader.revoke_device(device_id, policy_path)
        except GovError as error:
            return _json_error(error)
        return web.json_response({"revoked_devices": list(updated.revoked_devices)})

    async def readonly_write(request: web.Request) -> web.Response:
        try:
            readonly_proxy.guard_write(request.method.lower())
        except GovError as error:
            return _json_error(error)
        return web.json_response({})  # pragma: no cover - guard_write 总是抛

    app = web.Application()
    app.add_routes([
        web.get("/v1/admin/health", health),
        web.get("/v1/admin/overview", admin_overview),
        web.get("/v1/admin/instances", admin_instances),
        web.post("/v1/admin/devices/{device_id}/revoke", revoke_device),
        web.put("/v1/admin/cross_user/{tail:.*}", readonly_write),
        web.post("/v1/admin/cross_user/{tail:.*}", readonly_write),
    ])
    return app


def serve(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT, *, check_only: bool = False,
          instances_root: Path | str | None = None, audit_path: Path | str | None = None) -> int:
    """起管理进程。地址不合法 → exit 78（SystemExit 由 main 收成返回码）。"""
    net_guard.assert_bind_allowed(host)
    if not 1 <= int(port) <= 65535:
        raise GovError("bad_request", "端口要落在 1…65535", port=port)
    if check_only:
        build_app(host=host, port=int(port), instances_root=instances_root, audit_path=audit_path)
        return 0
    app = build_app(host=host, port=int(port), instances_root=instances_root, audit_path=audit_path)
    web.run_app(app, host=host, port=int(port), print=None)
    return 0


# ---------------------------------------------------------------- CLI
def _cmd_serve(args: argparse.Namespace) -> int:
    host = args.host or os.environ.get(HOST_ENV) or DEFAULT_HOST
    port = args.port if args.port is not None else int(os.environ.get(PORT_ENV) or DEFAULT_PORT)
    return serve(host, port, check_only=args.check, instances_root=args.instances_root, audit_path=args.audit_path)


def _cmd_audit_verify(args: argparse.Namespace) -> int:
    path = Path(args.path) if args.path else break_glass.audit_log_path()
    if not path.exists():
        print(f"审计日志不存在：{path}")
        return 0
    ok, lineno = audit_chain.verify(path)
    total = audit_chain.count(path)
    if ok:
        print(f"审计链完好：{total} 条，{path}")
        return 0
    print(f"审计链断了：第 {lineno} 行（共 {total} 条），{path}")
    return 1


def _cmd_instances_list(args: argparse.Namespace) -> int:
    rows = discovery.list_instances(args.root)
    if not rows:
        print("这台电脑上没有发现标准用户实例")
        return 0
    print(f"发现 {len(rows)} 个实例：")
    for row in rows:
        # 空的 / 刚建的数据目录扫不出 mtime，idle_seconds 是 None：打 "-"，别把 "Nones" 甩给运维
        idle = row["idle_seconds"]
        idle_text = "-" if idle is None else f"{idle}s"
        print(f"  {row['user']}\t{row['data_dir']}\t版本 {row['version'] or '-'}\t空闲 {idle_text}")
    return 0


def _cmd_policy_show(args: argparse.Namespace) -> int:
    policy = policy_loader.load(args.path)
    print(json.dumps(policy.to_dict(), ensure_ascii=False, indent=2))
    return 0


def _cmd_break_glass(args: argparse.Namespace) -> int:
    if args.action == "enter":
        state = break_glass.enter(args.reason, args.ttl)
    elif args.action == "exit":
        state = break_glass.exit()
    else:
        state = break_glass.status()
    print(json.dumps(state, ensure_ascii=False, indent=2))
    # 这条命令只改了「这个进程」的内存态，打印完就随进程退出而消失：写明，别让运维以为管理面已经解锁。
    print("注意：管理员模式只活在本进程内存里，进程退出即失效（令牌不落盘）。"
          "要作用于常驻管理面，请对管理进程调用 admin.break_glass.enter / status / exit。", file=sys.stderr)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pam-admin", description="Familiar 管理面（Enterprise 治理平面）")
    sub = parser.add_subparsers(dest="command", required=True)

    serve_cmd = sub.add_parser("serve", help="起管理进程（只许绑回环或 Tailnet）")
    serve_cmd.add_argument("--host", default="", help=f"监听地址（默认 {DEFAULT_HOST}；0.0.0.0 / :: / 公网地址会直接 exit 78）")
    serve_cmd.add_argument("--port", type=int, default=None, help=f"监听端口（默认 {DEFAULT_PORT}）")
    serve_cmd.add_argument("--check", action="store_true", help="只校验配置与路由，不 bind")
    serve_cmd.add_argument("--instances-root", default=None, help="实例发现扫哪个目录（默认 /Users 或 /home）")
    serve_cmd.add_argument("--audit-path", default=None, help="审计链文件位置")
    serve_cmd.set_defaults(func=_cmd_serve)

    audit_cmd = sub.add_parser("audit", help="审计链")
    audit_sub = audit_cmd.add_subparsers(dest="action", required=True)
    audit_verify = audit_sub.add_parser("verify", help="校验哈希链完整性")
    audit_verify.add_argument("--path", default=None, help="审计链文件位置")
    audit_verify.set_defaults(func=_cmd_audit_verify)

    instances_cmd = sub.add_parser("instances", help="本机实例")
    instances_sub = instances_cmd.add_subparsers(dest="action", required=True)
    instances_list = instances_sub.add_parser("list", help="列出本机各标准用户实例")
    instances_list.add_argument("--root", default=None, help="扫哪个目录（默认 /Users 或 /home）")
    instances_list.set_defaults(func=_cmd_instances_list)

    policy_cmd = sub.add_parser("policy", help="全局合规策略")
    policy_sub = policy_cmd.add_subparsers(dest="action", required=True)
    policy_show = policy_sub.add_parser("show", help="打印当前策略")
    policy_show.add_argument("--path", default=None, help="策略文件位置")
    policy_show.set_defaults(func=_cmd_policy_show)

    bg_cmd = sub.add_parser("break-glass", help="管理员模式")
    bg_sub = bg_cmd.add_subparsers(dest="action", required=True)
    bg_enter = bg_sub.add_parser("enter", help="进入管理员模式")
    bg_enter.add_argument("--reason", required=True, help="理由（至少 6 个字）")
    bg_enter.add_argument("--ttl", type=int, default=break_glass.DEFAULT_TTL_MINUTES, help="时长（分钟，1…120）")
    bg_enter.set_defaults(func=_cmd_break_glass)
    for action, txt in (("status", "看当前状态"), ("exit", "退出管理员模式")):
        item = bg_sub.add_parser(action, help=txt)
        item.set_defaults(func=_cmd_break_glass)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """命令行入口：返回退出码（不合法监听地址 → 78，由 run() 交给系统）。"""
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        return int(args.func(args))
    except SystemExit as stop:  # net_guard 的 exit(78)：收成返回码，测试与父进程都读得到
        code = stop.code if isinstance(stop.code, int) else 1
        return int(code)
    except GovError as error:
        print(json.dumps(error.body(), ensure_ascii=False))
        return 2


def run() -> None:
    """[project.scripts] pam-admin 指向这里。"""
    sys.exit(main())


if __name__ == "__main__":  # pragma: no cover
    run()
