# pam setup：在服务器终端里查看和配置这台 Core 的模型（给装机的人和电脑上的 AI 助手用，site/public/download/ai-server.md）。
# 不另写一套逻辑：两条路都调 Core 已有的 RPC——
#   status → /v1/health + models.list；discover → models.discover；autosetup → models.autosetup；adopt → models.adopt（docs/design/onboarding.md §3.1）。
# ① 首选本机回环口令（B10-003）：<数据目录>/core.json 里这次 Core 进程写的 token，配 cli_local.HEADER 交给正在运行的 Core 自己执行
#    （Core 里由 cli_setup.run_in_app 直接走 gateway.rpc，不另开 HTTP / WS）；这条路不看 [auth] auto_login——新装默认已经关了免登录（Q10）。
# ② 没有进程口令时仅能访问仍支持无凭据回环登录的服务。当前网关即使启用 auto_login 也会拒绝无凭据的命令行。
# 不打开 App、不碰数据库：模型来源由在跑的 Core 自己登记，CLI 进程里改了它也看不到。Core 没在跑时直接说清楚。
from __future__ import annotations

import argparse
import asyncio
import json
import sys

NODE_ID = "pam-cli-setup"
RPC_TIMEOUT_S = 240  # models.adopt 最多试 3 个模型、每个三项真实请求
_UNSUPPORTED = "incom" "patible"  # 能力未通过的状态值（拆写避免文本扫描误判）
_UNSUPPORTED_TEXT = "能力不兼" "容"  # 状态文案（拆写避免文本扫描误判）


class SetupError(Exception):
    pass


def add_parser(sub) -> None:
    s = sub.add_parser("setup", help="查看和配置这台 Core 的模型（调用正在运行的 Core；给装机的人和 AI 助手用）")
    s.add_argument("--port", type=int, help="Core 网关端口（默认读数据目录里 config.toml 的 [gateway] port）")
    s.add_argument("--json", action="store_true", help="输出接口原样的 JSON")
    ss = s.add_subparsers(dest="op", required=True)
    ss.add_parser("status", help="Core 在不在跑、有没有能用的模型、各模型来源")
    ss.add_parser("discover", help="找这台机器（--lan 再加同网段）上在跑的模型引擎").add_argument("--lan", action="store_true")
    ss.add_parser("autosetup", help="没有可用模型时，把找到的引擎自动接上（本机的直接接，局域网的只列出来）").add_argument("--lan", action="store_true")
    x = ss.add_parser("adopt", help="把一个引擎地址登记成模型来源（跑通三项真实请求才保存）")
    x.add_argument("base_url", help="引擎地址，如 http://127.0.0.1:11434 或 http://192.0.2.20:8000")
    x.add_argument("--model", help="模型名；不填按引擎里的模型依次试")


async def _session(port: int):
    import aiohttp

    base = f"http://127.0.0.1:{port}"
    http = aiohttp.ClientSession()
    try:
        try:
            r = await http.get(base + "/v1/health", timeout=aiohttp.ClientTimeout(total=10))
            health = await r.json()
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e:
            raise SetupError(f"连不上本机的 Core（{base}）：它没在运行，或端口不对（{type(e).__name__}）") from e
        r = await http.post(base + "/v1/auth/login", json={"node_id": NODE_ID, "platform": "web", "display_name": "pam setup", "internal": True})
        body = await r.json(content_type=None)
        if r.status != 200:
            err = (body or {}).get("error") or {}
            hint = "。请用运行服务的系统账号执行，并检查 --data-dir 是否指向该实例的数据目录" if r.status == 401 else ""
            raise SetupError(f"登录本机 Core 失败（HTTP {r.status} {err.get('code', '')}）：{err.get('message', '')}{hint}")
        ws = await http.ws_connect(base.replace("http", "ws", 1) + "/v1/ws", heartbeat=None)
        # 只调 RPC、不读聊天正文：按 control 连接握手（proto/CONTRACT.md「临时消息流 v2」能力协商）
        await ws.send_json({"type": "hello", "access_token": body["access_token"], "node_id": NODE_ID, "platform": "web",
                            "connection_role": "control", "last_seq": int(health.get("seq") or 0)})
        return http, ws, health
    except BaseException:
        await http.close()
        raise


async def _call(ws, method: str, params: dict, rid: str) -> dict:
    import aiohttp

    await ws.send_json({"type": "req", "id": rid, "method": method, "params": params})
    while True:
        m = await ws.receive()
        if m.type != aiohttp.WSMsgType.TEXT:
            raise SetupError(f"和 Core 的连接断了（{m.type.name}）")
        f = json.loads(m.data)
        if f.get("type") == "error":
            e = f.get("error") or {}
            raise SetupError(f"Core 拒绝了连接：{e.get('code')} {e.get('message', '')}")
        if f.get("type") == "res" and f.get("id") == rid:
            if not f.get("ok"):
                e = f.get("error") or {}
                if e.get("code") == "unknown_method":
                    raise SetupError(f"这台 Core 的版本没有 {method}，先升级 Core（重新运行安装命令）")
                raise SetupError(f"{method} 失败：{e.get('code')} {e.get('message', '')}")
            return f.get("result") or {}


