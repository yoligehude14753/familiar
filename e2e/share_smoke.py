# 干什么：共享算力冒烟的用例（由 e2e/share_smoke.sh 起好两个临时 Core 后调用）。分享方 Core 经 RPC 建分享 / 踢人 / 撤销，
#   接收方 Core 经 RPC 兑换、真聊天（chat.stream），看这一轮由哪个来源回答（models.list in_use）。第二个兑换设备用 relay/share/ref_client.py。
# 怎么跑：uv run --project core python e2e/share_smoke.py --owner URL --rx URL --rx-dir DIR --relay URL --ctl e2e/share_smoke.sh --out x.md
# 需要：aiohttp、cryptography（core 环境里都有）。只打印口令尾号，不写完整口令。
#   两个 Core 都以 internal 免口令登录，所以 --owner / --rx 必须是本机回环（share_smoke.sh 把分享方经 ssh -L 转到本机），见 ops/core_tunnel.py。
from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import importlib.util
import json
import secrets
import subprocess
import sys
import time
from pathlib import Path

import aiohttp
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "ops"))
from core_tunnel import require_loopback  # noqa: E402
TURN_TIMEOUT = 180
TEXT = "用一句话介绍你自己，不要用工具。"


class Core:
    """一个 Core 的 WS 客户端：req/res + 收事件。"""

    def __init__(self, http: aiohttp.ClientSession, url: str, name: str):
        self.http, self.url, self.name = http, url, name
        self.frames: list[dict] = []
        self.cond = asyncio.Condition()
        self.n = 0

    async def connect(self) -> None:
        node = f"share-smoke-{self.name}"
        r = await self.http.post(self.url + "/v1/auth/login", json={"passphrase": "", "node_id": node, "platform": "web",
                                                                    "display_name": node, "internal": True})
        tok = (await r.json())["access_token"]
        self.ws = await self.http.ws_connect(self.url.replace("http", "ws", 1) + "/v1/ws", heartbeat=None)
        await self.ws.send_json({"type": "hello", "connection_role": "control", "access_token": tok, "node_id": node, "platform": "web", "last_seq": 0})
        self.reader = asyncio.ensure_future(self._read())
        h = await self.wait(lambda f: f.get("type") in ("hello_ok", "error"), 15)
        assert h["type"] == "hello_ok", h

    async def _read(self) -> None:
        async for m in self.ws:
            if m.type == aiohttp.WSMsgType.TEXT:
                async with self.cond:
                    self.frames.append(json.loads(m.data))
                    self.cond.notify_all()

    async def wait(self, pred, timeout: float, start: int = 0) -> dict:
        end, i = time.monotonic() + timeout, start
        async with self.cond:
            while True:
                while i < len(self.frames):
                    i += 1
                    if pred(self.frames[i - 1]):
                        return self.frames[i - 1]
                left = end - time.monotonic()
                if left <= 0:
                    raise TimeoutError(f"{self.name}: {timeout:.0f}s 内没等到")
                try:
                    await asyncio.wait_for(self.cond.wait(), left)
                except asyncio.TimeoutError:
                    pass

    async def call(self, method: str, params: dict | None = None, timeout: float = 60):
        self.n += 1
        rid, start = f"{self.name}-{self.n}", len(self.frames)
        await self.ws.send_json({"type": "req", "id": rid, "method": method, "params": params or {}})
        res = await self.wait(lambda f: f.get("type") == "res" and f.get("id") == rid, timeout, start)
        if not res["ok"]:
            raise RuntimeError(f"{method}: {res['error'].get('code')} {res['error'].get('message')}")
        return res["result"]

    async def close(self) -> None:
        await self.ws.close()


def device_id_of(key_file: Path) -> str:
    pub = Ed25519PrivateKey.from_private_bytes(key_file.read_bytes()).public_key().public_bytes_raw()
    return base64.b32encode(hashlib.sha256(pub).digest()[:10]).decode().lower()


