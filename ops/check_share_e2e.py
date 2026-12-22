# 干什么：共享算力线上端到端：真分享方 Core（服务器组主核）经真中继（familiar.env 的 PAM_SHARE_RELAY_URL）给本机临时接收方 Core 分享算力。
#   经 ssh 隧道走主核本机回环登录（internal 测试设备，局域网来的 internal 免口令会 401，见 ops/core_tunnel.py）→ 记下 compute_share 原开关 → 打开 →
#   等连上中继 → share.create 拿口令 → 本机临时数据目录起接收方 App 兑换 → 加入使用顺序 → 真聊天一句 → 分享方看到用量 → share.revoke →
#   接收方再聊回 revoked → 恢复开关原值、删测试分享和测试设备令牌、删本机临时目录。
# 怎么跑：cd core && uv run python ../ops/check_share_e2e.py（ssh 主核 = HA_ADMIN_HOST / HA_SERVERS 第一台，端口取 HA_LAN_URL 的端口、缺省 PAM_PORT=18810；
#   中继地址取 HA_SHARE_RELAY_URL 第一个）
# 需要：ops/secrets/ha_group.env（HA_SHARE_RELAY_URL、HA_SERVERS 或 HA_ADMIN_HOST）、ssh 主核（隧道登录、清理测试数据）
import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from core_tunnel import core_url  # noqa: E402
from group_env import admin_host, env, need  # noqa: E402

PORT = int(os.getenv("PAM_PORT") or urlsplit(env("HA_LAN_URL")).port or 18810)
RELAY = (os.getenv("SHARE_RELAY") or need("HA_SHARE_RELAY_URL")).split()[0].rstrip("/")
NODE = f"probe-share-{int(time.time())}"
REMOTE_DB = os.getenv("REMOTE_DB", "~/.pam/pam.db")


class Owner:
    """经 ssh 隧道（主核本机回环）的 WS 调主核 RPC。"""

    def __init__(self, s: aiohttp.ClientSession, base: str):
        self.s, self.base, self.ws, self.n, self.events = s, base, None, 0, []

    async def open(self):
        tok = await (await self.s.post(self.base + "/v1/auth/login", json={"node_id": NODE, "platform": "web", "display_name": "共享算力验收", "internal": True})).json()
        self.ws = await self.s.ws_connect(self.base.replace("http://", "ws://") + "/v1/ws")
        await self.ws.send_json({"type": "hello", "access_token": tok["access_token"], "node_id": NODE, "platform": "web", "connection_role": "control", "last_seq": 10**12})
        while (f := json.loads((await self.ws.receive()).data))["type"] != "hello_ok":
            pass

    async def call(self, method: str, params: dict):
        self.n += 1
        rid = f"r{self.n}"
        await self.ws.send_json({"type": "req", "id": rid, "method": method, "params": params})
        while True:
            f = json.loads((await asyncio.wait_for(self.ws.receive(), 60)).data)
            if f.get("type") == "res" and f.get("id") == rid:
                if not f["ok"]:
                    raise RuntimeError(f"{method}: {f['error']}")
                return f["result"]


async def main() -> int:
    with core_url(ssh=admin_host(), port=PORT) as base:
        return await check(base)


