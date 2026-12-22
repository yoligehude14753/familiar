# 干什么：常驻入口监控的探测（ops/entry_monitor.sh 每轮调；策略见 docs/network-policy.md §6.3–6.5）。
#   --scope all：名册里的全部入口（局域网、tailnet、https 隧道 / 反向隧道、中继），在部署者局域网里用；
#   --scope public（默认）：只测公网入口（https、中继），在外用。令牌用常驻监控设备：经 ssh 到主核本机登录一次，之后经公网刷新。
#   每条入口：/v1/health（core_id 一致且 role=primary）→ Noise 握手（钉 core_pub）+ hello → GET /（http(s)，中继跳过）→ 测试旁聊发一条等回复 → 删旁聊。
#   每条入口有自己的总时限（ENTRY_BUDGET_S），一条卡住只记它失败、注明卡在哪一步，其他照测；进度写 <MONITOR_STATE>/probe-progress.json，
#   整轮被外层杀掉时 entry_monitor.sh 读它报「卡在哪条、哪一步」。
# 监控设备：node_id = entry-monitor-<随机>，internal 登录（不进设备页），凭据存 <MONITOR_STATE>/public-cred.json（0600，不打印令牌）。
#   --bootstrap：SSH 登录主核的运行账号，用远端 python3 在主核本机验证 PAM_HOME（默认 ~/.pam）和端口后登录。
# 怎么跑：cd core && uv run python ../ops/entry_probe.py [--scope all|public] [--bootstrap]；配置读环境变量（entry_monitor.sh 从组配置推出来传进来）：
#   LAN、SMOKE_SSH、PAM_PORT（18810）、SMOKE_EXPECT_CORE、BIND（https 出口网卡 IP，绕本机代理 fake-IP）、PIN_IPS（host=ip,...）、
#   MONITOR_STATE、PROBE_ENTRIES（逗号分隔，覆盖名册）、ENTRY_BUDGET_S、SMOKE_MODEL_TIMEOUT。
# 输出：「通过 …」「连通冒烟失败：<入口> <原因>」「监控出错：<原因>」。退出码：0 全通过；2 一条都没通（或凭据失效）；3 部分不通 / 模型不通；
#   4 监控自己出错（没有凭据、名册为空等，不是入口问题）。
import argparse
import asyncio
import base64
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import aiohttp
from yarl import URL

from pam.identity.noise import Handshake, NoiseChannel  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import core_tunnel  # noqa: E402


class Pin(aiohttp.abc.AbstractResolver):
    """把主机名钉到真实 IP（绕本机代理的 fake-IP）。不 import check_noise_paths：它在模块级就跑 main()。"""

    def __init__(self, ip):
        self.ip = ip

    async def resolve(self, host, port=0, family=socket.AF_INET):
        return [{"hostname": host, "host": self.ip, "port": port, "family": socket.AF_INET, "proto": 0, "flags": 0}]

    async def close(self):
        pass

STATE = Path(os.path.expanduser(os.getenv("MONITOR_STATE", "~/.pam/entry-monitor")))
CRED = STATE / "public-cred.json"
LEFT = STATE / "public-left-sessions.json"  # 上一轮没删掉的测试旁聊
PROGRESS = STATE / "probe-progress.json"  # 当前在测哪条、哪一步（外层整轮超时时读）
LAN = os.getenv("LAN", "")
SSH = os.getenv("SMOKE_SSH", "")
PORT = int(os.getenv("PAM_PORT", "18810"))
EXPECT = os.getenv("SMOKE_EXPECT_CORE", "")
BIND = os.getenv("BIND", "")
PIN_CACHE = STATE / "pin-cache.json"  # 解析到的真实 IP 记下来：负载高时 dig 很慢 / 超时（11-06 12:44 解析不到中继，只拿到代理的 fake-IP）
PIN_IPS = {}
try:
    PIN_IPS.update(json.loads(PIN_CACHE.read_text(encoding="utf-8")))
