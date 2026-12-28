# Windows x64 上本机自动装推理引擎（Strata）：scripts/install_engine.sh 的 Windows 版，同一套 plan 字段和 STEP / PROGRESS / FAILURE 输出协议，
# engines.install_plan / install_start 在 Windows 上跑 `python -m pam.model.engine_win`，其余端点和 Web 看到的东西和 Linux / Mac 一样。
# PROGRESS 契约（另一侧是 core/scripts/install_engine.sh 的 progress()：同一份契约的两个实现，字段名与取值口径必须一字不差，
#   test_engine_win.py 和 core/tests/test_install_engine_progress.py 各断言一次）：
#   PROGRESS:<JSON>{stage, step_index, step_total, done_gb, total_gb, mbps, eta_min, percent, text}
#   stage：detect / plan / download（terminal 段：装 Terminal、拉引擎包）/ model（拉权重）/ unit / wait / done；
#   不知道的字段就不写这个键（不拿 0 假装有值），text 是一句拼好的中文，各端原样显示、不自己算；
#   terminal 段每 ENGINE_DL_PROGRESS_S（默认 1）秒一行、同一秒内不重复，只有 done_gb / mbps（上游没给总大小）；
#   model 段每 ENGINE_PROGRESS_S（默认 4，3–5 秒）一行，带 total_gb / percent / eta_min；
#   两段的「已下多少」都走 _watch_dirs：%LOCALAPPDATA%\Strata、%APPDATA%\Strata、HF_HOME、%USERPROFILE% 下三处默认缓存，
#     存在才算、同一个目录和嵌在别的目录里的子目录都不重复算（os.walk 父目录已经把子目录算进去了）。
# 流程：官方 install.ps1 把 Terminal 装进 %LOCALAPPDATA%\Strata（不要管理员，包只从 GitHub 拿）→ strata launch 拉引擎、依赖和权重并后台起服务（上游 Windows 的路径，--save-preset 存预设）
#   → HKCU 的 Run 键 com.yoliyoli.familiar.engine 在登录时重新拉起（strata launch --preset，不用计划任务）→ 等 /v1/models。
# 模型表、选型规则、失败分类和 install_engine.sh 同一份，test_engine_win.py 守着两边一致；Strata 升级改了档位只改两处表。
# 支持的显卡（上游）：NVIDIA RTX 30 / 40 / 50（CUDA 12 / 13）、AMD RX 6000 / 7000 / 9000 和 Ryzen AI Max（Strix Halo）；Intel Arc 在 Windows 上没有引擎；Windows ARM 不支持。
# plan 的 gpu 字段一律是这台电脑真实的显卡名（不支持的 Intel 显卡、Radeon 核显、Windows on ARM 的集显也报，各端照它显示「装不了的原因」）；只有无头无显卡云机是空串。
# 用法：python -m pam.model.engine_win [--dry-run] [--plan] [--port 18099] [--model <id>] [--yes]
# 环境变量：STRATA_FEED（发布目录，默认官方 GitHub Releases；不做镜像）、STRATA_DATA_DIR（默认 %LOCALAPPDATA%\Strata）、ENGINE_PORT、ENGINE_WAIT_S（默认 1800）、ENGINE_PARALLEL（默认 4）、
#   ENGINE_CONTEXT（默认 131072）、ENGINE_DL_MBPS、ENGINE_PREP_MIN、ENGINE_PROGRESS_S（model 段进度行间隔，默认 4）、ENGINE_DL_PROGRESS_S（terminal 段，默认 1）
# 测试钩子（和 install_engine.sh 同名，设了 ENGINE_NVIDIA_SMI_OUT 或 ENGINE_UNAME_S 就不碰真机器）：ENGINE_NVIDIA_SMI_OUT、ENGINE_AMD_OUT（所有显示适配器，每行「名称, 显存MB」）、
#   ENGINE_UNAME_S（默认 Windows）、ENGINE_UNAME_M（默认 AMD64）、ENGINE_WIN_VER（如 10.0.19045）、ENGINE_MEM_GB、ENGINE_DF_KB、ENGINE_FAKE_INSTALL=1（跳过真下载，用 PATH 里假的 strata）
# 这台没有真 Windows 机器验证过：真机清单见 docs/design/engine-model-install.md「Windows 手动验证」。
from __future__ import annotations

import ipaddress
import json
import locale
import math
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from ..base import oscompat

MARKER_NAME = "familiar-install.json"
RUN_KEY = r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "com.yoliyoli.familiar.engine"
PRESET = "familiar-engine"
DEFAULT_FEED = "https://github.com/Niko1221/Strata/releases/latest/download"
EXTRA_DL_GB = 10      # MTP 草稿层、读图编码器、引擎、依赖（和 install_engine.sh 同值）
DISK_MARGIN_GB = 15
NVIDIA_SMI_TIMEOUT_S = 15
POWERSHELL_ADAPTER_TIMEOUT_S = 30
PROBE_TIMEOUT_S = 3
PLAN_BUDGET_S = NVIDIA_SMI_TIMEOUT_S + POWERSHELL_ADAPTER_TIMEOUT_S + PROBE_TIMEOUT_S + 7  # 安装前 --plan 的总时间预算

