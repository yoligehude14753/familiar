# 推理引擎的发现与零问题登记（docs/design/onboarding.md §3.1）：引擎由 Core 自己探、自己登记、自己自检，各端只显示结果。
# - discover(app, lan)：本机常见引擎端口上的 OpenAI 兼容服务（按 /v1/models 的 owned_by 和引擎自己的接口认类型），
#   加 detect_engines.sh 报的停着的引擎和机器信息；lan=True 再扫 Core 所在 /24 的同一组端口（只在用户或 agent 明确要求时扫）。
# - adopt(app, base_url, model)：走 models.set（三项真实请求通过才保存），不要 key；没给模型就自己挑，第一个不行换下一个；同地址只留一条来源。
# - autosetup(app, lan)：没有可用来源时才动。本机在跑的引擎直接登记；局域网里别的机器上的只列出来，等用户点（照 Home Assistant：发现的东西要确认才添加）。
# - 自动触发：pam serve 启动后、models.list 发现没有可用来源时（后台，30 秒一次）。config.toml [engines] autosetup = false 关掉自动触发和 autosetup（网页 / 手机的「让 Familiar 帮我配」也是它），discover / adopt（用户手动）不受影响。
#   最近一次安装是失败态（install_progress 的 state=failed，取消也算）时自动那条路一律不动：模型一接上端上就把卡片换成「接上了」，
#   用户再也看不到「重试」按钮（V-HEYI 报告第 2 条）。用户显式点重试 / 让 Familiar 帮我配不受这条限制。
# - start(app, kind)：models.engine_start（各端「启动」按钮）。按服务端探测结果找停着的引擎，只按两条实测依据拦
#   （busy：同机已有别的本机引擎在跑；vram：实测权重明显放不进实测空闲显存/内存），其余放行：按 start_argv 白名单拼出的 argv
#   后台拉起，立刻返回 {"ok": true, "starting": true}，进度由 engine-start.log + discover 轮询体现。「自动拉起」那条走
#   detect_engines.sh 的 auto_start（更严），两条互不影响——见下面「启动停着的引擎」那段的分叉说明。
# 用法：await engines.discover(app, lan=True)；await engines.adopt(app, "http://127.0.0.1:11434/v1")；await engines.autosetup(app)；await engines.start(app, "vllm")；engines.kick(app)
from __future__ import annotations

import asyncio
import copy
import hashlib
import ipaddress
import json
import logging
import math
import os
import platform
import re
import shutil
import socket
import sqlite3
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import httpx

from ..base import locale, respath, oscompat
from ..guard import subproc
from ..jobs import bg
from ..base.rpc_base import Field, Route, Schema
from . import engine_probe, engine_win
from .model_errors import public_model_result

if TYPE_CHECKING:
    from ..app import App

# 审计日志：「放行 / 拒绝启动引擎」的依据写在这里（这个文件里好几个函数把 log 当日志文件的句柄，所以模块级这个叫 logger）
logger = logging.getLogger("pam.engines")

# (类型, 端口)。9931 是 llama.cpp 上游现在的默认端口（旧版和 Docker 镜像是 8080）
# 8095 是 Strata 自己的默认端口（strata launch / serve 不指定 --port 时），Familiar 自己装的用 18099
PORTS: tuple[tuple[str, int], ...] = (("strata", 18099), ("strata", 8095), ("vllm", 8000), ("sglang", 30000), ("lmstudio", 1234),
                                      ("llamacpp", 8080), ("llamacpp", 9931), ("ollama", 11434))
NAMES = {"strata": "Strata", "vllm": "vLLM", "sglang": "SGLang", "lmstudio": "LM Studio", "llamacpp": "llama.cpp", "ollama": "Ollama", "tgi": "TGI"}
OWNERS = {"vllm": "vllm", "sglang": "sglang", "llamacpp": "llamacpp", "library": "ollama", "organization_owner": "lmstudio"}
NOT_CHAT = re.compile(r"embed|rerank|bge-|whisper|tts|asr|clip|diffusion|sdxl|flux|nomic|minilm|(^|[-_/])e5-|gte-", re.I)  # 不能聊天的模型名
DEFAULT_PORTS = {"strata": 18099, "vllm": 8000, "sglang": 30000, "lmstudio": 1234, "llamacpp": 8080, "ollama": 11434}
CMD_PORT_RE = re.compile(r"(?:^|\s)--port(?:=|\s+)(\d{1,5})(?:\s|$)")
SCRIPT: Path | None = respath.core_dir() / "scripts" / "detect_engines.sh"  # 仓库布局才有；没有就只用端口探测
MAX_TRY = 3  # 一个引擎最多试几个模型
FAIL_STREAK_MAX = 3
KICK_BACKOFF_S = (30.0, 60.0, 120.0, 300.0)  # KICK_EVERY 指数退避阶梯（秒）；连续失败 / 加载中不每 30s 硬敲
KICK_EVERY = KICK_BACKOFF_S[0]
KICK_MAX_EVERY = KICK_BACKOFF_S[-1]
LAN_NETS = tuple(ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))  # 白名单：只扫这三段里本机所在的 /24，其余一律不扫
RESERVED_NET = ipaddress.ip_network("172.21.0.0/16")
LAN_PORT_TIMEOUT = 0.4
LAN_PARALLEL = 64  # 并发连接封顶 64：避免 /24 × 8 端口同时开 200 条连接把本机 socket / 对端状态表打满
WIN_PLAN_TIMEOUT_S = engine_win.PLAN_BUDGET_S
ENGINE_START_ROUTE_TIMEOUT_S = max(120, engine_win.PLAN_BUDGET_S * 2 + 10)


def kick_interval(streak: int) -> float:
    """自动接入节流间隔：失败或加载瞬态越连续，等待越长（30 → 60 → 120 → 300 秒封顶）。"""
    idx = min(max(0, int(streak or 0)), len(KICK_BACKOFF_S) - 1)
    return KICK_BACKOFF_S[idx]


def is_transient_loading(e: dict) -> bool:
    """本机引擎正在加载 / 安装的瞬态：不是硬失败，不能计入 fail_streak 三振封顶。"""
    return isinstance(e, dict) and e.get("where") == "local" and e.get("state") in ("starting", "installing")


def _reset_streaks(st: dict) -> None:
    """引擎生命周期确认有进展（starting / running / 安装完成 / 显式重试）：清零失败与加载退避计数。"""
    st["fail_streak"] = 0
    st["loading_streak"] = 0
    st["streak_logged"] = False


def _nt() -> bool:
    return os.name == "nt"


def _root(base: str) -> str:
    u = (base or "").strip().rstrip("/")
    return u[:-3] if u.endswith("/v1") else u


def _endpoint_parts(base: str) -> tuple[str, str, int | None, str]:
    """方案的统一端点身份：scheme + 规范化主机 + 有效端口 + /v1 前的路径前缀（保留反代路径，不合并不同路径）。"""
    raw = (base or "").strip().rstrip("/")
    if not raw:
        return "http", "", None, ""
    if "://" not in raw:
        raw = "http://" + raw
    try:
        sp = urlsplit(raw)
    except ValueError:
        return "http", "", None, ""
    scheme = (sp.scheme or "http").lower()
    host = (sp.hostname or "").lower()
    if host in ("localhost", "::1", "0.0.0.0"):
        host = "127.0.0.1"
    try:
        port = sp.port or (443 if scheme == "https" else 80)
    except ValueError:
        port = 443 if scheme == "https" else 80
    path = re.sub(r"/{2,}", "/", (sp.path or "").rstrip("/"))
    if path.endswith("/v1"):
        path = path[:-3].rstrip("/")
    return scheme, host, port, path


def normalize_endpoint(base: str) -> str:
    scheme, host, port, path = _endpoint_parts(base)
    if not host:
        return ""
    fmt_host = f"[{host}]" if ":" in host else host
    return f"{scheme}://{fmt_host}:{port}{path}"


def _host_port(base: str) -> tuple[str, int | None]:
    _, host, port, _ = _endpoint_parts(base)
    return host, port


def _is_loopback_host(host: str) -> bool:
    h = (host or "").strip("[]").lower()
    if h in ("localhost", "127.0.0.1", "::1", "0.0.0.0"):
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def _key(base: str) -> tuple[str, str, int | None, str]:
    """端点身份（含 scheme 与路径前缀）：localhost / ::1 / 0.0.0.0 当 127.0.0.1，末尾 /v1 与斜杠按同一 API 根处理。"""
    return _endpoint_parts(base)


def is_chat_model(name: str) -> bool:
    return bool(name) and not NOT_CHAT.search(name)


def candidates(e: dict) -> list[str]:
    """这个引擎里按先后试哪些模型：已加载的在前（不用等冷启动），其余按引擎给的顺序；嵌入 / 重排 / 语音 / 画图模型不试。"""
    seen: list[str] = []
    for m in [*(e.get("loaded") or []), *(e.get("models") or [])]:
        if is_chat_model(m) and m not in seen:
            seen.append(m)
    return seen


async def _get_raw(http: httpx.AsyncClient, url: str, timeout: float = 3.0) -> tuple[str, object]:
    """读只读引擎接口：("json", data) / ("html", None) / ("none", None)。
    HTML 响应（8080 之类常见端口上的 WebUI / 静态页）与连不上、404 必须分开：
    受管 Strata 端口返回 HTML 说明端口被别的服务占用，不能当成「服务身份尚待确认」。"""
    try:
        r = await http.get(url, timeout=timeout)
        if r.status_code != 200:
            return "none", None
        ctype = (r.headers.get("content-type") or "").lower()
        text = r.text or ""
        if "text/html" in ctype or text.lstrip()[:1] == "<":
            return "html", None
        return "json", r.json()
    except (httpx.HTTPError, httpx.InvalidURL, ValueError):  # 连不上、不是 JSON、要 key 都算「这里没有引擎」
        return "none", None


async def _get(http: httpx.AsyncClient, url: str, timeout: float = 3.0):
    kind, data = await _get_raw(http, url, timeout)
    return data if kind == "json" else None


async def _get_text(http: httpx.AsyncClient, url: str, timeout: float = 3.0) -> str | None:
    """读纯文本只读接口（如 vLLM /metrics）：非 200、HTML、连不上都返回 None。"""
    try:
        r = await http.get(url, timeout=timeout)
        if r.status_code != 200:
            return None
        ctype = (r.headers.get("content-type") or "").lower()
        text = r.text or ""
        if "text/html" in ctype or text.lstrip()[:1] == "<":
            return None
        return text
    except (httpx.HTTPError, httpx.InvalidURL, ValueError):
        return None


def _is_sglang_info(sinfo: object) -> bool:
    """SGLang /get_server_info 的强身份字段；只有 context_length 不足以把服务认成 SGLang。"""
    return isinstance(sinfo, dict) and any(k in sinfo for k in ("model_path", "tokenizer_path", "max_running_requests"))


def _set_ctx(ctx: dict, models: list[str], value: object) -> None:
    """服务端上报的上下文与模型级上限同时存在时取较小值（服务端上下文只能封顶，不能抬高模型上限）。"""
    if not isinstance(value, (int, float)) or isinstance(value, bool) or value <= 0:
        return
    v = int(value)
    for m in models:
        cur = ctx.get(m)
        if isinstance(cur, (int, float)) and not isinstance(cur, bool) and cur > 0:
            ctx[m] = min(int(cur), v)
        else:
            ctx[m] = v


async def probe(http: httpx.AsyncClient, base: str, hint: str = "") -> dict | None:
    """base 上是不是 OpenAI 兼容的模型服务。是 → {kind, name, base_url, host, port, models, loaded, model, n_ctx, …}；不是 → None。"""
    root = _root(base)
    data = await _get(http, root + "/v1/models")
    if not isinstance(data, dict):
        return None
    raw_rows = data.get("data")
    if not isinstance(raw_rows, list):
        raw_rows = data.get("models")
    if not isinstance(raw_rows, list):
        return None
    rows = []
    for d in raw_rows:
        if isinstance(d, str) and d:
            rows.append({"id": d})
        elif isinstance(d, dict) and isinstance(d.get("id"), str) and d["id"]:
            rows.append(d)
    s = urlsplit(root)
    host = s.hostname or ""
    # owned_by 只是 /v1/models 自报字段：本机回环发现仍可作类型提示，远端 / 私网代理必须由引擎特征接口确认。
    owned_kind = next((OWNERS[o] for o in (str(d.get("owned_by") or "").lower() for d in rows) if o in OWNERS), "")
    kind = owned_kind if _is_loopback_host(host) else ""
    models, loaded, ctx = [d["id"] for d in rows], [], {}
    total_slots = None
    for d in rows:
        n = (d.get("meta") or {}).get("n_ctx") if isinstance(d.get("meta"), dict) else None
        n = n or d.get("max_model_len") or d.get("context_length") or d.get("max_context_length")
        if isinstance(n, (int, float)) and n > 0:
            ctx[d["id"]] = int(n)
        if isinstance(d.get("status"), dict) and d["status"].get("value") == "loaded":  # llama.cpp router
            loaded.append(d["id"])
    if kind in ("", "ollama") or hint == "ollama":
        ps = await _get(http, root + "/api/ps")
        if isinstance(ps, dict) and isinstance(ps.get("models"), list):
            kind = "ollama"
            ps_rows = [m for m in ps["models"] if isinstance(m, dict) and isinstance(m.get("name") or m.get("model"), str)]
            loaded = []
            for m in ps_rows:
                mname = m.get("name") or m.get("model")
                matched = [mid for mid in models if engine_probe.ollama_same_model(mid, mname)]
                if not models:
                    matched = [mname]
                loaded.extend(matched)
                _set_ctx(ctx, matched, m.get("context_length"))
    if kind in ("", "lmstudio") and hint in ("", "lmstudio"):
        v0 = await _get(http, root + "/api/v0/models")
        rows0 = engine_probe._lmstudio_rows(v0)
        if rows0:
            kind = "lmstudio"
            models = [d["id"] for d in rows0 if d.get("type") not in ("embeddings", "embedding")] or models
            loaded = [d["id"] for d in rows0 if d.get("state") == "loaded"]
            for d in rows0:
                if isinstance(d.get("max_context_length"), int):
                    _set_ctx(ctx, [d["id"]], d["max_context_length"])
    if not kind or hint == "strata":
        health = await _get(http, root + "/health")
        if isinstance(health, dict) and health.get("service") == "strata":
            kind = "strata"
            if isinstance(health.get("max_context"), int):
                _set_ctx(ctx, models, health["max_context"])
    if kind in ("", "llamacpp") and hint in ("", "llamacpp"):
        props = await _get(http, root + "/props")
        if engine_probe.is_llama_props(props):
            kind = "llamacpp"
            gs = props.get("default_generation_settings")
            nctx = gs.get("n_ctx") if isinstance(gs, dict) and gs.get("n_ctx") else props.get("n_ctx")
            if isinstance(nctx, (int, float)) and not isinstance(nctx, bool) and nctx > 0:
                _set_ctx(ctx, models, nctx)
            n = props.get("total_slots")
            if isinstance(n, int) and not isinstance(n, bool) and n > 0:
                total_slots = n
    if not kind:
        sinfo = await _get(http, root + "/get_server_info")
        if _is_sglang_info(sinfo):
            kind = "sglang"
            if isinstance(sinfo.get("context_length"), int) and sinfo["context_length"] > 0:
                _set_ctx(ctx, models, sinfo["context_length"])
    if not kind:
        # vLLM 的特征接口是 /metrics（vllm: 指标）；/v1/models 自报的 owned_by=vllm 不算确认。
        metrics = await _get_text(http, root + "/metrics")
        if metrics and re.search(r"(?m)^\s*vllm:", metrics):
            kind = "vllm"
    kind = kind or "openai"  # hint 只决定额外探测哪个接口，不能凭端口/提示把普通 OpenAI 服务认成 Strata
    e = {"kind": kind, "name": NAMES.get(kind, "OpenAI 兼容服务"), "base_url": root + "/v1", "host": s.hostname or "", "port": s.port,
         "state": "running", "models": models, "loaded": loaded, "total_slots": total_slots}
    cands = candidates(e)
    e["model"] = cands[0] if cands else None
    e["n_ctx"] = ctx.get(e["model"]) if e["model"] else None
    if kind == "ollama" and e["model"]:
        show = await engine_probe._ollama_show(http, {}, root, e["model"])
        e["n_ctx"] = engine_probe._min_ctx(e["n_ctx"], engine_probe._ollama_num_ctx(show))
    e["note"] = "" if cands else "在运行，但里面还没有能聊天的模型"
    return e