except (OSError, ValueError):
    pass
try:  # 组配置里已知的钉 IP（Cloudflare 任播地址、中转机 IP），不用每轮 dig
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from group_env import public_paths  # noqa: E402
    for _n, _u, _ip in public_paths():
        if _ip:
            PIN_IPS.setdefault(URL(_u.replace("{host}", "x")).host, _ip)
except Exception:  # noqa: BLE001  没有组配置也照常跑
    pass
PIN_IPS.update(dict(x.split("=", 1) for x in os.getenv("PIN_IPS", "").split(",") if "=" in x))
TEXT = os.getenv("SMOKE_TEXT", "连通测试，只回复两个字：收到")
MODEL_TIMEOUT = float(os.getenv("SMOKE_MODEL_TIMEOUT", "120"))
# 单次超时、次数（同 smoke_entries.py）：lan = 私网 http，tailnet = 其他 http（可能走 DERP）
LIMITS = {"lan": (8, 2), "tailnet": (20, 2), "https": (25, 3), "relay": (30, 3)}
# 每条入口的总时限：health + 握手（含重试）+ 页面 + 回复都在里面；到点只把这一条记为失败
BUDGET = float(os.getenv("ENTRY_BUDGET_S", str(MODEL_TIMEOUT + 120)))
# 整轮时限（外层 entry_monitor.sh 给，比它自己的 alarm 少一点）：每条入口最多分到「剩余时间 / 剩余条数」，保证整轮不被外层杀掉
ROUND = float(os.getenv("ROUND_BUDGET_S", "0"))
RED, GREEN, YELLOW, RESET = "\033[31;1m", "\033[32m", "\033[33m", "\033[0m"


def fail(entry, why):
    print(f"{RED}连通冒烟失败：{entry} {why}{RESET}", flush=True)


def oops(why):
    """监控自己的问题（不是入口不通）：entry_monitor.sh 按低一级报。"""
    print(f"监控出错：{why}", flush=True)


STEP = {"entry": "", "step": "", "since": 0.0}