# 镜像 / 代理变量：Core 起安装器子进程时经 engines.INSTALL_ENV_VARS 显式带上（oscompat.child_env 的白名单默认不给），
# 这里再兜一层 —— 独立跑 `python -m pam.model.engine_win`、或 Core 那份白名单又变了时，install.ps1 和 strata launch
# 的子进程照样看到同一个 STRATA_FEED / HF_ENDPOINT / 代理。传进来的 env 优先，它没写才用进程 env 补。
MIRROR_ENV = ("STRATA_FEED", "STRATA_DATA_DIR", "STRATA_BIN_DIR", "HF_ENDPOINT", "HF_HUB_ENDPOINT", "MODELSCOPE_ENDPOINT", "HF_HOME",
              "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "all_proxy", "no_proxy")
URL_USERINFO = re.compile(r"^(?P<scheme>[a-z][a-z0-9+.-]*://)[^/@\s]+@", re.I)


def mirror_note(env) -> str:
    """安装日志里那一行「镜像源：<值或 默认>」（和 engines.mirror_note 同一句口径）：凭据一律换成 ***@，不让 token 进日志。"""
    feed = str(env.get("STRATA_FEED") or "").strip()
    if feed:
        return "镜像源：" + URL_USERINFO.sub(lambda m: m.group("scheme") + "***@", feed)[:300]
    for k in ("HF_ENDPOINT", "HF_HUB_ENDPOINT", "MODELSCOPE_ENDPOINT"):
        if str(env.get(k) or "").strip():
            return f"镜像源：默认（{k}={str(env[k]).strip()[:300]}）"
    return "镜像源：默认"

# id | --family | --model | 显示名 | 模型下载 GB | 要的内存 GB | 专家常驻 GB | mem_total（和 install_engine.sh 的 PLAN_TABLE 逐行一致）
PLAN_TABLE = (
    ("qwen-iq3s", "qwen", "IQ3_S", "Qwen3.8-Flash-Next IQ3_S", 83.6, 62.0, 50.3, 0),
    ("qwen-iq3xxs", "qwen", "IQ3_XXS", "Qwen3.8-Flash-Next IQ3_XXS", 75.8, 60.0, 42.9, 0),
    ("swift-iq2xs", "swift", "IQ2_XS", "Swift 1.5 IQ2_XS（Qwen3.8-Flash-Next 微调，思考更短）", 68.0, 48.0, 35.5, 0),
    ("qwen-q2", "qwen", "Q2_0", "Qwen3.8-Flash-Next Q2_0", 66.4, 48.0, 34.0, 0),
    ("coder-iq1m", "coder", "IQ1_M", "Qwen3.8-Flash-Next Coder IQ1_M（一半专家，偏代码和工具）", 58.4, 32.0, 23.4, 0),
    ("gyro-m", "gyro", "Gyro-M", "Qwen3.8-Flash-Next Gyro-M", 92.0, 35.0, 32.1, 1),
    ("gyro-s", "gyro", "Gyro-S", "Qwen3.8-Flash-Next Gyro-S（最省内存）", 58.5, 27.6, 25.8, 1),
)
AMD_OK = re.compile(r"rx *[679][0-9]{3}|8060s|ryzen ai max|strix halo", re.I)  # Windows 上游：rdna2（RX 6000）、rdna3（RX 7000 和 Strix Halo）、rx9070（RX 9000）
NV_OK = re.compile(r"rtx *(?:[345][0-9]{3}|a[0-9]{4}|pro|ada|blackwell)", re.I)
STRIX = re.compile(r"8060s|ryzen ai max|strix halo", re.I)  # 统一内存：显存就是内存，不能把「显存」再加一遍
VIRTUAL_GPU = re.compile(r"microsoft basic|basic display|remote display|virtual display|parsec|standard vga|idd |indirect display", re.I)  # 无头云机的假适配器：不算真显卡


def _nvidia_supported(name: str) -> bool:
    """Windows 上支持的 NVIDIA 卡（RTX 30 / 40 / 50）：Quadro / GTX / 旧 RTX 20 系不在上游清单里。"""
    return bool(re.search(r"nvidia|geforce|rtx", name, re.I) and not re.search(r"quadro", name, re.I) and NV_OK.search(name))


# 六步的 id 与序号（和 install_engine.sh 的 step_index / stage_of 逐字一致）
STEP_IDS = ("detect", "plan", "terminal", "model", "unit", "wait")


def step_index(sid: str):
    """PROGRESS 的 step_index：这一步在六步里是第几步（1 起算），不认识的 id 返回 None（不写这个键）。"""
    return STEP_IDS.index(sid) + 1 if sid in STEP_IDS else None


def stage_of(sid: str) -> str:
    """步骤 id → stage：terminal 段下载的是 Terminal 包，对前端就是 download。"""
    return "download" if sid == "terminal" else sid


def plan_row(model_id: str):
    return next((r for r in PLAN_TABLE if r[0] == model_id), None)


def plan_pick(mem_gb: float, vram_gb: float) -> str:
    """同 install_engine.sh 的 plan_pick（Strata recommend()）：内存 + 显存 - 5 分档，再按内存，最后 Gyro；都放不下返回空串。"""
    t = mem_gb + vram_gb - 5
    low = mem_gb - 6 + (vram_gb - 6 if vram_gb - 6 > 0 else 0)
    if t >= 62:
        return "qwen-iq3s"
    if t >= 46:
        return "qwen-iq3xxs"
    if t >= 38:
        return "swift-iq2xs"
    if mem_gb >= 60:
        return "qwen-iq3xxs"
    if mem_gb >= 44:
        return "qwen-q2"
    if mem_gb >= 28:
        return "coder-iq1m"
    if low >= 23.4:
        return "coder-iq1m"
    if mem_gb + vram_gb >= 39:
        return "gyro-m"
    if mem_gb + vram_gb >= 31.6:
        return "gyro-s"
    return ""


# 失败分类：和 install_engine.sh 的 classify 同一套词表（顺序也一样，先匹配先赢）
CLASS_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("disk", ("no space left", "not enough free disk", "not enough disk", "disk full", "磁盘")),
    ("permission", ("permission denied", "eacces", "operation not permitted", "read-only file system", "权限")),
    ("network", ("could not resolve", "name or service not known", "timed out", "timeout", "connection refused", "connection reset", "network is unreachable",
                 "ssl error", "ssl:", "sslerror", "certificate", "curl: (", "failed to connect", "temporary failure", "http error", "http 403", "http 429",
                 "403 forbidden", "429 too many", "rate limit", "download failed", "urlopen", "connectionerror", "proxy")),
    ("os_version", ("needs macos", "macos 15", "or newer", "windows 10", "glibc", "os version", "too old")),
    ("gpu_unsupported", ("intel cpu", "apple silicon", "no supported gpu", "no nvidia", "no cuda", "unsupported gpu", "compute capability", "not supported", "no gpu", "driver")),
    ("memory", ("out of memory", "not enough memory", "oom-kill", "oom kill", "cannot allocate")),
)


def classify(text: str) -> str:
    t = (text or "").lower()
    for cls, words in CLASS_RULES:
        if any(w in t for w in words):
            return cls
    return "unknown"


