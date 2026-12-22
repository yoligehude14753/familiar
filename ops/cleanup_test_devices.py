# 干什么：清掉 Core 设备表里指定的测试设备（e2e / smoke / ops 留下的行）。**默认只列不删（dry-run）**，带 --apply 才真删。
#   登录走 Core 自己的合法路径：本机回环 + core.json 本机凭据 + [auth] auto_login 的普通设备身份（internal 令牌在 0.4 做不了 devices.remove，会 forbidden）
#   → devices.list → 只匹配「精确名单」→ 打印表格 → --apply 时逐个 devices.remove → 结束把脚本自己这台也移除（设备表净增 0）。
#   **必须在 Core 本机跑**（经 127.0.0.1）：用 --data-dir 或 PAM_HOME 指明本机 Core 的数据目录。
# 匹配规则（不再有宽松默认正则；之前的 `test` 会匹配到真实设备 qa-test-k20-admin）：
#   默认名单 DEFAULT_TARGETS（node_id 或名字 **整串相等**）；--node-id X（可重复）追加精确项；--pattern 是显式 opt-in 的正则（fullmatch）；
#   PROTECTED 里的设备任何参数都不删。在线的默认跳过（--include-online）；--older-than-days N 只删 N 天前活跃的。
# 怎么跑：
#   cd core && uv run python ../ops/cleanup_test_devices.py --data-dir ~/.pam --url http://127.0.0.1:18810                        # dry-run
#   cd core && uv run python ../ops/cleanup_test_devices.py --data-dir ~/.pam --url http://127.0.0.1:18810 --node-id foo --apply  # 真删默认名单 + foo
from __future__ import annotations

import argparse
import asyncio
import os
import re
import sys
import time
from pathlib import Path

import aiohttp

sys.path.insert(0, str(Path(__file__).resolve().parent))
from core_tunnel import local_login_headers  # noqa: E402

NODE = "cleanup-test-devices"
DEFAULT_TARGETS = ("xxhhai-ops",)  # 已知的测试残留；新的用 --node-id 显式加
PROTECTED = ("qa-test-k20-admin",)  # 真实设备，永不删


async def rpc_session(url: str, data_dir: str | Path):
    """普通设备登录（rejoin：上次结束时把自己移除过）+ WS hello；返回 (session, ws, call)。照 e2e/public_entry/approver.py。"""
    headers = local_login_headers(url, data_dir)
    s = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30), trust_env=False)
    try:
        async with s.post(url + "/v1/auth/login", headers=headers, allow_redirects=False,
                          json={"node_id": NODE, "platform": "web", "display_name": "清理测试设备（脚本）", "rejoin": True}) as response:
            if response.status != 200:
                raise SystemExit(f"登录失败 HTTP {response.status}，请核对本机凭据和 [auth] auto_login")
            r = await response.json()
            if not r.get("access_token"):
                raise SystemExit("登录失败，未收到设备令牌")
    except BaseException:
        await s.close()
        raise
    ws = await s.ws_connect(url.replace("http", "ws", 1) + "/v1/ws")
    cur = (await (await s.get(url + "/v1/health", headers={"Authorization": "Bearer " + r["access_token"]})).json()).get("seq", 0)
    await ws.send_json({"type": "hello", "access_token": r["access_token"], "node_id": NODE, "platform": "web", "connection_role": "control", "last_seq": cur})  # 只调 RPC，不读正文
    hello = await ws.receive_json()
    if hello.get("type") != "hello_ok":
        await s.close()
        raise SystemExit(f"hello 失败：{hello}")
    n = 0

    async def call(method: str, params: dict) -> dict:
        nonlocal n
        n += 1
        rid = f"c{n}"
        await ws.send_json({"type": "req", "id": rid, "method": method, "params": params})
        while True:
            m = await ws.receive(timeout=20)
            if m.type != aiohttp.WSMsgType.TEXT:
                raise RuntimeError(f"{method}: 连接已关闭（{m.type} {m.data!r}）")
            f = m.json()
            if f.get("type") == "res" and f.get("id") == rid:
                if not f.get("ok", True) or f.get("error"):
                    raise RuntimeError(f"{method}: {f.get('error')}")
                return f.get("result") or {}

    return s, ws, call