def step(entry, name):
    """记下现在做到哪一步；外层整轮超时时据此报「卡在哪条、哪一步」。"""
    STEP.update(entry=entry, step=name, since=time.time())
    try:
        PROGRESS.write_text(json.dumps({**STEP, "at": time.strftime("%H:%M:%S")}, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def kind(u):
    if is_relay(u):
        return "relay"
    if u.startswith("https://"):
        return "https"
    return "lan" if re.match(r"http://(localhost|127\.|10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)", u) else "tailnet"


def sh(*cmd, timeout=15) -> str:  # noqa: D401
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace").stdout.strip()
    except Exception:  # noqa: BLE001
        return ""


def is_relay(u):
    return bool(re.search(r"/h/[a-z2-7]{16}/?$", u))


def pin_ip(host):
    if host in PIN_IPS:
        return PIN_IPS[host]
    if m := re.search(r"(\d+)-(\d+)-(\d+)-(\d+)\.sslip\.io$", host):
        return ".".join(m.groups())
    ips = []
    for ns in ("1.1.1.1", "223.5.5.5"):
        ips = [x for x in sh("dig", "+short", "+tries=2", "+time=3", f"@{ns}", *(["-b", BIND] if BIND else []), host, "A", timeout=20).split() if re.fullmatch(r"[\d.]+", x)]
        if ips:
            break
    if not ips:
        try:
            ips = [a[4][0] for a in socket.getaddrinfo(host, 443, socket.AF_INET) if not a[4][0].startswith(("198.18.", "198.19."))]
        except OSError:
            ips = []
    if not ips:
        raise HandshakeError(f"解析不到 {host} 的真实 IP（dig @1.1.1.1 / @223.5.5.5 都没回，系统解析只有代理的 fake-IP）")
    PIN_IPS[host] = ips[0]
    try:
        PIN_CACHE.write_text(json.dumps({k: v for k, v in PIN_IPS.items()}), encoding="utf-8")
    except OSError:
        pass
    return ips[0]


def session(url, total=MODEL_TIMEOUT + 60):
    """https / 中继绑出口网卡、钉真实 IP；局域网 / tailnet 直连（tailnet 走 utun，不能绑 en0）。"""
    if url.startswith("https://"):
        conn = aiohttp.TCPConnector(resolver=Pin(pin_ip(URL(url).host)), local_addr=(BIND, 0) if BIND else None)
    else:
        conn = aiohttp.TCPConnector()
    return aiohttp.ClientSession(connector=conn, trust_env=False, timeout=aiohttp.ClientTimeout(total=total))


def save_cred(c: dict):
    STATE.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=STATE, encoding="utf-8", delete=False) as tmp:
        json.dump(c, tmp)
    os.replace(tmp.name, CRED)


def from_login(node, r: dict) -> dict:
    return {"node_id": node, "access_token": r["access_token"], "refresh_token": r["refresh_token"], "access_exp": time.time() + int(r.get("expires_in", 3600)),
            "core_pub": r["core_pub"], "host_id": r["host_id"], "core_id": EXPECT,
            "entries": [x["url"] for x in sorted(r.get("roster") or [], key=lambda x: x["priority"]) if not re.match(r"https?://(127\.|localhost)", x["url"])]}


def _ssh_login(host: str, port: int, node: str, expected: str) -> dict:
    """通过 stdin 发送纯标准库客户端，不要求主核安装运维脚本。"""
    client = Path(core_tunnel.__file__).read_text(encoding="utf-8")
    body = {"node_id": node, "platform": "web", "display_name": "入口监控", "internal": True}
    args = json.dumps([port, body, expected])
    client += f"\nprint(json.dumps(monitor_login(*json.loads({args!r}))))\n"
    proc = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "--", host, "python3 -I -"],
                          input=client, capture_output=True, encoding="utf-8", timeout=50)
    if proc.returncode:
        raise RuntimeError(f"SSH 或主核本机登录失败（退出码 {proc.returncode}），请检查运行账号、数据目录、端口与免登录设置")
    return json.loads(proc.stdout)


async def bootstrap() -> int:
    """只在主核本机发起监控设备登录，监控端只保存设备凭据。"""
    if not SSH:
        oops("没设 SMOKE_SSH，无法在主核本机登录")
        return 4
    try:
        node = (json.loads(CRED.read_text(encoding="utf-8"))["node_id"] if CRED.exists() else f"entry-monitor-{uuid.uuid4().hex[:8]}")
        res = await asyncio.to_thread(_ssh_login, SSH, PORT, node, EXPECT)
        cred = from_login(node, res)
        cred["core_id"] = res["core_id"]
        save_cred(cred)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as e:
        oops(f"经 ssh {SSH} 登录没成，拿不到监控设备凭据：{e if isinstance(e, RuntimeError) else type(e).__name__}")
        return 4
    print(f"监控设备 {node} 已拿到公网凭据（经 ssh 到 {SSH}），公网入口 {len(cred['entries'])} 条")
    return 0


async def refresh(c: dict) -> str:
    """access 还有 30 分钟以上就不刷（refresh token 用一次作废，少刷少冒风险）；否则经公网 https 入口逐个试。返回 ok / dead（凭据失效）/ net（都没通，access 还能用就照用）。"""
    if c["access_exp"] - time.time() > 1800:
        return "ok"
    for u in [x for x in c["entries"] if kind(x) == "https"]:
        try:
            async with session(u, 30) as s:
                async with s.post(u.rstrip("/") + "/v1/auth/refresh", json={"refresh_token": c["refresh_token"], "node_id": c["node_id"]}) as r:
                    res = await r.json(content_type=None)
                    if r.status == 401 or (r.status == 403 and (res.get("error") or {}).get("code") == "device_removed"):
                        return "dead"  # 403 lan_only（只局域网模式）不算凭据失效
                    if r.status != 200:
                        continue
            n = from_login(c["node_id"], res)
            n["core_id"] = c.get("core_id") or EXPECT
            c.update(n)
            save_cred(c)  # 新的一对立刻落盘：旧 refresh token 已作废
            print(f"  经 {u} 刷新了监控设备令牌")
            return "ok"
        except Exception as e:  # noqa: BLE001
            print(f"  {YELLOW}经 {u} 刷新令牌没通（{type(e).__name__}）{RESET}")
    return "net" if c["access_exp"] > time.time() + 60 else "dead"