def load_ref():
    spec = importlib.util.spec_from_file_location("ref_client", ROOT / "relay/share/ref_client.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class Smoke:
    def __init__(self, a):
        self.a = a
        self.rows: list[tuple[str, str, bool, str]] = []  # (用例, 期望, 通过, 实际)
        self.retries = 0  # 因分享方中继断开而重试的兑换次数

    def check(self, case: str, want: str, ok: bool, got: str) -> bool:
        self.rows.append((case, want, ok, got))
        print(f"{'✓' if ok else '✗'} {case}：{got}", flush=True)
        return ok

    async def chat(self) -> tuple[str, str, str]:
        """接收方聊一轮：返回 (回答它的来源 id, 状态, 回复前 40 字)。"""
        rx = self.rx
        start = len(rx.frames)
        r = await rx.call("chat.stream", {"text": TEXT})
        sid = r["session_id"]
        done = await rx.wait(lambda f: f.get("event") == "delta.turn_done" and f["payload"].get("session_id") == sid, TURN_TIMEOUT, start)
        # 控制连接不读消息流：回合结束后从 chat.history 取这一轮（本条用户消息之后）的助手正文
        history = (await rx.call("chat.history", {"session_id": sid, "limit": 10}))["messages"]
        user_index = next((index for index, message in enumerate(history) if message.get("message_id") == r.get("message_id")), -1)
        text = "".join(message.get("text") or "" for message in history[user_index + 1:] if message.get("role") == "assistant")
        v = await rx.call("models.list", {})
        status = done["payload"]["status"] + (f" {done['payload'].get('error')}" if done["payload"].get("error") else "")
        return v["in_use"], status, text.strip().replace("\n", " ")[:40]

    async def redeem_add(self, code: str) -> dict:
        # heyi→CF 的分享方长连接偶发断开（~3–10 s 重连）：落在断开窗口的兑换重试，记下重试次数
        for attempt in range(4):
            r = await self.rx.call("models.share_redeem", {"code": code, "name": "share-smoke Mac"})
            if r.get("ok") or r.get("code") not in ("owner_offline", "owner_timeout", "unreachable"):
                break
            self.retries += 1
            await self.wait_relay()
            await asyncio.sleep(2)
        if not r.get("ok"):
            return r
        v = await self.rx.call("models.share_add", {"pending_id": r["pending_id"]})
        return {**r, "sid": v["id"]}

    async def first(self, sid: str) -> None:
        """把这条共享来源挪到使用顺序第一位（后面依次是别的来源、平台模型＝本机假模型）。"""
        src = (await self.rx.call("models.list", {}))["sources"]
        order = [x["id"] for x in src]
        # 只留这一条共享开着：它不能用时下一个就是平台（本机假模型），回落看得清
        others = [x["id"] for x in src if x.get("kind") == "share" and x["id"] != sid]
        await self.rx.call("models.order", {"order": [sid] + [x for x in order if x != sid], "disabled": others})
        await asyncio.sleep(1)  # 等 Core 的 kv 变化触发 sync()，重建 providers 顺序

    async def row(self, sid: str) -> dict:
        return next(x for x in (await self.rx.call("models.list", {}))["sources"] if x["id"] == sid)

    def ctl(self, op: str) -> None:
        subprocess.run(["bash", self.a.ctl, op], check=True)

    async def via_share(self, case: str, sid: str) -> bool:
        await self.first(sid)
        used, st, text = await self.chat()
        return self.check(case, "由共享来源回答（heyi Strata）", used == sid and st == "done" and bool(text) and not text.startswith("测"),
                          f"in_use={used} {st} 「{text}」")

    async def falls_back(self, case: str, sid: str, want_state: set[str]) -> bool:
        used, st, text = await self.chat()
        state = (await self.row(sid)).get("state")
        ok = used != sid and st == "done" and text.startswith("测") and state in want_state
        return self.check(case, f"自动切到下一个来源，共享行标 {'/'.join(sorted(want_state))}", ok, f"in_use={used} {st} 「{text}」 state={state}")

    async def ref_redeem(self, ref, http, code: str):
        """第二台设备直接打中继兑换；本机到中继偶发连不上（TLS 卡住）时重试，不算用例失败。"""
        for i in range(4):
            try:
                return await ref.Receiver(self.a.relay, ref.Device(None), http).redeem(code)
            except aiohttp.ClientError:
                if i == 3:
                    raise
                self.retries += 1
                await asyncio.sleep(3)

    async def wait_relay(self) -> None:
        """等 owner Core 连上 relay（CF 免费版国内偶发 ~45s 断开，重连约 6s）。"""
        for _ in range(40):
            lst = await self.owner.call("share.list")
            if lst["relay"]["connected"]:
                return
            await asyncio.sleep(1)
        raise TimeoutError("owner relay 40s 内没有连上")

    async def mk(self, **p) -> dict:
        """等 relay 连上再建分享，避免 share.put 帧丢失。"""
        await self.wait_relay()
        return await self.owner.call("share.create", {"display_name": "heyi", **p})

    async def run(self) -> bool:
        ref = load_ref()
        async with aiohttp.ClientSession(trust_env=False) as http:
            self.owner, self.rx = Core(http, self.a.owner, "owner"), Core(http, self.a.rx, "rx")
            await self.owner.connect()
            await self.rx.connect()
            await self.wait_relay()
            lst = await self.owner.call("share.list")
            self.check("分享方连上中继", "relay.connected=true", bool(lst["relay"]["connected"]), json.dumps(lst["relay"], ensure_ascii=False))

            # 错口令（同时让接收方生成设备密钥，后面「指定的人」要它的共享 ID）
            fake = "FAMILIAR-" + "-".join("".join(secrets.choice("0123456789ABCDEFGHJKMNPQRSTVWXYZ") for _ in range(4)) for _ in range(4))
            r = await self.rx.call("models.share_redeem", {"code": fake})
            self.check("错口令", "兑换失败，提示口令不对", not r.get("ok") and r.get("code") == "wrong_code", f"{r.get('code')} 「{r.get('error')}」")
            my_id = device_id_of(Path(self.a.rx_dir) / "keys/share_ed25519.key")

            # 1 公开·限额
            q = await self.mk(mode="quota", limits={"daily_tokens": 200000})
            r = await self.redeem_add(q["code"])
            if self.check("限额 兑换", "成功，带每日额度", bool(r.get("ok")), f"label={r.get('label')!r} limits={r.get('limits')} owner_online={r.get('owner_online')}"):
                await self.via_share("限额 聊天", r["sid"])
                u = await self.owner.call("share.usage", {"share_id": q["share_id"]})
                self.check("限额 分享方看用量", "1 个兑换人、token 已记账", u["members"] == 1 and u["today_tokens"] > 0,
                           f"members={u['members']} today={u['today_tokens']} device=··{u['member_usage'][0]['device'] if u['member_usage'] else ''}")
            # 2 公开·席位（1 席）：第二台设备兑换应满员
            s = await self.mk(mode="seat", limits={"max_members": 1})
            r = await self.redeem_add(s["code"])
            if self.check("席位 兑换", "成功", bool(r.get("ok")), f"limits={r.get('limits')}"):
                await self.via_share("席位 聊天", r["sid"])
                st, j = await self.ref_redeem(ref, http, s["code"])  # 第二台设备
                self.check("席位 满员", "第二台设备兑换被拒（人数满）", st == 429 and (j.get("error") or {}).get("code") == "redeemers_full",
                           f"HTTP {st} {(j.get('error') or {}).get('code')} 「{(j.get('error') or {}).get('message')}」")
            # 3 公开·无限（后面用它测踢人）
            un = await self.mk(mode="unlimited")
            r_un = await self.redeem_add(un["code"])
            if self.check("无限 兑换", "成功，不限额度", bool(r_un.get("ok")), f"limits={r_un.get('limits')} code={r_un.get('code')} 「{r_un.get('error')}」"):
                await self.via_share("无限 聊天", r_un["sid"])
            # 4 指定的人：名单里是接收方的共享 ID
            d = await self.mk(mode="seat", scope="direct", allow=[my_id])
            st, j = await self.ref_redeem(ref, http, d["code"])  # 名单外设备
            self.check("指定的人 名单外", "兑换被拒，提示口令不对（不透露分享存在）", st == 403 and (j.get("error") or {}).get("code") == "wrong_code",
                       f"HTTP {st} {(j.get('error') or {}).get('code')} 「{(j.get('error') or {}).get('message')}」")
            r = await self.redeem_add(d["code"])
            if self.check("指定的人 名单内", "直接生效", bool(r.get("ok")), f"共享 ID ··{my_id[-6:]} code={r.get('code')} 「{r.get('error')}」"):
                await self.via_share("指定的人 聊天", r["sid"])
            # 5 超限：总额度 1 token，第一轮用掉，第二轮应切到下一个来源
            t = await self.mk(mode="quota", limits={"total_tokens": 1})
            r = await self.redeem_add(t["code"])
            if self.check("超限 兑换", "成功（总额度 1 token）", bool(r.get("ok")), f"limits={r.get('limits')} code={r.get('code')} 「{r.get('error')}」"):
                await self.first(r["sid"])
                used, st, text = await self.chat()
                self.check("超限 第一轮", "额度没用完时由共享回答（max_tokens 截到剩余额度）", st == "done",
                           f"in_use={used} {st} 「{text}」")
                await self.first(r["sid"])
                await self.falls_back("超限 第二轮", r["sid"], {"total_limit", "owner_limit"})
            # 6 踢人（无限那份）
            if r_un.get("ok"):
                mid = (await self.owner.call("share.usage", {"share_id": un["share_id"]}))["member_usage"][0]["member_id"]
                await self.wait_relay()
                await self.owner.call("share.kick", {"share_id": un["share_id"], "member_id": mid})
                await asyncio.sleep(1)
                await self.first(r_un["sid"])
                await self.falls_back("踢人", r_un["sid"], {"kicked", "invalid_token"})
            # 7 分享方离线 → 恢复（限额那份）
            q_sid = next((x["id"] for x in (await self.rx.call("models.list", {}))["sources"] if x.get("share_id") == q["share_id"]), None)
            if q_sid:
                await self.owner.close()
                self.ctl("owner-stop")
                await asyncio.sleep(2)
                await self.first(q_sid)
                await self.falls_back("分享方离线", q_sid, {"owner_offline"})
                self.ctl("owner-start")
                self.owner = Core(http, self.a.owner, "owner")
                await self.owner.connect()
                for _ in range(30):
                    if (await self.owner.call("share.list"))["relay"]["connected"]:
                        break
                    await asyncio.sleep(1)
                row = await self.rx.call("models.share_quota", {"id": q_sid})
                self.check("分享方回来 额度刷新", "共享行恢复可用", not row.get("state") and row.get("owner_online") is True,
                           f"state={row.get('state')} owner_online={row.get('owner_online')}")
                await self.via_share("分享方回来 聊天", q_sid)
                # 8 撤销
                await self.wait_relay()
                await self.owner.call("share.revoke", {"share_id": q["share_id"]})
                await asyncio.sleep(1)
                await self.first(q_sid)
                await self.falls_back("撤销", q_sid, {"revoked", "invalid_token"})
                r = await self.rx.call("models.share_redeem", {"code": q["code"]})
                self.check("撤销后再兑换", "兑换失败（已撤销）", not r.get("ok") and r.get("code") in ("revoked", "wrong_code"),
                           f"{r.get('code')} 「{r.get('error')}」")
            for s_ in (await self.owner.call("share.list"))["shares"]:  # 收尾：撤掉本次建的分享
                if s_["status"] == "active":
                    await self.wait_relay()
                await self.owner.call("share.revoke", {"share_id": s_["share_id"]})
            await self.owner.close()
            await self.rx.close()
        return all(ok for _, _, ok, _ in self.rows)

    def write(self, ok: bool) -> None:
        lines = [f"# 共享算力冒烟 {time.strftime('%F %T')}", "",
                 f"分享方 heyi 临时 Core（真 Strata）→ 中继 {self.a.relay} → 接收方本机临时 Core（备用来源 = 本机假模型，回复以「测」开头）。", "",
                 f"结果：{'全部通过' if ok else '有失败'}（{sum(r[2] for r in self.rows)}/{len(self.rows)}）；分享方中继断开导致的兑换重试 {self.retries} 次", "",
                 "| 用例 | 期望 | 结果 | 实际 |", "|---|---|---|---|"]
        lines += [f"| {c} | {w} | {'通过' if o else '**失败**'} | {g.replace('|', '/')} |" for c, w, o, g in self.rows]
        Path(self.a.out).write_text("\n".join(lines) + "\n", encoding="utf-8")


async def main() -> int:
    ap = argparse.ArgumentParser()
    for k in ("owner", "rx", "rx-dir", "relay", "ctl", "out"):
        ap.add_argument(f"--{k}", required=True)
    a = ap.parse_args()
    a.owner, a.rx = require_loopback(a.owner, "--owner"), require_loopback(a.rx, "--rx")
    s = Smoke(a)
    try:
        ok = await s.run()
    except Exception as e:  # noqa: BLE001  中途出错也把已跑的写下来
        s.check("脚本中断", "跑完全部用例", False, f"{type(e).__name__}: {e}"[:300])
        ok = False
    s.write(ok)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