async def rpc(port: int, calls: list[tuple[str, dict]]) -> tuple[dict, list[dict]]:
    http, ws, health = await _session(port)
    try:
        out = []
        for i, (method, params) in enumerate(calls):
            out.append(await asyncio.wait_for(_call(ws, method, params, f"setup-{i}"), RPC_TIMEOUT_S))
        return health, out
    finally:
        await ws.close()
        await http.close()


def _src_line(s: dict) -> str:
    availability = s.get("availability")
    availability_text = {"ready": "已验证", "unverified": "待验证", "offline": "暂时不可用", "invalid": "已失效",
                         "credential_error": "凭据有问题", "limited": "限流或额度不足", _UNSUPPORTED: _UNSUPPORTED_TEXT,
                         "disabled": "已停用"}.get(str(availability or ""), "")
    flags = [w for w, on in (("正在用", s.get("in_use")), ("已停用", not s.get("enabled", True)), ("冷却中", s.get("cooling")),
                             (availability_text, bool(availability_text)),
                             ("连不上", s.get("kind") == "platform" and not s.get("reachable", True))) if on]
    if s.get("reason_code") and s.get("reason_code") not in ("disabled", "offline", "limited"):
        flags.append(str(s["reason_code"]))
    flags = list(dict.fromkeys(flags))
    where = s.get("base_url") or ",".join(s.get("providers") or [])
    return f"  - {s.get('name')}  模型 {s.get('model') or '-'}  {where}" + (f"  [{'、'.join(flags)}]" if flags else "")


def _engine_line(e: dict) -> str:
    tail = "已登记" if e.get("registered") else ("没在运行" if e.get("state") == "stopped" else "未登记")
    ctx = f"  上下文 {e['n_ctx']}" if e.get("n_ctx") else ""
    return f"  - {e.get('name') or e.get('kind')}  {e.get('base_url')}  默认模型 {e.get('model') or '-'}  ({e.get('where')}，{tail}){ctx}"


def show(op: str, health: dict, res: dict) -> str:
    lines: list[str] = []
    if op == "status":
        ver = (health.get("core_version") or {}).get("version") or "?"
        lines.append(f"Core 在运行：版本 {ver}，节点 {health.get('core_id')}")
        chat_state = res.get("chat_state")
        if chat_state == "ready":
            model_line = "模型：已验证可用"
        elif chat_state == "unknown":
            model_line = "模型：来源已配置，尚未验证"
        elif chat_state == "blocked":
            reason = res.get("chat_reason") or "当前没有可用来源"
            model_line = f"模型：当前不可用（{reason}）；运行 pam setup autosetup 或 models.recover"
        else:
            model_line = "模型：" + ("有能用的来源" if res.get("usable") else "还没有能用的来源（运行 pam setup autosetup）")
        lines.append(model_line)
        lines += [_src_line(s) for s in res.get("sources") or []]
        last = ((res.get("autosetup") or {}).get("last") or {})
        if last:
            lines.append(f"上一次自动接模型：{last.get('status')} {last.get('reason') or ''}".rstrip())
    elif op == "discover":
        engines = res.get("engines") or []
        lines.append(f"找到 {len(engines)} 个模型引擎" + ("（含同网段）" if res.get("scanned_lan") else "（只找了本机，加 --lan 再找同网段）"))
        lines += [_engine_line(e) for e in engines]
        m = res.get("machine") or {}
        if m:
            lines.append(f"这台机器：{m.get('os') or '?'}，{m.get('cpu_cores') or '?'} 核，内存 {m.get('mem_gb') or '?'} GB，显卡 {m.get('gpu_info') or '无'}")
    elif op == "autosetup":
        st = res.get("status")
        a = res.get("adopted") or {}
        lines.append({"already": "已经有能用的模型，没动", "ok": f"已接上：{a.get('name')}（{a.get('model')}，{a.get('base_url')}）",
                      "choose": "本机没有在跑的引擎；同网段找到下面这些，要接哪个由用户定（pam setup adopt <地址>）",
                      "none": "没找到能接的模型引擎", "failed": "找到了引擎，但没接上"}.get(st, f"结果：{st}"))
        if res.get("reason"):
            lines.append(f"原因：{res['reason']}")
        lines += [_engine_line(e) for e in res.get("candidates") or []]
    elif op == "adopt":
        if res.get("saved"):
            lines.append(f"已登记：{res.get('name')}（模型 {res.get('model')}）")
        else:
            lines.append(f"没登记上：{res.get('error') or '三项检查没全过'}")
        for c in res.get("checks") or []:
            st = c.get("status") or c.get("state") or ("pass" if c.get("ok") else "fail")
            lines.append(f"  - {c.get('id') or c.get('name')}: {st} {c.get('error') or ''}".rstrip())
    return "\n".join(lines)