class HandshakeError(ConnectionError):
    """Noise 握手阶段对端没按协议回（断开、回文本、回空帧）；消息里写清楚是哪种，监控照原样报出去。"""


def describe(m: aiohttp.WSMessage) -> str:
    """握手阶段收到的非二进制帧 → 一句人话（关闭码、文本开头），不把 None 交给 Noise。"""
    if m.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING, aiohttp.WSMsgType.CLOSED):
        return f"对端关闭连接（close_code={m.data if m.type == aiohttp.WSMsgType.CLOSE else None}{'，' + str(m.extra) if m.extra else ''}）"
    if m.type == aiohttp.WSMsgType.ERROR:
        return f"连接出错（{type(m.data).__name__} {m.data}）"
    if m.type == aiohttp.WSMsgType.TEXT:
        return f"对端回了文本帧而不是 Noise 消息：{str(m.data)[:80]!r}"
    return f"对端回了 {m.type.name} 帧"


async def handshake_recv(ws) -> bytes:
    """握手 msg2：只收二进制且非空；其他情况抛 HandshakeError（旧代码返回 None，Noise 里 len(None) 报 TypeError）。"""
    m = await ws.receive()
    if m.type != aiohttp.WSMsgType.BINARY:
        raise HandshakeError(describe(m))
    if not m.data:
        raise HandshakeError("对端回了空的二进制帧（中继没转到 Core 的握手应答）")
    return m.data


async def noise_open(s, url, c):
    ws = await s.ws_connect(re.sub(r"^http", "ws", url.rstrip("/")) + "/v1/noise", max_msg_size=0)

    class T:
        async def recv(self):
            m = await ws.receive()
            return m.data if m.type == aiohttp.WSMsgType.BINARY else None

        async def send(self, b):
            await ws.send_bytes(b)

        async def close(self, code=1000):
            await ws.close(code=code)

    t, hs = T(), Handshake(True, os.urandom(32))
    try:
        await t.send(hs.write())
        hs.read(await handshake_recv(ws))
    except BaseException:
        await ws.close()
        raise
    if hs.rs != base64.urlsafe_b64decode(c["core_pub"] + "=="):
        await ws.close()
        raise RuntimeError("Core 公钥对不上（钉的 core_pub）")
    await t.send(hs.write(json.dumps({"type": "hello", "connection_role": "control", "access_token": c["access_token"], "node_id": c["node_id"], "platform": "web", "last_seq": 10 ** 12}).encode()))
    tx, rx = hs.split()
    ch = NoiseChannel(t, tx, rx, hs.rs)
    m = await recv(ch, lambda m: m.get("type") in ("hello_ok", "error"), 30)
    if m.get("type") != "hello_ok":
        await ws.close()
        raise RuntimeError(f"hello 被拒：{(m.get('error') or {}).get('code')}")
    return ws, ch


async def recv(ch, pred, timeout):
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


async def rpc(ch, rid, method, params, timeout=30):
    await ch.send_text(json.dumps({"type": "req", "id": rid, "method": method, "params": params}))
    r = await recv(ch, lambda m: m.get("type") == "res" and m.get("id") == rid, timeout)
    if not r.get("ok"):
        raise RuntimeError(f"{method} 失败：{(r.get('error') or {}).get('code')}")
    return r["result"]