async def _script() -> dict:
    """detect_engines.sh 的 JSON（机器信息、停着的引擎、它认出来的在用模型）；没有脚本 / 没有 bash / 超时 → {}。"""
    if _nt():  # Windows 没有 bash：显卡 / 内存 / 磁盘用 engine_win.detect 读（停着的引擎探不到，只靠端口探测）
        return await asyncio.to_thread(_win_machine)
    if SCRIPT is None or not SCRIPT.is_file():
        return {}
    try:
        _, out, _, _ = await subproc.run(["bash", str(SCRIPT)], 25, stderr=asyncio.subprocess.DEVNULL)  # 超时 / 被取消整组结束，脚本不留在后面（M-06）
        d = json.loads(out.decode("utf-8", "replace"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError, asyncio.TimeoutError):
        return {}


def _win_machine() -> dict:
    try:
        from . import engine_win

        i = engine_win.detect(dict(os.environ))
    except (ImportError, OSError, KeyError, TypeError, ValueError):  # 读不到就当没有，不影响发现
        return {}
    gpu = f"{i['gpu']} {(i['vram_mb'] + 512) // 1024} GB" if i["gpu"] else ""
    return {"os": f"Windows {platform.release()}".strip(), "mem_gb": i["mem_gb"], "disk_free_gb": i["disk_gb"], "gpu_info": gpu, "has_nvidia": i["vendor"] == "nvidia",
            "has_gpu": i["gpu_count"] > 0, "gpu_vendor": i["vendor"], "unified_memory": bool(engine_win.STRIX.search(i["gpu"] or ""))}


def _desktop_binary(kind: str) -> str:
    """桌面直接装的本机引擎可执行文件（不在 PATH 里也查常见安装位置）；没有就是没装。"""
    home = Path(os.path.expanduser("~"))
    candidates: list[Path] = []
    if kind == "ollama":
        names = ("ollama", "ollama.exe")
        candidates += [Path("/Applications/Ollama.app/Contents/Resources/ollama"), home / ".local" / "bin" / "ollama"]
        if os.environ.get("LOCALAPPDATA"):
            candidates.append(Path(os.environ["LOCALAPPDATA"]) / "Programs" / "Ollama" / "ollama.exe")
        if os.environ.get("PROGRAMFILES"):
            candidates.append(Path(os.environ["PROGRAMFILES"]) / "Ollama" / "ollama.exe")
    elif kind == "llamacpp":
        names = ("llama-server", "llama-server.exe")
        candidates += [Path("/opt/homebrew/bin/llama-server"), Path("/usr/local/bin/llama-server"),
                       home / ".local" / "bin" / "llama-server"]
    else:
        return ""
    for name in names:
        try:
            found = shutil.which(name)
        except (AttributeError, OSError, TypeError):
            found = None
        if found:
            return str(found)
    for p in candidates:
        try:
            if p.is_file():
                return str(p)
        except OSError:
            continue
    return ""


def _desktop_llama_model() -> str:
    """先用显式指定的 GGUF，否则只在常见模型目录里找可启动的模型。"""
    explicit = os.environ.get("LLAMA_MODEL", "").strip()
    if explicit:
        path = Path(explicit).expanduser()
        return str(path) if path.is_file() else ""
    home = Path.home()
    hub = Path(os.environ.get("HF_HOME") or home / ".cache" / "huggingface") / "hub"
    for root, patterns in ((home / "models", ("*.gguf", "*/*.gguf")),
                           (home / ".lmstudio" / "models", ("*/*/*.gguf", "*/*.gguf")),
                           (home / ".cache" / "lm-studio" / "models", ("*/*/*.gguf", "*/*.gguf")),
                           (hub, ("models--*/snapshots/*/*.gguf",))):
        for pattern in patterns:
            for path in sorted(root.glob(pattern)):
                if path.is_file() and "mmproj" not in path.name.lower() and is_chat_model(path.name):
                    return str(path)
    return ""


def _desktop_engines(existing: list[dict]) -> list[dict]:
    """非 systemd / docker 的桌面环境：探测已安装但停着的本机 Ollama / llama.cpp，给出可用的启停入口。"""
    have = {str(e.get("kind") or "") for e in existing
            if e.get("where") == "local" and e.get("kind") in ("ollama", "llamacpp")
            and e.get("state") in ("running", "starting", "stopped")}
    out: list[dict] = []
    for kind in ("ollama", "llamacpp"):
        if kind in have:
            continue
        exe = _desktop_binary(kind)
        if not exe:
            continue
        q = f'"{exe}"' if any(ch.isspace() for ch in exe) else exe
        label, port = NAMES[kind], DEFAULT_PORTS[kind]
        if kind == "ollama":
            cmd = f"{q} serve"
        else:
            model = _desktop_llama_model()
            arg = f'"{model}"' if any(ch.isspace() for ch in model) else model
            cmd = f"{q} -m {arg} --port {port}" if model else ""
        out.append({"kind": kind, "name": label, "base_url": "", "host": "127.0.0.1", "port": port,
                    "where": "local", "state": "stopped", "models": [], "loaded": [], "model": None,
                    "n_ctx": None, "start_cmd": cmd, "auto_start": False,
                    "auto_start_reason": "" if cmd else "未找到可用的 GGUF 模型文件",
                    "note": "已安装，未启动",
                    "_weights_gb": None, "_mem_fraction": None, "_desktop": True})
    return out


def lan_hosts() -> list[str]:
    """Core 出口网卡所在 /24 的其它地址；出口地址不在白名单三段（10/8、172.16/12、192.168/16）里就不扫。"""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))  # 不发包，只让系统选出口网卡
        ip = ipaddress.ip_address(s.getsockname()[0])
    except (OSError, ValueError):
        return []
    finally:
        s.close()
    if ip in RESERVED_NET or not any(ip in n for n in LAN_NETS):
        return []
    return [str(h) for h in ipaddress.ip_network(f"{ip}/24", strict=False).hosts() if h != ip]


async def _port_probe(host: str, port: int) -> bool:
    """单次 TCP 端口探测（不自建信号量；LAN 批量扫描由调用方共享并发控制）。"""
    try:
        _, w = await asyncio.wait_for(asyncio.open_connection(host, port), LAN_PORT_TIMEOUT)
    except (OSError, asyncio.TimeoutError):
        return False
    w.close()
    return True


async def _port_open(host: str, port: int, sem: asyncio.Semaphore) -> bool:
    async with sem:
        return await _port_probe(host, port)


def _loopback_urls(port: int) -> tuple[str, str]:
    """本机回环基地址候选：先 IPv4 127.0.0.1，再 IPv6 [::1]。"""
    return (f"http://127.0.0.1:{port}", f"http://[::1]:{port}")


async def _loopback_try(port: int, attempt):
    """在回环候选地址上依次执行 attempt(base_url)，返回第一个为真的结果；两处都没有返回 None。"""
    for base in _loopback_urls(port):
        got = await attempt(base)
        if got:
            return got
    return None


async def _probe_local(http: httpx.AsyncClient, port: int, hint: str = "") -> dict | None:
    """本机端口探测：先试 IPv4 127.0.0.1，再回退 IPv6 [::1]；返回第一个认出的引擎。"""
    return await _loopback_try(port, lambda base: probe(http, base, hint))


async def _loopback_get_raw(http: httpx.AsyncClient, port: int, path: str) -> tuple[str, object]:
    """在回环候选地址上读只读接口，返回第一个非 none 的 (kind, data)。"""
    async def attempt(base: str):
        kind, data = await _get_raw(http, base + path)
        return (kind, data) if kind != "none" else None

    got = await _loopback_try(port, attempt)
    return got if got else ("none", None)


async def _loopback_port_open(port: int) -> bool:
    return bool(await _loopback_try(port, lambda base: _port_probe(urlsplit(base).hostname or "", port)))


async def _scan_lan(http: httpx.AsyncClient) -> list[dict]:
    sem = asyncio.Semaphore(LAN_PARALLEL)
    pairs = [(h, kind, port) for h in lan_hosts() for kind, port in PORTS]
    opened = await asyncio.gather(*(_port_open(h, port, sem) for h, _, port in pairs))
    hits = [p for p, ok in zip(pairs, opened) if ok][:64]
    found = await asyncio.gather(*(probe(http, f"http://{h}:{port}", kind) for h, kind, port in hits))
    return [{**e, "where": "lan"} for e in found if e]


def _source_refs(app: "App") -> list[dict]:
    """来源精确目标：规范化端点 + Provider 实际服务的 alias + upstream_model(alias) 对应的真实 wire model。"""
    from ..conf.config import SRC_PREFIX

    refs: list[dict] = []
    for p in app.cfg.providers:
        if getattr(p, "user", False) or not getattr(p, "base_url", ""):
            continue
        refs.append({"id": "platform", "kind": "platform", "key": _key(p.base_url),
                     "endpoint": normalize_endpoint(p.base_url), "provider": p, "provider_name": p.name,
                     "aliases": list(p.models), "upstream": dict(p.upstream or {})})
    for it in app.model_sources._load()["items"]:
        if it.get("type") == "share" or not it.get("base_url"):
            continue
        sid = it["id"]
        alias = SRC_PREFIX + sid
        wire = str(it.get("model") or "")
        refs.append({"id": sid, "kind": it.get("type") or "user", "key": _key(it["base_url"]),
                     "endpoint": normalize_endpoint(it["base_url"]), "provider": None,
                     "provider_name": f"user:{it.get('name') or sid}#{sid}", "aliases": [alias],
                     "upstream": {alias: wire}, "wire_model": wire})
    return refs


def _refs_for(refs: list[dict], base_url: str, model: str | None, wire_model: str | None) -> list[dict]:
    """按规范化端点匹配；模型指定时只返回真正服务该 alias 且映射到指定 wire_model 的精确命中，否则空列表。
    model / wire_model 都必须由调用方显式给出：model=None 只表示列端点全部来源，绝不拿 model 冒充 wire_model。"""
    key = _key(base_url)
    same = [r for r in refs if r["key"] == key]
    if model is None:
        return same
    if wire_model is None:
        return []
    want = str(wire_model)
    exact: list[dict] = []
    for r in same:
        p = r.get("provider")
        if p is not None:
            aliases: list[str] = []
            for a in (r.get("aliases") or []):
                if a and a != "*" and a not in aliases:
                    aliases.append(a)
            for a in (r.get("upstream") or {}).keys():
                if a and a not in aliases:
                    aliases.append(a)
            if "*" in (p.models or []) and want not in aliases:
                aliases.append(want)
            hit_alias = None
            for a in aliases:
                try:
                    if p.serves(a) and p.upstream_model(a) == want:
                        hit_alias = a
                        break
                except (AttributeError, TypeError):
                    continue
            if hit_alias is not None:
                exact.append({**r, "alias": hit_alias, "wire_model": want, "provider_name": p.name})
            continue
        alias = (r.get("aliases") or [""])[0]
        wire = str((r.get("upstream") or {}).get(alias, r.get("wire_model") or ""))
        if wire == want:
            exact.append({**r, "alias": alias, "wire_model": wire})
    return exact


_MARKERS_CACHE: dict = {"sig": None, "items": []}


def _markers_cache_sig() -> tuple:
    """缓存键：标记文件的路径 + mtime_ns + 大小（外加 STRATA_BIN_DIR）：文件没动就不重复读盘和 realpath。"""
    entries: list[tuple] = []
    for d in _raw_marker_dirs():
        path = d / "familiar-install.json"
        try:
            st = path.stat()
        except OSError:
            entries.append((str(path), None, None))
        else:
            entries.append((str(path), st.st_mtime_ns, st.st_size))
    return (os.environ.get("STRATA_BIN_DIR") or "", tuple(entries))


def _managed_markers() -> list[dict]:
    """严格校验 Familiar 安装标记；返回 [{valid, marker, error, path, data_dir}]，foreign 标记忽略。
    Windows / macOS / Linux 分别按实际安装器写出的标记平台、服务类型和启动文件路径校验。
    按标记文件 mtime 缓存校验结果：模型请求热路径（compute_kind）不再反复同步 realpath / 读盘。"""
    sig = _markers_cache_sig()
    if _MARKERS_CACHE["sig"] == sig:
        return copy.deepcopy(_MARKERS_CACHE["items"])
    items = _read_managed_markers()
    _MARKERS_CACHE.update(sig=sig, items=copy.deepcopy(items))
    return items


def _read_managed_markers() -> list[dict]:
    home = Path(os.path.expanduser("~"))
    out: list[dict] = []
    for d in _marker_dirs():
        path = d / "familiar-install.json"
        try:
            m = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(m, dict) or m.get("by") != "familiar":
            continue
        errs: list[str] = []
        if m.get("version") != 1:
            errs.append("不支持的安装标记版本")
        plat = str(m.get("platform") or "")
        if not plat.startswith(("windows-", "macos-", "darwin-", "linux-")):
            errs.append("缺少受支持的平台类型")
        elif _nt() and not plat.startswith("windows-"):
            errs.append("安装标记的平台与当前 Windows 主机不一致")
        svc = m.get("service") if isinstance(m.get("service"), dict) else {}
        skind = svc.get("kind")
        is_win = plat.startswith("windows-")
        is_mac = plat.startswith(("macos-", "darwin-"))
        is_linux = plat.startswith("linux-")
        if is_win:
            if skind not in ("runkey", "none"):
                errs.append("Windows 安装标记的服务类型不对")
        elif is_mac:
            if skind not in ("launchd", "none"):
                errs.append("macOS 安装标记的服务类型不对")
        elif is_linux:
            if skind not in ("systemd", "runtime", "none"):
                errs.append("Linux 安装标记的服务类型不对")
        elif skind not in ("runkey", "launchd", "systemd", "runtime", "none"):
            errs.append("安装尚未完成（缺少受支持的服务启动项）")
        if skind == "none":
            errs.append("安装尚未完成（缺少受支持的服务启动项）")
        if m.get("preset") != "familiar-engine":
            errs.append("不是 Familiar 的引擎预设")
        port = m.get("port")
        if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
            errs.append("端口不合法")
        try:
            real_d = os.path.normcase(os.path.realpath(str(d)))
            real_md = os.path.normcase(os.path.realpath(str(Path(str(m.get("data_dir") or "")))))
        except OSError:
            real_d = real_md = ""
        if not str(m.get("data_dir") or "") or real_md != real_d:
            errs.append("标记的数据目录与当前受管安装不一致")
        sb_raw = str(m.get("strata_bin") or "")
        sb_ok = False
        try:
            if sb_raw:
                sb_real = os.path.normcase(os.path.realpath(sb_raw))
                if is_win:
                    expected = Path(str(m.get("data_dir") or str(d))) / "terminal" / "current" / "bin" / "strata.cmd"
                    sb_ok = os.path.normcase(os.path.realpath(str(expected))) == sb_real and os.path.isfile(sb_real)
                else:
                    # Unix 安装器把启动器放在 $STRATA_BIN_DIR/strata 或 $HOME/.local/bin/strata
                    bins: list[Path] = []
                    if os.environ.get("STRATA_BIN_DIR"):
                        bins.append(Path(os.environ["STRATA_BIN_DIR"]) / "strata")
                    bins.append(home / ".local" / "bin" / "strata")
                    sb_ok = any(os.path.normcase(os.path.realpath(str(b))) == sb_real and os.path.isfile(sb_real) for b in bins)
        except OSError:
            sb_ok = False
        if not sb_raw:
            errs.append("启动文件不存在")
        elif not sb_ok:
            errs.append("启动文件与 Familiar 安装布局不一致")
        out.append({"valid": not errs, "error": "；".join(errs) or None, "marker": m, "path": str(path), "data_dir": str(d)})
    return out


def _managed_engine_id(m: dict, path: str) -> str:
    seed = f"strata:managed:{m.get('port')}:{os.path.normcase(str(m.get('data_dir') or ''))}:{m.get('strata_bin') or path}"
    return "e:strata:managed:" + hashlib.sha1(seed.encode()).hexdigest()[:10]


def _managed_port_conflict(m: dict, path: str, port: int, url: str) -> dict:
    return {"kind": "strata", "name": NAMES["strata"], "base_url": url, "host": "127.0.0.1",
            "port": port, "where": "local", "state": "failed", "models": [], "loaded": [],
            "model": None, "n_ctx": None, "start_cmd": "", "auto_start": False,
            "auto_start_reason": "", "note": "目标端口被其他服务占用，不是 Familiar 管理的 Strata",
            "_installation": "managed", "_managed": False, "_marker_error": "port_conflict",
            "_engine_id": _managed_engine_id(m, path), "_start_ok": False,
            "_start_block": "port_conflict", "_weights_gb": None, "_mem_fraction": None}


def _default_port_for_kind(kind: str, start_cmd: str = "") -> int | None:
    """停着的本机引擎的预期端口：优先启动命令里写的 --port，其次引擎默认端口。"""
    m = CMD_PORT_RE.search(start_cmd or "")
    if m and 1 <= int(m.group(1)) <= 65535:
        return int(m.group(1))
    k = str(kind or "").lower()
    if k in ("llama.cpp", "llama_cpp"):
        k = "llamacpp"
    elif k == "lm-studio":
        k = "lmstudio"
    return DEFAULT_PORTS.get(k)


def _engine_id(e: dict) -> str:
    if e.get("_engine_id"):
        return str(e["_engine_id"])
    kind = str(e.get("kind") or "engine")
    url = str(e.get("base_url") or "")
    if url:
        try:
            host, port = _host_port(url)
        except ValueError:
            host, port = "", None
        if host and port:
            return f"e:{kind}:{host}:{port}"
    # 停着的 systemd / 桌面引擎没有 base_url：用预期端口建立稳定身份，启动后运行态是同一个 e:<kind>:<host>:<port>，
    # 不再用 sha1(start_cmd) 产生一个启动完成就永远对不上的实例 ID。
    port = e.get("port") if isinstance(e.get("port"), int) and not isinstance(e.get("port"), bool) else None
    if port is None:
        port = _default_port_for_kind(kind, str(e.get("start_cmd") or ""))
    host = str(e.get("host") or "127.0.0.1").lower()
    if _is_loopback_host(host) or not host:
        host = "127.0.0.1"
    if port is not None:
        return f"e:{kind}:{host}:{port}"
    seed = str(e.get("start_cmd") or e.get("label") or e.get("kind") or "")
    return f"e:{kind}:local:" + hashlib.sha1(seed.encode()).hexdigest()[:10]


def _machine(sc: dict) -> dict:
    m = {k: sc.get(k) for k in ("os", "cpu_cores", "mem_gb", "disk_free_gb", "gpu_info", "has_nvidia", "has_gpu", "gpu_vendor", "unified_memory") if sc.get(k) is not None}
    m.setdefault("os", f"{platform.system()} {platform.release()}".strip())
    m.setdefault("cpu_cores", os.cpu_count())
    if isinstance(sc.get("resources"), dict):
        m["gpus"] = sc["resources"].get("gpus") or []
        # mem_available_gb：没有显存空闲值（Mac 统一内存 / 没 nvidia-smi）时判「放不放得下」用的实测值
        if sc["resources"].get("mem_available_gb") is not None:
            m["mem_available_gb"] = sc["resources"]["mem_available_gb"]
    return m


