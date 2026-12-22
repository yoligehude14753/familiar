#!/usr/bin/env python3
# 干什么：从 Core 里原生地发一张「做完了」的主动卡到主聊天（V3 演示：「发现新增了相册，我已经剪好了，打开看一下」）。
#   不走相册上报的判断链路；卡和产品自己发的一样：存进 proactive_exits（点「打开」时 proactive.card.act 找得到）、
#   主聊天一条 source=proactive 的 proactive_card 消息、广播给各端、按钮只有一个「打开」指向一份产物。
#   Core 端入口是 proactive.card.inject（core/src/pam/initiative/proactive_exits.py，owner 设备才能调）；Core 没有这个方法（旧版本）时报 unknown_method、什么都不改。
# 用法：python3 ops/inject_proactive_card.py --core-url http://127.0.0.1:18810 \
#          --seen "手机相册里多了 3 段视频（昨晚 21:51–23:35，最长 37 秒）" --did "已经按卡点剪好一个 24 秒的竖屏版本，打开看一下" \
#          --artifact-id art_xxx            （或 --artifact-path outputs/v3.mp4：工作区里已有的文件，先登记成产物）
#      回滚：--rollback <message_id> --apply（走 messages.delete）；--apply 的结果（message_id 等）追加记在 ~/.cache/familiar-demo/inject-log.jsonl。
#      默认只 --dry-run：打印将发的内容，不连 Core；加 --apply 才真发。--text "看到了：…\n做了：…" 是 --seen / --did 的合写。
# 令牌：从 ~/.cache/familiar-demo/token-<端口>-<node_id>（最新的一个；--token-file 指定）读 access token，只用于连接，不打印。
# 需要：aiohttp（core venv 里有）。--core-url 是 http(s) 地址，走明文 /v1/ws（局域网 / 本机 / ssh 隧道；公网 Noise 入口不支持）。
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import time
from pathlib import Path

TOKEN_DIR = Path.home() / ".cache" / "familiar-demo"
LOG_FILE = TOKEN_DIR / "inject-log.jsonl"  # 每次 --apply / --rollback 记一行（时间、Core 地址、message_id、item_id、产物），方便清理；不含令牌
DEFAULT_SEEN = "手机相册里多了几段视频"
DEFAULT_BUTTON = "打开"


def split_text(text: str) -> tuple[str, str]:
    """「看到了：…\\n做了：…」→ (seen, did)；没有标签的整段当 did。"""
    text = text.replace("\\n", "\n").strip()
    seen = re.search(r"看到了[：:]\s*(.+?)(?=\n\s*做了[：:]|\Z)", text, re.S)
    did = re.search(r"做了[：:]\s*(.+)", text, re.S)
    if not seen and not did:
        return "", text
    return (seen.group(1).strip() if seen else ""), (did.group(1).strip() if did else "")


def build_params(args: argparse.Namespace) -> dict:
    seen, did = args.seen or "", args.did or ""
    if args.text:
        s, d = split_text(args.text)
        seen, did = seen or s, did or d
    if not did:
        raise SystemExit("要给 --did（做了什么）或 --text")
    if bool(args.artifact_id) == bool(args.artifact_path):
        raise SystemExit("--artifact-id、--artifact-path 要给且只给一个")
    p = {"seen": seen or DEFAULT_SEEN, "did": did, "button": args.button, "source": args.source}
    if args.artifact_id:
        p["artifact_id"] = args.artifact_id
    else:
        p["artifact_path"] = args.artifact_path
    for k in ("title", "topic"):
        if getattr(args, k):
            p[k] = getattr(args, k)
    return p


def find_token(token_file: str | None = None, directory: Path = TOKEN_DIR) -> tuple[str, str]:
    """(access_token, node_id)：token-<端口>-<node_id> 文件名里取 node_id；不给 --token-file 取最新的一个。"""
    path = Path(token_file).expanduser() if token_file else None
    if path is None:
        found = sorted(directory.glob("token-*"), key=lambda f: f.stat().st_mtime, reverse=True) if directory.is_dir() else []
        if not found:
            raise SystemExit(f"{directory} 里没有 token-<端口>-<node_id> 文件；用 --token-file 指定")
        path = found[0]
    m = re.match(r"token-\d+-(.+)$", path.name)
    node_id = m.group(1) if m else "inject-card"
    tok = path.read_text(encoding="utf-8").strip()
    if not tok.startswith("pat_"):
        raise SystemExit(f"{path.name} 不是 access token（应以 pat_ 开头）")
    return tok, node_id