async def chat(ch, left: list):
    """控制连接不读消息流：等本轮 turn_done，再从 chat.history 取这一轮（本条用户消息之后）的助手正文。"""
    await ch.send_text(json.dumps({"type": "req", "id": "c", "method": "chat.stream", "params": {"text": TEXT, "side": True, "origin_kind": "probe"}}))
    end, sid, user_message_id, early = time.monotonic() + MODEL_TIMEOUT, None, None, []
    while True:
        m = await recv(ch, lambda m: m.get("type") in ("res", "event"), end - time.monotonic())
        p = m.get("payload") or {}
        if m.get("type") == "res" and m.get("id") == "c":
            if not m.get("ok"):
                raise RuntimeError(f"chat.stream 失败：{(m.get('error') or {}).get('code')}")
            sid, user_message_id = m["result"]["session_id"], m["result"].get("message_id")
            left.append(sid)
            done = next((e["payload"] for e in early if e.get("event") == "delta.turn_done" and e["payload"].get("session_id") == sid), None)
            if done is None:
                continue
            p = done
        elif m.get("type") != "event":
            continue
        elif sid is None:
            early.append(m)
            continue
        elif not (p.get("session_id") == sid and m.get("event") == "delta.turn_done"):
            continue
        history = (await rpc(ch, "h", "chat.history", {"session_id": sid, "limit": 10}))["messages"]
        user_index = next((index for index, message in enumerate(history) if message.get("message_id") == user_message_id), -1)
        reply = "".join(message.get("text") or "" for message in history[user_index + 1:] if message.get("role") == "assistant").strip()
        if p.get("status") != "done" or not reply:
            raise RuntimeError(f"turn_done status={p.get('status')}，回复{'为空' if not reply else '不完整'}")
        return sid, reply


async def health(name, url, c) -> str:
    timeout, tries = LIMITS[kind(url)]
    took = []  # 每次的时刻、耗时和结果，失败时一起报（和中继、CF 的抖动对时间）
    for i in range(1, tries + 1):
        step(name, f"health 第 {i} 次")
        t0, at = time.monotonic(), time.strftime("%H:%M:%S")
        try:
            async with session(url, timeout) as s:
                async with s.get(url.rstrip("/") + "/v1/health", headers={"Connection": "close"}) as r:
                    h = await r.json(content_type=None)
        except Exception as e:  # noqa: BLE001
            took.append(f"{at} {time.monotonic() - t0:.1f}s {type(e).__name__}")
            if i == tries:
                fail(name, f"/v1/health 读不到（{tries} 次，单次 {timeout}s）：{'；'.join(took)}")
                return "down"
            print(f"  {YELLOW}{name} /v1/health 第 {i} 次没通：{took[-1]}，重试{RESET}", flush=True)
            continue
        took.append(f"{at} {time.monotonic() - t0:.1f}s HTTP {r.status}")
        if i > 1:
            print(f"  {name} /v1/health 第 {i} 次通了：{'；'.join(took)}", flush=True)
        if c.get("core_id") and (h.get("core_id") != c["core_id"] or h.get("role") != "primary"):
            fail(name, f"双主/错核：core_id={h.get('core_id')} role={h.get('role')}（应为 {c['core_id']}/primary）")
            return "split"
        return "ok"
    return "down"


async def delete_session(ch, rid, sid, left: list) -> None:
    """删测试旁聊；not_found（已被删 / 上一轮其实删掉了）当成删好了，不算失败。"""
    try:
        await rpc(ch, rid, "session.delete", {"session_id": sid})
    except RuntimeError as e:
        if "not_found" not in str(e):
            raise
    if sid in left:
        left.remove(sid)