async def discover(app: "App", lan: bool = False) -> dict:
    t0 = time.monotonic()
    last_start = _last_start(app)
    async with httpx.AsyncClient(trust_env=False) as http:
        local, sc = await asyncio.gather(asyncio.gather(*(_probe_local(http, port, kind) for kind, port in PORTS)), _script())
        engines = [{**e, "where": "local"} for e in local if e]
        seen = {_key(e["base_url"]) for e in engines}
        # Familiar 受管安装记录（Windows runkey / Mac launchd / 无 systemd Linux runtime）：先校验，再把
        # 自定义端口上的真实运行服务 / 停着的安装 / 中间态 / 端口冲突合并进来。
        markers = _managed_markers()
        for rec in markers:
            m = rec["marker"]
            port = m.get("port")
            if not rec["valid"]:
                pnum = port if isinstance(port, int) and not isinstance(port, bool) and 1 <= port <= 65535 else None
                url = f"http://127.0.0.1:{pnum}/v1" if pnum else ""
                prog = install_progress(app)
                mid_install = prog.get("state") == "running" and (m.get("service") or {}).get("kind") == "none"
                broken = {"kind": "strata", "name": NAMES["strata"], "base_url": url, "host": "127.0.0.1",
                          "port": pnum, "where": "local", "state": "installing" if mid_install else "failed",
                          "models": [], "loaded": [], "model": None,
                          "n_ctx": None, "start_cmd": "", "auto_start": False, "auto_start_reason": "",
                          "note": "正在安装 Strata 和模型" if mid_install else f"Familiar 安装记录不完整：{rec['error']}",
                          "_installation": "managed", "_managed": False, "_marker_error": rec["error"],
                          "_engine_id": _managed_engine_id(m, rec["path"]), "_start_ok": False, "_start_block": None,
                          "_weights_gb": None, "_mem_fraction": None}
                engines.append(broken)
                if url:
                    seen.add(_key(url))
                continue
            if not isinstance(port, int):
                continue
            url = f"http://127.0.0.1:{port}/v1"
            key = _key(url)
            hit = next((e for e in engines if _key(e["base_url"]) == key), None)
            if hit is None:
                try:
                    got = await _probe_local(http, port, "strata")
                except (ValueError, TypeError, RuntimeError, AttributeError, OSError):
                    got = None
                if got is not None and got.get("kind") != "strata":
                    # 只能是其它明确服务；普通 OpenAI 兼容服务不是 Familiar 管理的 Strata
                    engines.append(_managed_port_conflict(m, rec["path"], port, str(got.get("base_url") or url)))
                    seen.add(key)
                    continue
                if got is not None:
                    hit = {**got, "where": "local"}
                    engines.append(hit)
                    seen.add(key)
                else:
                    # 端口开着但服务身份尚不能确认：先区分「HTML = 别的 Web 服务占用端口」与「无响应 = 还没就绪」。
                    models_kind, _ = await _loopback_get_raw(http, port, "/v1/models")
                    health_kind, health = await _loopback_get_raw(http, port, "/health")
                    if "html" in (models_kind, health_kind):
                        engines.append(_managed_port_conflict(m, rec["path"], port, url))
                        seen.add(key)
                        continue
                    port_open = await _loopback_port_open(port)
                    if port_open:
                        svc = health.get("service") if health_kind == "json" and isinstance(health, dict) else None
                        note = ("目标端口已开放，但服务身份尚未确认（未看到 /health service=strata）" if svc != "strata"
                                else "Strata 正在加载模型，端口还没就绪")
                        eng = {"kind": "strata", "name": NAMES["strata"], "base_url": url, "host": "127.0.0.1", "port": port,
                               "where": "local", "state": "starting", "models": [], "loaded": [], "model": None, "n_ctx": None,
                               "start_cmd": "", "auto_start": False, "auto_start_reason": note, "note": note,
                               "_installation": "managed", "_managed": True, "_managed_marker": m,
                               "_engine_id": _managed_engine_id(m, rec["path"]), "_weights_gb": None, "_mem_fraction": None}
                        engines.append(eng)
                        seen.add(key)
                        continue
            if hit is not None:
                if hit.get("kind") != "strata":
                    engines.append(_managed_port_conflict(m, rec["path"], port, url))
                    seen.add(key)
                    continue
                hit["_installation"] = "managed"
                hit["_managed"] = True
                hit["_managed_marker"] = m
                hit["_engine_id"] = _managed_engine_id(m, rec["path"])
                continue
            p = install_progress(app)
            last = _last_start(app)
            so = _state(app).get("starting_op") or {}
            managed_id = _managed_engine_id(m, rec["path"])
            is_starting = bool(isinstance(last, dict) and last.get("state") == "starting" and last.get("kind") == "strata"
                               and (last.get("port") in (None, port)) and time.time() - float(last.get("at") or 0) < START_WATCH_S)
            op_starting = bool(so and (so.get("engine_id") == managed_id or so.get("port") == port))
            if p.get("state") == "running" or _state(app).get("installing"):
                state, note = "installing", "正在安装 Strata 和模型"
            elif is_starting or op_starting:
                state, note = "starting", "Strata 正在加载模型，端口还没就绪"
            else:
                state, note = "stopped", "Strata 已安装，尚未启动"
            svc = m.get("service") if isinstance(m.get("service"), dict) else {}
            start_cmd = ""
            if svc.get("kind") == "systemd":
                unit = str(svc.get("name") or Path(str(svc.get("file") or "")).name or "").strip()
                if UNIT_RE.fullmatch(unit):
                    start_cmd = f"systemctl --user start {unit}"
            eng = {"kind": "strata", "name": NAMES["strata"], "base_url": url, "host": "127.0.0.1", "port": port,
                   "where": "local", "state": state, "models": [], "loaded": [],
                   "model": m.get("model") or None, "n_ctx": None, "start_cmd": start_cmd,
                   "auto_start": False, "auto_start_reason": "由 Familiar 管理安装，可手动启动" if start_cmd or svc.get("kind") != "systemd" else "由 Familiar 管理安装（systemd 启动单元不可用）",
                   "note": note, "_installation": "managed", "_managed": True, "_managed_marker": m,
                   "_engine_id": managed_id, "_weights_gb": None, "_mem_fraction": None,
                   "_start_error": _start_error_for(last, "strata", engine_id=managed_id, port=port)}
            engines.append(eng)
            seen.add(key)
        for se in sc.get("engines") or []:
            if not isinstance(se, dict):
                continue
            kind, url = str(se.get("kind") or ""), str(se.get("base_url") or "")
            if se.get("state") == "running":
                if url and _key(url) not in seen:  # 脚本从进程 / 容器端口映射里找到的、不在常见端口上的引擎
                    e = await probe(http, url, kind)
                    if e:
                        engines.append({**e, "where": "local"})
                        seen.add(_key(url))
                hit = next((e for e in engines if url and _key(e["base_url"]) == _key(url)), None)
                sel = se.get("selected_model")
                if hit and isinstance(sel, str) and sel in hit["models"] and is_chat_model(sel):  # 引擎启动参数里配的那个模型优先
                    hit["loaded"] = [sel, *[m for m in hit["loaded"] if m != sel]]
                    hit["model"] = candidates(hit)[0]
                if hit:  # 容器声明的显存占比也带上（后续 OOM 预检和「放不放得下」的展示都用它）
                    hit["_mem_fraction"] = se.get("mem_fraction")
            elif se.get("state") == "starting":
                # 容器已经 Up、端口还没就绪（模型正在读进显存）：不登记成可用来源，但要以 state="starting" 透出去——
                # 各端据此显示「正在加载」而不是「没在运行」，服务端的 busy 判定也据此拦住并发启动第二个大模型
                hit = next((e for e in engines if url and _key(e.get("base_url") or "") == _key(url)), None)
                if hit is not None:
                    if hit.get("state") in ("stopped", "starting"):
                        hit.update(state="starting", note="正在加载模型，端口还没就绪" + (f"（{url}）" if url else ""),
                                   auto_start_reason=str(se.get("auto_start_reason") or "正在加载模型（端口还没就绪）"))
                    continue
                if not any(e.get("state") == "starting" and e.get("kind") == kind for e in engines) and (not url or _key(url) not in seen):
                    eng = {"kind": kind, "name": NAMES.get(kind, kind or "引擎"), "base_url": url, "host": "127.0.0.1", "port": None,
                           "where": "local", "state": "starting", "models": [], "loaded": [], "model": se.get("selected_model") or None,
                           "n_ctx": None, "start_cmd": "", "auto_start": False,
                           "auto_start_reason": str(se.get("auto_start_reason") or "正在加载模型（端口还没就绪）"),
                           "_weights_gb": measured_weights_gb(se), "_mem_fraction": se.get("mem_fraction"),
                           "note": "正在加载模型，端口还没就绪" + (f"（{url}）" if url else "")}
                    eng["_start_error"] = _start_error_for(last_start, kind, engine_id=_engine_id(eng), port=eng["port"]) or _script_start_error(se)
                    engines.append(eng)
            elif not any(e["kind"] == kind and e.get("state") in ("running", "starting", "stopped") for e in engines):
                cmd = str(se.get("start_cmd") or "")
                weights = measured_weights_gb(se)
                try:
                    st_host, st_port = _host_port(url) if url else ("127.0.0.1", None)
                except ValueError:
                    st_host, st_port = "127.0.0.1", None
                if _is_loopback_host(str(st_host or "")) or not st_host:
                    st_host = "127.0.0.1"
                eng = {"kind": kind, "name": NAMES.get(kind, kind or "引擎"), "base_url": url, "host": st_host, "port": st_port, "where": "local",
                       "state": "stopped", "models": [], "loaded": [], "model": se.get("selected_model") or None, "n_ctx": None,
                       "start_cmd": cmd, "auto_start": bool(se.get("auto_start")), "auto_start_reason": str(se.get("auto_start_reason") or ""),
                       # 实测权重（脚本 hf_dir_bytes / manifest_bytes / stat 量的）：判「放不放得下」只用实测值，没扫到就是 None
                       "_weights_gb": weights, "_mem_fraction": se.get("mem_fraction"),
                       # 最近一次启动失败的真原因（Core 后台盯出来的，或容器自己 Exited 时的 docker logs 末条）
                       # start_cmd / 显存测量是 Core 的执行与判定元数据，用户行只给稳定状态。
                       "note": "已安装，未启动"}
                eng["_start_error"] = _start_error_for(last_start, kind, engine_id=_engine_id(eng), port=eng["port"]) or _script_start_error(se)
                engines.append(eng)
        for de in await asyncio.to_thread(_desktop_engines, engines):
            de["_start_error"] = _start_error_for(last_start, de["kind"], engine_id=_engine_id(de), port=de["port"])
            engines.append(de)
        if lan:
            engines += [e for e in await _scan_lan(http) if _key(e["base_url"]) not in seen]
    refs = _source_refs(app)
    rows_by_id = {r["id"]: r for r in app.model_sources.view(refresh=False)["sources"]}
    for e in engines:
        e.setdefault("_installation", "external")
        e["engine_id"] = _engine_id(e)
        matches: list[dict] = []
        selected_wire = str(e.get("model") or "").strip()
        if e.get("base_url") and selected_wire:
            for ref in _refs_for(refs, e["base_url"], selected_wire, selected_wire):
                if not any(m.get("id") == ref["id"] and m.get("provider_name") == ref.get("provider_name")
                           and m.get("alias") == ref.get("alias") and m.get("wire_model") == ref.get("wire_model") for m in matches):
                    matches.append(ref)
        ids = list(dict.fromkeys(r["id"] for r in matches))
        e["source_ids"] = ids
        e["registered"] = bool(ids)
        e["_ambiguous_target"] = len(matches) > 1
        e["source_id"] = ids[0] if len(ids) == 1 and len(matches) == 1 else None
        row = rows_by_id.get(ids[0]) if len(ids) == 1 else None
        e["source_enabled"] = bool(row.get("enabled")) if row is not None else None
        e["availability"] = row.get("availability") if row is not None else None
        e["chat_capable"] = bool(candidates(e)) if e.get("state") in ("running", "starting") else (False if e.get("state") == "failed" else None)
    for e in engines:
        e["start_error"] = e.pop("_start_error", None)
        if e["start_error"]:
            failure = e["start_error"]
            failure["text"] = failure["error"] = _start_summary(failure["code"], locale.effective(app))
            failure["fail_text"] = None
    machine = _machine(sc)
    for e in engines:  # 停着的本机引擎：算一次「用户点启动放不放行」。和 auto_start（自动拉起，更严）是两条独立的判定，端上分开读
        if e["where"] == "local" and e["state"] == "stopped":
            e["_start_ok"], e["_start_block"], e["_start_detail"] = start_verdict(e, engines, machine)
    for e in engines:
        state = e.get("state")
        acts: list[str] = []
        if state in ("installing", "starting"):
            acts = ["wait"]
        elif state == "running" and e.get("chat_capable"):
            if e.get("where") == "local" and e.get("model") and not e.get("_ambiguous_target"):
                # 新版 Core：运行中的本机引擎统一走 models.recover(verify_and_use) 异步接入
                acts = ["verify_and_use"]
            elif len(e.get("source_ids") or []) == 1 and not e.get("_ambiguous_target"):
                acts = ["verify_and_use"]
            elif not e.get("source_ids"):
                acts = ["adopt"]
        elif state == "stopped" and e.get("where") == "local" and e.get("_start_ok") \
                and (e.get("_managed") or start_argv(e)[0] is not None):
            acts = ["start_and_use"]
        elif state == "failed" and e.get("_marker_error") and e.get("_marker_error") != "port_conflict":
            acts = ["install_and_use"]
        e["actions"] = acts
    return {"engines": engines, "machine": machine, "scanned_lan": bool(lan), "ms": int((time.monotonic() - t0) * 1000)}


def label(e: dict) -> str:
    """来源显示名：本机的就是引擎名，别的机器带上地址。"""
    return e["name"] if e.get("where") != "lan" else f"{e['name']} · {e['host']}"[:40]


async def _resolve_adopt_instance(app: "App", base_url: str, engine_id: str | None) -> tuple[dict | None, dict | None]:
    """模型接入边界：把可缺省的 base_url / engine_id 解析成唯一引擎实例。
    同地址有多个实例时拒绝，绝不替调用者挑一个（防止失败实例被另一台正常实例顶替）。"""
    base = str(base_url or "").strip()
    raw = str(engine_id or "").strip() or None
    root = _root(base)
    if base and not re.match(r"^https?://[^\s/]+$", root):
        return None, {"saved": False, "checks": [], "error": ("Enter the full engine address, including http:// or https:// and the port." if locale.effective(app) == "en" else "请输入完整的引擎地址，例如 http://主机:端口。")}
    if not base and not raw:
        return None, {"saved": False, "checks": [], "error": ("Enter the engine address." if locale.effective(app) == "en" else "请填写引擎地址。")}
    found = await discover(app, lan=False)
    rows = found.get("engines") or []
    if raw:
        exact = next((x for x in rows if x.get("engine_id") == raw), None)
        if exact is not None:
            if base and (not exact.get("base_url") or _key(exact["base_url"]) != _key(root)):
                return None, {"saved": False, "checks": [], "engine_id": raw, "error": ("The engine address changed. Search again." if locale.effective(app) == "en" else "引擎地址已变更，请重新查找。"),
                              "reason_code": "engine_mismatch"}
            if exact.get("state") != "running":
                return None, {"saved": False, "checks": [], "engine_id": raw, "error": ("This engine is not running." if locale.effective(app) == "en" else "这个引擎没有运行。"),
                              "reason_code": "engine_not_found"}
            return {"engine_id": raw, "base_url": base or str(exact.get("base_url") or ""), "engine": exact}, None
        if not base:
            return None, {"saved": False, "checks": [], "engine_id": raw, "error": ("Engine not found. Search again." if locale.effective(app) == "en" else "没有找到这个引擎，请重新查找。"),
                          "reason_code": "engine_not_found"}
        return {"engine_id": raw, "base_url": base}, None
    key = _key(root)
    same = [x for x in rows if x.get("base_url") and _key(x["base_url"]) == key]
    if len(same) > 1:
        return None, {"saved": False, "checks": [], "engine_id": None, "reason_code": "ambiguous_target",
                      "error": ("Several engines share this address. Choose one to connect." if locale.effective(app) == "en" else "同一地址有多个引擎，请选择要接入的引擎。")}
    if len(same) == 1:
        row = same[0]
        eid = str(row.get("engine_id") or "").strip()
        if not eid:
            return None, {"saved": False, "checks": [], "error": ("Engine not found. Search again." if locale.effective(app) == "en" else "没有找到这个引擎，请重新查找。"), "reason_code": "engine_not_found"}
        if row.get("state") != "running":
            return None, {"saved": False, "checks": [], "engine_id": eid, "error": ("This engine is not running." if locale.effective(app) == "en" else "这个引擎没有运行。"),
                          "reason_code": "engine_not_found"}
        return {"engine_id": eid, "base_url": base, "engine": row}, None
    async with httpx.AsyncClient(trust_env=False) as http:
        probed = await probe(http, root, "")
    if probed is None:
        return None, {"saved": False, "checks": [], "error": ("No model engine is running at this address." if locale.effective(app) == "en" else "这个地址上没有找到在运行的模型引擎")}
    local = _host_port(root)[0] == "127.0.0.1"
    eid = _engine_id({**probed, "where": "local" if local else "lan"})
    return {"engine_id": eid, "base_url": base, "engine": {**probed, "where": "local" if local else "lan", "engine_id": eid}}, None


def _failure_text(res: dict) -> str:
    from . import recovery

    code = res.get("reason_code")
    for msg in (res.get("error"), (res.get("test") or {}).get("error")):
        if msg and msg != code:
            return str(msg)
    return recovery.reason_message(code) or "没有通过检查"


