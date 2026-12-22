# 干什么：发版后端到端连通冒烟。对部署目标的每个真实入口跑「Noise 握手（钉 core_pub）+ hello → GET / 拿页面（200 且含 <div id="root"> 与 /assets/index-*.js）
#   → 在测试旁聊里发一条 chat.stream，等到 delta.turn_done 且回复非空」；中继入口只走 Noise 不拿页面。另查双主。跑完删测试旁聊、测试设备的令牌/节点/设备登记。
# 怎么跑：cd core && uv run python ../ops/smoke_entries.py [--host <ssh 别名>]；core/scripts/deploy_core.sh <host> --apply 部署成功后自动调用。
# 需要：能 ssh 到部署目标（经 ssh -L 连它的 127.0.0.1:PAM_PORT 免口令登录、读名册，ssh 清理）。不含任何个人默认值：全部来自组配置 / 环境变量 / 目标的 /v1/health。
#
# 配置（环境变量优先，没设的从组配置读：PAM_HA_GROUP，默认 PAM_HA_TOKEN 旁边的 ha_group.env，同 ops/ha_env.sh）：
#   --host / SMOKE_HOST  部署目标 ssh 别名；没有组配置时必须给
#   HA_SERVERS           "node_id:ssh别名 ..."（组配置字段）；有就逐台 ssh 读 127.0.0.1 的 /v1/health 查双主，登录 / 清理走当前主核那台
#   PAM_PORT（18810）、PAM_REMOTE_HOME（~/.pam）同 ha_env.sh
#   SMOKE_ENTRIES        设了就只测这些；否则 = 主核 /v1/health 的 roster + Mac 前端地址覆盖 + SMOKE_EXTRA。两个变量格式相同，解析在 ops/entry_spec.py
#                        （与 e2e/test_smoke.py 共用）：空白或逗号分隔，每条「名=地址」或纯地址，地址里 {host} 换成主核 host_id；
#                        例 "lan=http://192.168.199.118:18810 cf=https://familiar.yoliyoli.uk"
#   SMOKE_MAC_DEFAULTS   macOS 上读哪些 defaults 域的 web_override（Mac App 开发者选项「前端地址」）当额外入口；默认产品包名 dev.yoli.pam.mac，设空不读
#   BIND                 https 入口绑定的本机出口 IP（绕本机代理 TUN 的 fake-IP），绑了就 dig @1.1.1.1 钉真实 IP；macOS 默认 en0 地址，其他系统默认不绑
#   PIN_IPS              host=ip,host=ip 手工钉 IP
#   SMOKE_TIMEOUT_<LAN|TAILNET|HTTPS|RELAY> / SMOKE_TRIES_<...>  入口单次握手超时与次数，默认 lan（私网 http）8 s×1、tailnet（其他 http，可能走 DERP）20 s×2、
#     https 25 s×3、relay 30 s×3（11-05 实测：国内到 Cloudflare 免费版约一半连接 TCP/TLS 要 3–17 s 或超时，境外 <2 s；DERP 往返 1.1–1.5 s；ops/probe_ws_phases.py）
# 判定（deploy_core.sh 按退出码接）：
#   0 全部通过
#   2 部署失败：一条入口都没通，或双主（组里多台 role=primary / 某入口 /v1/health 的 core_id 不是主核或 role≠primary），或登录不了
#   3 只告警不挡发版（红字）：部分入口不通（如国内到 Cloudflare 偶发超时）、模型回复不通、清理失败
# 每条最终失败都打印红字「连通冒烟失败：<入口> <原因>」，中间重试打印普通字。不打印 token / key。
import argparse
import asyncio
import base64
import json
import os
import re
import shlex
import socket
import subprocess
import sys
import time
import uuid