async def one(name, url, c, left: list) -> str:
    """一条入口：health → 握手 → 页面 → 回复。返回 ok / model（入口通、模型不通）/ down / split。"""
    relay = kind(url) == "relay"
    if not relay and (h := await health(name, url, c)) != "ok":
        return h
    timeout, tries = LIMITS[kind(url)]
    took = []
    for i in range(1, tries + 1):
        step(name, f"握手 第 {i} 次")
        t0, at = time.monotonic(), time.strftime("%H:%M:%S")
        s = None
        try:
            s = session(url)
            ws, ch = await asyncio.wait_for(noise_open(s, url, c), timeout)
        except Exception as e:  # noqa: BLE001
            if s:
                await s.close()
            why = f"握手超时（>{timeout}s）" if isinstance(e, asyncio.TimeoutError) else f"握手失败：{type(e).__name__} {e}"
            took.append(f"{at} {time.monotonic() - t0:.1f}s {why}")
            if i == tries:
                fail(name, f"握手 {tries} 次都没成：{'；'.join(took)}")
                return "down"
            print(f"  {YELLOW}{name} 第 {i} 次：{took[-1]}，重试{RESET}", flush=True)
            continue
        try:
            t_hs, page = time.monotonic() - t0, "跳过（中继）"
            if not relay:
                step(name, "页面")
                try:
                    async with s.get(url.rstrip("/") + "/", timeout=aiohttp.ClientTimeout(total=timeout)) as r:
                        body = await r.text()
                except Exception as e:  # noqa: BLE001
                    if i == tries:
                        fail(name, f"握手通了但页面没拿到（共 {tries} 次）：{type(e).__name__}")
                        return "down"
                    print(f"  {YELLOW}{name} 第 {i} 次握手通了、页面没拿到（{type(e).__name__}），重试{RESET}", flush=True)
                    continue
                if r.status != 200 or '<div id="root">' not in body:
                    fail(name, f"页面 HTTP {r.status}，未见前端入口标记")
                    return "down"
                page = "ok"
            for sid in list(left):  # 顺手删上一轮没删掉的
                try:
                    await delete_session(ch, "x" + sid[-6:], sid, left)
                except Exception:  # noqa: BLE001
                    pass
            step(name, "回复")
            t1 = time.monotonic()
            try:
                sid, text = await chat(ch, left)
            except Exception as e:  # noqa: BLE001
                fail(name, f"模型回复失败：{'超时（>' + format(MODEL_TIMEOUT, 'g') + 's）' if isinstance(e, (TimeoutError, asyncio.TimeoutError)) else e}")
                return "model"
            step(name, "删测试旁聊")
            try:
                await delete_session(ch, "d", sid, left)
            except Exception as e:  # noqa: BLE001  删不掉记下来下一轮补删，不算入口失败
                print(f"  {name} 测试旁聊 {sid} 这轮没删掉（{e}），下一轮补删", flush=True)
            print(f"{GREEN}通过{RESET} {name}  握手+hello {t_hs:.2f}s（第 {i} 次{'，之前 ' + '；'.join(took) if took else ''}）  页面 {page}  回复 {time.monotonic() - t1:.1f}s「{text[:20]}」", flush=True)
            return "ok"
        finally:
            await ws.close()
            await s.close()
    return "down"


async def guarded(u, c, left: list, budget: float = BUDGET) -> str:
    """一条入口套总时限：到点只记这条失败、注明卡在哪一步，其他照测。"""
    try:
        return await asyncio.wait_for(one(u, u, c, left), budget)
    except asyncio.TimeoutError:
        fail(u, f"这条入口 {budget:.0f}s 没测完，卡在「{STEP['step'] or '开始'}」（该步已 {time.time() - STEP['since']:.0f}s）")
        return "model" if STEP["step"] in ("回复", "删测试旁聊") else "down"
    except (ConnectionError, OSError, aiohttp.ClientError) as e:  # 网络层的问题算这条入口不通
        fail(u, f"{STEP['step'] or '开始'}：{type(e).__name__} {e}")
        return "down"
    except Exception as e:  # noqa: BLE001  脚本自己的 bug：一条入口出意外不拖垮整轮，按监控出错报
        oops(f"{u} 探测脚本出错（{STEP['step'] or '开始'}）：{type(e).__name__} {e}")
        return "error"