def plan(devices: list[dict], targets: tuple[str, ...] | list[str], older_than_days: float | None, include_online: bool,
         now_ms: int | None = None, pattern: str = "") -> list[dict]:
    """给每行打上 will_remove / reason。纯函数，便于单测。targets 精确相等（node_id 或名字）；pattern 非空才额外 fullmatch。"""
    rx = re.compile(pattern) if pattern else None
    tg = set(targets)
    now_ms = now_ms if now_ms is not None else int(time.time() * 1000)
    cut = now_ms - older_than_days * 86400_000 if older_than_days is not None else None
    out = []
    for d in devices:
        nid, name = str(d.get("node_id") or ""), str(d.get("name") or "")
        row = {**d, "will_remove": False, "reason": ""}
        if nid == NODE:
            row["reason"] = "本脚本自己，结束时移除"
        elif nid in PROTECTED or name in PROTECTED:
            row["reason"] = "受保护，不删"
        elif not (nid in tg or name in tg or (rx and (rx.fullmatch(nid) or rx.fullmatch(name)))):
            row["reason"] = "不匹配"
        elif d.get("online") and not include_online:
            row["reason"] = "在线，跳过（--include-online）"
        elif cut is not None and (d.get("last_seen_at") or 0) > cut:
            row["reason"] = f"最近 {older_than_days:g} 天内活跃，跳过"
        else:
            row["will_remove"], row["reason"] = True, "删"
        out.append(row)
    return out


def _fmt_ts(ms: int | None) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ms / 1000)) if ms else "-"


def render(rows: list[dict]) -> str:
    head = ("node_id", "名字", "platform", "last_seen", "在线", "处理")
    body = [(r["node_id"], r.get("name") or "（未命名）", r.get("platform") or "-", _fmt_ts(r.get("last_seen_at")), "是" if r.get("online") else "否",
             r["reason"]) for r in rows]
    w = [max(len(str(x[i])) for x in [head, *body]) for i in range(len(head))]
    line = lambda x: "  ".join(str(v).ljust(w[i]) for i, v in enumerate(x))  # noqa: E731
    return "\n".join([line(head), line(["-" * n for n in w]), *(line(b) for b in body)])


async def run(url: str, targets, older_than_days: float | None, yes: bool, include_online: bool, out=print, pattern: str = "", *, data_dir: str | Path) -> tuple[list[dict], list[str]]:
    """返回 (计划表, 实际删掉的 node_id)。不带 yes 只列。"""
    url = url.rstrip("/")
    s, ws, call = await rpc_session(url, data_dir)
    removed: list[str] = []
    try:
        devices = (await call("devices.list", {})).get("devices") or []
        rows = plan(devices, targets, older_than_days, include_online, pattern=pattern)
        out(render(rows))
        todo = [r["node_id"] for r in rows if r["will_remove"]]
        out(f"\n共 {len(rows)} 台，匹配待删 {len(todo)} 台。")
        if not yes:
            out("dry-run：没有删任何设备。确认无误后加 --apply 执行。")
        else:
            for nid in todo:
                try:
                    await call("devices.remove", {"node_id": nid})
                    removed.append(nid)
                    out(f"已移除 {nid}")
                except RuntimeError as e:
                    out(f"移除 {nid} 失败：{e}")
            out(f"删掉 {len(removed)}/{len(todo)} 台。")
        try:  # 结束移除自己这台（吊销令牌、不留在设备表；Core 会回 res 后关掉这条连接）
            await call("devices.remove", {"node_id": NODE})
        except (RuntimeError, aiohttp.ClientError, asyncio.TimeoutError, TypeError) as e:
            out(f"吊销自己的令牌失败（不影响结果）：{e}")
    finally:
        await ws.close()
        await s.close()
    return rows, removed


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="清掉 Core 设备表里指定的测试设备；默认 dry-run，--apply 才删。")
    ap.add_argument("--url", required=True, help="Core 地址（在 Core 本机跑，用 http://127.0.0.1:18810）")
    ap.add_argument("--data-dir", default=os.environ.get("PAM_HOME"), help="本机 Core 数据目录，默认取 PAM_HOME")
    ap.add_argument("--node-id", action="append", default=[], help=f"追加一个精确的 node_id/名字（可重复）；默认名单 {', '.join(DEFAULT_TARGETS)}")
    ap.add_argument("--only", action="store_true", help="只用 --node-id，不含默认名单")
    ap.add_argument("--pattern", default="", help="显式正则（fullmatch node_id 或名字），默认无")
    ap.add_argument("--older-than-days", type=float, default=None, help="只删 last_seen 在 N 天前（或从没连过）的")
    ap.add_argument("--apply", "--yes", dest="apply", action="store_true", help="真删；不带只打印会删哪些")
    ap.add_argument("--include-online", action="store_true", help="在线的也删（默认跳过）")
    a = ap.parse_args(argv)
    if not a.data_dir:
        ap.error("请用 --data-dir 指定本机 Core 数据目录或设置 PAM_HOME")
    targets = list(a.node_id) + ([] if a.only else list(DEFAULT_TARGETS))
    asyncio.run(run(a.url, targets, a.older_than_days, a.apply, a.include_online, pattern=a.pattern, data_dir=a.data_dir))
    return 0


if __name__ == "__main__":
    sys.exit(main())