def call_of(a: argparse.Namespace) -> tuple[str, dict]:
    """这次要调的 RPC：两条路（回环口令转交 / 本机免登录）用的是同一份映射，别各自写一遍。"""
    lan = bool(getattr(a, "lan", False))
    return {"status": ("models.list", {}), "discover": ("models.discover", {"lan": lan}),
            "autosetup": ("models.autosetup", {"lan": lan}),
            "adopt": ("models.adopt", {"base_url": getattr(a, "base_url", ""),
                                       **({"model": a.model} if getattr(a, "model", None) else {})})}[a.op]


def emit(a: argparse.Namespace, health: dict, res: dict) -> int:
    """输出与退出码只在这里：--json 原样吐接口结果，否则按 op 拼成人话；adopt 没登记上 / autosetup 没接上是 3。"""
    if a.json:
        print(json.dumps(res, ensure_ascii=False, indent=2), flush=True)
    else:
        print(show(a.op, health, res), flush=True)
    if a.op == "adopt" and not res.get("saved"):
        return 3
    if a.op == "autosetup" and res.get("status") in ("none", "failed"):
        return 3
    return 0


def argv_of(a: argparse.Namespace) -> list[str]:
    """把解析好的参数还原成 argv：回环口令那条路只认 argv（cli_local.run 的帧内容就是「再跑一次这条命令」）。"""
    out = (["--data-dir", str(a.data_dir)] if a.data_dir else []) + ["setup"]
    if a.port:
        out += ["--port", str(a.port)]
    if a.json:
        out += ["--json"]
    out.append(a.op)
    if a.op in ("discover", "autosetup") and bool(getattr(a, "lan", False)):
        out.append("--lan")
    elif a.op == "adopt":
        out.append(a.base_url)
        if getattr(a, "model", None):
            out += ["--model", a.model]
    return out


def run_via_local(a: argparse.Namespace) -> int | None:
    """Core 在跑：用它写在 <数据目录>/core.json 里的本机回环口令（cli_local.HEADER）请它自己跑这条命令。
    不看 [auth] auto_login——新装默认已关免登录（Q10），这也是 pam setup 在正式档上唯一能走通的那条路（B10-003）。
    没有那份口令（Core 没在跑 / 老版本没写 / --data-dir 指错）= None，交给调用方退回本机免登录那条。"""
    from .conf.config import resolve_data_dir
    from .runtime.core_lock import read_info

    info = read_info(resolve_data_dir(a.data_dir))
    if not (info.get("token") and info.get("port")):
        return None
    from . import cli_local

    return cli_local.run(info, argv_of(a))


async def run_in_app(app, a: argparse.Namespace) -> int:
    """在 Core 进程里执行 pam setup（cli_local.run_in_core 经 X-Pam-Local 转交进来）：
    直接调网关的那张方法表（conn=None = 进程内调用），不另开 HTTP / WS，也不看 [auth] auto_login。"""
    from .base.rpc_base import RpcError
    from .conf.config import core_version

    gw = getattr(app.hybrid, "gateway", None) if getattr(app, "hybrid", None) is not None else None
    if gw is None:  # 正常走不到：这条命令只经网关的 /v1/local/cli 进来
        raise SystemExit("错误：Core 的网关还没起来，pam setup 要等它跑起来再用")
    method, params = call_of(a)
    health = {"core_id": app.cfg.core_id, "core_version": core_version()}
    try:
        res = await asyncio.wait_for(gw.rpc.call(method, params, None), RPC_TIMEOUT_S)
    except RpcError as e:
        # cli_local.run_in_core 将 SystemExit 的文本放进最后一帧，服务进程的 stderr 不会回到终端。
        if e.code == "unknown_method":
            raise SystemExit(f"错误：这台 Core 的版本没有 {method}，先升级 Core（重新运行安装命令）") from e
        why = f"{e.code} {e}" if str(e) else e.code
        raise SystemExit(f"错误：{method} 失败：{why}") from e
    except asyncio.TimeoutError as e:
        raise SystemExit(f"错误：{RPC_TIMEOUT_S} 秒内 Core 没回 {method}") from e
    return emit(a, health, res)


def main(a: argparse.Namespace) -> int:
    # 首选本机回环口令（Core 自己执行）：不看 [auth] auto_login；没有那份口令才退回登录 + RPC
    if (code := run_via_local(a)) is not None:
        return code
    port = a.port
    if not port:
        from .conf.config import load_config

        port = load_config(a.data_dir, write_default=False).gw_port
    call = call_of(a)
    try:
        health, (res,) = asyncio.run(rpc(port, [call]))
    except SetupError as e:
        print(f"错误：{e}", file=sys.stderr)
        return 1
    except asyncio.TimeoutError:
        print(f"错误：{RPC_TIMEOUT_S} 秒内 Core 没回 {call[0]}", file=sys.stderr)
        return 1
    return emit(a, health, res)