async def main(scope: str) -> int:
    if not CRED.exists():
        oops(f"没有监控设备凭据 {CRED}：要先在家（或能 ssh 到主核时）跑一次 --bootstrap")
        return 4
    c = json.loads(CRED.read_text(encoding="utf-8"))
    if os.getenv("PROBE_ENTRIES") or os.getenv("PUBLIC_ENTRIES"):
        c["entries"] = [u.strip().format(host=c["host_id"]) for u in (os.getenv("PROBE_ENTRIES") or os.environ["PUBLIC_ENTRIES"]).split(",") if u.strip()]
    # 先刷令牌：局域网 /v1/health 的名册要带登录令牌才给（U-08）
    st = await refresh(c)
    if st == "dead":
        fail("公网凭据", "监控设备的 refresh token 失效（被吊销 / 过期 / 刷新时网络断了一半），回到家后会自动重新 bootstrap")
        CRED.rename(CRED.with_suffix(".dead"))
        return 2
    if scope == "all" and LAN:
        # 在家：名册以局域网 Core 当前给的为准（凭据里存的是登录那会儿的公网部分；局域网 / tailnet 也要测）
        try:
            async with aiohttp.ClientSession(trust_env=False, timeout=aiohttp.ClientTimeout(total=10)) as s:
                async with s.get(LAN + "/v1/health", headers={"Authorization": "Bearer " + c["access_token"]}) as r:
                    roster = [x["url"] for x in sorted((await r.json(content_type=None)).get("roster") or [], key=lambda x: x["priority"])]
            if roster and not os.getenv("PROBE_ENTRIES"):
                c["entries"] = [u for u in roster if not re.match(r"https?://(127\.|localhost)", u)]
        except Exception as e:  # noqa: BLE001  局域网 Core 读不到：照凭据里的测，局域网那条会在下面报不通
            print(f"  读 {LAN} 的名册没成（{type(e).__name__}），按凭据里的名册测", flush=True)
            if LAN not in c["entries"]:
                c["entries"].insert(0, LAN)
    entries = [u for u in c["entries"] if scope == "all" or kind(u) in ("https", "relay")]
    if not entries:
        oops(f"凭据里没有{'公网' if scope == 'public' else ''}入口（名册为空），重新 --bootstrap")
        return 4
    left = json.loads(LEFT.read_text(encoding="utf-8")) if LEFT.exists() else []
    print(f"探测（{'全部' if scope == 'all' else '公网'}）：监控设备 {c['node_id']}，出口绑定 {BIND or '无'}，入口 {len(entries)} 条，"
          f"每条时限 {BUDGET:g}s，期望主核 {c.get('core_id') or '?'}", flush=True)
    res, t_round = {}, time.monotonic()
    try:
        for k, u in enumerate(entries):
            budget = BUDGET
            if ROUND:
                budget = min(BUDGET, max(30.0, (ROUND - (time.monotonic() - t_round)) / (len(entries) - k)))
            res[u] = await guarded(u, c, left, budget)
    finally:
        LEFT.write_text(json.dumps(left), encoding="utf-8") if left else LEFT.unlink(missing_ok=True)
        step("", "完成")
    print("结果：" + "  ".join(f"{u}={v}" for u, v in res.items()))
    tested = {u: v for u, v in res.items() if v != "error"}
    if not tested:
        return 4
    up = [u for u, v in tested.items() if v in ("ok", "model")]
    if not up or any(v == "split" for v in tested.values()):
        return 2
    return 0 if all(v == "ok" for v in res.values()) else 3


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--bootstrap", action="store_true", help="登录一次，存下监控设备凭据")
    ap.add_argument("--scope", choices=("all", "public"), default="public", help="all = 名册全部入口（在家），public = 只测公网入口（在外）")
    a = ap.parse_args()
    sys.exit(asyncio.run(bootstrap() if a.bootstrap else main(a.scope)))