async def _adopt_impl(app: "App", base_url: str, model: str | None, *, engine_id: str,
                      allow_disabled: bool = False, save_platform_pref: bool = False,
                      engine: dict | None = None) -> dict:
    ms = app.model_sources
    root = _root(base_url)
    if not re.match(r"^https?://[^\s/]+$", root):
        return {"saved": False, "checks": [], "error": ("Enter the full engine address, including http:// or https:// and the port." if locale.effective(app) == "en" else "请输入完整的引擎地址，例如 http://主机:端口。")}
    mid = str(engine_id or "").strip()
    if not mid:
        return {"saved": False, "checks": [], "engine_id": engine_id, "error": ("Choose an engine to connect." if locale.effective(app) == "en" else "请选择要接入的引擎。"),
                "reason_code": "engine_not_found"}
    local = _host_port(root)[0] == "127.0.0.1"
    async with httpx.AsyncClient(trust_env=False) as http:
        if isinstance(engine, dict) and engine.get("engine_id") == mid:
            e = dict(engine)
        else:
            found = await discover(app, lan=False)
            exact = next((x for x in found.get("engines") or [] if x.get("engine_id") == mid), None)
            if exact is not None:
                e = exact
            else:
                probed = await probe(http, root, "strata" if ":strata:" in mid else "")
                e = {**probed, "where": "local" if local else "lan"} if probed is not None else None
                if e is not None and _engine_id(e) != mid:
                    e = None
        if e is None:
            return {"saved": False, "checks": [], "engine_id": mid, "error": ("Engine not found. Search again." if locale.effective(app) == "en" else "没有找到这个引擎，请重新查找。"),
                    "reason_code": "engine_not_found"}
        if not e.get("base_url") or _key(e.get("base_url")) != _key(root):
            return {"saved": False, "checks": [], "engine_id": mid, "error": ("The engine address changed. Search again." if locale.effective(app) == "en" else "引擎地址已变更，请重新查找。"),
                    "reason_code": "engine_mismatch"}
        if e.get("state") != "running":
            return {"saved": False, "checks": [], "engine_id": mid, "error": ("This engine is not running." if locale.effective(app) == "en" else "这个引擎没有运行。"),
                    "reason_code": "engine_not_found"}
        e = {**e, "engine_id": mid, "where": e.get("where") or ("local" if local else "lan")}
    all_chat = candidates(e)
    if model and model.strip():
        want = model.strip()
        if not all_chat or want not in all_chat:
            return {"saved": False, "checks": [], "engine_id": e.get("engine_id"), "error": ("Choose an available chat model." if locale.effective(app) == "en" else "请选择引擎中可用的聊天模型。"),
                    "reason_code": "model_not_found"}
        tries = [want]
    else:
        tries = all_chat[:MAX_TRY]
    if not tries:
        return {"saved": False, "checks": [], "engine_id": e.get("engine_id"),
                "error": ("The engine has no chat model." if locale.effective(app) == "en" else "引擎正在运行，但没有可聊天的模型。"), "reason_code": "no_chat_model"}
    base_v1 = _root(base_url) + "/v1"
    refs = _source_refs(app)
    d0 = ms._load()
    res: dict = {}
    for m in tries:
        matches = _refs_for(refs, base_v1, m, m)
        # 同一目标去重（同一 Provider 同一 alias/wire 只算一个）
        uniq: list[dict] = []
        for ref in matches:
            k = (ref.get("id"), ref.get("provider_name"), ref.get("alias"), ref.get("wire_model"))
            if all((x.get("id"), x.get("provider_name"), x.get("alias"), x.get("wire_model")) != k for x in uniq):
                uniq.append(ref)
        matches = uniq
        if len(matches) > 1:
            ids = list(dict.fromkeys(r["id"] for r in matches))
            msg = "Choose the source to test for this engine." if locale.effective(app) == "en" else "有多个来源匹配这个引擎，请选择要测试的来源。"
            if all(r.get("id") == "platform" for r in matches):
                msg = "Choose the platform model to test." if locale.effective(app) == "en" else "有多个平台模型匹配这个引擎，请选择要测试的模型。"
            return {"saved": False, "checks": [], "id": None, "source_ids": ids, "engine_id": e.get("engine_id"),
                    "reason_code": "ambiguous_target", "error": msg}
        if matches:
            ref = matches[0]
            local_running = e.get("where") == "local" and e.get("state") == "running"
            if ref["id"] == "platform":
                target = {"base_url": base_v1, "endpoint": normalize_endpoint(base_v1),
                          "provider_name": ref.get("provider_name"), "alias": ref.get("alias"),
                          "wire_model": ref.get("wire_model"), "model": ref.get("wire_model") or m}
                pub_target = {k: target[k] for k in ("endpoint", "alias", "wire_model")}
                if local_running:
                    # 已有本机来源的验证也归到 recovery 操作，和用户点击 verify_and_use 共用一次验证，
                    # keep_order 保留自动接入不改用户顺序；停用检查与平台目标解析由 connect_engine 统一处理。
                    from . import recovery
                    res = await recovery.connect_engine(app, e, m, wait=True, allow_disabled=allow_disabled, keep_order=True)
                    if res.get("ok") and res.get("state") == "ready":
                        if save_platform_pref:
                            ms.platform_chat_target(save=target)
                        return {**res, "saved": True, "id": "platform", "source_id": "platform", "existing": True,
                                "name": "平台模型", "model": m, "engine_id": e.get("engine_id"),
                                "_target": target, "target": pub_target, "tried": [m]}
                    out = {**res, "saved": False, "id": "platform", "source_id": "platform", "existing": True,
                           "name": "平台模型", "model": m, "engine_id": e.get("engine_id"),
                           "_target": target, "target": pub_target, "tried": [m]}
                    out["error"] = _failure_text(out)
                    return out
                disabled = "platform" in set(d0.get("disabled") or [])
                if disabled and not allow_disabled:
                    return {"saved": False, "checks": [], "id": "platform", "disabled": True, "source_id": "platform",
                            "engine_id": e.get("engine_id"), "error": ("Enable the platform model before testing." if locale.effective(app) == "en" else "请先启用平台模型再验证。")}
                res = await ms.retest("platform", level="basic", target=target, only_checks=("reply", "tools"))
                if res.get("ok") and not res.get("stale"):
                    ms.schedule_capabilities("platform", target=target)
                    if save_platform_pref:
                        ms.platform_chat_target(save=target)
                    return {**res, "saved": True, "id": "platform", "existing": True, "name": "平台模型", "model": m,
                            "engine_id": e.get("engine_id"), "_target": target,
                            "target": pub_target, "tried": [m]}
                return {**res, "saved": False, "id": "platform", "existing": True, "name": "平台模型", "model": m,
                        "engine_id": e.get("engine_id"), "_target": target,
                        "target": pub_target, "tried": [m]}
            sid = ref["id"]
            it = next((x for x in d0["items"] if x.get("id") == sid), None)
            if it is None:
                continue
            pub_name = it.get("name") or label(e)
            if local_running:
                from . import recovery
                res = await recovery.connect_engine(app, e, m, wait=True, allow_disabled=allow_disabled, keep_order=True)
                if res.get("ok") and res.get("state") == "ready":
                    return {**res, "saved": True, "id": sid, "source_id": sid, "existing": True,
                            "name": pub_name, "model": m, "engine_id": e.get("engine_id"), "tried": [m]}
                out = {**res, "saved": False, "id": sid, "source_id": sid, "existing": True,
                       "name": pub_name, "model": m, "engine_id": e.get("engine_id"), "tried": [m]}
                out["error"] = _failure_text(out)
                return out
            if sid in set(d0.get("disabled") or []) and not allow_disabled:
                return {"saved": False, "checks": [], "id": sid, "disabled": True, "source_id": sid,
                        "engine_id": e.get("engine_id"),
                        "error": ("Enable the source before testing." if locale.effective(app) == "en" else "请先启用这个来源再验证。")}
            res = await ms.retest(sid, level="basic", only_checks=("reply", "tools"),
                                  target={"model": m, "wire_model": m, "endpoint": normalize_endpoint(base_v1),
                                          "base_url": base_v1, "alias": ref.get("alias")})
            if res.get("ok") and not res.get("stale"):
                ms.schedule_capabilities(sid)
                return {**res, "saved": True, "id": sid, "existing": True, "name": pub_name, "model": m,
                        "engine_id": e.get("engine_id"), "tried": [m]}
            return {**res, "saved": False, "id": sid, "existing": True, "name": pub_name, "model": m,
                    "engine_id": e.get("engine_id"), "tried": [m]}
        if e.get("where") == "local" and e.get("state") == "running":
            # 运行中的本机引擎统一走 recovery.verify_and_use 操作（并发自动 / 手动接入共用一次验证与一个终态）
            from . import recovery
            res = await recovery.connect_engine(app, e, m, wait=True, allow_disabled=allow_disabled, keep_order=True)
            if res.get("ok") and res.get("state") == "ready":
                sid = res.get("source_id") or res.get("id")
                test = res.get("test") or {}
                out = {**res, "saved": True, "id": sid, "source_id": sid, "name": label(e), "model": m,
                       "engine_id": e.get("engine_id"), "tried": tries[:tries.index(m) + 1]}
                if isinstance(test.get("checks"), list) and "checks" not in out:
                    out["checks"] = test["checks"]
                out.update(ms.view())
                return out
            res = {**res, "saved": False, "name": label(e), "model": m, "engine_id": e.get("engine_id"),
                   "tried": tries[:tries.index(m) + 1]}
            res["error"] = _failure_text(res)
        else:
            res = await ms.set({"name": label(e), "base_url": root + "/v1", "model": m})
            if res.get("saved"):
                return {**res, "name": label(e), "model": m, "engine_id": e.get("engine_id"), "tried": tries[:tries.index(m) + 1]}
        if res.get("error_kind") in ("connect", "proxy", "timeout", "network"):
            break
    return {**res, "saved": False, "name": label(e), "model": tries[-1], "engine_id": e.get("engine_id"), "tried": tries}


async def adopt(app: "App", base_url: str, model: str | None, *, engine_id: str, engine: dict | None = None) -> dict:
    """把这个地址上的引擎登记成模型来源；已有 user / platform 复用并按目标重测，不重写名称/参数/顺序。
    engine_id 必须由边界解析成唯一实例；model 显式传 None 表示按引擎聊天候选依次试。"""
    res = await _adopt_impl(app, base_url, model, engine_id=engine_id, engine=engine)
    return public_model_result(res, locale.effective(app))


async def _selfcheck(app: "App", sid: str) -> None:
    """登记后在后台跑一次 quick 自检（输出上限、上下文、闲置卸载、取消），结果记在来源上，设置 › 模型 和 agent 都看得到。"""
    await app.model_sources.retest(sid, level="quick")
    app.bus.emit("models.updated", {"tested": sid})


def _state(app: "App") -> dict:
    st = getattr(app, "_engines_state", None)
    if st is None:
        st = app._engines_state = {"running": False, "last": None, "kicked": 0.0, "auto": False, "cfg": app.cfg,  # type: ignore[attr-defined]
                                   "fail_streak": 0, "loading_streak": 0, "streak_logged": False}
    return st


def view(app: "App") -> dict:
    """models.list 里的 autosetup 字段。"""
    st = _state(app)
    return {"state": "running" if st["running"] else "idle", **({"last": st["last"]} if st["last"] else {})}


def _public(e: dict) -> dict:
    # state 三档（running / starting / stopped）+ start_error 是跨端契约（W03+W10）：任何状态都带，
    # 前端据此在「加载中」显示进度、在「已退出」几秒内看到真原因（fail_code/fail_text/error 来自最近一次启动失败）
    out = {k: e.get(k) for k in ("engine_id", "kind", "name", "base_url", "where", "host", "port", "state", "installation",
                                 "models", "model", "registered", "source_id", "source_ids", "source_enabled", "availability",
                                 "chat_capable", "actions", "n_ctx", "note", "start_error")}
    out["installation"] = e.get("_installation") or "external"
    out["chat_capable"] = e.get("chat_capable")
    out["actions"] = list(e.get("actions") or [])
    if e.get("state") != "running":  # 没在服务的：怎么启动、能不能直接启动（各端「启动」按钮和 OOM 判断都读这三个）
        out.update(start_cmd=e.get("start_cmd") or "", auto_start=bool(e.get("auto_start")), auto_start_reason=e.get("auto_start_reason") or "")
        # start_allowed / start_blocked 是「用户手动点启动」那条路的判定（busy / vram / 放行），auto_start 是「自动拉起」那条；
        # 两条分开给：自动那条没扫到权重就不动，手动那条只要没实测出放不下就让人点（详见 start_verdict）
        if "_start_ok" in e:
            out.update(start_allowed=bool(e["_start_ok"]), start_blocked=e.get("_start_block"))
    return out


async def autosetup(app: "App", lan: bool = False, auto: bool = False) -> dict:
    """没有可用模型来源时把能接的接上。status：already / ok / choose / none / failed（见 onboarding.md）。同时只跑一个。
    auto=True：Core 自己触发的那条（kick / 定时 beats），最近一次安装是失败态时直接不动 —— 见下面那条守卫。"""
    st = _state(app)
    cfg = st["cfg"]
    en = cfg.language == "en"
    if not cfg.engine_autosetup:
        return {"status": "none", "candidates": [], "reason": ""}
    if auto and install_failed(app):
        # 失败卡片摆出来之后不许抢：接上任何一个来源都会让端上把「安装失败 / 重试」换成「已经接上了」，
        # 用户就再没有重试的入口（V-HEYI 报告第 2 条）。这里提前返回，连 models.updated 都不发
        # （st["last"] 不动、失败进度也不动），用户点重试或「让 Familiar 帮我配」（RPC，auto=False）照常走。
        return {"status": "none", "candidates": [], "reason": ""}
    if st.get("running"):
        return {"status": "none", "candidates": [], "reason": ""}
    streak = int(st.get("fail_streak") or 0)
    if auto and streak >= FAIL_STREAK_MAX:
        if not st.get("streak_logged"):
            st["streak_logged"] = True
            logger.info("autosetup 跳过：连续 %d 次没接上模型来源，等用户显式重试", FAIL_STREAK_MAX)
        return {"status": "none", "candidates": [], "reason": ""}
    if not auto:
        _reset_streaks(st)  # 用户显式调用：重置连续失败计数，允许重新发现
    rec = st.get("recovery")
    if isinstance(rec, dict) and rec.get("state") == "running":
        return {"status": "none", "candidates": [], "reason": ""}
    current = app.model_sources.view(refresh=False)
    # 只有真实健康证据（ready）才短路自动发现；unknown 不能当成功，但后台也不自动接管用户已有配置。
    if current.get("chat_state") == "ready" or (auto and current.get("chat_state") == "unknown"):
        _reset_streaks(st)
        return {"status": "already", "candidates": [], "reason": ""}
    st["running"] = True
    out: dict = {"status": "none", "candidates": [], "reason": ""}
    try:
        found = await discover(app, lan=lan)
        engines = found["engines"]
        failed: list[dict] = []
        for e in (x for x in engines if x["where"] == "local" and x["state"] == "running" and x["model"]):
            res = await _adopt_impl(app, e["base_url"], e.get("model"), engine_id=str(e.get("engine_id") or ""),
                                    engine=e)
            if res.get("saved"):
                out = {"status": "ok", "candidates": [], "reason": "",
                       "adopted": {"id": res["id"], "name": res.get("name") or e.get("name"), "model": res["model"],
                                   "base_url": e["base_url"]}}
                break
            failed.append({**e, "note": _failure_text(public_model_result(res, locale.effective(app)))})
        if out["status"] != "ok":
            remote = [e for e in engines if e["where"] == "lan" and e["model"] and not e["registered"]]
            idle = [e for e in engines if e["where"] == "local" and (e["state"] != "running" or not e["model"])]
            if remote:
                out = {"status": "choose", "candidates": [_public(e) for e in remote + failed + idle],
                       "reason": f"Found {len(remote)} model engine(s) on your network." if en else f"局域网里找到 {len(remote)} 个模型引擎。"}
            elif failed:
                f = failed[0]
                out = {"status": "failed", "candidates": [_public(e) for e in failed + idle],
                       "reason": f"Found {f['name']}, but it didn't pass the check: {f['note']}" if en else f"找到了 {f['name']}，但没通过检查：{f['note']}"}
            elif idle:
                i = idle[0]
                out = {"status": "none", "candidates": [_public(e) for e in idle],
                       "reason": (f"{i['name']} is installed on the Agent Computer but " + ("not running." if i["state"] != "running" else "has no chat model yet.")) if en
                       else f"Agent Computer 上有 {i['name']}，但" + ("没在运行。" if i["state"] != "running" else "里面还没有能聊天的模型。")}
            else:
                where = ("the Agent Computer or your network" if en else "Agent Computer 和局域网里") if lan else ("the Agent Computer" if en else "Agent Computer 上")
                out = {"status": "none", "candidates": [],
                       "reason": f"No running model engine found on {where}." if en else f"{where}没有找到在运行的模型引擎。"}
        if out["status"] in ("ok", "already"):
            _reset_streaks(st)
        elif any(is_transient_loading(x) for x in engines):
            # 引擎还在 starting / installing（本地大模型冷加载要几分钟）：不计入三振，只推进加载退避阶梯
            st["fail_streak"] = 0
            st["streak_logged"] = False
            st["loading_streak"] = min(len(KICK_BACKOFF_S) - 1, int(st.get("loading_streak") or 0) + 1)
        elif auto:
            # 用共享实时计数累加，别拿进入时的本地快照覆盖并发显式重试 / 清理后的计数
            st["loading_streak"] = 0
            st["fail_streak"] = min(FAIL_STREAK_MAX, int(st.get("fail_streak") or 0) + 1)
        st["last"] = {"status": out["status"], "reason": out["reason"], "at": int(time.time() * 1000)}
        return out
    finally:
        st["running"] = False
        app.bus.emit("models.updated", {"autosetup": st["last"]["status"] if st["last"] else None})


def install_failed(app: "App") -> bool:
    """最近一次安装是不是失败 / 取消态（取消也落成 failed + fail_code=cancelled）。失败卡片出来之后，自动接模型不许再动。"""
    try:
        return install_progress(app)["state"] == "failed"
    except (OSError, ValueError):  # 读进度读崩了不该拦住正常接入（读不到就当没失败）
        return False


def kick(app: "App", force: bool = False) -> bool:
    """自动触发：只在 pam serve 里（attach 过）且没关开关时；节流 KICK_EVERY。返回这次有没有起后台任务。"""
    st = _state(app)
    if force:
        # 强制触发来自启动 / 安装完成或用户显式动作：这是新的引擎生命周期，先清三振再判上限，
        # 否则之前 fail_streak 到 3 后自动接入会永久卡死。
        _reset_streaks(st)
    rec = st.get("recovery")
    if isinstance(rec, dict) and rec.get("state") == "running":
        return False
    streak = int(st.get("fail_streak") or 0)
    if streak >= FAIL_STREAK_MAX:
        if not st.get("streak_logged"):
            st["streak_logged"] = True
            logger.info("autosetup 暂停：连续 %d 次没接上模型来源，等用户显式调用 models.autosetup", FAIL_STREAK_MAX)
        return False
    interval = kick_interval(max(streak, int(st.get("loading_streak") or 0)))
    if st.get("starting") or not (st["auto"] and st["cfg"].engine_autosetup) or st["running"] or (not force and time.monotonic() - st["kicked"] < interval):
        return False
    if install_failed(app):
        # 安装失败 / 取消之后：自动接入一律不跑（失败卡片要留给用户点「重试」）。
        # 用户点重试成功了才会再走这条路，或用户自己点「让 Familiar 帮我配」（RPC 直接调 autosetup）。
        if not st.get("failed_logged"):  # 每 30 秒一拍：同一次失败只记一条，别把 Core 日志刷成 2880 行/天
            st["failed_logged"] = True
            logger.info("autosetup 跳过：最近一次安装是失败态，等用户点重试")
        return False
    st["failed_logged"] = False
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    st["kicked"] = time.monotonic()
    bg.spawn(autosetup(app, auto=True), name="engines.auto")
    return True


def attach(app: "App") -> None:
    """pam serve 启动时调：打开自动触发并立刻跑一次（装完就能聊，不等客户端来问）；Core 重启前起的引擎安装还在跑就接着盯，装完马上接上。"""
    _state(app)["auto"] = True
    if app.modules.enabled("model_sources"):
        kick(app, force=True)
    _, pid = _install_files(app)
    if _alive(pid):
        try:
            expected = _pid_text(pid)
            bg.spawn(_watch_install(app, pid, None, expected_pid=expected), name="engines.watch_install")
        except RuntimeError:  # 没有事件循环：装完由下一次自动查找接上
            pass


# ---------- 在这台机器上装 Strata（core/scripts/install_engine.sh，proto/CONTRACT.md「装推理引擎」）----------
# Core 就装在那台 GPU 机器上：各端点「安装推理引擎」= models.engine_install，脚本在后台跑（新会话，Core 重启也不断），
# 输出进 <data>/logs/engine-install.log；models.engine_progress 读日志里最后一次安装的 STEP / PROGRESS 行，text 由脚本拼好，各端原样显示。
# PROGRESS 行里的数值（done_gb / total_gb / mbps / eta_min / percent / step_index / step_total / stage）另外解析成结构化字段：
# 端上要画进度条，只看一句 text 只能显示一个灰按钮。text 照样返回，老端不受影响。
INSTALL_SCRIPT = respath.core_dir() / "scripts" / "install_engine.sh"
INSTALL_LOG = "engine-install.log"
RUN_MARK = "\n### 安装推理引擎 "  # 每次安装在日志里的分隔行（脚本自己的步骤行是「==> [id] …」，不能用它）
INSTALL_STEPS = {"detect": "检测显卡和内存", "plan": "选模型", "terminal": "安装 Strata", "model": "下载引擎和模型", "unit": "设置开机自动启动", "wait": "第一次加载模型"}
# 脚本的步 → 端上进度条用的阶段（枚举写死在 proto/CONTRACT.md，不跟着脚本的步名走）：
# terminal 是拉引擎本体，算 download；其余同名。认不出的步不给 stage，端上就还是只显示 text。
INSTALL_STAGE = {"detect": "detect", "plan": "plan", "terminal": "download", "model": "model", "unit": "unit", "wait": "wait"}
INSTALL_ORDER = ("detect", "plan", "terminal", "model", "unit", "wait")  # 脚本 step() 的固定顺序：脚本没给序号时按它推刻度
STAGES = ("detect", "plan", "download", "model", "unit", "wait", "done")
PROGRESS_NUMS = ("percent", "done_gb", "total_gb", "mbps", "eta_min")
PROGRESS_INTS = ("step_index", "step_total")
STAGE_WORDS = (("检测", "detect"), ("选模型", "plan"), ("下载", "model"), ("已下", "model"), ("加载", "wait"), ("开机", "unit"), ("自动启动", "unit"))

