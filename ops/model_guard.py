#!/usr/bin/env python3
# 干什么：本机模型服务健康看守（每分钟由 familiar-model-guard.timer 跑一次，ops/install_model_guard.sh 安装；设计 docs/design/vision-guard.md）。
#   每轮发一个极小的文字请求和一个极小的读图请求（每轮换一张 64×64 的图：服务端按图缓存编码结果，同一张图测不到编码器）。
#   任一失败算这一轮失败；连续 GUARD_FAILS 轮失败就 systemctl --user restart GUARD_UNIT，两次重启至少隔 GUARD_GAP_S 秒。
#   忙不算坏：探测请求超时时引擎里有别的请求在跑（发之前就有，或超时后还有我们之外的）、或回 429，这一轮不计；
#   只有空闲还超时、明确的服务端错误（HTTP 非 200）、连不上才计。
#   服务没在运行（被人停了）不拉起；端口没开且服务启动不到 GUARD_GRACE_S 秒（还在加载模型）不计失败。
#   每次重启记一行到 GUARD_LOG，并照 ~/.pam/monitor 的格式追加一行 ALERT 到同目录的 alerts.log。
# 怎么跑：systemd 调；手动：python3 ops/model_guard.py（配置读环境变量，安装脚本写在 ~/.config/familiar-model-guard.env）
# 需要：python3 标准库、systemctl --user
import base64
import json
import os
import re
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zlib
from pathlib import Path

E = os.environ
URL = E.get("GUARD_URL", "http://127.0.0.1:18099/v1").rstrip("/")
UNIT = E.get("GUARD_UNIT", "strata.service")
MODEL = E.get("GUARD_MODEL", "")
FAILS = int(E.get("GUARD_FAILS", "3"))
GAP_S = float(E.get("GUARD_GAP_S", "600"))
GRACE_S = float(E.get("GUARD_GRACE_S", "2400"))
TIMEOUT_S = float(E.get("GUARD_TIMEOUT_S", "90"))
IMAGE = E.get("GUARD_IMAGE", "1") != "0"
TOKEN_FILE = E.get("GUARD_TOKEN_FILE", "")
SYSTEMCTL = E.get("GUARD_SYSTEMCTL", "systemctl --user").split()
PAM_HOME = Path(E.get("PAM_HOME", str(Path.home() / ".pam")))
LOG = Path(E.get("GUARD_LOG", str(PAM_HOME / "monitor" / "logs" / "model-guard.log")))
STATE = Path(E.get("GUARD_STATE", str(Path.home() / ".cache" / "familiar-model-guard" / (UNIT + ".json"))))
OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # 探的是本机服务：不走环境 / 系统代理


def log(msg: str, alert: bool = False) -> None:
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(f"{ts} {msg}\n")
    if alert:
        with (LOG.parent / "alerts.log").open("a", encoding="utf-8") as f:
            f.write(f"[{ts}] ALERT: {msg}\n")


def png(seed: int, size: int = 64) -> bytes:
    """一张纯色小 PNG，颜色随 seed 变（每轮不同，服务端不会命中图片缓存）。"""
    rgb = bytes(((seed >> s) & 0xFF) for s in (0, 8, 16))
    raw = b"".join(b"\x00" + rgb * size for _ in range(size))

    def chunk(t: bytes, d: bytes) -> bytes:
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def http(method: str, path: str, body: dict | None = None, timeout: float = 10) -> tuple[int, str]:
    headers = {"Content-Type": "application/json"}
    if TOKEN_FILE and Path(TOKEN_FILE).is_file():
        headers["Authorization"] = "Bearer " + Path(TOKEN_FILE).read_text(encoding="utf-8").strip()
    req = urllib.request.Request(URL + path, json.dumps(body).encode() if body is not None else None, headers, method=method)
    try:
        with OPENER.open(req, timeout=timeout) as r:
            return r.status, r.read(2000).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read(500).decode("utf-8", "replace")


def unit_state() -> tuple[str, float]:
    """(ActiveState, 已运行秒数)。"""
    out = subprocess.run([*SYSTEMCTL, "show", "-p", "ActiveState", "-p", "ActiveEnterTimestampMonotonic", UNIT],
                         capture_output=True, text=True, timeout=20, encoding="utf-8", errors="replace").stdout
    kv = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    since = int(kv.get("ActiveEnterTimestampMonotonic") or 0) / 1e6
    return kv.get("ActiveState", ""), (time.monotonic() - since) if since else 0.0


def in_flight() -> int | None:
    """引擎里正在跑的请求数（和 core/src/pam/engine_probe.busy 同一套接口）：Strata /v1/status、llama.cpp /slots、vLLM /metrics。
    都读不到回 None。"""
    root = URL[:-3] if URL.endswith("/v1") else URL
    for url in (URL + "/status", root + "/slots", root + "/metrics"):
        headers = {"Authorization": "Bearer " + Path(TOKEN_FILE).read_text(encoding="utf-8").strip()} if TOKEN_FILE and Path(TOKEN_FILE).is_file() else {}
        try:
            with OPENER.open(urllib.request.Request(url, headers=headers), timeout=5) as r:
                body = r.read(200_000).decode("utf-8", "replace")
        except (OSError, ValueError):
            continue
        if url.endswith("/metrics"):
            m = re.search(r"^vllm:num_requests_running(?:\{[^}]*\})?\s+([0-9.]+)", body, re.M)
            if m:
                return int(float(m.group(1)))
            continue
        try:
            d = json.loads(body)
        except ValueError:
            continue
        act = d.get("activity") if isinstance(d, dict) else None
        if isinstance(act, dict) and isinstance(act.get("in_flight"), int):
            return act["in_flight"]
        if isinstance(d, list) and d and isinstance(d[0], dict) and "is_processing" in d[0]:
            return sum(1 for x in d if isinstance(x, dict) and x.get("is_processing"))
    return None