def next_for(cls: str, data_dir: str = "", log_dir: str = "") -> str:
    return {
        "network": "检查这台机器能不能访问 github.com（Strata 的安装包只从 GitHub 下）和 huggingface.co / modelscope.cn；通了再点重试，会接着已下好的部分继续",
        "disk": f"清出磁盘空间后重试（安装位置 {data_dir} 所在的盘要留足计划里写的容量）；也可以把 STRATA_DATA_DIR 指到更大的盘",
        "permission": "安装只写你自己的用户目录（%LOCALAPPDATA%\\Strata、%APPDATA%\\Strata）；检查这些目录的写权限，不要用管理员身份重试",
        "gpu_unsupported": "改用云 API 的模型来源，或让朋友共享的机器给你算力链接",
        "os_version": "升级系统后重试（Strata 要 Windows 10 或 11，64 位）",
        "memory": "换个小一点的模型，或改用云 API 的模型来源；也可以让朋友共享的机器给你算力链接",
        "startup": f"看 {log_dir}\\serve.log 找引擎为什么没起来；常见是显存或内存被别的程序占着，关掉再重试",
    }.get(cls, f"完整日志在 {log_dir}\\install.log；到这台机器上手动运行 strata launch 看具体报错")


def _decode_output(raw: bytes) -> str:
    """解码命令输出：UTF-8（PowerShell 现在显式设了）→ 本机区域编码（中文 Windows OEM 的 GBK）→ gb18030 兜底。"""
    if isinstance(raw, str):
        return raw
    raw = raw or b""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        pass
    enc = locale.getpreferredencoding(False)
    if enc and enc.lower().replace("_", "-") not in ("utf-8", "utf8"):
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            pass
    return raw.decode("gb18030", errors="replace")


def _run(argv, timeout=60, env=None):
    """(退出码, 输出)。找不到命令 127，超时 124。"""
    try:
        r = subprocess.run(argv, capture_output=True, timeout=timeout, env=env, stdin=subprocess.DEVNULL)
        return r.returncode, _decode_output((r.stdout or b"") + (r.stderr or b""))
    except FileNotFoundError:
        return 127, "not found"
    except subprocess.TimeoutExpired:
        return 124, "timed out"
    except OSError as e:
        return 126, str(e)


def _mem_gb_real() -> int:
    if os.name != "nt":
        return 0
    import ctypes

    class MS(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong), ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong), ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong), ("sullAvailExtendedVirtual", ctypes.c_ulonglong)]

    ms = MS()
    ms.dwLength = ctypes.sizeof(MS)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms))  # type: ignore[attr-defined]
    return int(ms.ullTotalPhys / 1073741824 + 0.5)


ADAPTER_PS = ("[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
              "Get-ItemProperty 'HKLM:\\SYSTEM\\CurrentControlSet\\Control\\Class\\{4d36e968-e325-11ce-bfc1-08002be10318}\\0*' -ErrorAction SilentlyContinue | "
              "Where-Object { $_.DriverDesc } | ForEach-Object { $m = $_.'HardwareInformation.qwMemorySize'; "
              "if ($m -is [byte[]]) { $m = [BitConverter]::ToUInt64($m, 0) }; \"$($_.DriverDesc), $([int64]($m / 1MB))\" }")


def _lines(text: str):
    for line in (text or "").splitlines():
        if "," in line and line.strip():
            name, _, mb = line.rpartition(",")
            mb = mb.strip()
            yield name.strip(), (int(mb) if mb.isdigit() else 0)


def _nvidia_smi(env) -> str:
    """找 nvidia-smi：PATH 优先，再 Windows 两个标准安装位置，都没有时交回名字让调用方报 not found。"""
    found = shutil.which("nvidia-smi")
    if found:
        return found
    for path in (
        os.path.join(env.get("SystemRoot", r"C:\Windows"), "System32", "nvidia-smi.exe"),
        os.path.join(env.get("ProgramFiles", r"C:\Program Files"), "NVIDIA Corporation", "NVSMI", "nvidia-smi.exe"),
    ):
        if os.path.isfile(path):
            return path
    return "nvidia-smi"