async def check(base: str) -> int:
    from pam.app import App
    from pam.conf.config import load_config
    from pam.model.llm import LLMClient
    from pam.entry.rpc import Rpc

    ok, steps = True, []

    def step(name, t0, detail=""):
        steps.append(f"{name} {time.time() - t0:.1f}s{(' ' + detail) if detail else ''}")
        print(steps[-1], flush=True)

    tmp = Path(tempfile.mkdtemp(prefix="pam-share-rx-"))
    from pam.conf import familiar_env

    familiar_env.update(tmp / "pam", {"PAM_SHARE_RELAY_URL": RELAY})  # 接收方这台临时 Core 的通道地址：写进它的 familiar.env（唯一来源）
    share_id, was_on, rx = None, None, None
    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=False)) as s:
        own = Owner(s, base)
        try:
            await own.open()
            mods = (await own.call("modules.list", {}))["modules"]  # {id: {enabled, ...}}
            was_on = bool(mods["compute_share"]["enabled"])
            if not was_on:
                await own.call("modules.set", {"id": "compute_share", "enabled": True})
            t = time.time()
            for _ in range(120):  # 连中继：国内到 CF 常要几秒，最多等 60 s
                lst = await own.call("share.list", {})
                if lst["relay"]["connected"]:
                    break
                await asyncio.sleep(0.5)
            assert lst["relay"]["configured"] and lst["relay"]["connected"], lst["relay"]
            step("分享方连上中继", t)

            t = time.time()
            sh = await own.call("share.create", {"label": "验收", "mode": "quota", "limits": {"total_tokens": 20000, "max_members": 1}})
            share_id = sh["share_id"]
            step("生成口令", t, sh["code"][:9] + "…")

            cfg = load_config(tmp / "pam")
            cfg.probe_ttl_s = 0
            rx = App(cfg, llm_factory=LLMClient)
            rx.modules.set("share_receive", True)
            rr = Rpc(rx, background=lambda c: None)
            t = time.time()
            r = await rr.call("models.share_redeem", {"code": sh["code"], "name": "验收接收方"})
            assert r.get("ok"), r
            v = await rr.call("models.share_add", {"pending_id": r["pending_id"]})
            row = next(x for x in v["sources"] if x["kind"] == "share")
            step("兑换并加入", t, f"model={r.get('models')}")

            t = time.time()
            res = await rx.llm.chat([{"role": "user", "content": "只回答数字：17+25=?"}], role="chat", max_tokens=200)
            assert res.provider.startswith("share:") and "42" in res.text, (res.provider, res.text[:80])
            step("发消息收到回复", t, repr(res.text.strip()[:40]))

            u = await own.call("share.usage", {"share_id": share_id})
            assert u["members"] == 1 and u["total_tokens"] > 0, u
            step("分享方看到用量", t, f"{u['total_tokens']} tokens")

            t = time.time()
            await own.call("share.revoke", {"share_id": share_id})
            await asyncio.sleep(1)
            try:
                await rx.llm.chat([{"role": "user", "content": "再来一句"}], role="chat", max_tokens=50)
            except Exception:  # noqa: BLE001  只有这一个来源：撤销后应失败
                pass
            gone = next(x for x in (await rr.call("models.list", {}))["sources"] if x["id"] == row["id"])
            assert gone["state"] in ("revoked", "invalid_token"), gone
            assert not rx.model_sources.key_file(row["id"]).exists()
            step("撤销后接收方失效", t, gone["state"])
        except Exception as e:  # noqa: BLE001
            ok = False
            print(f"失败：{type(e).__name__}: {e}", flush=True)
        finally:
            if own.ws is not None and was_on is False:
                try:
                    await own.call("modules.set", {"id": "compute_share", "enabled": False})
                    print("已恢复 compute_share = 关", flush=True)
                except Exception as e:  # noqa: BLE001
                    ok = False
                    print(f"恢复开关失败：{e}", flush=True)
            if own.ws is not None:
                await own.ws.close()
            if rx is not None:
                await rx.llm.aclose()
                await rx.close()
    shutil.rmtree(tmp, ignore_errors=True)
    # 清理：测试分享（含成员、用量）和测试设备令牌
    sid = share_id or ""
    clean = ("import sqlite3,os; c=sqlite3.connect(os.path.expanduser(%r)); "
             "m=[r[0] for r in c.execute('SELECT member_id FROM share_members WHERE share_id=?',(%r,))]; "
             "[c.execute('DELETE FROM share_usage WHERE member_id=?',(x,)) for x in m]; "
             "c.execute('DELETE FROM share_members WHERE share_id=?',(%r,)); c.execute('DELETE FROM share_shares WHERE share_id=?',(%r,)); "
             "[c.execute(q,(%r,)) for q in ('DELETE FROM auth_tokens WHERE node_id=?','DELETE FROM nodes WHERE node_id=?','DELETE FROM devices WHERE node_id=?')]; c.commit()"
             ) % (REMOTE_DB, sid, sid, sid, NODE)
    subprocess.run(["ssh", admin_host(), f'python3 -c "{clean}"'], check=True)
    print("已清理测试分享和测试设备", flush=True)
    print("通过" if ok else "未通过")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