class Rpc:
    """明文 /v1/ws 上的最小请求端：hello 之后发 req 等 res。"""

    def __init__(self, http, url: str, token: str, node_id: str):
        self.http, self.url, self.token, self.node_id, self.n = http, url.rstrip("/"), token, node_id, 0

    async def connect(self) -> None:
        self.ws = await self.http.ws_connect(self.url.replace("http", "ws", 1) + "/v1/ws", heartbeat=20)
        await self.ws.send_json({"type": "hello", "access_token": self.token, "node_id": self.node_id, "platform": "web", "connection_role": "control", "last_seq": 0})
        while True:
            frame = await asyncio.wait_for(self.ws.receive_json(), 20)
            if frame.get("type") == "hello_ok":
                return
            if frame.get("type") == "error":
                raise SystemExit(f"连接被拒：{(frame.get('error') or {}).get('code')}（令牌过期了？重新登录后更新 {TOKEN_DIR}）")

    async def call(self, method: str, params: dict, timeout: float = 30) -> dict:
        self.n += 1
        rid = f"inj{self.n}"
        await self.ws.send_json({"type": "req", "id": rid, "method": method, "params": params})
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            frame = await asyncio.wait_for(self.ws.receive_json(), deadline - time.monotonic())
            if frame.get("type") == "res" and frame.get("id") == rid:
                if not frame.get("ok"):
                    err = frame.get("error") or {}
                    raise RuntimeError(f"{method}: {err.get('code')} {err.get('message')}")
                return frame["result"]
        raise TimeoutError(method)


def log_line(rec: dict, path: Path | None = None) -> None:
    path = path or LOG_FILE
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"at": time.strftime("%Y-%m-%d %H:%M:%S"), **rec}, ensure_ascii=False) + "\n")
    except OSError:
        pass


async def rollback(args: argparse.Namespace, rpc_factory, out, log_path: Path | None) -> int:
    """回滚 = 走 Core 正常的删除路径（messages.delete，各端收到 message.deleted），不碰库。"""
    if not args.apply:
        out(f"[dry-run] 将调用 messages.delete {{message_id: {args.rollback}}}（删掉那条卡消息）。加 --apply 才真删。")
        return 0
    if not args.core_url:
        raise SystemExit("--apply 要给 --core-url")
    token, node_id = find_token(args.token_file)
    import aiohttp

    async with aiohttp.ClientSession() as http:
        rpc = rpc_factory(http, args.core_url, token, node_id) if rpc_factory else Rpc(http, args.core_url, token, node_id)
        await rpc.connect()
        try:
            res = await rpc.call("messages.delete", {"message_id": args.rollback})
        except RuntimeError as e:
            out(f"删除失败：{e}")
            return 1
    log_line({"action": "rollback", "core": args.core_url, "message_id": args.rollback}, log_path)
    out(json.dumps(res, ensure_ascii=False))
    return 0


async def run(args: argparse.Namespace, rpc_factory=None, out=print, log_path: Path | None = None) -> int:
    if args.rollback:
        return await rollback(args, rpc_factory, out, log_path)
    params = build_params(args)
    if not args.apply:
        out("[dry-run] 不连 Core、不发。将调用 proactive.card.inject：")
        out(json.dumps(params, ensure_ascii=False, indent=2))
        out("加 --apply 才真发。")
        return 0
    if not args.core_url:
        raise SystemExit("--apply 要给 --core-url")
    token, node_id = find_token(args.token_file)
    import aiohttp

    async with aiohttp.ClientSession() as http:
        rpc = rpc_factory(http, args.core_url, token, node_id) if rpc_factory else Rpc(http, args.core_url, token, node_id)
        await rpc.connect()
        try:
            res = await rpc.call("proactive.card.inject", params)
        except RuntimeError as e:
            msg = str(e)
            if "unknown_method" in msg:
                out(f"这台 Core 还没有 proactive.card.inject（版本太旧，需要带这个方法的版本）：{msg}")
                return 3
            out(f"发送失败：{msg}")
            return 1
    out(json.dumps(res, ensure_ascii=False, indent=2))
    log_line({"action": "apply", "core": args.core_url, **{k: res.get(k) for k in ("message_id", "item_id", "artifact_id", "delivered")}}, log_path)
    if not res.get("delivered"):
        out(f"卡已存下但没进主聊天：{res.get('held_reason')}（主动消息关着 / 暂停中，放开后会发出）")
        return 2
    return 0


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="往主聊天发一张带〔打开〕的主动卡（默认 dry-run）")
    ap.add_argument("--core-url", help="Core 的 http(s) 地址（--apply 必填）")
    ap.add_argument("--seen", help="「看到了：」那一行")
    ap.add_argument("--did", help="「做了：」那一行")
    ap.add_argument("--text", help="「看到了：…\\n做了：…」合写；与 --seen / --did 同给时后者优先")
    ap.add_argument("--button", default=DEFAULT_BUTTON, help="按钮文字，默认「打开」")
    ap.add_argument("--artifact-id", help="已有的产物 id")
    ap.add_argument("--artifact-path", help="工作区相对路径，先登记成产物")
    ap.add_argument("--title", help="用 --artifact-path 登记时的产物标题")
    ap.add_argument("--topic", help="卡的主题名（默认按产物生成，不会并进别的卡）")
    ap.add_argument("--source", default="proactive", help="消息来源，目前只有 proactive")
    ap.add_argument("--token-file", help=f"令牌文件，默认 {TOKEN_DIR} 里最新的 token-*")
    ap.add_argument("--rollback", metavar="MESSAGE_ID", help="删掉之前发的那条卡消息（messages.delete，正常删除路径）；同样默认 dry-run，加 --apply 才删")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--dry-run", action="store_true", help="只打印（默认）")
    g.add_argument("--apply", action="store_true", help="真发")
    return ap


def main(argv: list[str] | None = None) -> int:
    return asyncio.run(run(parser().parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main())