import aiohttp
from yarl import URL

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from check_noise_paths import Pin, noise_open  # noqa: E402
from entry_spec import is_lan_url, parse_entries  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def group_env() -> dict:
    """组配置 ha_group.env（KEY=value / KEY="a b"），找法同 ops/ha_env.sh。"""
    tok = os.getenv("PAM_HA_TOKEN") or os.path.join(REPO, "ops/secrets/ha.token")
    out = {}
    try:
        for line in open(os.getenv("PAM_HA_GROUP") or os.path.join(os.path.dirname(tok), "ha_group.env"), encoding="utf-8"):
            if m := re.match(r"\s*([A-Za-z_]\w*)=(.*)$", line):
                out[m.group(1)] = " ".join(shlex.split(m.group(2), comments=True))
    except (OSError, ValueError):
        pass
    return out


GROUP = group_env()
cfg = lambda k, d="": os.environ[k] if k in os.environ else GROUP.get(k, d)  # noqa: E731
SERVERS = [tuple(e.split(":", 1)) if ":" in e else (e, e) for e in cfg("HA_SERVERS").split()]  # [(node_id, ssh 别名)]
PORT = int(cfg("PAM_PORT", "18810"))
REMOTE_HOME = cfg("PAM_REMOTE_HOME", "~/.pam")
MAC_DEFAULTS = os.getenv("SMOKE_MAC_DEFAULTS", "dev.yoli.pam.mac" if sys.platform == "darwin" else "").split(",")
PIN_IPS = dict(x.split("=", 1) for x in os.getenv("PIN_IPS", "").split(",") if "=" in x)
TEXT = os.getenv("SMOKE_TEXT", "连通测试，只回复两个字：收到")
HEALTH_TRIES = int(os.getenv("SMOKE_HEALTH_TRIES", "3"))
MODEL_TIMEOUT = float(os.getenv("SMOKE_MODEL_TIMEOUT", "180"))
LIMITS = {k: (float(os.getenv(f"SMOKE_TIMEOUT_{k.upper()}", t)), int(os.getenv(f"SMOKE_TRIES_{k.upper()}", n)))
          for k, t, n in (("lan", 8, 1), ("tailnet", 20, 2), ("https", 25, 3), ("relay", 30, 3))}
NODE = f"smoke-{uuid.uuid4().hex[:8]}"
RED, GREEN, YELLOW, RESET = "\033[31;1m", "\033[32m", "\033[33m", "\033[0m"
SIDS: list[str] = []  # 还没删掉的测试旁聊
ALL_SIDS: list[str] = []  # 本次建过的全部测试旁聊（清理后到库里核对）