# 装引擎的子进程要吃到的镜像 / 代理变量：subproc 的 run / start 都过 oscompat.child_env 的白名单（C5-11），
# 名单外的一律不继承 —— 后端进程 env 里明明有 STRATA_FEED，UI 触发的安装子进程却看不到，于是永远走官方 GitHub 默认源
# （heyi-141 真机验收第 1 条：黑洞源只有后端直接触发才生效）。这里显式带上，没设就一条都不加。
INSTALL_ENV_VARS = ("STRATA_FEED", "STRATA_DATA_DIR", "STRATA_BIN_DIR", "HF_ENDPOINT", "HF_HOME", "HF_HUB_ENDPOINT", "MODELSCOPE_ENDPOINT",
                    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "all_proxy", "no_proxy")
# 日志里「镜像源：…」这一行看哪几个：下载源优先，其次 HF / ModelScope 端点；代理不进这一行（它是通道不是源）
MIRROR_VARS = ("STRATA_FEED", "HF_ENDPOINT", "HF_HUB_ENDPOINT", "MODELSCOPE_ENDPOINT")
URL_USERINFO = re.compile(r"^(?P<scheme>[a-z][a-z0-9+.-]*://)[^/@\s]+@", re.I)


def install_env() -> dict:
    """装引擎子进程要显式带上的变量：只带后端进程 env 里真有值的（一个都没设就是空 dict，子进程 env 与改动前一模一样）。"""
    return {k: v for k in INSTALL_ENV_VARS if (v := os.environ.get(k))}


def _mask(value: str) -> str:
    """日志里只留主机和路径：http://user:token@mirror/seed → http://***@mirror/seed（凭据不进日志，排障只要看是哪个源）。"""
    return URL_USERINFO.sub(lambda m: m.group("scheme") + "***@", str(value or "").strip())[:300]


def mirror_note() -> str:
    """安装日志里那一行「镜像源：<值或 默认>」：STRATA_FEED 优先（那就是真正的下载源），
    只有 HF / ModelScope 端点时如实写「默认」再加一句是哪个变量（GitHub 源没被替换，别让人以为换过了）。"""
    for k in MIRROR_VARS:
        v = os.environ.get(k)
        if v:
            return f"镜像源：{_mask(v)}" if k == "STRATA_FEED" else f"镜像源：默认（{k}={_mask(v)}）"
    return "镜像源：默认"


def stage_of(name: str) -> str | None:
    """脚本的步名 / 阶段名 → 固定的七个阶段之一。认不出返回 None（不编一个枚举外的值给端上）。"""
    n = (name or "").strip().lower()
    return n if n in STAGES else INSTALL_STAGE.get(n)


def _num(v) -> float | None:
    """PROGRESS 里的数：数字或数字串（带 % 也认）才认，别的一律 None——不拿 0 冒充实测值。"""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        x = float(v)
    elif isinstance(v, str):
        try:
            x = float(v.strip().rstrip("%").strip())
        except ValueError:
            return None
    else:
        return None
    return x if math.isfinite(x) else None


def _count(v) -> int | None:
    x = _num(v)
    return None if x is None or x < 1 else int(x)


def progress_fields(payload: str) -> dict:
    """PROGRESS: 后面那截 → 结构化字段（外加脚本的 text 原文）。
    JSON 和 `k=v k=v` 两种形状都收（脚本换写法不用改这里）：多出来的键忽略，缺的键不出现，两样都读不出返回 {}。
    这里只做「读得懂就读」，任何解析失败都只是少几个字段，绝不抛——安装进度读崩了比没进度更糟。"""
    s = (payload or "").strip()
    if not s:
        return {}
    raw: dict = {}
    if s[:1] in "{[":
        try:
            d = json.loads(s)
        except ValueError:
            d = None
        if isinstance(d, dict):
            raw = d
    if not raw and "=" in s:  # k=v：空格 / 逗号 / 分号都当分隔（一行一段或整行挤一起都行）
        for tok in re.split(r"[\s,;]+", s):
            k, eq, v = tok.partition("=")
            if eq and k.strip():
                raw[k.strip().strip("\"'")] = v.strip().strip("\"'")
    out: dict = {}
    for k in PROGRESS_NUMS:
        x = _num(raw.get(k))
        if x is not None:
            out[k] = x
    for k in PROGRESS_INTS:
        n = _count(raw.get(k))
        if n is not None:
            out[k] = n
    st = stage_of(str(raw.get("stage") or raw.get("step") or ""))
    if st:
        out["stage"] = st
    if raw.get("text"):
        out["text"] = str(raw["text"])
    return out


def _stage_from_hint(idx: int | None, text: str) -> str | None:
    """脚本没给阶段（老日志、或只有 k=v 的 PROGRESS）时推一个：先按序号对脚本的固定顺序，再退到文本关键词。"""
    if idx and 1 <= idx <= len(INSTALL_ORDER):
        return stage_of(INSTALL_ORDER[idx - 1])
    for word, name in STAGE_WORDS:
        if word in (text or ""):
            return name
    return None


def _install_argv(*args: str) -> list[str] | None:
    """装引擎的命令：Linux / Mac 跑 install_engine.sh，Windows 跑 pam.model.engine_win（同一套参数和输出协议）；这台 Familiar 不带脚本返回 None。"""
    if _nt():
        return [sys.executable, "-m", "pam.model.engine_win", *args]
    if not INSTALL_SCRIPT.is_file():
        return None
    return ["bash", str(INSTALL_SCRIPT), *args]


def _install_files(app: "App") -> tuple[Path, Path]:
    d = app.cfg.data_dir / "logs"
    return d / INSTALL_LOG, d / "engine-install.pid"


_ENGINE_DIAGNOSTIC = re.compile(
    r"[\r\n{}]|Traceback|\b\w+(?:Error|Exception)\b|error:|\bHTTP\s+\d{3}\b|[A-Z]:[\\/]|(?:^|[\s（：])/(?:[^/\s]+/)+|"
    r"https?://|\.log\b|\.toml\b|\.ps1\b|strata launch|install_engine|(?:STRATA|ENGINE|PAM)_[A-Z_]+|%\w+%", re.I)


def _install_issue(code: str, lang: str, plan: dict | None = None) -> str:
    p = plan or {}
    if code == "disk" and p.get("disk_free_gb") is not None and p.get("disk_need_gb"):
        free, need = p["disk_free_gb"], p["disk_need_gb"]
        return f"Only {free} GB free. Installation requires {need} GB." if lang == "en" else f"磁盘只剩 {free} GB，安装需要 {need} GB。"
    if code == "memory_untested" and p.get("mem_gb"):
        return (f"This model has not been tested with {p['mem_gb']} GB of memory." if lang == "en"
                else f"这个模型尚未在 {p['mem_gb']} GB 内存上测试。")
    issues = {
        "network": ("下载没完成。", "The download did not finish."),
        "permission": ("没有权限写安装位置。", "Cannot write to the installation folder."),
        "disk": ("磁盘空间不够。", "There is not enough disk space."),
        "startup": ("引擎没能启动。", "The engine failed to start."),
        "gpu_unsupported": ("Agent Computer 不支持这个引擎。", "The Agent Computer does not support this engine."),
        "memory": ("内存不足。", "There is not enough memory."),
        "manual_model": ("需要手动准备模型文件。", "This GPU requires local model files."),
        "os_version": ("系统版本过低。", "The operating system is too old."),
        "cancelled": ("已取消安装。", "Installation cancelled."),
    }
    zh, en = issues.get(code, ("引擎安装未完成。", "Engine installation did not finish."))
    return en if lang == "en" else zh


async def install_plan(model: str | None, *, allow_untested: bool = False, lang: str = "zh") -> dict:
    """install_engine.sh --plan：这台机器装哪个模型、下载多大、要多久（只读）。装不了时多 fail_code / fail_text（同 install_progress）。
    download_gb 是下载总量，disk_need_gb 是安装所需磁盘，vram_gb 是卡容量，vram_need_gb 是预计显存需求。
    model 显式传 None 表示让安装器自动选。"""
    out = await _install_plan(model, allow_untested=allow_untested, lang=lang)
    return _present_install_plan(out, lang)


def _present_install_plan(raw: dict, lang: str) -> dict:
    """恢复检查和独立安装计划共用同一套提示，保留安装器计算的资源数字。"""
    out = dict(raw)
    if out.get("ok") is False:
        code = fail_code(str(out.get("class") or out.get("fail_code") or ""))
        # 未实测的 Mac 由页面提供确认按钮。脚本的 next 是命令行用法，不能和按钮重复显示。
        next_step = None if code == "memory_untested" else out.get("next") or out.get("fail_text") or None
        reason = str(out.get("reason") or "")
        if _ENGINE_DIAGNOSTIC.search(reason) or (lang == "en" and re.search(r"[一-鿿]", reason)):
            out["reason"] = (_install_issue(code, lang, out) if code != "unknown" else
                             "Could not read the installation plan." if lang == "en" else "无法读取安装计划。")
        if next_step and (_ENGINE_DIAGNOSTIC.search(next_step) or (lang == "en" and re.search(r"[一-鿿]", next_step))):
            next_step = engine_win.next_for(code, lang=lang)
        out = {**{k: v for k, v in out.items() if k not in ("class", "next")}, "fail_code": code, "fail_text": next_step}
    elif lang == "en" and out.get("download_gb") and out.get("disk_need_gb") and out.get("minutes"):
        out["text"] = f"Download about {out['download_gb']} GB. Allow {out['disk_need_gb']} GB of disk space and about {out['minutes']} minutes."
        if out.get("vram_warning"):
            out["vram_warning"] = "Free up GPU memory before installing."
    return out


async def _install_plan(model: str | None, *, allow_untested: bool = False, lang: str = "zh") -> dict:
    en = lang == "en"
    update = "Update Familiar and try again." if en else "请更新 Familiar 后重试。"
    want = str(model or "").strip()
    argv = _install_argv("--plan", *(["--model", want] if want else []), *(["--allow-untested"] if allow_untested else []))
    if argv is None:
        return {"ok": False, "reason": "This version cannot install engines." if en else "当前版本无法安装模型引擎。", "class": "unknown", "next": update}
    timeout_s = WIN_PLAN_TIMEOUT_S if _nt() else 30
    try:
        # 和 install_start 带同一份变量：--plan 走的这条路也要和后端进程看到同一个镜像 / 代理（否则「计划」与「真装」用的源不一致）
        rc, out, _, _ = await subproc.run(argv, timeout_s, allow_vars=INSTALL_ENV_VARS)  # 超时 / 被取消整组结束（M-06）
    except asyncio.TimeoutError:
        return {"ok": False, "reason": f"The Agent Computer check timed out after {timeout_s} seconds." if en else f"检查 Agent Computer 超时（{timeout_s} 秒）。",
                "class": "unknown", "next": "Try again later." if en else "请稍后重试。"}
    except OSError as e:
        logger.warning("engine plan failed to start: %s", e)
        return {"ok": False, "reason": "Could not start the installer." if en else "无法启动安装程序。", "class": "unknown", "next": update}
    text = out.decode("utf-8", "replace").strip()
    try:
        return json.loads(text.splitlines()[-1])
    except (ValueError, IndexError):
        logger.warning("invalid engine plan (exit %s)", rc)
        return {"ok": False, "reason": "Could not read the installation plan." if en else "无法读取安装计划。", "class": "unknown", "next": update}


def _alive(pid_file: Path) -> bool:
    try:
        return oscompat.pid_alive(int(pid_file.read_text(encoding="utf-8").strip()))
    except (OSError, ValueError):
        return False


FAIL_CODES = ("network", "disk", "permission", "gpu_unsupported", "os_version", "memory", "memory_untested", "manual_model", "startup", "cancelled", "unknown")


def fail_code(cls: str) -> str:
    """安装失败的结构化类别（枚举）：脚本的 FAILURE 行给什么类就是什么类，不在枚举里的记 unknown。"""
    return cls if cls in FAIL_CODES else "unknown"


def _progress_none() -> dict:
    """还没开始装时的空进度：结构化字段一律 None（缺就是没有，不拿 0 冒充）。text 保留老端那句空的。"""
    return {"state": "idle", "step": "", "text": "",
            "percent": None, "done_gb": None, "total_gb": None, "mbps": None, "eta_min": None,
            "step_index": None, "step_total": None, "stage": None}


def install_progress(app: "App") -> dict:
    """最近一次安装的进度：state = idle / running / done / failed，step 和给人看的 text（脚本的 PROGRESS 行优先），
    外加 PROGRESS 行里的数值（percent / done_gb / total_gb / mbps / eta_min / step_index / step_total / stage）。"""
    log, pid = _install_files(app)
    if not log.is_file():
        return _progress_none()
    with log.open("rb") as r:
        r.seek(0, os.SEEK_END)
        r.seek(max(0, r.tell() - 200_000))
        tail = r.read().decode("utf-8", "replace")
    run = tail[tail.rfind(RUN_MARK):] if RUN_MARK in tail else tail
    step, text, err, done, cls, nxt = "", "", "", False, "", ""
    vals: dict = {}
    for line in run.splitlines():
        line = line.strip()
        if line.startswith("STEP:start:"):
            # 新的 STEP 开始 = 上一次失败之后的「重试 / 下一步」：把上一次的失败原因清掉，别让上一轮的 fail 一直压着状态
            step, text, err, cls, nxt = line[11:], "", "", "", ""
        elif line.startswith("FAILURE:"):  # 失败原因分类和下一步（STEP:fail 前一行）
            try:
                f = json.loads(line[8:])
                cls, nxt = str(f.get("class") or ""), str(f.get("next") or "")
            except ValueError:
                pass
        elif line.startswith("STEP:fail:"):
            step, _, err = line[10:].partition(":")
        elif line == "STEP:done:wait":
            done = True
        elif line.startswith("PROGRESS:"):
            f = progress_fields(line[9:])
            text = f.pop("text", "") or text
            # 只覆盖这一行自己带的字段：脚本某一行少给几个数（比如 wait 阶段没有 mbps），不会把前面已经算出来的抹成 None
            vals.update(f)
    running = _alive(pid)
    # 状态优先级（契约）：STEP:fail: / FAILURE: 一旦落盘就立刻 failed —— 不能被 _alive(pid) 压成 running。
    # 原来这里是 "running" if running ...：脚本失败退出、pid 文件还没清（或者进程正卡在退出里）时，
    # 前端会一直显示「安装中」直到 PID 被复用/机器重启，用户看不到任何原因。failed > done > running > idle。
    failed_now = bool(err) or bool(cls)
    state = "failed" if failed_now else "done" if done else "running" if running else "failed" if step else "idle"
    if state == "failed" and not err:
        err = "安装中途停了（机器重启或进程被结束），点重试会接着已经下好的部分继续"
    label = INSTALL_STEPS.get(step, step)
    failed = state == "failed"
    code = fail_code(cls) if failed else None
    idx, total = vals.get("step_index"), vals.get("step_total")
    if idx is None and step in INSTALL_ORDER:  # 脚本没给序号就按它的固定顺序推：进度条要有刻度，空着就画不出来
        idx, total = INSTALL_ORDER.index(step) + 1, total or len(INSTALL_ORDER)
    # PROGRESS 行自己说的阶段优先（脚本最清楚这一步在干什么），其次按 STEP:start 的步名推
    stage = vals.get("stage") or stage_of(step)
    if idx is not None and idx > (total or idx):  # 序号比总步数还大当没有（日志被截断 / 脚本换了步数），不硬画
        idx = None
    if stage is None and state != "done":
        stage = _stage_from_hint(idx, text or err)
    pct = None
    if state == "done":  # 装完了就是 100%：总大小和已下大小这时已经不相等（还有预留给依赖的部分）
        pct = 100.0
    else:
        pct = vals.get("percent")
        done_gb, total_gb = vals.get("done_gb"), vals.get("total_gb")
        if pct is None and done_gb is not None and total_gb:
            pct = done_gb / total_gb * 100  # 脚本没给 percent 就从实测的已下 / 总量算
        if pct is not None:
            pct = round(min(100.0, max(0.0, pct)), 1)  # 脚本算出来的数可能因为估算偏差越界：夹紧再给端上
    lang = locale.effective(app)
    if lang == "en":
        label = {"detect": "Checking hardware", "plan": "Choosing a model", "terminal": "Installing Strata",
                 "model": "Downloading the engine and model", "unit": "Setting up automatic startup", "wait": "Loading the model"}.get(step, "")
        text = label
    if failed:
        if lang == "en" or not re.search(r"[一-鿿]", err) or _ENGINE_DIAGNOSTIC.search(err):
            err = _install_issue(code, lang)
        if nxt and (lang == "en" or _ENGINE_DIAGNOSTIC.search(nxt)):
            nxt = engine_win.next_for(code, lang=lang)
    done_text = "Engine installed. Connecting…" if lang == "en" else "推理引擎装好了，正在接上"
    preparing = "Preparing…" if lang == "en" else "正在准备…"
    return {"state": state, "step": step, "step_label": label, "error": err or None,
            "fail_code": code, "fail_text": (nxt or None) if failed else None,  # 端上只按 fail_code 取显示、fail_text 是脚本给的下一步，不再自己分类
            "text": done_text if state == "done" else err if state == "failed" else text or (f"{label}…" if label else preparing),
            "percent": pct,
            "done_gb": vals.get("done_gb"), "total_gb": vals.get("total_gb"),
            "mbps": vals.get("mbps"), "eta_min": vals.get("eta_min"),
            "step_index": idx, "step_total": total,
            "stage": "done" if state == "done" else stage or None}


def _pid_text(pid_file: Path) -> str | None:
    try:
        return pid_file.read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


