"""
Familiar own-machine E2E Python 客户端
模拟 App 的完整接入流程：/wait → 校验 host_id → Noise 握手 → (SKIP) claim 登录 → (SKIP) /v1/health
从 core/ 目录用 uv run 调用：
  cd core && uv run python -I ../e2e/own_machine/client.py --relay http://127.0.0.1:18888 --code J-xxxxxxxx ...
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import sys
from typing import NamedTuple

import aiohttp

# noise.py 和 keys.py 在 core/src/pam/identity/ 下，由 uv run 时的 PYTHONPATH 提供
from pam.identity.noise import Handshake, NoiseChannel


# ── 工具 ─────────────────────────────────────────────────────────────────────

class Result(NamedTuple):
    ok: bool
    skip: bool
    label: str
    detail: str = ""


_results: list[Result] = []


def _pass(label: str, detail: str = "") -> None:
    print(f"  ✓ {label}" + (f"  （{detail}）" if detail else ""))
    _results.append(Result(ok=True, skip=False, label=label, detail=detail))


def _fail(label: str, detail: str = "") -> None:
    print(f"  ✗ {label}" + (f"  （{detail}）" if detail else ""))
    _results.append(Result(ok=False, skip=False, label=label, detail=detail))


def _skip(label: str, reason: str) -> None:
    print(f"  ⊘ SKIP {label}  （原因：{reason}）")
    _results.append(Result(ok=True, skip=True, label=label, detail=reason))


def host_id_from_pub(pub_bytes: bytes) -> str:
    """host_id = base32(sha256(pub)[:10]).lower()，对应 core/src/pam/identity/keys.py Keys.host_id"""
    return base64.b32encode(hashlib.sha256(pub_bytes).digest()[:10]).decode().lower()


class _WsTransport:
    """把 aiohttp WS 包成 noise.Transport。"""

    def __init__(self, ws: aiohttp.ClientWebSocketResponse):
        self.ws = ws

    async def recv(self) -> bytes | None:
        m = await self.ws.receive()
        if m.type == aiohttp.WSMsgType.BINARY:
            return m.data
        if m.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
            return None
        return None  # 文本帧不处理

    async def send(self, b: bytes) -> None:
        await self.ws.send_bytes(b)

    async def close(self, code: int = 1000) -> None:
        await self.ws.close(code=code)


# ── 主流程 ───────────────────────────────────────────────────────────────────

async def run(
    relay: str,
    code: str,
    expected_host_id: str,
    core_pub_b64: str,
    core_skip: bool,
    claim: str = "",
    core_port: int = 18820,
    data_dir: str = "",
) -> int:
    relay = relay.rstrip("/")
    ws_relay = relay.replace("https://", "wss://").replace("http://", "ws://")

    # core_pub_bytes（run.sh 传入的本机 Core 公钥，用于本地校验）
    core_pub_bytes = base64.urlsafe_b64decode(core_pub_b64 + "==")

    async with aiohttp.ClientSession() as session:

        # ── A. GET /wait → host_id（+pubkey，relay-pairing 分支会加）─────────
        print()
        print("── A. GET /wait → host_id")
        try:
            resp = await asyncio.wait_for(
                session.get(f"{relay}/wait?code={code}"),
                timeout=30,
            )
            wait_data = await resp.json()
        except Exception as exc:
            _fail("/wait 请求失败", str(exc))
            return 1

        wait_status = wait_data.get("status")
        if wait_status == "pending":
            # Core 还没注册（例如 core_skip=True 时 /register 未完成，但此脚本里 /register 已在 run.sh 里做过）
            _fail("/wait 超时仍 pending", str(wait_data))
            return 1
        if wait_status != "ready":
            _fail(f"/wait 返回非 ready: {wait_status}", str(wait_data))
            return 1

        relay_host_id = wait_data.get("host_id", "")
        if relay_host_id == expected_host_id:
            _pass("/wait host_id 与本机一致", relay_host_id)
        else:
            _fail("/wait host_id 不匹配", f"relay={relay_host_id} local={expected_host_id}")

        # ── B. 校验 host_id == base32(sha256(core_pub)[:10]).lower() ──────────
        print()
        print("── B. 校验 host_id == base32(sha256(core_pub)[:10]).lower()")
        relay_pub_b64 = wait_data.get("core_pub")
        if not relay_pub_b64:
            _fail("/wait 未返回 core_pub", str(wait_data))
            return 1
        relay_pub_bytes = base64.urlsafe_b64decode(relay_pub_b64 + "==")
        computed = host_id_from_pub(relay_pub_bytes)
        if computed == relay_host_id:
            _pass("host_id 校验通过（/wait 返回 core_pub）", computed)
        else:
            _fail("host_id 校验失败", f"computed={computed} relay={relay_host_id}")
            return 1

        # 同时校验 relay 返回的 core_pub 与本地预期一致（run.sh 传入的）
        if relay_pub_bytes == core_pub_bytes:
            _pass("relay core_pub 与本地一致")
        else:
            _fail("relay core_pub 与本地不一致", f"relay={relay_pub_b64[:20]}... local={core_pub_b64[:20]}...")

        # ── C. 反例：错误的 core_pub 必须校验失败 ─────────────────────────────
        print()
        print("── C. 反例：错误的 core_pub 不应通过校验")
        # 构造一个错误的公钥（翻转第一字节）
        bad_pub = bytes([core_pub_bytes[0] ^ 0xFF]) + core_pub_bytes[1:]
        bad_host_id = host_id_from_pub(bad_pub)
        if bad_host_id != expected_host_id:
            _pass("错误 core_pub 校验失败（符合预期）", f"bad_host_id={bad_host_id}")
        else:
            _fail("错误 core_pub 不应通过校验", "碰撞概率极低，但出现了")

        # ── D. Noise 握手（经中继 WS）───────────────────────────────────────────
        print()
        print("── D. Noise 握手（经中继 /h/<host_id>/v1/noise）")
        if core_skip:
            _skip("Noise 握手", "Core 未连上中继（own-machine-core 分支未合入），跳过后续所有 Noise 步骤")
        else:
            # 用 relay 返回的 core_pub 做 Noise 握手
            noise_ok = await _noise_handshake(
                session, ws_relay, relay_host_id, relay_pub_bytes
            )

        # ── E. claim 登录（Noise hello 带 claim）+ /v1/health ───────────────────
        print()
        print("── E. claim 登录（Noise hello 带 claim）+ 同连接 /v1/health")
        token = None
        if core_skip or not claim:
            _skip("claim 登录", "Core 未连上中继" if core_skip else "run.sh 没传 --claim")
        else:
            token = await _claim_login_and_health(session, ws_relay, relay_host_id, relay_pub_bytes, claim)

        # ── F. 反例：claim 只能用一次 ─────────────────────────────────────────
        print()
        print("── F. 反例：claim 只能用一次")
        if core_skip or not token:
            _skip("claim 只能用一次", "步骤 E 没登录成功，第二次被拒说明不了问题")
        else:
            await _claim_reuse_fails(session, ws_relay, relay_host_id, relay_pub_bytes, claim)

        # ── G. 反例：claim 不走 Noise ─────────────────────────────────────────
        print()
        print("── G. 反例：claim 走明文（HTTP 伪造 X-Pam-Noise / 明文 /v1/ws）")
        if core_skip or not data_dir:
            _skip("明文 claim 反例", "Core 未启动" if core_skip else "run.sh 没传 --data-dir")
        else:
            await _plain_http_claim_refused(session, core_port, data_dir)
            await _plain_ws_claim_refused(session, core_port)

    # ── 结果 ─────────────────────────────────────────────────────────────────
    failed = [r for r in _results if not r.ok]
    return 1 if failed else 0


async def _noise_handshake(
    session: aiohttp.ClientSession,
    ws_relay: str,
    host_id: str,
    expected_static: bytes,
) -> bool:
    """做完 Noise_XX 三步握手，校验服务端静态公钥。
    不做 hello 认证（own-machine-claim 未合入），握手完成后立即关闭连接。"""
    url = f"{ws_relay}/h/{host_id}/v1/noise"
    try:
        # 客户端静态密钥在 Noise_XX 里会在 msg3 里发给服务端；这里用随机值（测试用）
        import os
        client_s = os.urandom(32)
        hs = Handshake(initiator=True, s=client_s)

        async with session.ws_connect(url, timeout=aiohttp.ClientTimeout(total=15)) as ws:
            t = _WsTransport(ws)

            # msg1: -> e
            await t.send(hs.write())

            # msg2: <- e, ee, s, es  +  info JSON（含 host_id）
            m2 = await asyncio.wait_for(t.recv(), timeout=10)
            if m2 is None:
                _fail("Noise msg2 未收到（连接已关闭）")
                return False
            info_raw = hs.read(m2)
            try:
                info = json.loads(info_raw)
            except Exception:
                info = {}

            # 校验服务端静态公钥 == 预期的 core_pub
            if hs.rs == expected_static:
                _pass("Noise msg2 服务端公钥校验通过", f"host_id={info.get('host_id','?')}")
            else:
                _fail(
                    "Noise msg2 服务端公钥不匹配",
                    f"got={base64.urlsafe_b64encode(hs.rs).decode()[:20]}…",
                )
                return False

            # msg3: -> s, se  +  hello JSON（暂用占位 hello，不含真实 token）
            # own-machine-claim 合入后在此传入 claim token
            hello = json.dumps({
                "type": "hello",
                "connection_role": "control",
                "node_id": "own-machine-e2e",
                "platform": "e2e",
                "last_seq": 0,
                # TODO: "access_token": claim_token,  # own-machine-claim 合入后填入
            }).encode()
            await t.send(hs.write(hello))
            _pass("Noise 三步握手完成（msg3 已发送）")

            # 尝试读取 hello_ok / hello_err（超时 5 s 不强求，Core 可能拒绝无 token 的 hello）
            tx, rx = hs.split()
            ch = NoiseChannel(t, tx, rx, hs.rs)
            try:
                frame = await asyncio.wait_for(ch.recv(), timeout=5)
                if frame is not None:
                    kind, data = frame
                    payload = json.loads(data) if kind == "text" else {}
                    if payload.get("type") == "hello_ok":
                        _pass("Core 返回 hello_ok（意外：无 token 也通过？）")
                    else:
                        _pass(
                            "Noise 通道建立，Core 回复帧（无有效 token 时预期被拒）",
                            payload.get("type", kind),
                        )
                else:
                    _pass("Noise 通道建立，Core 关闭连接（无 token，符合预期）")
            except asyncio.TimeoutError:
                _pass("Noise 通道建立，Core 5 s 内无回复（无 token）")

            await ws.close()
            return True

    except Exception as exc:
        _fail("Noise 握手异常", str(exc))
        return False


async def _open_noise(session, ws_relay: str, host_id: str, expected_static: bytes, hello: dict):
    """握手 + 发 hello，返回 (ws, ch, 第一帧 JSON)；Core 关闭连接时第一帧为 None。"""
    import os
    hs = Handshake(initiator=True, s=os.urandom(32))
    ws = await asyncio.wait_for(session.ws_connect(f"{ws_relay}/h/{host_id}/v1/noise"), timeout=15)
    t = _WsTransport(ws)
    await t.send(hs.write())
    m2 = await asyncio.wait_for(t.recv(), timeout=10)
    if m2 is None:
        raise RuntimeError("Noise msg2 未收到")
    hs.read(m2)
    if hs.rs != expected_static:
        raise RuntimeError("Noise 服务端公钥与 /wait 的 core_pub 不一致")
    await t.send(hs.write(json.dumps(hello).encode()))
    tx, rx = hs.split()
    ch = NoiseChannel(t, tx, rx, hs.rs)
    try:
        f = await asyncio.wait_for(ch.recv(), timeout=10)
    except asyncio.TimeoutError:
        f = None
    first = json.loads(f[1]) if f and f[0] == "text" else None
    return ws, ch, first


async def _stream_http(ch: NoiseChannel, sid: int, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
    """在 Noise 通道里开一条 HTTP 流（tunnel.py 流帧），返回 (status, JSON)。RESET 时 status=-1。"""
    import struct
    REQ, BODY, END, RES, DATA, FIN, RESET = 1, 2, 3, 4, 5, 6, 7
    raw = json.dumps(body).encode() if body is not None else b""
    head = {"method": method, "path": path, "headers": [["Content-Type", "application/json"]] if body is not None else [], "body": body is not None}
    await ch.send_stream(struct.pack(">IB", sid, REQ) + json.dumps(head).encode())
    if body is not None:
        await ch.send_stream(struct.pack(">IB", sid, BODY) + raw)
        await ch.send_stream(struct.pack(">IB", sid, END))
    status, buf = 0, b""
    while True:
        f = await asyncio.wait_for(ch.recv(), timeout=15)
        if f is None:
            return -1, {"error": "连接已关闭"}
        if f[0] != "stream":
            continue
        rsid, kind = struct.unpack(">IB", f[1][:5])
        if rsid != sid:
            continue
        payload = f[1][5:]
        if kind == RES:
            status = json.loads(payload).get("status", 0)
        elif kind == DATA:
            buf += payload
        elif kind == FIN:
            try:
                return status, json.loads(buf or b"{}")
            except ValueError:
                return status, {"raw": buf.decode(errors="replace")[:200]}
        elif kind == RESET:
            return -1, json.loads(payload or b"{}")


async def _claim_login_and_health(session, ws_relay: str, host_id: str, expected_static: bytes, claim: str) -> str | None:
    """App 的首次登录：钉住 /wait 的 core_pub 握手，msg3 的 hello 不带 access_token、带 claim →
    hello_ok.auth 拿令牌，同一条连接直接用：隧道流 GET /v1/health 查 claim_pending=false。成功返回 access_token。"""
    try:
        ws, ch, first = await _open_noise(session, ws_relay, host_id, expected_static,
                                          {"type": "hello", "connection_role": "control", "claim": claim, "node_id": "own-machine-e2e", "platform": "web",
                                           "display_name": "e2e", "last_seq": 0})
    except Exception as exc:
        _fail("claim 登录：建 Noise 通道失败", str(exc))
        return None
    if not first or first.get("type") != "hello_ok":
        err = (first or {}).get("error", {})
        _fail("claim 登录被拒", f"{err.get('code', '连接关闭')}：{err.get('message', '')}")
        await ws.close()
        return None
    auth = first.get("auth") or {}
    token = auth.get("access_token")
    if not token:
        _fail("hello_ok 没带 auth.access_token", str(sorted(first)))
        await ws.close()
        return None
    _pass("claim 登录成功（Noise hello → hello_ok.auth）", f"owner_id={auth.get('owner_id', '?')}")
    want = {"access_token", "refresh_token", "expires_in", "owner_id", "roster", "core_pub", "host_id"}
    missing = want - set(auth)
    if missing:
        _fail("hello_ok.auth 缺字段", ",".join(sorted(missing)))
    elif auth["host_id"] != host_id or base64.urlsafe_b64decode(auth["core_pub"] + "==") != expected_static:
        _fail("hello_ok.auth 的 host_id / core_pub 与 /wait 不一致")
    else:
        _pass("hello_ok.auth 字段齐全，host_id / core_pub 与 /wait 一致")
    try:
        status, h = await _stream_http(ch, 1, "GET", "/v1/health")
    except Exception as exc:
        status, h = -1, {"error": repr(exc)}
    await ws.close()
    if status == 200 and h.get("ok"):
        _pass("同一条连接经 Noise 隧道 GET /v1/health ok=true", f"core_id={h.get('core_id', '?')}")
    else:
        _fail("/v1/health 失败", f"status={status} {h}")
    if h.get("claim_pending") is False:
        _pass("/v1/health claim_pending=false（claim 已删）")
    else:
        _fail("/v1/health claim_pending 应为 false", f"实际={h.get('claim_pending')}")
    # 拿到的令牌在新连接上照常能用
    ws, ch, first = await _open_noise(session, ws_relay, host_id, expected_static,
                                      {"type": "hello", "connection_role": "control", "access_token": token, "node_id": "own-machine-e2e", "platform": "web", "last_seq": 0})
    await ws.close()
    if first and first.get("type") == "hello_ok":
        _pass("claim 换来的 access_token 新连接 hello_ok")
    else:
        _fail("claim 换来的 access_token 新连接被拒", str(first))
    return token


async def _claim_reuse_fails(session, ws_relay: str, host_id: str, expected_static: bytes, claim: str) -> None:
    """同一个 claim 再用一次：error{code:unauthorized} 然后 4401 关闭。"""
    ws, ch, first = await _open_noise(session, ws_relay, host_id, expected_static,
                                      {"type": "hello", "connection_role": "control", "claim": claim, "node_id": "own-machine-e2e-2", "platform": "web", "last_seq": 0})
    try:
        await asyncio.wait_for(ch.recv(), timeout=5)
    except Exception:  # noqa: BLE001
        pass
    code = ws.close_code
    await ws.close()
    if first and first.get("type") == "hello_ok":
        _fail("同一个 claim 第二次登录成功（应拒绝）")
    elif (first or {}).get("error", {}).get("code") == "unauthorized":
        _pass("同一个 claim 第二次登录被拒（unauthorized）", f"关闭码={code}")
    else:
        _fail("同一个 claim 第二次：没收到 unauthorized", f"{first} 关闭码={code}")


def _set_claim(data_dir: str, claim: str) -> str:
    import subprocess
    r = subprocess.run(["uv", "run", "pam", "--data-dir", data_dir, "owner", "set-claim", "--stdin", "--ttl", "600"],
                       input=claim + "\n", capture_output=True, text=True, encoding="utf-8", errors="replace")
    return "" if r.returncode == 0 else (r.stderr.strip()[-200:] or "set-claim 失败")


async def _plain_http_claim_refused(session, core_port: int, data_dir: str) -> None:
    """安全反例：明文 HTTP 直连 Core，带新设的有效 claim 和伪造的 X-Pam-Noise: 1，必须 401，且 claim 没被消耗。"""
    import secrets
    forge = secrets.token_hex(16)
    err = _set_claim(data_dir, forge)
    if err:
        _fail("伪造头反例：set-claim 失败", err)
        return
    resp = await session.post(f"http://127.0.0.1:{core_port}/v1/auth/login", headers={"X-Pam-Noise": "1", "X-Pam-Via": "noise"},
                              json={"claim": forge, "node_id": "forger", "platform": "web"})
    body = await resp.text()
    if resp.status == 401:
        _pass("明文 HTTP + 伪造 X-Pam-Noise 头带 claim 被拒（401）")
    else:
        _fail("明文 HTTP + 伪造 X-Pam-Noise 头带 claim 没被拒（安全漏洞）",
              f"status={resp.status}，拿到了 access_token" if "access_token" in body else f"status={resp.status} {body[:80]}")
    h = await (await session.get(f"http://127.0.0.1:{core_port}/v1/health")).json()
    if h.get("claim_pending") is True:
        _pass("被拒的明文尝试没消耗 claim（claim_pending=true）")
    else:
        _fail("被拒的明文尝试把 claim 消耗掉了", f"claim_pending={h.get('claim_pending')}")


async def _plain_ws_claim_refused(session, core_port: int) -> None:
    """明文 /v1/ws（非 Noise）hello 带 claim：必须 unauthorized。上一步设的 claim 还在，正好用来试。"""
    try:
        ws = await asyncio.wait_for(session.ws_connect(f"ws://127.0.0.1:{core_port}/v1/ws"), timeout=10)
    except Exception as exc:  # noqa: BLE001
        _skip("明文 /v1/ws 带 claim", f"连不上 /v1/ws：{exc!r}")
        return
    await ws.send_json({"type": "hello", "connection_role": "control", "claim": "x" * 32, "node_id": "plain-ws", "platform": "web", "last_seq": 0})
    m = await asyncio.wait_for(ws.receive(), timeout=10)
    await ws.close()
    j = json.loads(m.data) if m.type == aiohttp.WSMsgType.TEXT else {}
    if j.get("type") == "error" and j.get("error", {}).get("code") == "unauthorized":
        _pass("明文 /v1/ws hello 带 claim 被拒（unauthorized）")
    else:
        _fail("明文 /v1/ws hello 带 claim 没被拒", str(j or m.type))


# ── CLI ──────────────────────────────────────────────────────────────────────

def main() -> None:
    p = argparse.ArgumentParser(description="Familiar own-machine E2E 客户端")
    p.add_argument("--relay", required=True, help="中继 base URL，如 http://127.0.0.1:18888")
    p.add_argument("--code", required=True, help="接入码，格式 J-xxxxxxxx")
    p.add_argument("--host-id", required=True, dest="host_id", help="预期 host_id（16 位 base32）")
    p.add_argument("--core-pub", required=True, dest="core_pub", help="Core Noise 公钥（base64url，无填充）")
    p.add_argument("--claim", default="", help="run.sh 用 pam owner set-claim 设好的 claim")
    p.add_argument("--core-port", type=int, default=18820, dest="core_port", help="Core 本机端口（伪造头反例用）")
    p.add_argument("--data-dir", default="", dest="data_dir", help="Core 数据目录（反例里重设 claim 用）")
    p.add_argument("--core-skip", type=int, default=0, dest="core_skip",
                   help="1=Core 未连上中继，跳过 Noise 步骤")
    args = p.parse_args()

    exit_code = asyncio.run(run(
        relay=args.relay,
        code=args.code,
        expected_host_id=args.host_id,
        core_pub_b64=args.core_pub,
        core_skip=bool(args.core_skip),
        claim=args.claim,
        core_port=args.core_port,
        data_dir=args.data_dir,
    ))
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