def sh(*cmd, inp=None, timeout=15) -> str:
    try:
        return subprocess.run(cmd, input=inp, capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace").stdout.strip()
    except Exception:  # noqa: BLE001
        return ""


BIND = os.getenv("BIND", sh("ipconfig", "getifaddr", "en0") if sys.platform == "darwin" else "")
SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-o", "ControlMaster=no", "-o", "ControlPath=none"]


def fail(entry, why):
    print(f"{RED}连通冒烟失败：{entry} {why}{RESET}", flush=True)


def kind(url):
    if re.search(r"/h/[a-z2-7]{16}/?$", url):
        return "relay"
    if url.startswith("https://"):
        return "https"
    return "lan" if is_lan_url(url) else "tailnet"


def pin_ip(host):
    """真实 IP：PIN_IPS > sslip 主机名里的 IP > dig @1.1.1.1 / @223.5.5.5（绑 BIND，绕本机代理 fake-IP）> 系统解析（排除 198.18.0.0/15 fake-IP）。同一主机只解析一次。"""
    if host in PIN_IPS:
        return PIN_IPS[host]
    if re.fullmatch(r"[\d.]+", host):
        return host
    if m := re.search(r"(\d+)-(\d+)-(\d+)-(\d+)\.sslip\.io$", host):
        return ".".join(m.groups())
    for ns in ("1.1.1.1", "223.5.5.5"):
        ips = [x for x in sh("dig", "+short", "+tries=3", "+time=3", f"@{ns}", "-b", BIND, host, "A").split() if re.fullmatch(r"[\d.]+", x)]
        if ips:
            PIN_IPS[host] = ips[0]
            return ips[0]
    try:
        ips = [a[4][0] for a in socket.getaddrinfo(host, 443, socket.AF_INET) if not a[4][0].startswith(("198.18.", "198.19."))]
    except OSError:
        ips = []
    if not ips:
        raise RuntimeError(f"解析不到 {host} 的真实 IP")
    PIN_IPS[host] = ips[0]
    return ips[0]


def session_for(url):
    host = URL(url).host
    if url.startswith("https://") and (BIND or host in PIN_IPS):
        conn = aiohttp.TCPConnector(resolver=Pin(pin_ip(host)), local_addr=(BIND, 0) if BIND else None)
    else:
        conn = aiohttp.TCPConnector()
    return aiohttp.ClientSession(connector=conn, trust_env=False, timeout=aiohttp.ClientTimeout(total=MODEL_TIMEOUT + 60))


class Tunnel:
    """ssh -L 本机随机口 → <ssh 别名> 的 127.0.0.1:PORT（免口令登录只给非公网来源，经 ssh 落在回环上）。"""

    def __init__(self, ssh):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        self.port = s.getsockname()[1]
        s.close()
        self.p = subprocess.Popen(["ssh", *SSH_OPTS, "-o", "ExitOnForwardFailure=yes", "-N", "-L", f"127.0.0.1:{self.port}:127.0.0.1:{PORT}", ssh],
                                  stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", self.port), 0.2).close()
                break
            except OSError:
                if self.p.poll() is not None:
                    raise RuntimeError(f"ssh -L 到 {ssh} 失败")
                time.sleep(0.2)
        else:
            self.close()
            raise RuntimeError(f"ssh -L 到 {ssh} 20 s 没起来")
        self.base = f"http://127.0.0.1:{self.port}"

    def close(self):
        self.p.terminate()


def remote_health(ssh) -> dict:
    out = sh("ssh", *SSH_OPTS, ssh, f"curl -s -m 10 --noproxy '*' http://127.0.0.1:{PORT}/v1/health", timeout=30)
    try:
        return json.loads(out)
    except ValueError:
        return {}


async def recv_until(ch, pred, timeout):
    end = time.monotonic() + timeout
    while True:
        left = end - time.monotonic()
        if left <= 0:
            raise TimeoutError
        f = await asyncio.wait_for(ch.recv(), left)
        if f is None:
            raise ConnectionError("连接关闭")
        if f[0] == "text" and pred(m := json.loads(f[1])):
            return m


async def rpc(ch, rid, method, params, timeout):
    await ch.send_text(json.dumps({"type": "req", "id": rid, "method": method, "params": params}))
    res = await recv_until(ch, lambda m: m.get("type") == "res" and m.get("id") == rid, timeout)
    if not res.get("ok"):
        raise RuntimeError(f"{method} 失败：{(res.get('error') or {}).get('code')}")
    return res["result"]


async def history_reply(ch, session_id, user_message_id, timeout):
    """chat.history 里这条用户消息之后的助手正文（持久历史，同 drive_chat.py 的兜底）。"""
    result = await rpc(ch, "h", "chat.history", {"session_id": session_id, "limit": 10}, max(timeout, 10))
    history = result.get("messages") or []
    user_index = next((index for index, message in enumerate(history) if message.get("message_id") == user_message_id), -1)
    return "".join(message.get("text") or "" for message in history[user_index + 1:] if message.get("role") == "assistant").strip()

async def chat(ch, timeout):
    """在新建的测试旁聊（side=True，不进主聊天）里发一条，等 delta.turn_done；返回 (session_id, 回复文本)。
    助手正文只走 stream v2 临时帧，control 连接不是聊天读者、收不到，所以回合结束后从 chat.history 取正文。"""
    t_end = time.monotonic() + timeout
    await ch.send_text(json.dumps({"type": "req", "id": "c", "method": "chat.stream", "params": {"text": TEXT, "side": True}}))
    sid, user_message_id, early = None, None, []
    while True:
        m = await recv_until(ch, lambda m: m.get("type") in ("res", "event"), t_end - time.monotonic())
        if m.get("type") == "res" and m.get("id") == "c":
            if not m.get("ok"):
                raise RuntimeError(f"chat.stream 失败：{(m.get('error') or {}).get('code')}")
            sid = m["result"]["session_id"]
            user_message_id = m["result"].get("message_id")
            SIDS.append(sid)
            ALL_SIDS.append(sid)
            pending_events, early = early, []  # res 前已到的事件
        elif m.get("type") == "event":
            if sid is None:
                early.append(m)
                continue
            pending_events = [m]
        else:
            continue
        for event in pending_events:
            payload = event.get("payload") or {}
            if payload.get("session_id") != sid or event.get("event") != "delta.turn_done":
                continue
            if payload.get("status") != "done":
                raise RuntimeError(f"turn_done status={payload.get('status')}")
            text = await history_reply(ch, sid, user_message_id, t_end - time.monotonic())
            if not text:
                raise RuntimeError("回复为空（chat.history 里没有助手正文）")
            return sid, text


async def health(name, url, expect) -> str:
    """GET /v1/health：core_id == expect 且 role == primary。https 连测 HEALTH_TRIES 次、每次新连接（CF 多 connector 轮流应答）。
    返回 ok / split（读到了但不是主核：双主或错核）/ down（按入口类型重试后仍读不到）。"""
    timeout, tries = LIMITS[kind(url)]
    seen, i, net_fail = [], 0, 0
    while i < (HEALTH_TRIES if url.startswith("https://") else 1):
        try:
            async with session_for(url) as s:
                async with s.get(url.rstrip("/") + "/v1/health", headers={"Connection": "close"},
                                 timeout=aiohttp.ClientTimeout(total=timeout)) as r:
                    h = await r.json(content_type=None)
        except Exception as e:  # noqa: BLE001
            net_fail += 1
            if net_fail >= tries:
                fail(name, f"/v1/health 读不到（{tries} 次，单次 {timeout:g}s）：{type(e).__name__} {e}")
                return "down"
            print(f"  {YELLOW}{name} /v1/health 第 {net_fail} 次没通（{type(e).__name__}），重试{RESET}", flush=True)
            continue
        i += 1
        seen.append(f"{h.get('core_id')}/{h.get('role')}")
        if h.get("core_id") != expect or h.get("role") != "primary":
            fail(name, f"双主/错核：/v1/health core_id={h.get('core_id')} role={h.get('role')}（应为 core_id={expect} role=primary）")
            return "split"
    print(f"  {name} /v1/health ×{len(seen)}：{' '.join(seen)}", flush=True)
    return "ok"


async def one(name, url, tok, pin) -> str:
    """握手 → 页面 → 模型回复。返回 ok / model（入口通、模型不通）/ down（入口不通）；最终失败已打印红字。"""
    relay = kind(url) == "relay"
    timeout, tries = LIMITS[kind(url)]
    t0 = time.monotonic()
    for attempt in range(1, tries + 1):
        ta = time.monotonic()
        s = None
        try:
            s = session_for(url)
            ws, ch = await asyncio.wait_for(noise_open(s, url, tok, pin, NODE), timeout)
        except Exception as e:  # noqa: BLE001
            if s:
                await s.close()
            why = f"握手超时（>{timeout:g}s）" if isinstance(e, asyncio.TimeoutError) else f"握手失败：{type(e).__name__} {e}"
            if attempt == tries:
                fail(name, f"{why}（共 {tries} 次）")
                return "down"
            print(f"  {YELLOW}{name} 第 {attempt} 次{why}，{time.monotonic() - ta:.1f}s 后重试{RESET}", flush=True)
            continue
        try:
            t_hs = time.monotonic() - ta
            page = "跳过（中继）"
            if not relay:
                t1 = time.monotonic()
                try:
                    async with s.get(url.rstrip("/") + "/", timeout=aiohttp.ClientTimeout(total=timeout)) as r:
                        body = await r.text()
                except Exception as e:  # noqa: BLE001
                    if attempt == tries:
                        fail(name, f"握手通了但页面没拿到（共 {tries} 次）：{type(e).__name__} {e}")
                        return "down"
                    print(f"  {YELLOW}{name} 第 {attempt} 次握手通了、页面没拿到（{type(e).__name__}），重试{RESET}", flush=True)
                    continue
                if r.status != 200 or '<div id="root">' not in body or not re.search(r'/assets/index-[\w-]+\.js', body):
                    fail(name, f"页面 HTTP {r.status}，未见前端入口标记")
                    return "down"
                page = f"{time.monotonic() - t1:.2f}s"
            t2 = time.monotonic()
            try:
                sid, text = await chat(ch, MODEL_TIMEOUT)
                t_chat = time.monotonic() - t2
                await rpc(ch, "d", "session.delete", {"session_id": sid}, 30)
                SIDS.remove(sid)
            except TimeoutError:
                fail(name, f"模型回复超时（>{MODEL_TIMEOUT:g}s）")
                return "model"
            except Exception as e:  # noqa: BLE001
                fail(name, f"模型回复失败：{e}")
                return "model"
            print(f"{GREEN}通过{RESET} {name:16s} 握手+hello {t_hs:.2f}s（第 {attempt} 次）  页面 {page}  回复 {t_chat:.1f}s「{text[:20]}」  合计 {time.monotonic() - t0:.1f}s", flush=True)
            return "ok"
        finally:
            await ws.close()
            await s.close()
    return "down"


async def clean(base, ssh, tok, pin) -> bool:
    """删没来得及删的测试旁聊（经主核回环 session.delete，连带消息/事件），再到主核库里删测试设备并核对没残留。"""
    ok = True
    if SIDS:
        try:
            async with aiohttp.ClientSession(trust_env=False) as s:
                ws, ch = await noise_open(s, base, tok, pin, NODE)
                for i, sid in enumerate(list(SIDS)):
                    await rpc(ch, f"x{i}", "session.delete", {"session_id": sid}, 60)
                    SIDS.remove(sid)
                await ws.close()
        except Exception as e:  # noqa: BLE001
            fail("清理", f"测试旁聊没删掉 {SIDS}：{type(e).__name__} {e}")
            ok = False
    q = (f"import os, sqlite3; c = sqlite3.connect(os.path.expanduser({REMOTE_HOME + '/pam.db'!r})); n = {NODE!r}\n"
         "for t in ('auth_tokens', 'nodes', 'devices'): c.execute('DELETE FROM ' + t + ' WHERE node_id=?', (n,))\n"
         "c.commit()\n"
         "print(sum(c.execute('SELECT count(*) FROM ' + t + ' WHERE node_id=?', (n,)).fetchone()[0] for t in ('auth_tokens', 'nodes', 'devices'))"
         f" + sum(c.execute('SELECT count(*) FROM ' + t + ' WHERE session_id=?', (i,)).fetchone()[0] for i in {ALL_SIDS!r} for t in ('sessions', 'messages')))\n")
    left = sh("ssh", *SSH_OPTS, ssh, "python3", "-", inp=q, timeout=60)
    if left != "0":
        fail("清理", f"测试设备 {NODE} 仍有残留（{left or '核对失败'}）")
        ok = False
    if ok:
        print(f"已清理测试设备 {NODE} 与测试旁聊")
    return ok


async def main(host) -> int:
    servers = SERVERS or ([(None, host)] if host else [])
    if not servers:
        print(f"{RED}连通冒烟失败：没有部署目标（给 --host / SMOKE_HOST，或组配置 HA_SERVERS）{RESET}")
        return 2
    # 双主：组里每台 ssh 读自己的 /v1/health，role=primary 的只能有一台
    states = {ssh: remote_health(ssh) for _, ssh in servers}
    prim = [ssh for ssh, h in states.items() if h.get("role") == "primary"]
    print("服务器：" + "  ".join(f"{n or ssh}@{ssh}={h.get('core_id', '?')}/{h.get('role', '读不到')}" for (n, ssh), h in zip(servers, states.values())))
    if len(prim) > 1:
        fail("双主", f"{', '.join(prim)} 都是 role=primary")
        return 2
    if not prim:
        fail("主核", "没有一台 role=primary（读不到或都是备核）")
        return 2
    ssh = prim[0]
    expect = states[ssh]["core_id"]
    try:
        tun = Tunnel(ssh)
    except RuntimeError as e:
        fail("登录", str(e))
        return 2
    try:
        async with aiohttp.ClientSession(trust_env=False, timeout=aiohttp.ClientTimeout(total=20)) as s:
            r = await s.post(tun.base + "/v1/auth/login", json={"node_id": NODE, "platform": "web", "display_name": "连通冒烟"})
            tok = await r.json()
            assert r.status == 200, f"HTTP {r.status} {tok.get('error') if isinstance(tok, dict) else ''}"
            # /v1/health 的名册要带登录令牌才给（U-08）：登录后带着令牌读
            roster = [x["url"] for x in sorted((await (await s.get(tun.base + "/v1/health", headers={"Authorization": "Bearer " + tok["access_token"]})).json()).get("roster") or [], key=lambda x: x["priority"])]
    except Exception as e:  # noqa: BLE001
        fail("登录", f"{ssh} 127.0.0.1:{PORT} {type(e).__name__} {e}")
        tun.close()
        return 2
    pin = base64.urlsafe_b64decode(tok["core_pub"] + "==")
    if only := parse_entries(os.getenv("SMOKE_ENTRIES"), tok["host_id"]):
        entries = only
    else:
        entries = [(u, u) for u in roster]
        for dom in filter(None, MAC_DEFAULTS):
            if (wo := sh("defaults", "read", dom, "web_override").rstrip("/")) and wo not in roster:
                entries.append((f"mac-override {wo}", wo))
    entries += parse_entries(os.getenv("SMOKE_EXTRA"), tok["host_id"])
    if not entries:
        fail("入口", f"{ssh} 的 /v1/health 名册为空，也没给 SMOKE_ENTRIES")
        tun.close()
        return 2
    print(f"冒烟设备 {NODE}，登录经 {ssh} 回环，出口绑定 {BIND or '无'}，入口 {len(entries)} 条，期望主核 core_id={expect}")
    res = {}
    try:
        for name, url in entries:
            h = "ok" if kind(url) == "relay" else await health(name, url, expect)
            res[name] = h if h != "ok" else await one(name, url, tok["access_token"], pin)
    finally:
        clean_ok = await clean(tun.base, ssh, tok["access_token"], pin)
        tun.close()
    split = [n for n, v in res.items() if v == "split"]
    up = [n for n, v in res.items() if v in ("ok", "model")]
    down = [n for n, v in res.items() if v == "down"]
    model = [n for n, v in res.items() if v == "model"]
    print("结果：" + "  ".join(f"{n}={v}" for n, v in res.items()))
    if split or not up:
        return 2
    if down or model or not clean_ok:
        print(f"{RED}连通冒烟告警（不挡发版）：{'不通 ' + ', '.join(down) if down else ''}{' 模型不通 ' + ', '.join(model) if model else ''}"
              f"{' 清理失败' if not clean_ok else ''}；通的入口 {', '.join(up)}{RESET}", flush=True)
        return 3
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default=os.getenv("SMOKE_HOST", ""), help="部署目标 ssh 别名（有组配置 HA_SERVERS 时可省）")
    code = asyncio.run(main(ap.parse_args().host))
    print({0: f"{GREEN}连通冒烟通过{RESET}", 2: f"{RED}连通冒烟失败：入口全不通 / 双主 / 登录不了（exit 2，判部署失败）{RESET}",
           3: f"{RED}连通冒烟部分失败（exit 3，至少一条入口通，只告警）{RESET}"}[code])
    sys.exit(code)