async def _watch_install(app: "App", pid_file: Path, recovery_op: dict | None = None, *, expected_pid: str | None = None) -> None:
    from . import recovery
    op_id = recovery_op.get("operation_id") if isinstance(recovery_op, dict) else None
    use_op = bool(op_id and recovery_op.get("mode") == "use")
    if expected_pid is None:
        expected_pid = _pid_text(pid_file)
    last = ""
    try:
        while True:
            cur_pid = _pid_text(pid_file)
            if cur_pid != expected_pid:
                # PID 文件已属于新的安装任务（或被别的入口清掉）：旧 watcher 不读新进度、不删新 PID 文件
                if use_op:
                    rec_cur = recovery._current_op(app)
                    if isinstance(rec_cur, dict) and rec_cur.get("operation_id") == op_id and rec_cur.get("state") == "running":
                        recovery.finish_operation(app, op_id, "cancelled", reason_code="install_replaced", stage="installing")
                return
            if not _alive(pid_file):
                break
            p = install_progress(app)
            if p["state"] != last:
                last = p["state"]
                app.bus.emit("models.updated", {"engine_install": p["state"], "engine_progress": p})
            await asyncio.sleep(3)
        # 只有仍属于本任务的 PID 文件才清理
        if _pid_text(pid_file) == expected_pid:
            pid_file.unlink(missing_ok=True)
        p = install_progress(app)
        app.bus.emit("models.updated", {"engine_install": p["state"], "engine_progress": p})
        if p["state"] == "done":
            _reset_streaks(_state(app))
        if use_op:
            cur_op = recovery._current_op(app)
            if not (isinstance(cur_op, dict) and cur_op.get("operation_id") == op_id and cur_op.get("state") == "running"):
                return
            if p["state"] == "done":
                recovery.advance_operation(app, op_id, "verifying")
                try:
                    ok = await recovery.complete_install_use(app, operation_id=op_id,
                                                             port=(cur_op or {}).get("port"))
                except asyncio.CancelledError:
                    recovery.finish_operation(app, op_id, "cancelled", reason_code="cancelled", stage="verifying")
                    raise
                except (RuntimeError, OSError, ValueError, TypeError, LookupError, AttributeError, sqlite3.DatabaseError) as exc:
                    logger.warning("engine verification after installation failed: %s", exc)
                    recovery.finish_operation(app, op_id, "failed", reason_code="verify_failed", stage="verifying",
                                              error="Model verification failed after installation." if locale.effective(app) == "en" else "安装后验证失败，请重新检查模型。")
                    return
                if not ok:
                    cur_op = recovery._current_op(app)
                    if isinstance(cur_op, dict) and cur_op.get("operation_id") == op_id and cur_op.get("state") == "running":
                        recovery.finish_operation(app, op_id, "failed",
                                                  reason_code=str(cur_op.get("reason_code") or "no_chat_model"),
                                                  stage="verifying")
            elif p["state"] == "failed":
                if p.get("fail_code") == "cancelled":
                    recovery.finish_operation(app, op_id, "cancelled", reason_code="cancelled", stage="installing")
                else:
                    recovery.finish_operation(app, op_id, "failed",
                                              reason_code=str(p.get("fail_code") or "install_failed"), stage="installing",
                                              error=p.get("error"))
            else:
                recovery.finish_operation(app, op_id, "failed", reason_code="install_failed", stage="installing")
        elif p["state"] in ("done", "running"):
            kick(app, force=True)
    except asyncio.CancelledError:
        if use_op:
            recovery.finish_operation(app, op_id, "cancelled", reason_code="cancelled", stage="installing")
        raise
    except Exception:
        if use_op:
            recovery.finish_operation(app, op_id, "failed", reason_code="install_failed", stage="installing")
        raise
    finally:
        st = _state(app)
        if recovery_op and isinstance(st.get("install_op"), dict) and st["install_op"].get("operation_id") == op_id:
            st.pop("install_op", None)
        if use_op:
            cur_op = recovery._current_op(app)
            if isinstance(cur_op, dict) and cur_op.get("operation_id") == op_id and cur_op.get("state") == "running":
                recovery.finish_operation(app, op_id, "failed", reason_code="install_failed", stage="installing")


async def install_start(app: "App", model: str = "", allow_untested: bool = False, *, recovery_op: dict | None = None) -> dict:
    """后台跑 install_engine.sh --yes。已经在装就不再起第二个。用户点了按钮 / 在审批卡上点了允许才调。"""
    if model and not re.fullmatch(r"[\w.:/@+\-]+", model):
        return {"started": False, "error": "Choose a valid model." if locale.effective(app) == "en" else "请重新选择要安装的模型。"}
    cmd = _install_argv("--yes", *(["--model", model] if model else []), *(["--allow-untested"] if allow_untested else []))
    if cmd is None:
        return {"started": False, "error": "Update Familiar to install an engine." if locale.effective(app) == "en" else "请先更新 Familiar 再安装引擎。"}
    log, pid = _install_files(app)
    st = _state(app)
    if _alive(pid) or st.get("installing"):  # installing：已经有一个在 await 起进程、pid 文件还没写（两个端同时点「安装」）
        return {"started": False, "running": True, **install_progress(app),
                **({"operation_id": (st.get("install_op") or {}).get("operation_id")} if st.get("install_op") else {})}
    st["installing"] = True  # 先占位再起：await 期间第二个调用进不来（selfupdate.apply 同一个写法）
    p = None
    expected_pid = None
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("ab") as w:
            w.write(f"{RUN_MARK}{time.strftime('%F %T')} {' '.join(cmd)}\n".encode())
            # 这一行是排障入口：装的到底是哪个源。写在这里而不是等子进程自己说 —— 子进程起不来、脚本被换掉、或第一步就失败时，只剩这一行。
            w.write(f"{mirror_note()}\n".encode())
            w.flush()
            p = await subproc.start(cmd, stdout=w, stderr=subproc.STDOUT, stdin=subproc.DEVNULL, detach=True, outlive=True,
                                    env=install_env(), allow_vars=INSTALL_ENV_VARS)  # 句柄自己收尸，_alive 不会被僵尸骗成一直为真
        pid.write_text(str(p.pid), encoding="utf-8")
        expected_pid = str(p.pid)
    except BaseException:
        if p is not None:
            try:
                oscompat.stop_tree(int(p.pid), 2)
            except (OSError, ValueError, TypeError):
                pass
            try:
                pid.unlink(missing_ok=True)
            except OSError:
                pass
        raise
    finally:
        st["installing"] = False
    op_owner = None
    if recovery_op is not None:
        op_owner = {**dict(recovery_op), "pid": p.pid}
        st["install_op"] = dict(op_owner)
    _reset_streaks(st)
    bg.spawn(_watch_install(app, pid, op_owner, expected_pid=expected_pid), name="engines.watch_install")
    return {"started": True, **install_progress(app), **({"operation_id": op_owner.get("operation_id")} if op_owner else {})}


CANCELLED = "已取消安装。已经下好的部分留着，点重试会接着下"


def install_cancel(app: "App", grace: float = 5.0) -> dict:
    """取消正在跑的引擎安装：脚本起在自己的进程组里（start_new_session），整组先 TERM、等 grace 秒还在再 KILL（oscompat.stop_tree），
    日志里记一行 STEP:fail:<当前步>:已取消，进度按失败显示、可以重试。没在装返回 cancelled=False。"""
    log, pid = _install_files(app)
    if not _alive(pid):
        return {"cancelled": False, **install_progress(app)}
    step = install_progress(app)["step"] or "plan"
    try:
        oscompat.stop_tree(int(pid.read_text(encoding="utf-8").strip()), grace)
    except (OSError, ValueError):
        pass
    with log.open("ab") as w:
        w.write(("FAILURE:" + json.dumps({"step": step, "class": "cancelled", "next": "点重试会接着已经下好的部分继续"}, ensure_ascii=False) + f"\nSTEP:fail:{step}:{CANCELLED}\n").encode())
    pid.unlink(missing_ok=True)
    st = _state(app)
    rec = st.get("recovery")
    if isinstance(rec, dict) and rec.get("action") == "install_and_use" and rec.get("state") == "running":
        owner = st.get("install_op") if isinstance(st.get("install_op"), dict) else {}
        if not owner or owner.get("operation_id") == rec.get("operation_id"):
            try:
                from . import recovery
                recovery.finish_operation(app, rec.get("operation_id"), "cancelled", reason_code="cancelled", stage="installing")
            except (OSError, ValueError, TypeError, LookupError, RuntimeError, AttributeError, sqlite3.DatabaseError):
                pass
    if isinstance(st.get("install_op"), dict):
        st.pop("install_op", None)
    app.bus.emit("models.updated", {"engine_install": "failed", "engine_progress": install_progress(app)})
    return {"cancelled": True, **install_progress(app)}


# ---------- 启停 Familiar 装的引擎（setup.engine start / stop / restart 用）----------
# 装引擎时写的标记（familiar-install.json，by=familiar）记着启动项种类：systemd 的仍走 systemctl --user（setup_tools 原来的路径）；
# launchd（Mac）、runkey（Windows）、runtime（没有 systemd 的 Linux）没有「单元」可 systemctl，这里按标记拼命令。
def _raw_marker_dirs() -> list[Path]:
    home = Path(os.path.expanduser("~"))
    raw = [Path(os.environ["STRATA_DATA_DIR"])] if os.environ.get("STRATA_DATA_DIR") else []
    if os.environ.get("LOCALAPPDATA"):
        raw.append(Path(os.environ["LOCALAPPDATA"]) / "Strata")
    raw += [Path(os.environ.get("XDG_DATA_HOME") or home / ".local" / "share") / "strata", home / ".local" / "share" / "strata"]
    return raw


def _marker_dirs() -> list[Path]:
    raw = _raw_marker_dirs()
    out: list[Path] = []
    seen: set[str] = set()
    for p in raw:
        try:
            key = os.path.normcase(os.path.realpath(str(p)))
        except OSError:
            key = os.path.normcase(str(p))
        if key in seen:
            continue
        seen.add(key)
        out.append(p)
    return out