def detect(env, run=_run) -> dict:
    """平台、显卡、显存、内存、磁盘。钩子模式（设了 ENGINE_NVIDIA_SMI_OUT / ENGINE_UNAME_S）不碰真机器。"""
    # ENGINE_UNAME_S 单独设置时只在真正执行命令的路径下视为钩子；测试注入假 run 时仍要能验证真实的 PowerShell 回退。
    hooked = "ENGINE_NVIDIA_SMI_OUT" in env or "ENGINE_AMD_OUT" in env or ("ENGINE_UNAME_S" in env and run is _run)
    os_name = env.get("ENGINE_UNAME_S") or ("Windows" if hooked else __import__("platform").system())
    arch = (env.get("ENGINE_UNAME_M") or ("AMD64" if hooked else __import__("platform").machine())).upper()
    arch = {"X86_64": "AMD64", "ARM64": "ARM64", "AARCH64": "ARM64"}.get(arch, arch)
    ver = env.get("ENGINE_WIN_VER") or ("10.0.19045" if hooked else __import__("platform").version())
    major = int(re.match(r"(\d+)", ver).group(1)) if re.match(r"(\d+)", ver or "") else 0
    gpus: list[tuple[str, int, str]] = []  # (名称, 显存 MB, 厂商)
    bad = ""  # 真实存在、但 Strata 在 Windows 上没有引擎的显示适配器（Intel 显卡、Radeon 核显、Windows on ARM 的集显）：plan 里要报出真名
    smi = env["ENGINE_NVIDIA_SMI_OUT"] if "ENGINE_NVIDIA_SMI_OUT" in env else (
        "" if hooked else run([_nvidia_smi(env), "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"], NVIDIA_SMI_TIMEOUT_S)[1])
    for name, mb in _lines(smi):
        gpus.append((name, mb, "nvidia"))
    if not gpus:
        adapters = env["ENGINE_AMD_OUT"] if "ENGINE_AMD_OUT" in env else (
            "" if hooked else run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ADAPTER_PS], POWERSHELL_ADAPTER_TIMEOUT_S)[1])
        for name, mb in _lines(adapters):
            if not name or VIRTUAL_GPU.search(name):
                continue
            if re.search(r"amd|radeon", name, re.I) and AMD_OK.search(name):
                gpus.append((name, mb, "amd"))
            elif _nvidia_supported(name):
                gpus.append((name, mb, "nvidia"))
            else:
                bad = bad or name
    mem = int(env["ENGINE_MEM_GB"]) if env.get("ENGINE_MEM_GB", "").isdigit() else (0 if hooked else _mem_gb_real())
    if env.get("ENGINE_DF_KB", "").isdigit():
        disk_gb = int(env["ENGINE_DF_KB"]) // 1048576
    else:
        try:
            disk_gb = int(shutil.disk_usage(data_dir(env) if os.path.isdir(data_dir(env)) else os.path.expanduser("~")).free // 1073741824)
        except OSError:
            disk_gb = 0
    best = max(gpus, key=lambda g: g[1], default=None)
    return {"os": os_name, "arch": arch, "win_major": major, "gpu_count": len(gpus), "gpu": best[0] if best else "", "vram_mb": best[1] if best else 0,
            "vendor": best[2] if best else "", "bad_gpu": bad, "mem_gb": mem, "disk_gb": disk_gb, "hooked": hooked}


def data_dir(env) -> str:
    return env.get("STRATA_DATA_DIR") or os.path.join(env.get("LOCALAPPDATA") or os.path.expanduser("~\\AppData\\Local"), "Strata")


def make_plan(info: dict, env, want_model: str = "", port: int = 18099) -> dict:
    """和 install_engine.sh --plan 同样的字段。ok=False 时 reason / class / next 说清楚为什么、接下来怎么办。"""
    dd = data_dir(env)
    logs = os.path.join(dd, "logs")
    out = {"ok": False, "model": "", "label": "", "family": "", "strata_model": "", "download_gb": 0, "disk_need_gb": 0, "download_minutes": 0, "prepare_minutes": 0,
           # gpu 只报真名：支持的卡报支持的，不支持的卡（Intel / Radeon 核显 / Windows on ARM 的集显）也报出来（各端要显示「这台电脑的显卡是 X，装不了」）；
           # 无头无显卡云机读不到适配器，才是空串
           "minutes": 0, "gpu": info["gpu"] or info["bad_gpu"], "gpu_count": info["gpu_count"], "vram_gb": (info["vram_mb"] + 512) // 1024, "mem_gb": info["mem_gb"], "disk_free_gb": info["disk_gb"],
           "low_ram": False, "port": port, "already_running": False, "text": "", "reason": "", "platform": "windows-x86_64", "backend": "", "gpu_vendor": info["vendor"],
           "unified_memory": False, "context": 0, "service": "runkey", "class": "", "next": ""}

    def fail(reason: str, cls: str, nxt: str = ""):
        out.update(ok=False, reason=reason, **{"class": cls}, next=nxt or next_for(cls, dd, logs), text="", model="")
        return out

    dl_mbps = float(env.get("ENGINE_DL_MBPS") or 16.7)
    prep = int(env.get("ENGINE_PREP_MIN") or 8)
    out["backend"] = {"nvidia": "cuda", "amd": "hip"}.get(info["vendor"], "")
    out["context"] = int(env.get("ENGINE_CONTEXT") or 131072)
    out["prepare_minutes"] = prep
    if info["os"] != "Windows":
        return fail(f"这是 Windows 版的安装器，当前系统是 {info['os']}", "gpu_unsupported")
    if info["arch"] != "AMD64":
        return fail(f"这台电脑是 {info['arch']}（Windows on ARM）：Strata 没有 ARM 处理器的引擎，只支持 Intel / AMD 处理器的 Windows 电脑", "gpu_unsupported")
    if info["win_major"] < 10:
        return fail("Windows 版本太旧：Strata 要 Windows 10 或 11（64 位）", "os_version")
    if info["gpu_count"] == 0:
        if info["bad_gpu"]:
            return fail(f"这台电脑的显卡 {info['bad_gpu']} 不在 Strata 的 Windows 支持清单里（NVIDIA RTX 30 / 40 / 50，AMD RX 6000 / 7000 / 9000、Ryzen AI Max；Intel 显卡没有 Windows 引擎）", "gpu_unsupported")
        return fail("没检测到 Strata 在 Windows 上支持的显卡（NVIDIA RTX 30 / 40 / 50，或 AMD RX 6000 / 7000 / 9000、Ryzen AI Max；Intel 显卡没有 Windows 引擎）", "gpu_unsupported")
    unified = bool(STRIX.search(info["gpu"]))
    out["unified_memory"] = unified
    vram_gb = 0 if unified else out["vram_gb"]
    mem = info["mem_gb"]
    if want_model:
        row = plan_row(want_model)
        if not row:
            return fail(f"不认识的模型 {want_model}（可选：{' / '.join(r[0] for r in PLAN_TABLE)}）", "unknown", "换成可选的模型 id 重试")
    else:
        mid = plan_pick(mem, vram_gb)
        if not mid:
            return fail(f"内存 {mem} GB、显存 {vram_gb} GB 太少：Strata 最小的模型也要内存加显存约 32 GB（或 32 GB 内存）", "memory")
        row = plan_row(mid)
    mid, family, smodel, label, dl_gb, need_gb, arena_gb, memtot = row
    have = mem + (vram_gb if memtot else 0)
    low_ram = have < need_gb
    total_gb = dl_gb + EXTRA_DL_GB
    disk_need = math.ceil(dl_gb + DISK_MARGIN_GB + ((arena_gb + 1) if low_ram and not memtot else 0))
    dl_min = math.ceil(total_gb * 1000 / dl_mbps / 60)
    minutes = dl_min + prep
    per_min = f"{dl_mbps * 60 / 1000:.1f}"
    text = (f"装 Strata 和 {label}：要下载约 {math.ceil(total_gb)} GB，按每分钟约 {per_min} GB 算要 {dl_min} 分钟；装依赖、准备模型和首次加载再约 {prep} 分钟，合计约 {minutes} 分钟。磁盘要留 {disk_need} GB。")
    if low_ram:
        text += f"内存 {mem} GB 比这个模型要的 {need_gb:g} GB 少，Strata 会从硬盘读一部分专家，回答会慢一些。"
    if vram_gb < 12 and not unified:
        text += "显存不到 12 GB：能跑，但大部分专家在 CPU 上算，比较慢。"
    if info["vendor"] == "amd":
        text += "AMD 显卡走 HIP 引擎。"
    if unified:
        text += "这是 Ryzen AI Max：显存就是内存，Windows 里要在 AMD 驱动里给显卡分够内存（上游建议 64 GB 以上）。"
    out.update(model=mid, label=label, family=family, strata_model=smodel, download_gb=math.ceil(total_gb), disk_need_gb=disk_need, download_minutes=dl_min,
               minutes=minutes, low_ram=low_ram, text=text, ok=True)
    if info["disk_gb"] < disk_need:
        return fail(f"磁盘只剩 {info['disk_gb']} GB，装 {label} 要约 {disk_need} GB", "disk")
    return out


def _probe(port: int, timeout: float = PROBE_TIMEOUT_S) -> bool:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for host in ("127.0.0.1", "[::1]"):
        try:
            with opener.open(f"http://{host}:{port}/v1/models", timeout=timeout) as r:
                if r.status == 200:
                    return True
        except Exception:  # noqa: BLE001 —— 没有服务、连不上都算没起来
            continue
    return False


def _is_local_url(url: str) -> bool:
    """请求目标是本机或局域网（回环 / 私网 / 链路本地 / localhost / .local / 单段主机名）时不走系统代理。"""
    try:
        host = (urlsplit(str(url or "")).hostname or "").strip("[]").lower()
    except ValueError:
        return False
    if not host:
        return False
    if host == "localhost" or host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
        return bool(ip.is_loopback or ip.is_private or ip.is_link_local)
    except ValueError:
        return "." not in host


def _dir_kb(paths) -> int:
    total = 0
    for root in paths:
        for dp, _dn, fn in os.walk(root):
            for f in fn:
                try:
                    total += os.path.getsize(os.path.join(dp, f))
                except OSError:
                    pass
    return total // 1024


def _watch_dirs(env) -> list[str]:
    """下载落到的目录：Strata 数据目录 / 日志目录、%APPDATA%\\Strata、HF_HOME、%USERPROFILE% 下 Hugging Face / ModelScope / Strata 三处缓存。
    只留真的存在的目录（变量没设、目录还没建都跳过，不报错）；同一个目录（HF_HOME 指到 %USERPROFILE%\\.cache\\huggingface 这种）
    和嵌在别的目录里的子目录都只算一次，否则「已下多少」会凭空翻倍。和 install_engine.sh 的 watch_dirs 同一套判据。"""
    home = env.get("USERPROFILE") or os.path.expanduser("~")
    cands = [data_dir(env), os.path.join(data_dir(env), "logs"), (os.path.join(env["APPDATA"], "Strata") if env.get("APPDATA") else ""), env.get("HF_HOME") or "",
             os.path.join(home, ".cache", "huggingface"), os.path.join(home, ".cache", "modelscope"), os.path.join(home, ".cache", "strata")]
    kept: list[str] = []
    for c in cands:
        if not c or not os.path.isdir(c):
            continue
        real = os.path.realpath(c)
        if real not in kept:
            kept.append(real)
    return [a for a in kept if not any(a != b and a.startswith(b + os.sep) for b in kept)]


class Installer:
    """把每一步的副作用（跑命令、下载、探端口、睡）都做成可替换的，test_engine_win.py 用假的跑完整流程。"""

    def __init__(self, env, emit=None, run=_run, popen=subprocess.Popen, fetch=None, probe=_probe, sleep=time.sleep, now=time.time):
        # 镜像 / 代理：进程 env 里有、传进来的 env 没写的补上（install.ps1 的 e2 和 strata launch 都从 self.env 出发）
        self.env = {**{k: os.environ[k] for k in MIRROR_ENV if os.environ.get(k)}, **(env or {})}
        self.run, self.popen, self.probe, self.sleep, self.now = run, popen, probe, sleep, now
        self.emit = emit or (lambda s: print(s, flush=True))
        self.fetch = fetch or self._fetch
        self.dd = data_dir(self.env)  # 统一走合并后的 env：STRATA_DATA_DIR 从进程 env 来也认
        self.logs = os.path.join(self.dd, "logs")
        self.cfg = os.path.join(self.env.get("APPDATA") or os.path.expanduser("~\\AppData\\Roaming"), "Strata")
        self.bin_dir = os.path.join(self.dd, "terminal", "current", "bin")
        self.strata = os.path.join(self.bin_dir, "strata.cmd")
        self.marker_path = os.path.join(self.dd, MARKER_NAME)
        self.step_cur = ""
        self.fresh = True

    # ---- 输出协议 ----
    def step(self, sid: str, text: str):
        self.step_cur = sid
        self.emit(f"STEP:start:{sid}")
        self.emit(f"==> [{sid}] {text}")

    def done(self, sid: str):
        self.emit(f"STEP:done:{sid}")

    def progress(self, stage: str, *, idx=None, step_total=None, done_gb=None, total_gb=None, mbps=None, eta_min=None, percent=None, text=""):
        """一行 PROGRESS（字段契约见文件头）：传进来的键才写，不知道的值不拿 0 顶替。跟 install_engine.sh 的 progress() 一字不差。"""
        si = step_index(self.step_cur) if idx is None else idx
        body = {"stage": stage}
        for k, v in (("step_index", si), ("step_total", len(STEP_IDS) if step_total is None else step_total), ("done_gb", done_gb), ("total_gb", total_gb),
                     ("mbps", mbps), ("eta_min", eta_min), ("percent", percent)):
            if v is not None:
                body[k] = v
        body["text"] = text
        self.emit("PROGRESS:" + json.dumps(body, ensure_ascii=False))

    def watch_download(self, p, stage: str, tick: float, total=None, extra_min: int = 0, dl_mbps: float | None = None) -> bool:
        """盯着 p 跑完，每 tick 秒刷一行 PROGRESS（和 install_engine.sh 的 watch_dl 同一套算法与节奏）。
        total=None 表示这一段上游没给总大小：只写 done_gb / mbps，不写 total_gb / eta_min / percent。
        返回 False = 连续 ENGINE_STALL_S 秒（terminal 段 120 / model 段 300）一个字节都没长，已经卡死，调用方要快失败；
        同样的 done_gb 和速度不重复刷（每 60 秒补一行心跳），不再把 0.0 GB / 0.0 MB/s 刷成 94 KB 垃圾。"""
        watch = _watch_dirs(self.env)
        base, t0 = _dir_kb(watch), self.now()
        hist = [(t0, base)]
        last_s = None
        stall_s = float(self.env.get("ENGINE_STALL_S") or (120 if stage == "download" else 300))
        last_kb, last_change = base, t0
        last_text, last_emit = "", 0.0
        while p.poll() is None:
            self.sleep(tick)
            if p.poll() is not None:
                break
            now = self.now()
            if last_s is not None and int(now) == last_s:  # 同一秒内不重复刷（间隔设成小数时也不会刷爆日志）
                continue
            last_s = int(now)
            kb = _dir_kb(watch)
            if kb == last_kb:  # 卡死判定只看有没有新字节（慢 ≠ 卡）
                if now - last_change >= stall_s:
                    done_gb = round(max((kb - base) * 1024 / 1e9, 0), 1)
                    self.progress(stage, done_gb=done_gb,
                                  text=f"{int(now - last_change)} 秒没有任何字节增长，下载卡住了（不是慢：检查网络 / 代理或 STRATA_FEED 镜像后重试）")
                    return False
            else:
                last_kb, last_change = kb, now
            hist = (hist + [(now, kb)])[-7:]  # 速度按最近约 6 个间隔算
            dt = max(now - hist[0][0], 1)
            done_gb = round(max((kb - base) * 1024 / 1e9, 0), 1)
            mbps = round(max((kb - hist[0][1]) * 1024 / 1e6 / dt, 0), 1)
            if total is None:
                what = " Strata Terminal 和引擎包" if stage == "download" else ""
                text = f"正在下载{what}，已下 {done_gb} GB，当前 {mbps} MB/s（这一段上游没给总大小，先不报还要多久）"
                if text == last_text and now - last_emit < 60:
                    continue
                last_text, last_emit = text, now
                self.progress(stage, done_gb=done_gb, mbps=mbps, text=text)
                continue
            left = max(total - done_gb, 0)
            percent = min(int(done_gb * 100 / total) if total > 0 else 0, 100)
            if left <= total * 0.03:
                text = f"已下 {done_gb} GB，下载基本完成，正在装依赖和准备模型，还要约 {extra_min} 分钟"
                eta = extra_min
            elif mbps < 0.5:
                eta = math.ceil(left * 1000 / (dl_mbps or float(self.env.get("ENGINE_DL_MBPS") or 16.7)) / 60) + extra_min
                text = f"已下 {done_gb} / {math.ceil(total)} GB，这会儿没在下载（在解压或校验），按每分钟 1 GB 算还要约 {eta} 分钟"
            else:
                eta = math.ceil(left * 1000 / mbps / 60) + extra_min
                text = f"已下 {done_gb} / {math.ceil(total)} GB，当前 {mbps} MB/s，还要约 {eta} 分钟"
            if text == last_text and now - last_emit < 60:
                continue
            last_text, last_emit = text, now
            self.progress(stage, done_gb=done_gb, total_gb=total, mbps=mbps, eta_min=eta, percent=percent, text=text)
        return True

    def _stop_stalled(self, p):
        # stop_tree 已经限时等过，这里只收取退出码，不能再无限等卡住的子进程。
        say = self.emit
        try:
            stopped = oscompat.stop_tree(p.pid)
            if p.poll() is None or not stopped:
                say("  警告：无法确认安装进程已停止，它可能还在后台跑")
        except (OSError, subprocess.SubprocessError) as e:
            say(f"  警告：停止安装进程失败，它可能还在后台跑（{e}）")

    def die(self, cls: str, msg: str) -> int:
        self.emit("FAILURE:" + json.dumps({"step": self.step_cur or "detect", "class": cls, "next": next_for(cls, self.dd, self.logs)}, ensure_ascii=False))
        self.emit(f"STEP:fail:{self.step_cur or 'detect'}:{msg}")
        print(f"错误：{msg}", file=sys.stderr)
        return 1

    # ---- 卸载标记（字段和 install_engine.sh 的 write_marker 一致，多一个 path_entry / 启动项 Run 键）----
    def write_marker(self, kind: str, name: str, plan: dict):
        os.makedirs(self.dd, exist_ok=True)
        m = {"by": "familiar", "version": 1, "platform": "windows-x86_64", "fresh_terminal": self.fresh, "strata_bin": self.strata, "data_dir": self.dd, "state_dir": self.logs,
             "config_dir": self.cfg, "preset": PRESET, "model": plan.get("strata_model", ""), "port": plan["port"], "service": {"kind": kind, "name": name, "file": ""},
             "installed_at": time.strftime("%F %T")}
        if self.fresh:
            m["path_entry"] = self.bin_dir  # install.ps1 往用户 PATH 加的那一项；卸载只在 Terminal 是 Familiar 全新装的时候才去掉它
        with open(self.marker_path, "w", encoding="utf-8") as w:
            json.dump(m, w, ensure_ascii=False)

    def _fetch(self, url: str, dest: str):
        """下载一个几 KB 的安装脚本（install.ps1）：连接 / 读取都限时，失败重试 2 次。
        原来 timeout=120：国内被 objects.githubusercontent.com 的 RST / 黑洞卡住时，前端就一直显示「安装中」。
        这里和 install_engine.sh 的 curl --connect-timeout 10 --max-time 30 --retry 2 对齐（总等待 ≤ 40 s），
        被重置时抛一句能照着做的话（classify 认 connection reset → network 类）。"""
        opener = (urllib.request.build_opener(urllib.request.ProxyHandler({}))
                  if _is_local_url(url) else urllib.request.build_opener())
        req = urllib.request.Request(url, headers={"User-Agent": "Familiar-EngineInstaller"})
        last: Exception | None = None
        for attempt in range(3):
            try:
                with opener.open(req, timeout=15) as r, open(dest, "wb") as w:
                    shutil.copyfileobj(r, w)
                return
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:  # 逐次重试，最后一次把原因抛出去
                last = e
                if attempt < 2:
                    time.sleep(2)
        reason = getattr(last, "reason", last)
        if isinstance(reason, (ConnectionResetError, ConnectionAbortedError)) or "reset" in str(reason).lower():
            raise RuntimeError(f"connection reset：访问 {url} 时连接被重置（网络重置），检查代理或把 STRATA_FEED 配成国内镜像后重试")
        raise RuntimeError(f"{type(reason).__name__}: {reason}（连不上 {url}，检查网络 / 代理或换 STRATA_FEED 镜像）")

    def run_cmd(self, plan: dict, family="", smodel="", context=0, parallel=0, port=0) -> list[str]:
        return [self.strata, "launch", "--family", family, "--model", smodel, "--context", str(context), "--parallel", str(parallel), "--port", str(port),
                "--access", "local", "--no-api-key", "--tune", "skip", "--save-preset", PRESET, "--no-tui", "--yes"]

    def run_value(self) -> str:
        """登录时跑的命令：用 PowerShell 隐藏窗口调 strata.cmd launch --preset（launch 把服务起在后台就返回）。"""
        q = self.strata.replace("'", "''")
        return f'powershell.exe -NoProfile -WindowStyle Hidden -Command "& \'{q}\' launch --preset {PRESET} --no-tui --yes"'

    # ---- 主流程 ----
    def main(self, argv: list[str]) -> int:
        dry, plan_only, yes, want, port = False, False, False, "", int(self.env.get("ENGINE_PORT") or 18099)
        i = 0
        while i < len(argv):
            a = argv[i]
            if a == "--dry-run":
                dry = True
            elif a == "--plan":
                plan_only = True
            elif a in ("--yes", "--allow-untested"):  # --allow-untested 只对 Mac 有意义，这里接受并忽略，让 Core 对各平台用同一套参数
                yes = True
            elif a in ("--port", "--model") and i + 1 < len(argv):
                i += 1
                if a == "--port":
                    port = int(argv[i]) if argv[i].isdigit() else 0
                else:
                    want = argv[i]
            else:
                print(f"未知参数：{a}", file=sys.stderr)
                return 2
            i += 1
        if not 1 <= port <= 65535:
            print(f"端口不对：{port}", file=sys.stderr)
            return 2
        say = (lambda s: None) if plan_only else self.emit
        self.emit_orig = self.emit
        if plan_only:
            self.emit = lambda s: None
        self.step("detect", "检测系统、显卡、显存、内存、磁盘")
        info = detect(self.env, self.run)
        say(f"  系统：windows-{info['arch']}，显卡：{info['gpu_count']} 张" + (f"，最大 {info['gpu']} {(info['vram_mb'] + 512) // 1024} GB（{info['vendor']}）" if info["gpu"] else "")
            + f"；内存：{info['mem_gb']} GB；可用磁盘：{info['disk_gb']} GB")
        already = (not dry) and (not info["hooked"]) and self.probe(port)
        self.done("detect")
        self.step("plan", "按内存和显存选模型")
        plan = make_plan(info, self.env, want, port)
        plan["already_running"] = already
        if plan_only:
            self.emit = self.emit_orig
            self.emit(json.dumps(plan, ensure_ascii=False))
            return 0
        if not plan["ok"]:
            self.emit("FAILURE:" + json.dumps({"step": "plan", "class": plan["class"] or "unknown", "next": plan["next"]}, ensure_ascii=False))
            self.emit(f"STEP:fail:plan:{plan['reason']}")
            print(f"错误：{plan['reason']}", file=sys.stderr)
            return 1
        say(f"  选中：{plan['label']}（{plan['model']}）。{plan['text']}")
        if already:
            say(f"  127.0.0.1:{port} 已经有引擎在响应 /v1/models，不重复安装")
            for s in ("plan", "terminal", "model", "unit", "wait"):
                self.done(s)
            return 0
        self.done("plan")
        return self.install(plan, dry, want)

    def install(self, plan: dict, dry: bool, want: str) -> int:
        env, say = self.env, self.emit
        family, smodel = plan["family"], plan["strata_model"]
        context = int(plan["context"])
        parallel = int(env.get("ENGINE_PARALLEL") or 4)
        port, total = plan["port"], float(plan["download_gb"])
        # 落盘统计的间隔：model 段（权重）默认 4 秒（3–5 秒一次，每 10 秒一次时前端那几分钟看不到变化）；
        # terminal 段（Terminal 包）默认 1 秒，同一秒内不重复刷。和 install_engine.sh 的两个环境变量同名同默认值。
        wait_s, prog_s = int(env.get("ENGINE_WAIT_S") or 1800), float(env.get("ENGINE_PROGRESS_S") or 4)
        dl_tick, dl_mbps, prep = float(env.get("ENGINE_DL_PROGRESS_S") or 1), float(env.get("ENGINE_DL_MBPS") or 16.7), plan["prepare_minutes"]
        # 归属：这台机器上原来就有 Strata 吗（重跑安装沿用第一次的判断）
        old = None
        try:
            with open(self.marker_path, encoding="utf-8") as r:
                old = json.load(r).get("fresh_terminal")
        except (OSError, ValueError):
            pass
        pre = os.path.isfile(self.strata) or os.path.isdir(self.dd)
        self.fresh = old if isinstance(old, bool) else not pre
        # terminal
        self.step("terminal", f"安装 Strata Terminal 到 {self.dd}")
        say(mirror_note(env))  # 排障入口：这次装到底走哪个源（失败在下载之前时，日志里就只剩这一行说话）
        if env.get("ENGINE_FAKE_INSTALL") == "1":
            say("  [fake] 跳过真下载，用 PATH 里的假 strata")
            self.strata = shutil.which("strata") or self.strata
        elif os.path.isfile(self.strata):
            say("  已有 Strata Terminal，跳过")
        elif dry:
            say(f"  [dry-run] 下载 {env.get('STRATA_FEED') or DEFAULT_FEED}/install.ps1 并用 PowerShell 运行（装进 {self.dd}，不要管理员）")
        else:
            feed = (env.get("STRATA_FEED") or DEFAULT_FEED).rstrip("/")
            tmp = os.path.join(env.get("TEMP") or env.get("TMP") or os.path.expanduser("~"), "strata-install.ps1")
            try:
                self.fetch(f"{feed}/install.ps1", tmp)
            except Exception as e:  # noqa: BLE001
                return self.die(classify(str(e)) if classify(str(e)) != "unknown" else "network", f"装 Strata Terminal 没成功（下载 {feed}/install.ps1 失败：{e}）")
            e2 = {**os.environ, **env, "STRATA_FEED": feed, "STRATA_DATA_DIR": self.dd}
            # 后台跑 install.ps1 + watch_download 盯落盘：这一段原来全程静默（前台等，几分钟里前端只有一句 STEP:start:terminal）。
            # 输出进 install.log（和 strata launch 同一份），stdout 只留 STEP / PROGRESS 协议行。
            log = os.path.join(self.logs, "install.log")
            os.makedirs(self.logs, exist_ok=True)
            with open(log, "ab") as lw:
                lw.write(f"==> {time.strftime('%F %T')} powershell -File {tmp}\n".encode("utf-8"))
                lw.flush()
                p = self.popen(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", tmp], stdout=lw, stderr=subprocess.STDOUT,
                               stdin=subprocess.DEVNULL, env=e2)
                ok = self.watch_download(p, stage_of("terminal"), dl_tick)
            if not ok:
                self._stop_stalled(p)
                return self.die("network", f"下载 Strata 安装脚本卡住了：连续 {int(float(env.get('ENGINE_STALL_S') or 120))} 秒没有任何字节增长。"
                                           f"检查网络 / 代理，或把 STRATA_FEED 配成国内镜像后重试（默认从 {feed} 下）")
            rc = p.wait()
            if rc != 0:
                try:
                    why = ([x for x in open(log, encoding="utf-8", errors="replace").read().splitlines() if x.strip()] or [""])[-1][:240]
                except OSError:
                    why = ""
                return self.die(classify(why) if classify(why) != "unknown" else "network", f"装 Strata Terminal 没成功（install.ps1 退出码 {rc}）：{why}")
        if not dry:
            self.write_marker("none", "", plan)
        self.done("terminal")
        # model
        self.step("model", f"下载引擎和 {plan['label']}（约 {plan['download_gb']} GB，这一步最久）")
        # 初始 PROGRESS 必须是这一步的第一条输出：原来第一行要等一个 prog_s（10 秒）的 sleep 之后才出现，前端那 10 秒是空白
        if not dry:
            self.progress(stage_of("model"), done_gb=0.0, percent=0, text=f"开始下载模型 {plan['label']}（约 {plan['download_gb']} GB），先准备下载环境")
        cmd = self.run_cmd(plan, family, smodel, context, parallel, port)
        log = os.path.join(self.logs, "install.log")
        if dry:
            say(f"  [dry-run] {' '.join(cmd)} >>{log}")
            say(f"  [dry-run] 每 {prog_s:g}s 一行 PROGRESS（stage=model）：按 %LOCALAPPDATA%\\Strata、%APPDATA%\\Strata、HF_HOME、%USERPROFILE% 下三处缓存里存在的那些目录的增长量算已下多少、当前速度和还要多久")
        else:
            os.makedirs(self.logs, exist_ok=True)
            with open(log, "ab") as lw:
                lw.write(f"==> {time.strftime('%F %T')} {' '.join(cmd)}\n".encode("utf-8"))
                lw.flush()
                p = self.popen(cmd, stdout=lw, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL)
                # 权重下到哪由 Strata 决定（数据目录 / HF_HOME / 三处默认缓存都可能），watch_download 里一起盯
                ok = self.watch_download(p, stage_of("model"), prog_s, total, prep, dl_mbps)
            if not ok:
                self._stop_stalled(p)
                return self.die("network", f"下载模型卡住了：连续 {int(float(env.get('ENGINE_STALL_S') or 300))} 秒没有任何字节增长（不是慢）。"
                                           "检查网络 / 代理，或换个下载源（ENGINE_SOURCE=huggingface/modelscope）后重试，已经下好的部分会接着下")
            rc = p.wait()
            if rc != 0:
                try:
                    lines = [x for x in open(log, encoding="utf-8", errors="replace").read().splitlines() if re.search(r"error|fail|not enough|refus|denied|cannot|needs|unsupported|no space", x, re.I)]
                    why = (lines[-1] if lines else "")[:240]
                except OSError:
                    why = ""
                return self.die(classify(why), f"strata launch 没成功（退出码 {rc}）：{why or '没有输出'}；完整日志在 {log}。重试会接着已经下好的部分继续")
        self.done("model")
        # unit：登录时重新拉起
        self.step("unit", f"写登录启动项 {RUN_KEY}\\{RUN_NAME}")
        if dry:
            say(f"  [dry-run] reg add {RUN_KEY} /v {RUN_NAME} /t REG_SZ /d {self.run_value()} /f")
        else:
            rc, out = self.run(["reg", "add", RUN_KEY, "/v", RUN_NAME, "/t", "REG_SZ", "/d", self.run_value(), "/f"], 30)
            if rc != 0:
                say("  警告：登录启动项没写成功：重新登录后引擎不会自动拉起，手动运行 strata launch --preset familiar-engine 即可")
            self.write_marker("runkey", RUN_NAME, plan)
        self.done("unit")
        # wait
        self.step("wait", f"等 http://127.0.0.1:{port}/v1/models 有响应（最多 {wait_s}s，模型要加载）")
        if dry:
            say(f"  [dry-run] 每 5 s 探一次，200 即完成；超时就报 STEP:fail:wait 并提示看 {self.logs}\\serve.log")
        else:
            t, ok, nxt = 0, False, 0
            while t < wait_s:
                if self.probe(port):
                    ok = True
                    break
                if t >= nxt:
                    # 这一段不下载（重心是把模型读进显存）：不写 mbps —— 没在下载时写 0 会让人以为卡住了
                    self.progress(stage_of("wait"), done_gb=math.ceil(total), total_gb=math.ceil(total), eta_min=(180 - t + 59) // 60 if t < 180 else 1,
                                  percent=100, text=f"下载和准备都好了，正在第一次加载模型（Strata 说一般 1–3 分钟），已等 {t} 秒")
                    nxt = t + int(prog_s * 3)
                self.sleep(5)
                t += 5
            if not ok:
                return self.die("startup", f"等了 {wait_s}s 引擎还没响应；看 {self.logs}\\serve.log")
        self.done("wait")
        # 最后一行 stage=done：前端按 percent=100 收进度条，不用自己判断「STEP:done:wait 之后还算不算在装」
        if not dry:
            self.progress("done", idx=len(STEP_IDS), done_gb=math.ceil(total), total_gb=math.ceil(total), percent=100, text="引擎装好并已就绪")
        say(f"完成：Strata 在 http://127.0.0.1:{port}/v1 提供 {plan['label']}；回到 App 重新检测即可登记成模型来源")
        return 0


def main(argv: list[str] | None = None) -> int:
    return Installer(dict(os.environ)).main(list(sys.argv[1:] if argv is None else argv))


if __name__ == "__main__":
    sys.exit(main())