class Busy(Exception):
    """超时时引擎里有别的请求在跑：是忙，不是坏。"""


def ask(body: dict, what: str, before: int | None) -> str | None:
    """发一个探测请求；成功回 None，失败回说明。超时而引擎在忙（发之前就有请求在跑，或超时后还有我们之外的请求）抛 Busy。
    429（排队满）也算忙。"""
    try:
        code, text = http("POST", "/chat/completions", body, TIMEOUT_S)
    except OSError as e:
        if "timed out" not in str(e):
            raise
        after = in_flight()
        if (before or 0) > 0 or (after or 0) > 1:
            raise Busy(f"{what}排队超时，引擎里有 {max(before or 0, (after or 1) - 1)} 个请求在跑")
        return f"{what}超时（{TIMEOUT_S:.0f} s）且引擎空闲" if before is not None or after is not None else f"{what}超时（{TIMEOUT_S:.0f} s），看不到引擎在跑的请求数"
    if code == 429:
        raise Busy(f"{what} HTTP 429（排队满）")
    return None if code == 200 else f"{what} HTTP {code}: {text[:200]}"


def probe(model: str) -> str | None:
    """文字 + 读图各一次；都成功回 None，否则回失败说明。引擎忙到排队超时抛 Busy（不计失败）。"""
    base = {"model": model, "max_tokens": 1, "temperature": 0, "stream": False, "chat_template_kwargs": {"enable_thinking": False}}
    before = in_flight()
    why = ask({**base, "messages": [{"role": "user", "content": "ping"}]}, "文字请求", before)
    if why or not IMAGE:
        return why
    img = "data:image/png;base64," + base64.b64encode(png(int(time.time() // 60))).decode()
    msg = [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": img}}, {"type": "text", "text": "颜色？"}]}]
    return ask({**base, "messages": msg}, "读图请求", before)


def main() -> int:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    st = json.loads(STATE.read_text(encoding="utf-8")) if STATE.is_file() else {}
    fails, last_restart = int(st.get("fails", 0)), float(st.get("last_restart", 0))
    active, up_s = unit_state()
    if active != "active":
        if fails:
            log(f"{UNIT} 状态 {active or '未知'}，不拉起，计数清零")
        STATE.write_text(json.dumps({"fails": 0, "last_restart": last_restart}), encoding="utf-8")
        return 0
    try:
        code, text = http("GET", "/models")
        if code == 200:
            why = probe(MODEL or (json.loads(text).get("data") or [{}])[0].get("id", ""))
        else:
            why = f"/models HTTP {code}: {text[:200]}"
    except Busy as e:  # 忙不是坏：这一轮不计数，之前的计数也不清（忙之前就在坏的不算恢复）
        log(f"{UNIT} 这一轮不计：{e}")
        STATE.write_text(json.dumps({"fails": fails, "last_restart": last_restart}), encoding="utf-8")
        return 0
    except (OSError, ValueError) as e:  # 连不上 / 超时 / 回包不是 JSON
        if up_s < GRACE_S and isinstance(e, OSError) and "timed out" not in str(e):
            STATE.write_text(json.dumps({"fails": 0, "last_restart": last_restart}), encoding="utf-8")
            return 0  # 刚启动、端口还没开：在加载模型
        why = f"{type(e).__name__}: {e}"
    if why is None:
        if fails:
            log(f"{UNIT} 恢复（之前连续 {fails} 轮失败）")
        STATE.write_text(json.dumps({"fails": 0, "last_restart": last_restart}), encoding="utf-8")
        return 0
    fails += 1
    log(f"{UNIT} 第 {fails} 轮失败：{why}")
    now = time.time()
    if fails >= FAILS:
        if now - last_restart < GAP_S:
            log(f"{UNIT} 该重启了，但离上次重启只有 {now - last_restart:.0f} s（至少隔 {GAP_S:.0f} s），这轮不重启")
        else:
            log(f"重启 {UNIT}：连续 {fails} 轮失败，最后一次：{why[:160]}", alert=True)
            r = subprocess.run([*SYSTEMCTL, "restart", UNIT], capture_output=True, text=True, timeout=300, encoding="utf-8", errors="replace")
            if r.returncode:
                log(f"重启 {UNIT} 失败（{r.returncode}）：{r.stderr.strip()[:200]}", alert=True)
            fails, last_restart = 0, now
    STATE.write_text(json.dumps({"fails": fails, "last_restart": last_restart}), encoding="utf-8")
    if LOG.is_file() and LOG.stat().st_size > 2_000_000:
        lines = LOG.read_text(encoding="utf-8", errors="replace").splitlines()[-5000:]
        LOG.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