def familiar_marker() -> dict | None:
    for d in _marker_dirs():
        try:
            m = json.loads((d / "familiar-install.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(m, dict) and m.get("by") == "familiar":
            return m
    return None


def _uid() -> int:
    """当前用户的 uid（launchctl 的 gui/<uid> 域）：取家目录属主，Windows 上不会走到这里。"""
    try:
        return os.stat(os.path.expanduser("~")).st_uid
    except OSError:
        return 501


def control_cmds(op: str, m: dict) -> list[list[str]] | None:
    """按标记给出 start / stop / restart 要依次跑的命令；systemd 或标记不全返回 None（交给原来的 systemctl 路径）。"""
    kind, exe, preset = (m.get("service") or {}).get("kind"), str(m.get("strata_bin") or ""), str(m.get("preset") or "familiar-engine")
    if not exe or kind not in ("launchd", "runkey", "runtime"):
        return None
    stop = [exe, "runtime", "stop", "--profile", preset] if kind == "runtime" else [exe, "launch", "--stop"]
    start = {"runtime": [exe, "runtime", "start", "--profile", preset, "--wait", "0", "--shutdown-timeout", "45", "--quiet"],
             "launchd": ["launchctl", "kickstart", "-k", f"gui/{_uid()}/{(m.get('service') or {}).get('name') or 'uk.yoliyoli.pam-engine'}"],
             "runkey": [exe, "launch", "--preset", preset, "--no-tui", "--yes"]}[kind]
    return {"start": [start], "stop": [stop], "restart": [stop, start]}.get(op)


# ---------- 启动停着的引擎（models.engine_start，各端「启动」按钮）----------
# 端上只报 kind：命令一律由 Core 按服务端认出来的形态（detect_engines.sh 的 start_cmd、Familiar 自己的安装标记）重新拼 argv，
# 从 start_cmd 里只取单元名 / 容器名，两者都要过字符白名单。端上传来的任何字符串都不进 argv，也不经过 shell。
#
# 「用户手动点启动」和「自动拉起」是两条判定，故意分叉：
# - 自动拉起（detect_engines.sh 的 auto_start → autosetup / 开机自动接）：没人看着，失败就是白占一遍 CPU/显存和下载流量，
#   所以脚本那边更严（没扫到权重、多个模型没选、按 AUTO_START_MEM_FACTOR 算不下就一律不动）。
# - 手动点启动（这里）：用户在等结果，权重很可能不在默认 ~/.cache/huggingface（自定义路径、Ollama manifests、别的盘、还没下完），
#   引擎自己也会按启动参数去下，所以「没扫到权重」不构成拒绝理由。只有两条能拒：busy（同机已有别的本机推理引擎在跑）、
#   vram（拿得到实测权重和实测空闲显存/内存，且权重明显放不下才拦）。
ENGINE_START_LOG = "engine-start.log"
UNIT_RE = re.compile(r"[\w@.:\-]{1,200}")            # systemd 单元名
CONTAINER_RE = re.compile(r"[A-Za-z0-9][\w.:\-]{0,199}")   # docker 容器名
SYSTEMCTL_START = re.compile(r"systemctl\s+(--user\s+)?start\s+(.*)$")
DOCKER_START = re.compile(r"docker\s+start\s+(.*)$")
START_REASONS = ("busy", "vram")  # 手动启动只认这两条拒绝理由（契约枚举）：busy 有别的引擎在跑，vram 实测放不下
VRAM_FACTOR = 1.0                 # 手动这条路只拦「权重本身就放不进空闲显存」；自动那条另有 AUTO_START_MEM_FACTOR（1.2，含 KV 余量）

# ---------- 启动后跟踪（消灭 fire-and-forget）----------
# 启动命令是 detach 出去的（模型加载要几分钟，不能卡住 RPC），所以「到底起没起来」必须另有人盯：
# 后台每 2 秒看一次 docker inspect / systemctl is-active 和端口，容器一退就抓 docker logs --tail 30 提炼真原因，
# 写进 engine-last-start.json 并发 models.updated —— 前端几秒内看到 ValueError: Free memory…，而不是盲等 3 分钟。
START_RECORD = "engine-last-start.json"
START_WATCH_S = float(os.environ.get("ENGINE_START_WATCH_S") or 600)  # 本地大模型冷加载可达数分钟（审计建议 600s，env 可覆盖）
START_LOADING_MAX_S = float(os.environ.get("ENGINE_START_LOADING_MAX_S") or max(START_WATCH_S, 1800.0))  # 容器/单元仍活着加载时的总等待上限
START_ERROR_TTL = 3600.0  # 一小时内的启动失败还挂在引擎条目上；再老的当历史，不吓人
ERROR_RE = re.compile(
    r"ValueError|RuntimeError|AssertionError|Traceback|OutOfMemory|out of memory|OOM|CUDA error|"
    r"Free memory|No available memory|not enough memory|Address already in use|"
    r"could not|failed to|Error:|error:", re.I)
START_FAIL_NEXT = "看容器 / 单元日志里的第一条报错；显存不够就换小一点的模型或调低显存占用比例后重试"


def _start_record(app: "App") -> Path:
    return app.cfg.data_dir / START_RECORD


def _last_start(app: "App") -> dict | None:
    """最近一次「用户点启动」的结果（Core 自己写的，和 install 的进度文件分开）。读不到就是没有，不抛。"""
    try:
        d = json.loads(_start_record(app).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) else None


def _save_start(app: "App", rec: dict) -> None:
    try:
        f = _start_record(app)
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_suffix(".tmp")
        tmp.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
        tmp.replace(f)  # 原子替换：discover 随时可能在读，不能让它读到半个 JSON
    except OSError:
        pass


START_ERROR_CODES: tuple[tuple[str, str], ...] = (
    ("vram", r"out of memory|\boom\b|Free memory|No available memory|not enough memory|CUDA error|memory_utilization"),
    ("port", r"address already in use|port is already allocated|bind.*failed"),
    ("docker", r"Cannot connect to the Docker daemon|docker: |Error response from daemon"),
    ("missing", r"no such file|not found|No such file or directory|权重"),
    ("permission", r"permission denied|operation not permitted|EACCES"),
    ("timeout", r"timed out|timeout|deadline exceeded"),
)


def start_error_code(text: str) -> str:
    """start_error.code：前端按 text 自己也能分类，这里先把同一套关键词归类好（两边判据一致，端上不用自己再猜）。"""
    for code, pat in START_ERROR_CODES:
        if re.search(pat, text or "", re.I):
            return code
    return "unknown"


def _start_summary(code: str, lang: str) -> str:
    causes = {
        "vram": ("显存不足，请换用较小的模型。", "There is not enough GPU memory. Choose a smaller model."),
        "port": ("引擎端口已被占用。", "Another program is using the engine’s port."),
        "docker": ("请先在 Agent Computer 上启动 Docker。", "Start Docker on the Agent Computer first."),
        "missing": ("找不到模型文件，请检查安装位置。", "Model files not found. Check the installation folder."),
        "permission": ("没有权限启动这个引擎。", "You do not have permission to start this engine."),
        "timeout": ("引擎启动超时，请重新检查状态。", "Startup timed out. Check the engine status again."),
    }
    zh, en = causes.get(code, ("引擎启动失败，请检查 Agent Computer 上的引擎。", "The engine failed to start. Check it on the Agent Computer."))
    return en if lang == "en" else zh


def start_error(text: str, log: str, fail_code: str = "startup", fail_text: str = START_FAIL_NEXT) -> dict:
    """从启动记录提取类别。原始日志保留在 Agent Computer，旧端字段不再带日志原文。"""
    code = start_error_code(f"{text}\n{log}")
    summary = _start_summary(code, "zh")
    return {"code": code, "text": summary, "log": "", "fail_code": fail_code,
            "fail_text": None, "error": summary, "tail": ""}


def _start_error_for(last: dict | None, kind: str, *, engine_id: str, port: int | None) -> dict | None:
    """把「最近一次启动失败」映射成引擎条目上的 start_error（炼出来的原因 + 原始尾部日志）。
    只按精确实例归因：engine_id 与 port 必须都匹配；旧记录缺少实例身份时宁可不显示，也不按 kind/端口猜。"""
    if not last or not engine_id or last.get("kind") != kind or last.get("state") != "failed":
        return None
    if last.get("engine_id") != engine_id or last.get("port") != port:
        return None
    try:
        age = time.time() - float(last.get("at") or 0)
    except (TypeError, ValueError):
        age = START_ERROR_TTL + 1
    if age > START_ERROR_TTL:
        return None
    return {**start_error(str(last.get("error") or ""), str(last.get("tail") or ""),
                          str(last.get("fail_code") or "startup"), str(last.get("fail_text") or START_FAIL_NEXT)),
            "at": last.get("at")}


def _script_start_error(se: dict) -> dict | None:
    """容器自己 Exited 时 detect_engines.sh 抓的最后一条报错（docker logs --tail 30）：没有起过就没这个键。"""
    e = str(se.get("start_error") or "").strip()
    return start_error(e, e) if e else None


def _tail_error(text: str, limit: int = 300) -> str:
    """从一段日志尾部挑出最像根因的那一行：显存不足、端口被占、CUDA / Docker 报错最优先；
    只有泛化行（ValueError / Traceback / "Engine core initialization failed. See root cause above."）时才退回它们。
    端上按 text 里的关键字分类（out of memory / address already in use / no such file …），所以先保这些词。"""
    pick, best = "", 9
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        if re.search(r"out of memory|Free memory|No available memory|not enough memory|address already in use|"
                     r"port is already allocated|Cannot connect to the Docker daemon|CUDA error", line, re.I):
            rank = 1
        elif ERROR_RE.search(line):
            rank = 2
        else:
            continue
        if rank <= best:
            best = rank
            pick = line[:limit]
    return pick


async def _docker_state(name: str) -> tuple[str, int, str]:
    """docker inspect 的 (状态, 退出码, 错误)：一次调用拿全，容器名已经过 CONTAINER_RE 校验。"""
    try:
        _, out, _, _ = await subproc.run(["docker", "inspect", "-f", "{{.State.Status}}|{{.State.ExitCode}}|{{.State.Error}}", name], 15)
    except (OSError, asyncio.TimeoutError):
        return "", 0, ""
    line = (out.decode("utf-8", "replace").strip().splitlines() or [""])[0]
    parts = line.split("|")
    status = parts[0].strip() if parts else ""
    try:
        code = int(parts[1]) if len(parts) > 1 and parts[1].strip() else 0
    except ValueError:
        code = 0
    return status, code, (parts[2].strip() if len(parts) > 2 else "")


async def _docker_logs(name: str) -> str:
    """docker logs --tail 30：显式按 UTF-8 解（Windows 控制台代码页是 GBK，不解会把中文报错吞成乱码）。"""
    try:
        _, out, _, _ = await subproc.run(["docker", "logs", "--tail", "30", name], 20)
    except (OSError, asyncio.TimeoutError):
        return ""
    return out.decode("utf-8", "replace")


async def _unit_logs(unit: str, user: bool) -> str:
    argv = ["journalctl", *(["--user"] if user else []), "-u", unit, "-n", "30", "--no-pager", "-o", "cat"]
    try:
        _, out, _, _ = await subproc.run(argv, 20)
    except (OSError, asyncio.TimeoutError):
        return ""
    return out.decode("utf-8", "replace")


async def _container_ports(name: str) -> list[int]:
    """容器实际的宿主端口（和 detect_engines.sh 的 docker_engine_port 同一套判据）：
    host 网络用 --port（SGLang 的 10814 就是这种），否则看 PortBindings 里和 --port 对得上的那条，最后兜底全部映射。
    启动跟踪不能只看常见端口表：10814 这种动态端口不在表里，只看表会把「其实起来了」判成失败。"""
    try:
        _, out, _, _ = await subproc.run(["docker", "inspect", "-f",
                                          "{{.HostConfig.NetworkMode}}|{{json .HostConfig.PortBindings}}|{{json .Args}}", name], 15)
    except (OSError, asyncio.TimeoutError):
        return []
    mode, _, rest = out.decode("utf-8", "replace").strip().partition("|")
    binds, _, args = rest.partition("|")
    # .Args 是紧凑 JSON（"--port","10814"）：引号、逗号、空格都可能夹在中间，所以匹配「--port 后面第一串数字」
    m = re.search(r"--port[\"'=,\s]+(\d{1,5})", args or "")
    inner = int(m.group(1)) if m else None
    ports: list[int] = []
    if mode.strip() == "host" and inner:
        ports.append(inner)
    try:
        d = json.loads(binds) if binds.strip() else {}
    except ValueError:
        d = {}
    if isinstance(d, dict):
        for key, arr in d.items():
            for b in (arr if isinstance(arr, list) else []):
                hp = str((b or {}).get("HostPort") or "") if isinstance(b, dict) else ""
                if not hp.isdigit():
                    continue
                if inner is not None and key.split("/")[0] == str(inner):
                    ports.insert(0, int(hp))
                else:
                    ports.append(int(hp))
    if inner:
        ports.append(inner)
    seen: list[int] = []
    for p in ports:
        if p not in seen:
            seen.append(p)
    return seen


async def _port_ready(kind: str, extra: "list[int] | None" = None, *, port: int | None = None) -> bool:
    """只认本次启动目标的明确端口（受管/容器），并确认是同类服务且有聊天模型；不扫同类其他端口。"""
    ports = [port] if port is not None else list(dict.fromkeys([*(extra or []), *(p for k, p in PORTS if k == kind)]))
    async with httpx.AsyncClient(trust_env=False) as http:
        for pnum in ports:
            got = await _probe_local(http, pnum, "strata" if kind == "strata" else kind)
            if got is None:
                continue
            if kind == "strata":
                if got.get("kind") == "strata" and candidates(got):
                    return True
                continue
            if (got.get("kind") in (kind, "openai", "") or kind == "") and candidates(got):
                return True
    return False


def measured_weights_gb(se: dict) -> float | None:
    """脚本实测的权重大小（GB）：detect_engines.sh 的 local_models[].size_gb（来自 hf_dir_bytes / manifest_bytes / stat）。
    选中的模型优先；有多个模型又没选（needs_choice）就当没有实测值——用户还没定用哪个，拿其中一个大小的去拦是猜。
    但「容器启动参数里配的那一个模型」是实测出来的唯一答案：机器上还躺着 whisper 这类小模型时，
    不能因为它凑成「多个模型」就把权重大小降级成 None —— P11 的 vLLM OOM 就是这么被绕过的。
    一个都没扫到才返回 None：没扫到 ≠ 权重是 0。"""
    rows = [m for m in (se.get("local_models") or []) if isinstance(m, dict) and isinstance(m.get("size_gb"), (int, float))]
    if not rows:
        return None
    sel = se.get("selected_model")
    pick = next((m for m in rows if sel and m.get("name") == sel), None)
    if pick is None:
        # configured=1 是「启动参数 / docker mount 映射出来的那个路径」：只有一个时它就是这台引擎真正要加载的权重
        cfg = [m for m in rows if m.get("configured")]
        if len(cfg) == 1:
            pick = cfg[0]
        elif len(rows) == 1:
            pick = rows[0]
    return float(pick["size_gb"]) if pick else None


def fraction_reserve_gb(machine: dict, frac: float | None) -> float | None:
    """显存预检的第二条依据：容器自己声明的显存占比（--gpu-memory-utilization / --mem-fraction-static）× 单卡总显存。
    权重扫不到时（模型在容器里、宿主机上看不见目录）靠它判「放不放得下」；连占比也没有就返回 None（未知就是未知）。"""
    if not isinstance(frac, (int, float)) or not 0 < float(frac) <= 1:
        return None
    total = [g.get("mem_total_mb") for g in (machine.get("gpus") or []) if isinstance(g, dict) and isinstance(g.get("mem_total_mb"), (int, float))]
    if not total:
        return None
    return round(max(float(v) for v in total) * float(frac) / 1024, 1)


def _free_capacity(machine: dict) -> tuple[float | None, str]:
    """实测的空闲容量（GB）和它来自哪（显存 / 内存）：有显存空闲值就加总显存；Mac 统一内存和没 nvidia-smi 的看 MemAvailable。
    两边都读不到返回 (None, "")——这时不许拒（没有实测值就没有依据）。"""
    gpus = [g for g in (machine.get("gpus") or []) if isinstance(g, dict)]
    free_mb = [g.get("mem_free_mb") for g in gpus if isinstance(g.get("mem_free_mb"), (int, float))]
    if free_mb:
        return round(sum(float(v) for v in free_mb) / 1024, 1), "显存"
    mem = machine.get("mem_available_gb")
    if isinstance(mem, (int, float)):
        return round(float(mem), 1), "内存"
    return None, ""


def start_verdict(e: dict, engines: list[dict], machine: dict) -> tuple[bool, str | None, dict]:
    """用户手动点启动放不放行 → (放行?, 拒绝理由, 判断依据)。依据同时进日志，出问题能查到是哪个引擎、哪条 reason、实测值多少。
    「没扫到权重」不在这里出现：那不是实测出来的放不下。"""
    kind = str(e.get("kind") or "")
    # busy 包括「容器 Up、端口还没响应」（state=starting）：正在加载的大模型已经占了显存，这时候再起一个就是 OOM
    busy = next((x for x in engines if x.get("where") == "local" and x.get("state") in ("running", "starting") and x.get("kind") != kind), None)
    weights = e.get("_weights_gb")
    frac = e.get("_mem_fraction")
    free_gb, free_from = _free_capacity(machine)
    estimate = fraction_reserve_gb(machine, frac) if weights is None else None
    detail = {"weights_gb": weights, "free_gb": free_gb, "free_from": free_from or None,
              "mem_fraction": frac, "estimate_gb": estimate}
    if busy is not None:
        return False, "busy", {**detail, "running": str(busy.get("name") or busy.get("kind") or ""), "running_kind": busy.get("kind")}
    if weights is not None and free_gb is not None and weights * VRAM_FACTOR > free_gb:
        return False, "vram", detail
    if weights is None and estimate is not None and free_gb is not None and estimate > free_gb:
        return False, "vram", detail
    return True, None, detail


def _veto_text(e: dict, why: str, detail: dict) -> str:
    """拒绝时交给端上的一句人话（端上只负责显示）：带上实测值，别让人猜为什么起不来。"""
    if why == "busy":
        other = str(detail.get("running") or "")
        return f"已经有 {other} 在运行，同一台机器上先停掉它再启动 {e.get('name') or '这个引擎'}" if other \
            else "这台机器上已经有别的推理引擎在跑，先停掉它再启动这个"
    weights, free_gb = detail.get("weights_gb"), detail.get("free_gb")
    if weights is not None and free_gb is not None:
        return f"{e.get('name') or '这个引擎'} 的模型约 {weights:g} GB，实测空闲{detail.get('free_from') or '显存'} {free_gb:g} GB，放不下"
    estimate = detail.get("estimate_gb")
    if estimate is not None and free_gb is not None:
        return (f"{e.get('name') or '这个引擎'} 声明要占 {float(detail.get('mem_fraction') or 0) * 100:g}% 显存（约 {estimate:g} GB），"
                f"实测空闲{detail.get('free_from') or '显存'} {free_gb:g} GB，放不下")
    return str(e.get("auto_start_reason") or "") or "空闲显存放不下这个模型"


def _audit(app: "App", msg: str) -> None:
    """把这次放行/拒绝的依据也写进 engine-start.log：和拉起命令那条挨着看，不用去翻 Core 日志。写不进去不影响启动。"""
    try:
        f = app.cfg.data_dir / "logs" / ENGINE_START_LOG
        f.parent.mkdir(parents=True, exist_ok=True)
        with f.open("ab") as w:
            w.write(f"{time.strftime('%F %T')} {msg}\n".encode())
    except OSError as e:  # best-effort: engine-start.log 是审计流水，写不进去不影响启动
        logger.warning("写 engine-start.log 失败（审计流水，不影响启动）：%s", e)


def start_argv(e: dict) -> tuple[list[str] | None, str]:
    """停着的引擎 → (要跑的命令, 认不出时给端上的原因)。认 systemctl start / docker start，
    以及桌面常见的 `ollama serve` / `llama-server …`；argv 一律重拼、不经过 shell，其余不代跑。"""
    cmd = str(e.get("start_cmd") or "").strip()
    m = SYSTEMCTL_START.search(cmd)
    if m:
        unit = m.group(2).strip()
        if not UNIT_RE.fullmatch(unit):
            return None, f"{e.get('name') or '这个引擎'} 的启动命令认不出来，请在 Agent Computer 上手动启动"
        return (["systemctl", "--user", "start", unit] if m.group(1) else ["sudo", "-n", "systemctl", "start", unit]), ""
    m = DOCKER_START.search(cmd)
    if m:
        name = m.group(1).strip()
        if not CONTAINER_RE.fullmatch(name):
            return None, f"{e.get('name') or '这个引擎'} 的容器名认不出来，请在 Agent Computer 上手动启动"
        return ["docker", "start", name], ""
    tokens = _split_start_cmd(cmd)
    if tokens:
        exe_name = re.split(r"[\\/]", tokens[0])[-1].lower()
        if exe_name in ("ollama", "ollama.exe") and len(tokens) >= 2 and tokens[1] == "serve":
            extra = tokens[2:]
            ok = True
            i = 0
            while i < len(extra):
                tok = extra[i]
                if tok in ("--host", "--port"):
                    if i + 1 >= len(extra) or not re.fullmatch(r"[A-Za-z0-9.:_-]{1,64}", extra[i + 1]):
                        ok = False
                        break
                    i += 2
                    continue
                if re.fullmatch(r"--(?:host|port)=[A-Za-z0-9.:_-]{1,64}", tok):
                    i += 1
                    continue
                ok = False
                break
            if not ok:
                return None, f"{e.get('name') or '这个引擎'} 的启动命令认不出来，请在 Agent Computer 上手动启动"
            return [tokens[0], "serve", *extra], ""
        if exe_name in ("llama-server", "llama-server.exe"):
            if any("\x00" in t or "\n" in t or "\r" in t or re.search(r"[;&|`$<>]", t) for t in tokens):
                return None, f"{e.get('name') or '这个引擎'} 的启动命令认不出来，请在 Agent Computer 上手动启动"
            model_args = ("-m", "--model", "-hf", "--hf-repo", "--model-url")
            if not any((t in model_args and i + 1 < len(tokens) and not tokens[i + 1].startswith("-"))
                       or (t.partition("=")[0] in model_args and t.partition("=")[2])
                       for i, t in enumerate(tokens)):
                return None, "启动 llama.cpp 前需要先指定模型"
            return tokens, ""
    return None, f"认不出启动方式，请在 Agent Computer 上手动启动 {e.get('name') or '这个引擎'}。"


def _split_start_cmd(cmd: str) -> list[str]:
    """把服务端探测到的启动命令拆成 argv 片段（只支持成对引号与空白，Windows 反斜杠路径原样保留）。"""
    tokens: list[str] = []
    buf: list[str] = []
    quote = ""
    for ch in cmd or "":
        if quote:
            if ch == quote:
                quote = ""
            else:
                buf.append(ch)
        elif ch in ("'", '"'):
            quote = ch
        elif ch.isspace():
            if buf:
                tokens.append("".join(buf))
                buf = []
        else:
            buf.append(ch)
    if quote:
        return []
    if buf:
        tokens.append("".join(buf))
    return tokens


async def _watch_start(app: "App", kind: str, label: str, container: str | None, unit: str | None, user_unit: bool, *,
                       engine_id: str, port: int | None, handle=None, recovery_op: dict | None = None) -> None:
    """盯一次「用户点启动」直到有结论：容器/单元退了、或端口真回了 /v1/models。
    所有成功、失败、异常、取消路径通过 finally 收口，并且只在解除启动互斥之后为旧启动入口触发一次自动发现。"""
    from . import recovery
    op_id = recovery_op.get("operation_id") if isinstance(recovery_op, dict) else None
    use_op = bool(op_id and recovery_op.get("mode") == "use")
    requested_model = recovery_op.get("model") if isinstance(recovery_op, dict) else None
    t0 = time.monotonic()
    rec: dict = {"kind": kind, "name": label, "state": "starting", "at": time.time(), "error": None, "tail": "",
                 "fail_code": None, "fail_text": None, "engine_id": engine_id, "port": port,
                 **({"operation_id": op_id} if recovery_op else {})}
    try:
        _save_start(app, rec)
        tail = ""
        cports = await _container_ports(container) if container else []
        target_port = port if port is not None else (cports[0] if cports else None)
        deadline = t0 + START_WATCH_S
        max_deadline = t0 + max(START_WATCH_S, START_LOADING_MAX_S)
        extended = False
        alive_loading = False
        while True:
            if time.monotonic() >= deadline:
                if alive_loading and deadline < max_deadline:
                    # 容器/单元还活着、模型仍在加载：不报启动失败，继续等到加载上限（默认 1800s）
                    deadline = min(max_deadline, max(time.monotonic(), deadline) + START_WATCH_S)
                    extended = True
                    logger.info("engine_start 仍在加载 kind=%s name=%s elapsed=%.0fs（继续等到 %.0fs）",
                                kind, label, time.monotonic() - t0, max_deadline - t0)
                else:
                    tail = await _docker_logs(container) if container else (await _unit_logs(unit, user_unit) if unit else "")
                    spent = int(max_deadline - t0) if extended else int(START_WATCH_S)
                    rec.update(state="failed", tail=tail[-2000:], fail_code="startup", fail_text=START_FAIL_NEXT,
                               error=_tail_error(tail) or f"启动 {spent} 秒后端口仍未就绪（模型太大 / 显存不足，也可能只是加载慢，点重新检测看看）")
                    break
            await asyncio.sleep(2.0)
            alive_loading = False
            if handle is not None:
                rc = getattr(handle, "returncode", None)
                if isinstance(rc, int) and rc != 0:
                    rec.update(state="failed", error=f"启动器退出码 {rc}", tail="", fail_code="startup", fail_text=START_FAIL_NEXT)
                    break
            if container:
                status, code, err = await _docker_state(container)
                if status in ("exited", "dead"):
                    tail = await _docker_logs(container)
                    rec.update(state="failed", tail=tail[-2000:], fail_code="startup", fail_text=START_FAIL_NEXT,
                               error=_tail_error(tail) or err or f"容器退出了（{status}，ExitCode {code}）")
                    break
                if status == "created" and time.monotonic() - t0 > 15:  # docker start 直接失败：容器停在 created 不动
                    rec.update(state="failed", error=err or f"容器没有起来（docker start 失败，状态 {status}）", tail=err,
                               fail_code="startup", fail_text=START_FAIL_NEXT)
                    break
                if status != "running":
                    continue
                alive_loading = True
            elif unit:
                argv = ["systemctl", *(["--user"] if user_unit else []), "is-active", unit]
                try:
                    _, out, _, _ = await subproc.run(argv, 10)
                    st = out.decode("utf-8", "replace").strip()
                except (OSError, asyncio.TimeoutError):
                    st = ""
                if st in ("failed", "inactive"):
                    tail = await _unit_logs(unit, user_unit)
                    rec.update(state="failed", error=_tail_error(tail) or f"单元 {unit} 没起来（{st}）", tail=tail[-2000:],
                               fail_code="startup", fail_text=START_FAIL_NEXT)
                    break
                if st not in ("active", "activating", "reloading"):
                    continue
                alive_loading = True
            if await _port_ready(kind, cports, port=target_port):
                rec.update(state="running", error=None, tail="")
                _reset_streaks(_state(app))
                break
        _save_start(app, rec)
        logger.info("engine_start 结果 kind=%s name=%s state=%s error=%s", kind, label, rec["state"], rec.get("error"))
        if rec["state"] == "failed":
            code = start_error_code(f"{rec['error']} {rec['tail']}")
            public_start = {**rec, "error": _start_summary(code, locale.effective(app)), "tail": "",
                            "fail_text": None}
        else:
            public_start = rec
        app.bus.emit("models.updated", {"engine_start": public_start})
        cur_op = recovery._current_op(app)
        op_owned = bool(op_id and isinstance(cur_op, dict) and cur_op.get("operation_id") == op_id and cur_op.get("state") == "running")
        if rec["state"] == "running" and use_op and op_owned:
            recovery.advance_operation(app, op_id, "verifying")
            try:
                ok = await recovery.complete_engine_use(app, engine_id=engine_id, port=target_port, operation_id=op_id,
                                                        model=requested_model)
            except asyncio.CancelledError:
                recovery.finish_operation(app, op_id, "cancelled", reason_code="cancelled", stage="verifying")
                raise
            except (RuntimeError, OSError, ValueError, TypeError, LookupError, AttributeError, sqlite3.DatabaseError) as exc:
                logger.warning("engine verification after startup failed: %s", exc)
                recovery.finish_operation(app, op_id, "failed", reason_code="verify_failed", stage="verifying",
                                          error="Model verification failed after startup." if locale.effective(app) == "en" else "启动后验证失败，请重新检查模型。")
                ok = False
            if not ok:
                rec.update(state="failed", error="引擎已启动，但没有通过模型检查或没有可用聊天模型")
                _save_start(app, rec)
                cur_op = recovery._current_op(app)
                if isinstance(cur_op, dict) and cur_op.get("operation_id") == op_id and cur_op.get("state") == "running":
                    recovery.finish_operation(app, op_id, "failed", reason_code=str(cur_op.get("reason_code") or "verify_failed"), stage="verifying")
        elif rec["state"] == "failed" and use_op and op_owned:
            recovery.finish_operation(app, op_id, "failed", reason_code=str(rec.get("fail_code") or "start_failed"),
                                      stage="starting", error=public_start.get("error"))
        _save_start(app, rec)
    except asyncio.CancelledError:
        if use_op:
            recovery.finish_operation(app, op_id, "cancelled", reason_code="cancelled", stage="verifying")
        raise
    except Exception:
        if use_op:
            recovery.finish_operation(app, op_id, "failed", reason_code="start_failed", stage="starting")
        raise
    finally:
        st = _state(app)
        so = st.get("starting_op") if isinstance(st.get("starting_op"), dict) else {}
        if not op_id or not so or so.get("operation_id") == op_id:
            st.pop("starting_op", None)
            st.pop("starting", None)
        if use_op and op_id:
            cur_op = recovery._current_op(app)
            if isinstance(cur_op, dict) and cur_op.get("operation_id") == op_id and cur_op.get("state") == "running":
                recovery.finish_operation(app, op_id, "failed", reason_code="start_failed",
                                          stage=str(cur_op.get("stage") or "starting"))
        # 旧启动入口：解除互斥后再触发一次自动发现（启动期间 start/kick 都不重复触发）
        if rec.get("state") == "running" and not use_op:
            kick(app, force=True)


async def start(app: "App", kind: str, *, engine_id: str, rev: int | None = None,
                recovery_op: dict | None = None) -> dict:
    """启动一个停着的本机引擎（用户点了「启动」）。engine_id 由调用方（RPC 边界或恢复操作）解析成唯一本机实例；
    内部只按 engine_id 精确定位，不再按 kind/port 猜目标。"""
    kind = re.sub(r"[^a-z0-9]", "", (kind or "").lower())
    eid = str(engine_id or "").strip()
    if not eid:
        return {"ok": False, "starting": False, "started": False, "kind": kind, "reason": None,
                "auto_start": False, "auto_start_reason": "缺少引擎实例，请重新发现"}
    st = _state(app)
    if st.get("starting"):
        existing = st.get("starting_op") or {}
        return {"ok": False, "starting": True, "started": False, "kind": kind, "reason": "busy", "auto_start": True,
                "auto_start_reason": "已有引擎正在启动 / 加载，等待当前目标完成后再试",
                "engine_id": existing.get("engine_id"), "operation_id": existing.get("operation_id")}
    st["starting"] = True
    accepted = False
    spawned = None
    try:
        found = await discover(app)
        e = next((x for x in found["engines"] if x.get("engine_id") == eid and x.get("where") == "local"), None)
        if e is None:
            return {"ok": False, "starting": False, "started": False, "kind": kind, "engine_id": eid,
                    "reason": None, "auto_start": False, "auto_start_reason": ("Engine not found. Search again." if locale.effective(app) == "en" else "没有找到这个引擎，请重新查找。")}
        kind = re.sub(r"[^a-z0-9]", "", str(e.get("kind") or kind).lower())
        loading = e if e.get("state") in ("starting", "installing") else next(
            (x for x in found["engines"] if x["where"] == "local" and x["state"] in ("starting", "installing") and x["kind"] == kind), None)
        if loading is not None:  # 上一次点的启动还在加载（容器 Up、端口没就绪）：别再起第二个把显存挤爆
            _reset_streaks(st)
            return {"ok": False, "starting": True, "started": False, "kind": kind, "name": loading.get("name"), "reason": "busy",
                    "engine_id": loading.get("engine_id"), "auto_start": False,
                    "auto_start_reason": f"{loading.get('name') or kind} 正在加载模型（端口还没就绪），等它起来再操作"}
        if e.get("state") == "failed":
            return {"ok": False, "starting": False, "started": False, "kind": kind, "name": e.get("name"), "reason": None,
                    "auto_start": False, "auto_start_reason": e.get("note") or "这个引擎安装异常，不能直接启动"}
        if e.get("state") != "stopped":
            return {"ok": False, "starting": False, "started": False, "kind": kind, "reason": None,
                    "auto_start": False, "auto_start_reason": ("No matching stopped engine found on the Agent Computer. Search again." if locale.effective(app) == "en" else "Agent Computer 上找不到这个已停止的引擎，请重新查找。")}
        if recovery_op is not None and recovery_op.get("mode") == "use":
            from . import recovery
            cur_op = recovery._current_op(app)
            if not (isinstance(cur_op, dict) and cur_op.get("operation_id") == recovery_op.get("operation_id")
                    and cur_op.get("state") == "running"):
                return {"ok": False, "starting": False, "started": False, "kind": kind, "reason": "operation_changed",
                        "auto_start": False, "auto_start_reason": "原恢复操作已失效，不再启动"}
            expected_rev = recovery_op.get("expected_order_rev")
            if expected_rev is not None and int(expected_rev) != int(app.model_sources._load().get("order_rev") or 0):
                return {"ok": False, "starting": False, "started": False, "kind": kind, "reason": "config_changed",
                        "auto_start": False, "auto_start_reason": "配置在受理后已变化，不再启动"}
        allowed, why, detail = start_verdict(e, found["engines"], found["machine"])
        if not allowed:
            why = why if why in START_REASONS else None  # 契约枚举外的理由一概不给（端上按这个枚举分支）
            text = _veto_text(e, str(why), detail)
            # 审计：哪台引擎、哪条 reason、实测值多少（Core 日志 + engine-start.log 各一份，排障时不用猜）
            logger.info("engine_start 拒绝 kind=%s name=%s reason=%s 依据=%s", kind, e.get("name"), why, json.dumps(detail, ensure_ascii=False))
            _audit(app, f"没启动 {e.get('name') or kind}（kind={kind}）：reason={why} 依据={json.dumps(detail, ensure_ascii=False)}")
            return {"ok": False, "starting": False, "started": False, "kind": kind, "name": e["name"], "reason": why,
                    "start_cmd": e.get("start_cmd") or "", "auto_start": False, "auto_start_reason": text, "measured": detail}
        reason = str(e.get("auto_start_reason") or "")
        argv, why = None, ""
        marker = e.get("_managed_marker") if e.get("_managed") else None
        if marker is None and kind == "strata":
            minimal_marker = familiar_marker()  # 最小标记 / 脚本提供的停着引擎；损坏标记不会进入 stopped 分支
            if minimal_marker is not None:
                # 已有同端口被明确拒绝的标记时，不能再用最小标记兜底绕过拒绝结论
                bad_same = any(not r.get("valid") and isinstance((r.get("marker") or {}).get("port"), int)
                               and (e.get("port") is None or int(r["marker"]["port"]) == int(e.get("port")))
                               for r in _managed_markers())
                if not bad_same:
                    marker = minimal_marker
        if marker and kind == "strata":  # Familiar 自己装的：Mac launchd / Windows 登录项 / 没有 systemd 的 Linux 按标记起
            cmds = control_cmds("start", marker)
            argv = cmds[0] if cmds else None
        if argv is None:
            argv, why = start_argv(e)
        if argv is None:
            # 认得放行，但认不出怎么起（不是 systemd 单元也不是 docker 容器）：这不是策略拒绝，reason 留空，交回那句人话
            logger.info("engine_start 放行但认不出启动方式 kind=%s name=%s 依据=%s", kind, e.get("name"), json.dumps(detail, ensure_ascii=False))
            _audit(app, f"没启动 {e.get('name') or kind}（kind={kind}）：认不出启动方式（{why}）")
            return {"ok": False, "starting": False, "started": False, "kind": kind, "name": e["name"], "reason": None,
                    "auto_start": True, "auto_start_reason": "Start the engine manually on the Agent Computer." if locale.effective(app) == "en" else why}
        logger.info("engine_start 放行 kind=%s name=%s argv=%s 依据=%s", kind, e.get("name"), argv, json.dumps(detail, ensure_ascii=False))
        _audit(app, f"启动 {e.get('name') or kind}（kind={kind}）：放行 依据={json.dumps(detail, ensure_ascii=False)}")
        logf = app.cfg.data_dir / "logs" / ENGINE_START_LOG
        logf.parent.mkdir(parents=True, exist_ok=True)
        with logf.open("ab") as w:
            w.write(f"{RUN_MARK}{time.strftime('%F %T')} {' '.join(argv)}\n".encode())
            w.flush()
            handle = await subproc.start(argv, stdout=w, stderr=subproc.STDOUT, stdin=subproc.DEVNULL, detach=True, outlive=True)
            spawned = handle
        # 起完立刻挂上跟踪（detach 出去的命令拿不到退出码，所以用 docker inspect / systemctl is-active + 端口回探来判死活）
        m = DOCKER_START.search(" ".join(argv))
        container = m.group(1).strip() if m and CONTAINER_RE.fullmatch(m.group(1).strip()) else None
        mu = SYSTEMCTL_START.search(" ".join(argv))
        unit = mu.group(2).strip() if mu and UNIT_RE.fullmatch(mu.group(2).strip()) else None
        target_port = e.get("port")
        op_id = recovery_op.get("operation_id") if recovery_op else f"start:{secrets_hex()}"
        st["starting_op"] = {"operation_id": op_id, "engine_id": e.get("engine_id"), "port": target_port,
                             "kind": kind, "at": time.time()}
        if recovery_op is not None:
            recovery_op.update(operation_id=op_id, state="running", stage="starting", engine_id=e.get("engine_id"))
        bg.spawn(_watch_start(app, kind, str(e.get("name") or kind), container, unit, bool(mu and mu.group(1)),
                              engine_id=str(e.get("engine_id") or eid), port=target_port, handle=handle,
                              recovery_op=recovery_op or {"operation_id": op_id}),
                 name="engines.watch_start")
        accepted = True
        _reset_streaks(st)
        # 不再在启动完成前调用无效的 kick：旧模式 watcher 在解除互斥后执行一次自动发现，恢复操作由 watcher 定向完成。
    finally:
        if not accepted:
            st.pop("starting", None)
            st.pop("starting_op", None)
            if spawned is not None:
                pid0 = getattr(spawned, "pid", None)
                if isinstance(pid0, int):
                    try:
                        oscompat.stop_tree(pid0, 2)
                    except (OSError, ValueError, TypeError):
                        pass
    return {"ok": True, "starting": True, "started": True, "kind": kind, "name": e["name"], "cmd": argv, "start_cmd": e.get("start_cmd") or "",
            "auto_start": True, "auto_start_reason": reason, "measured": detail,
            "engine_id": e.get("engine_id"), "operation_id": (recovery_op or {}).get("operation_id"),
            "note": "引擎加载模型可能要几分钟；过一会儿点「重新检测」看它起来没有"}


def secrets_hex() -> str:
    """轻量操作 ID 后缀（不引入凭据值）。"""
    return f"{int(time.time() * 1000):x}{os.getpid():x}"


def routes(app) -> "list[Route]":

    def owner(conn) -> None:
        from ..identity import trust

        trust.require(trust.who_of(conn), "owner_device", msg="只有 owner 的设备能看和装这台机器的推理引擎")

    async def engine_plan_(p, conn):
        owner(conn)
        return {**await install_plan(None, lang=locale.effective(app)), "progress": install_progress(app)}

    async def engine_install_(p, conn):
        owner(conn)
        model = str(p.get("model") or "")
        if not p.get("allow_untested"):
            return await install_start(app, model)
        from . import recovery

        # 「仍然安装」也由恢复操作持有，安装完成后才能继续验证并接入同一个目标。
        res = await recovery.recover(app, {"action": "install_and_use", "model": model, "allow_untested": True})
        progress = install_progress(app)
        if res.get("state") == "awaiting_confirmation":
            return {**progress, "started": False, "running": True}
        if res.get("ok"):
            return {**progress, "started": True, "running": res["state"] == "running", "operation_id": res["operation_id"]}
        lang = locale.effective(app)
        error = _present_install_plan(res.get("plan") or {}, lang).get("reason") or _failure_text(public_model_result(res, lang))
        return {**progress, "started": False, "running": False, "error": error}

    async def engine_progress_(p, conn):
        owner(conn)
        return install_progress(app)

    async def engine_cancel_(p, conn):
        owner(conn)
        return await asyncio.to_thread(install_cancel, app)

    async def engine_start_(p, conn):
        owner(conn)
        kind = re.sub(r"[^a-z0-9]", "", str(p.get("kind") or "").lower())
        eid = str(p.get("engine_id") or "").strip() or None
        found = await discover(app)
        local_rows = [e for e in found.get("engines") or [] if e.get("where") == "local"
                      and e.get("state") in ("stopped", "starting", "installing")]
        if eid:
            rows = [e for e in local_rows if e.get("engine_id") == eid]
            if rows and kind and re.sub(r"[^a-z0-9]", "", str(rows[0].get("kind") or "").lower()) != kind:
                return {"ok": False, "starting": False, "started": False, "kind": kind, "name": rows[0].get("name"),
                        "reason": None, "auto_start": False, "auto_start_reason": ("The engine type changed. Search again." if locale.effective(app) == "en" else "引擎类型已变更，请重新查找。")}
        else:
            if not kind:
                return {"ok": False, "starting": False, "started": False, "kind": kind, "reason": None,
                        "auto_start": False, "auto_start_reason": ("Choose an engine to start." if locale.effective(app) == "en" else "请选择要启动的引擎。")}
            rows = [e for e in local_rows
                    if re.sub(r"[^a-z0-9]", "", str(e.get("kind") or "").lower()) == kind]
        if not rows:
            return {"ok": False, "starting": False, "started": False, "kind": kind, "reason": None,
                    "auto_start": False, "auto_start_reason": ("No matching stopped engine found on the Agent Computer. Search again." if locale.effective(app) == "en" else "Agent Computer 上找不到这个已停止的引擎，请重新查找。")}
        if len(rows) > 1:
            return {"ok": False, "starting": False, "started": False, "kind": kind, "reason": None,
                    "auto_start": False, "auto_start_reason": ("Choose one of the matching engines on the Agent Computer." if locale.effective(app) == "en" else "Agent Computer 上有多个同类引擎，请选择一个。")}
        return await start(app, kind or str(rows[0].get("kind") or ""), engine_id=str(rows[0].get("engine_id") or ""))

    async def discover_(p, conn):
        owner(conn)  # 探测会向本机和局域网地址发请求：不给内部登录和对端
        d = await discover(app, lan=bool(p.get("lan")))
        return {**d, "engines": [_public(e) for e in d["engines"]]}

    async def adopt_(p, conn):
        from .model_sources import SourceError

        owner(conn)
        eid = str(p.get("engine_id") or "").strip() or None
        base = str(p.get("base_url") or "").strip()
        if not base and not eid:
            raise SourceError(("Enter the engine address." if locale.effective(app) == "en" else "请填写引擎地址。"))
        target, err = await _resolve_adopt_instance(app, base, eid)
        if err is not None:
            return {"saved": bool(err.get("saved", False)), "checks": err.get("checks") or [],
                    "engine_id": err.get("engine_id"), "reason_code": err.get("reason_code"),
                    "error": err.get("error")}
        assert target is not None
        res = await adopt(app, base or str(target["base_url"]), str(p.get("model") or "") or None,
                          engine_id=str(target["engine_id"]), engine=target.get("engine"))
        out = res if res.get("saved") else {**app.model_sources.view(), **res}
        out = {k: v for k, v in out.items() if not str(k).startswith("_")}
        if eid and "engine_id" not in out:
            out["engine_id"] = eid
        return out

    async def autosetup_(p, conn):
        owner(conn)
        return await autosetup(app, lan=bool(p.get("lan")))

    async def recover_(p, conn):
        owner(conn)
        from . import recovery
        action = p.get("action")
        engine_id = p.get("engine_id")
        source_id = p.get("source_id")
        model = p.get("model")
        rev = p.get("rev")
        payload = {"action": action, "engine_id": engine_id, "source_id": source_id, "model": model, "rev": rev}
        res = await recovery.recover(app, payload)
        lang = locale.effective(app)
        res = public_model_result(res, lang)
        if isinstance(res.get("plan"), dict):
            res["plan"] = _present_install_plan(res["plan"], lang)
        if "error_detail" in res:
            return {"ok": res.get("ok"), "state": res.get("state"), "stage": res.get("stage"),
                    "operation_id": res.get("operation_id"), "engine_id": res.get("engine_id"),
                    "source_id": res.get("source_id"), "revision": res.get("revision"), "order_rev": res.get("order_rev"),
                    "recovery": res.get("recovery"), "engines": res.get("engines"), "choices": res.get("choices"),
                    "plan": res.get("plan"), "test": res.get("test"), "error": res.get("error"),
                    "reason": res.get("reason"), "reason_code": res.get("reason_code"),
                    "auto_start_reason": res.get("auto_start_reason"), "saved": res.get("saved"),
                    "source_ids": res.get("source_ids"),
                    "started": res.get("started"), "starting": res.get("starting"), "running": res.get("running"),
                    "chat_state": res.get("chat_state"), "chat_reason": res.get("chat_reason"),
                    "error_detail": None}
        return {"ok": res.get("ok"), "state": res.get("state"), "stage": res.get("stage"),
                "operation_id": res.get("operation_id"), "engine_id": res.get("engine_id"),
                "source_id": res.get("source_id"), "revision": res.get("revision"), "order_rev": res.get("order_rev"),
                "recovery": res.get("recovery"), "engines": res.get("engines"), "choices": res.get("choices"),
                "plan": res.get("plan"), "test": res.get("test"), "error": res.get("error"),
                "reason": res.get("reason"), "reason_code": res.get("reason_code"),
                "auto_start_reason": res.get("auto_start_reason"), "saved": res.get("saved"),
                "source_ids": res.get("source_ids"),
                "started": res.get("started"), "starting": res.get("starting"), "running": res.get("running"),
                "chat_state": res.get("chat_state"), "chat_reason": res.get("chat_reason")}

    return [
        Route("models.discover", discover_, owner="U05-llm", kind="read"),
        Route("models.adopt", adopt_, owner="U05-llm", kind="write"),
        Route("models.autosetup", autosetup_, owner="U05-llm", kind="write"),
        Route("models.recover", recover_, owner="U05-llm", kind="write", timeout_s=360,  # recovery.RECOVER_BUDGET_S(300) + 60s 余量（审计 >=360）
              params_schema=Schema(fields={"action": Field("str", required=True, enum=("inspect", "start_and_use", "verify_and_use", "install_and_use")),
                                           "engine_id": Field("str"), "source_id": Field("str"), "model": Field("str"),
                                           "rev": Field("int", nullable=True)})),
            Route("models.engine_plan", engine_plan_, owner="U05-llm", kind="read"),
            Route("models.engine_install", engine_install_, owner="U05-llm", kind="write", timeout_s=30),
            Route("models.engine_progress", engine_progress_, owner="U05-llm", kind="write"),
            Route("models.engine_cancel", engine_cancel_, owner="U05-llm", kind="write"),
            Route("models.engine_start", engine_start_, owner="U05-llm", kind="write", timeout_s=ENGINE_START_ROUTE_TIMEOUT_S,
                  params_schema=Schema(fields={"kind": Field("str"), "engine_id": Field("str")}))]


def services() -> list:
    from ..base.lifecycle import Service

    return [Service("engines.attach", "U05-llm", "background", lambda app, ctx: attach(app), needs_gateway=True, required=False)]
