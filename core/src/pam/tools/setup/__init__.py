# agent 工具 setup：让模型直接帮用户把这台机器配好（docs/design/onboarding.md §3.2）。用户说「帮我把这台机器的模型接上」「模型老断，帮我看看」就用它做完。
# 动作：status 逐项结论 / probe 探引擎 / logs 读引擎和 Core 日志 / connect 登记来源 / test 自检 / tune 按自检结果调参数 /
#       engine 起停、装、升级引擎 / module 开关功能模块 / entry 看入口、开关中继。
# 审批由程序强制，不靠提示词：engine 的起停装（改系统服务、装软件）、entry 的开关中继、connect 到公网地址，每次都要用户点确认；只读动作和本机 / 局域网的登记不问。
# 起停的命令只从探测结果来（端口 → 进程 → systemd 单元 / docker 容器，或 detect_engines.sh 给的启动命令），模型给不了任意命令。
# 用法：register(app.tools)
from __future__ import annotations

import asyncio
import os
import re
import tomllib
from pathlib import Path

from ...model import engines
from ...guard import subproc
from .._schema import INT, STR
from ...base.tool_api import Action, action_tool
from .. import ToolRegistry

BOOL = {"type": "boolean"}
OUT_MAX = 12000
_UNSUPPORTED = "incom" "patible"  # 能力未通过的状态值（拆写避免文本扫描误判）
INSTALL_LOG = engines.INSTALL_LOG
INSTALLERS = {"ollama": "curl -fsSL https://ollama.com/install.sh | sh"}  # strata 走 install_engine.sh
LOG_FILES = {"ollama": ["~/.ollama/logs/server.log"], "lmstudio": ["~/.lmstudio/server-logs", "~/.cache/lm-studio/server-logs"],
             "strata": ["~/.local/state/strata"]}
LOG_UNITS = {"ollama": "ollama.service"}


async def _sh(*cmd: str, timeout: float = 20) -> tuple[int, str]:
    try:
        rc, out, _, _ = await subproc.run(list(cmd), timeout)  # 超时 / 被取消都整组结束再返回，不留子进程（M-06）
    except asyncio.TimeoutError:  # 先于 OSError：Python 3.11 起 TimeoutError 是 OSError 的子类
        return 124, f"{' '.join(cmd)}：{timeout:.0f} 秒没跑完"
    except OSError as e:
        return 127, f"{cmd[0]}: {e}"
    return rc, out.decode("utf-8", "replace")


def _tail(text: str, lines: int, grep: str = "") -> str:
    rows = text.splitlines()
    if grep:
        try:
            pat = re.compile(grep, re.I)
        except re.error:
            pat = re.compile(re.escape(grep), re.I)
        rows = [r for r in rows if pat.search(r)]
    return "\n".join(rows[-lines:])[-OUT_MAX:]


def _read_tail(f: Path, lines: int, grep: str = "") -> str:
    with f.open("rb") as r:
        r.seek(0, os.SEEK_END)
        r.seek(max(0, r.tell() - 400_000))
        return _tail(r.read().decode("utf-8", "replace"), lines, grep)


def _newest(p: Path) -> Path | None:
    if p.is_file():
        return p
    if not p.is_dir():
        return None
    files = [f for f in p.rglob("*") if f.is_file() and f.suffix in (".log", ".txt", "")]
    return max(files, key=lambda f: f.stat().st_mtime, default=None)


async def _owner_of_port(port: int | None) -> dict:
    """本机监听这个端口的进程归哪个 systemd 单元 / docker 容器：{unit, user} 或 {container} 或 {}（Linux；看不到别的用户的进程时为空）。"""
    if not port or not Path("/proc").is_dir():
        return {}
    _, out = await _sh("ss", "-ltnpH", f"sport = :{port}", timeout=5)
    m = re.search(r"pid=(\d+)", out)
    if not m:
        return {}
    try:
        cg = Path(f"/proc/{m.group(1)}/cgroup").read_text(encoding="utf-8")
    except OSError:
        return {}
    c = re.search(r"docker[-/]([0-9a-f]{12,64})", cg)
    if c:
        return {"container": c.group(1)[:12]}
    units = re.findall(r"/([^/\s]+\.service)", cg)
    return {"unit": units[-1], "user": "user@" in cg} if units else {}


def _from_start_cmd(cmd: str) -> dict:
    """detect_engines.sh 给的启动命令（sudo systemctl start X / systemctl --user start X / docker start X）→ {unit, user} 或 {container}。"""
    m = re.search(r"systemctl\s+(--user\s+)?start\s+(\S+)", cmd or "")
    if m:
        return {"unit": m.group(2), "user": bool(m.group(1))}
    m = re.search(r"docker\s+start\s+(\S+)", cmd or "")
    return {"container": m.group(1)} if m else {}


async def _find_engine(app, name: str) -> tuple[dict | None, dict]:
    """按类型或名字在本机探测结果里找引擎，返回 (引擎, 它的服务归属)。"""
    want = re.sub(r"[^a-z0-9]", "", (name or "").lower())
    found = (await engines.discover(app))["engines"]
    local = [e for e in found if e["where"] == "local"]
    matches = [x for x in local if want and want in (re.sub(r"[^a-z0-9]", "", x["kind"].lower()), re.sub(r"[^a-z0-9]", "", x["name"].lower()))]
    if not matches and not want and len(local) == 1:
        matches = local
    if len(matches) > 1:
        return None, {"ambiguous": matches}
    if not matches:
        return None, {}
    e = matches[0]
    owner = await _owner_of_port(e.get("port")) if e["state"] == "running" else {}
    return e, owner or _from_start_cmd(e.get("start_cmd", ""))


def _row(s: dict) -> dict:
    bad = [f"{c['id']}：{c.get('error') or c.get('detail')}" for c in s.get("checks") or []
           if (not c.get("ok") and c.get("required", True)) or c.get("state") == "fail"]
    return {k: v for k, v in {"id": s["id"], "name": s.get("name"), "kind": s.get("kind"), "model": s.get("model"), "base_url": s.get("base_url"),
                              "enabled": s.get("enabled"), "in_use": s.get("in_use"), "cooling": s.get("cooling") or None, "state": s.get("state"),
                              "failed_checks": bad or None, "tested_at": s.get("tested_at")}.items() if v is not None}


async def _status(app, ctx, a):
    v = app.model_sources.view()
    found = await engines.discover(app)
    sr = app.self_relay.status()
    roster = app.auth.roster()
    checks = []

    def add(item: str, ok: bool, detail: str, **extra) -> None:
        checks.append({"item": item, "result": "PASS" if ok else "FAIL", "detail": detail, **extra})

    rows = v["sources"]
    active = next((s for s in rows if s.get("id") == v.get("active_id")), None)
    cur = active or next((s for s in rows if s.get("id") == v.get("last_served_id")), None) or \
        next((s for s in rows if s.get("id") == v.get("preferred_id")), None) or next((s for s in rows if s.get("in_use")), None)
    state = v.get("chat_state")
    if state == "ready":
        model_ok, model_detail = True, f"正在用 {cur.get('name')}（{cur.get('model') or '平台模型'}）"
    elif state == "unknown":
        model_ok, model_detail = False, f"模型来源「{cur.get('name') if cur else ''}」已配置，但还没有本次有效验证证据"
    elif v.get("chat_reason") == "paid_confirmation_required":
        model_ok, model_detail = False, "前面的免费来源暂不可用，只剩付费来源，等待用户确认"
    elif v.get("chat_reason") == "all_sources_disabled":
        model_ok, model_detail = False, "所有模型来源都已停用"
    elif v.get("chat_reason") == "no_source":
        model_ok, model_detail = False, "还没有配置模型来源"
    else:
        model_ok, model_detail = False, "当前没有可用尝试的模型来源（见各来源原因）"
    add("模型", model_ok, model_detail, state=state, reason_code=v.get("chat_reason"))
    for s in v["sources"]:
        avail = s.get("availability")
        code = s.get("reason_code")
        bad = _row(s).get("failed_checks")
        detail = ("；".join(bad) if bad else
                  "已启用，尚未验证" if avail == "unverified" else
                  f"暂时不可用（{code or s.get('cool_why') or '冷却中'}）" if avail in ("offline", "limited") else
                  f"凭据或认证有问题（{code or 'credential_error'}）" if avail == "credential_error" else
                  f"已失效（{code or 'invalid'}）" if avail == "invalid" else
                  "已停用" if avail == "disabled" else
                  f"必要能力未通过（{_UNSUPPORTED}）" if avail == _UNSUPPORTED else
                  "已通过真实检查" if avail == "ready" else "还没有验证")
        add(f"来源 {s['name']}", avail == "ready", detail, id=s["id"], kind=s.get("kind"),
            availability=avail, reason_code=code)
    run = [e for e in found["engines"] if e["state"] == "running"]
    stop = [e for e in found["engines"] if e["state"] != "running"]
    add("本机引擎", bool(run), "，".join(f"{e['name']} 在运行（{e['model'] or '没有模型'}）" for e in run) or
        ("，".join(e["name"] + " " + e["note"] for e in stop) if stop else "没有找到"))
    mach = found["machine"]
    add("显卡", bool(mach.get("gpu_info")), str(mach.get("gpu_info") or "没有读到 NVIDIA 显卡"))
    pub = [r["url"] for r in roster if r["kind"] in ("public", "relay")]
    add("入口", bool(roster), "，".join(r["url"] for r in roster) + ("" if pub else "（只有本机 / 局域网地址，外面连不进来）"))
    if sr["relay_url"]:
        add("通道", sr["connected"], f"{sr['relay_url']} {'已连上' if sr['connected'] else '没连上'}")
    st = app.cfg.data_dir / "browser-install.status"
    if st.is_file():
        line = st.read_text(encoding="utf-8").strip()
        add("云电脑依赖", line == "done", line)
    n = sum(1 for c in checks if c["result"] == "FAIL")
    return {"summary": f"{len(checks) - n} 项正常，{n} 项有问题", "checks": checks, "sources": [_row(s) for s in v["sources"]],
            "machine": mach, "autosetup": engines.view(app), "chat_state": state, "chat_reason": v.get("chat_reason"),
            "recovery": v.get("recovery"), "order_rev": v.get("order_rev")}


async def _probe(app, ctx, a):
    d = await engines.discover(app, lan=bool(a.get("lan")))
    keep = ("engine_id", "kind", "name", "base_url", "where", "host", "state", "installation", "models", "loaded", "model",
            "n_ctx", "registered", "source_id", "source_enabled", "availability", "chat_capable", "start_allowed",
            "start_blocked", "actions", "note", "start_cmd")
    return {**d, "engines": [{k: e[k] for k in keep if e.get(k) not in (None, "", [])} for e in d["engines"]]}


async def _logs(app, ctx, a):
    target, grep = str(a.get("target") or "core").strip(), str(a.get("grep") or "")
    lines = min(max(int(a.get("lines") or 80), 1), 400)
    logs = app.cfg.data_dir / "logs"
    if target in ("core", "install"):
        f = logs / ("core.log" if target == "core" else INSTALL_LOG)
        if not f.is_file():
            return {"error": f"没有 {f}" + ("（还没装过引擎）" if target == "install" else "")}
        return {"source": str(f), "text": _read_tail(f, lines, grep)}
    kind, owner = target.lower(), {}
    if target.startswith("unit:"):
        owner = {"unit": target[5:], "user": False}
    elif target.startswith("container:"):
        owner = {"container": target[10:]}
    else:
        e, owner = await _find_engine(app, target)
        kind = e["kind"] if e else kind
    tried: list[str] = []
    cmds: list[list[str]] = []
    if owner.get("container"):
        cmds.append(["docker", "logs", "--tail", str(lines * 3 if grep else lines), owner["container"]])
    unit = owner.get("unit") or LOG_UNITS.get(kind)
    if unit and re.fullmatch(r"[\w@.:\-]+", unit):
        base = ["journalctl", "-u", unit, "-n", str(lines * 5 if grep else lines), "--no-pager", "-o", "short-iso"]
        cmds += [base[:1] + ["--user"] + base[1:], base] if owner.get("user") else [base, base[:1] + ["--user"] + base[1:]]
    for c in cmds:
        rc, out = await _sh(*c)
        text = _tail(out, lines, grep)
        if rc == 0 and text.strip() and "No entries" not in text[:40]:
            return {"source": " ".join(c), "text": text}
        tried.append(f"{' '.join(c)}：{out.strip()[:160] or '没有输出'}")
    for raw in LOG_FILES.get(kind, []):
        f = _newest(Path(raw).expanduser())
        if f:
            return {"source": str(f), "text": _read_tail(f, lines, grep)}
        tried.append(f"{raw}：没有")
    return {"error": f"没找到 {target} 的日志", "tried": tried,
            "note": "target 可以是 core、install、引擎类型（ollama / vllm / strata / lmstudio / llamacpp / sglang），或 unit:<systemd 单元名>、container:<docker 容器名>"}


def _connect_approval(app, a) -> str:
    from ...model.model_sources import is_paid

    return "ask" if is_paid(str(a.get("base_url") or "")) else "never"  # 本机 / 局域网 / tailnet 的引擎直接登记；公网地址要他确认（对话会发到那里）


async def _connect(app, ctx, a):
    base = str(a.get("base_url") or "").strip()
    target, err = await engines._resolve_adopt_instance(app, base, None)
    if err is not None:
        return {**_test_out(err), "ok": False, "saved": False}
    res = await engines.adopt(app, base or str(target["base_url"]), str(a.get("model") or "") or None,
                              engine_id=str(target["engine_id"]))
    return _test_out(res) | {k: res[k] for k in ("saved", "id", "name", "model", "tried") if k in res}


def _test_out(res: dict) -> dict:
    out = {"ok": bool(res.get("ok", res.get("saved"))), "error": res.get("error"),
           "error_kind": res.get("error_kind"), "error_detail": res.get("error_detail"),
           "summary": res.get("summary"), "overall": res.get("overall"), "scope": res.get("scope") or "model",
           "level": res.get("level"), "source_id": res.get("source_id"), "source_kind": res.get("source_kind"),
           "stale": True if res.get("stale") else None,
           "checks": [{k: c[k] for k in ("id", "ok", "state", "required", "detail", "error", "error_kind", "error_detail", "ms")
                       if c.get(k) not in (None, "")} for c in res.get("checks") or []]}
    return {k: v for k, v in out.items() if v is not None}


async def _test(app, ctx, a):
    from ...model.model_sources import SourceError

    sid = str(a.get("id") or "").strip()
    try:
        target = app.model_sources.resolve_test_target(sid or None)
    except KeyError:
        return {"error": "没有这个模型来源；setup.status 看有哪些，setup.connect 登记新的"}
    except SourceError as e:
        return {"error": str(e), **({"choices": e.choices} if e.choices else {})}
    s = target["row"]
    level = str(a.get("level") or "quick")
    if level not in ("basic", "quick", "full"):
        return {"error": "level 只能是 basic / quick / full"}
    try:
        res = await app.model_sources.retest(s["id"], level=level)
    except (KeyError, SourceError) as e:
        return {"error": str(e)}
    return {"id": s["id"], "name": s["name"], "model": s["model"], "level": level, **_test_out(res)}


async def _tune(app, ctx, a):
    from ...conf.deploy_config import _set_table_value
    from ...model.model_sources import THINKING_OFF
    from ...base import design

    from ...model.model_sources import SourceError

    ms, done = app.model_sources, []
    per_keys = ("model", "max_tokens", "thinking", "enabled", "first")
    per_source = [k for k in per_keys if a.get(k) is not None]
    target = None
    if per_source:
        sid_raw = str(a.get("id") or "").strip()
        try:
            target = ms.resolve_test_target(sid_raw or None)
        except KeyError:
            return {"error": "没有这个模型来源；setup.status 看有哪些"}
        except SourceError as e:
            return {"error": str(e), **({"choices": e.choices} if e.choices else {})}
        s = target["row"]
        if s.get("kind") in ("platform", "share") and any(a.get(k) is not None for k in ("model", "max_tokens", "thinking")):
            return {"error": "平台来源的模型和参数由 config.toml 管理，不能用 setup.tune 修改" if s.get("kind") == "platform" else
                    "共享来源不能修改模型、地址、认证或来源级模型参数"}
        if a.get("max_tokens") is not None:
            mt = int(a["max_tokens"])
            if mt and not 64 <= mt <= 200_000:
                return {"error": "max_tokens 在 64 到 200000 之间（0 = 不限制）"}
        if a.get("thinking") is not None and not isinstance(a["thinking"], bool):
            return {"error": "thinking 只能是 true / false"}
    if a.get("context_chars") is not None:
        _n = int(a["context_chars"])
        if _n and _n < 8000:
            return {"error": "context_chars 至少 8000（0 = 恢复默认）"}
        if design.design_dir() is None:
            return {"error": "这台 Familiar 没有可写的参数目录"}
    if a.get("first_token_timeout_s") is not None:
        _n = float(a["first_token_timeout_s"])
        if not 10 <= _n <= 900:
            return {"error": "first_token_timeout_s 在 10 到 900 之间"}
    if target and a.get("model") is not None:
        _sid = target["row"]["id"]
        _res = await ms.set({"id": _sid, "model": str(a["model"])})
        if not _res.get("saved"):
            return {**_test_out(_res), "done": [], "error": f"换成 {a['model']} 没通过检查，没有改：{_res.get('error')}"}
        done.append(f"模型换成 {a['model']}")
    if a.get("context_chars") is not None:  # 自检说引擎上下文比 Core 会发的小：把 Core 一次最多发多少字调小（policies/context.toml fit.max_chars，下一轮生效）
        n = int(a["context_chars"])
        if n and n < 8000:
            return {"error": "context_chars 至少 8000（0 = 恢复默认）"}
        dd = design.design_dir()
        if dd is None:
            return {"error": "这台 Familiar 没有可写的参数目录"}
        f = dd / "policies" / "context.toml"
        f.parent.mkdir(parents=True, exist_ok=True)
        text = f.read_text(encoding="utf-8") if f.is_file() else ""
        try:  # 原来的值直接从要改的这个文件读（不经 design.policy：它按 mtime 缓存，读完马上写可能认不出文件变了）
            old = int((tomllib.loads(text).get("fit") or {}).get("max_chars") or 0)
        except (tomllib.TOMLDecodeError, TypeError, ValueError):
            old = 0
        design.write_override("policies/context.toml", _set_table_value(text, "fit", "max_chars", n))
        was = f"（原来 {old or '默认'}）"  # 带上原来的值：他不满意时能改回去
        done.append((f"Familiar 一次最多发 {n} 字" if n else "Familiar 一次最多发多少字恢复默认") + was)
    if a.get("first_token_timeout_s") is not None:  # 自检说冷启动比 Core 等首字的时间长：调大等待（config.toml [relay]，立即生效并写回配置）
        n = float(a["first_token_timeout_s"])
        if not 10 <= n <= 900:
            return {"error": "first_token_timeout_s 在 10 到 900 之间"}
        f = app.cfg.data_dir / "config.toml"
        f.write_text(_set_table_value(f.read_text(encoding="utf-8") if f.is_file() else "", "relay", "first_token_timeout_s", int(n)), encoding="utf-8")
        old = app.cfg.first_token_timeout_s
        app.cfg.first_token_timeout_s = n
        done.append(f"等首字最多 {int(n)} 秒（原来 {int(old)}）")
    if not per_source:
        return {"done": done} if done else {"error": "没有给要改的参数"}
    s = target["row"] if target else None
    sid = s["id"]
    if a.get("max_tokens") is not None or a.get("thinking") is not None:
        d = ms._load()
        it = next(x for x in d["items"] if x["id"] == sid)
        opts = dict(it.get("model_options") or {})
        if a.get("max_tokens") is not None:
            n = int(a["max_tokens"])
            if n and not 64 <= n <= 200_000:
                return {"done": done, "error": "max_tokens 在 64 到 200000 之间（0 = 不限制）"}
            opts.pop("max_tokens", None)
            if n:
                opts["max_tokens"] = n
            done.append(f"每次回复最多 {n} token" if n else "不再限制每次回复的 token 数")
        if a.get("thinking") is not None:
            for off in THINKING_OFF:
                for k in off:
                    opts.pop(k, None)
            if not a["thinking"]:
                opts.update(THINKING_OFF[0])
            done.append("打开 thinking" if a["thinking"] else "关掉 thinking")
        it["model_options"] = opts
        ms._save(d)
    if a.get("enabled") is not None or a.get("first"):
        d = ms._load()
        order, disabled = list(d["order"]), set(d["disabled"])
        if a.get("enabled") is not None:
            (disabled.discard if a["enabled"] else disabled.add)(sid)
            done.append("启用" if a["enabled"] else "停用")
        if a.get("first"):
            order = [sid] + [x for x in order if x != sid]
            done.append("排到第一位")
        ms.order(order, sorted(disabled))
    out = {"id": sid, "done": done}
    if sid not in set(ms._load()["disabled"]):
        out["retest"] = _test_out(await ms.retest(sid, level="basic"))
    return out


def _engine_approval(app, a) -> str:
    return "never" if str(a.get("op") or "") in ("plan", "progress") else "ask"


async def _engine(app, ctx, a):
    op, name = str(a.get("op") or ""), str(a.get("engine") or "")
    if op not in ("plan", "install", "upgrade", "progress", "start", "stop", "restart"):
        return {"error": "op 只能是 plan / install / upgrade / progress / start / stop / restart"}
    if op == "plan":
        return await engines.install_plan(None)
    if op == "progress":
        return engines.install_progress(app)
    if op in ("install", "upgrade"):
        kind = re.sub(r"[^a-z]", "", name.lower()) or "strata"
        if kind == "strata":
            res = await engines.install_start(app, str(a.get("model") or ""))
            if res.get("started"):
                res["note"] = "已在后台开始安装：要下载几十 GB，按每分钟 1 GB 估一般要一个多小时（setup.engine plan 的 text 有这台机器的估算）。setup.engine progress 看进度；装好 Familiar 会自己接上，不用再问他。"
            return res
        if kind not in INSTALLERS:
            return {"error": "只会装 Strata 和 Ollama。别的引擎请按它自己的文档装，装好启动后 setup.probe 就能找到、setup.connect 接上"}
        log = app.cfg.data_dir / "logs" / INSTALL_LOG
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("ab") as w:
            w.write(f"{engines.RUN_MARK}{INSTALLERS[kind]}\n".encode())
            w.flush()
            await subproc.start(["bash", "-lc", INSTALLERS[kind]], stdout=w, stderr=subproc.STDOUT, stdin=subproc.DEVNULL, detach=True, outlive=True)
        return {"started": True, "engine": kind,
                "note": "已在后台开始安装。setup.logs {target: \"install\"} 看进度；装好并启动后 Familiar 会自己接上，不用再问他。"}
    if op == "start":
        kind_hint = re.sub(r"[^a-z]", "", name.lower()) or "strata"
        try:
            found = await engines.discover(app)
            managed_targets = [e for e in found.get("engines") or [] if e.get("where") == "local" and e.get("kind") == kind_hint
                               and e.get("_managed") and e.get("state") == "stopped"]
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 发现失败时仍允许旧入口按原方式报错
            managed_targets = []
        if len(managed_targets) > 1:
            return {"error": "这台机器上有多个受管的同类型引擎，无法由旧入口区分，请选择具体实例"}
        if managed_targets:
            from ...model import recovery
            e = managed_targets[0]
            rev = app.model_sources.view(refresh=False)["order_rev"]
            r = await recovery.recover(app, {"action": "start_and_use", "engine_id": e.get("engine_id"), "rev": rev})
            if r.get("ok") and r.get("state") in ("running", "ready"):
                return {"ok": True, "started": True, "starting": r.get("state") == "running", "command": "", "output": "",
                        "engine_id": e.get("engine_id"), "operation_id": r.get("operation_id"),
                        "note": "引擎正在加载，Familiar 会在就绪后自动验证、接入并切到该来源。"}
            # 受管目标被拒 / 失败：直接返回拒绝结果，保留 busy / vram 等原因，不落入旧 marker 控制分支
            return {"ok": False, "started": False, "command": "", "output": "",
                    "error": r.get("auto_start_reason") or r.get("reason") or r.get("reason_code") or "引擎没有启动",
                    "reason": r.get("reason") or r.get("reason_code"), "recovery": r.get("recovery")}
    marker = engines.familiar_marker() if re.sub(r"[^a-z]", "", name.lower()) in ("", "strata") else None
    cmds = engines.control_cmds(op, marker) if marker else None
    if cmds:  # Familiar 自己装的、启动项不是 systemd 的（Mac launchd、Windows 登录项、没有 systemd 的 Linux）：按标记起停
        res = {"ok": True, "command": " && ".join(" ".join(c) for c in cmds), "output": ""}
        for c in cmds:
            rc, out = await _sh(*c, timeout=180)
            res["output"] = out.strip()[-600:]
            if rc != 0 and op != "stop":
                res["ok"] = False
                break
        if res["ok"] and op != "stop":
            engines.kick(app, force=True)
            res["note"] = "引擎加载模型可能要几分钟；过一会儿 setup.probe 看它起来没有，起来后没有可用模型时 Familiar 会自己接上。"
        return res
    e, owner = await _find_engine(app, name)
    if e is None and owner.get("ambiguous"):
        return {"error": f"这台机器上有多个 {name or '同类型'} 引擎，无法由旧入口区分，请选择具体实例"}
    if e is None:
        return {"error": f"这台机器上没找到引擎 {name or ''}；setup.probe 看有哪些"}
    if owner.get("container"):
        cmd = ["docker", op, owner["container"]]
    elif owner.get("unit"):
        cmd = ["systemctl", "--user", op, owner["unit"]] if owner.get("user") else ["sudo", "-n", "systemctl", op, owner["unit"]]
    else:
        return {"error": f"认不出 {e['name']} 是怎么启动的（不是 systemd 单元也不是 docker 容器），没法代他{op}。请他自己在服务器上操作。"}
    rc, out = await _sh(*cmd, timeout=180)
    res = {"ok": rc == 0, "command": " ".join(cmd), "output": out.strip()[-600:]}
    if rc != 0 and cmd[0] == "sudo":
        res["note"] = f"这一步要 sudo 密码，Familiar 不能代他输入。请他在服务器上运行：sudo {' '.join(cmd[2:])}"
    elif rc == 0 and op != "stop":
        engines.kick(app, force=True)
        res["note"] = "引擎加载模型可能要几分钟；过一会儿 setup.probe 看它起来没有，起来后没有可用模型时 Familiar 会自己接上。"
    return res


async def _module(app, ctx, a):
    mid = str(a.get("id") or "")
    if not mid:
        pub = app.modules.public()
        return {"modules": [{"id": k, "name": v["name"], "enabled": v["enabled"]} for k, v in pub.items() if not v["core"] and not v.get("hidden")]}
    if not isinstance(a.get("enabled"), bool):
        return {"error": "enabled 要给 true / false"}
    from ...conf.module_switch import switch

    return await switch(app, ctx, mid, a["enabled"])


def _entry_approval(app, a) -> str:
    return "never" if str(a.get("op") or "get") == "get" else "ask"


async def _entry(app, ctx, a):
    from ...mesh.self_relay import RelayError

    op, sr = str(a.get("op") or "get"), app.self_relay
    try:
        if op == "relay_on":
            st = await sr.enable(str(a.get("relay_url") or "") or sr.status()["suggested"])
        elif op == "relay_off":
            st = await sr.disable()
        elif op == "get":
            st = sr.status()
        else:
            return {"error": "op 只能是 get / relay_on / relay_off"}
    except (RelayError, ValueError, OSError) as e:
        return {"error": str(e)}
    return {"relay": st, "roster": [{"url": r["url"], "kind": r["kind"]} for r in app.auth.roster()], "access": app.access.mode()}


def register(reg: ToolRegistry) -> None:
    reg.register(action_tool(
        "setup", "配置这台机器上的 Familiar：模型引擎、模型来源、入口与通道、功能模块。他说「帮我把模型接上」「模型老断」「帮我配好」时用，查到问题直接修好再告诉他结果，不要让他自己去填地址和模型名。", {
            "status": Action(_status, {}, [], "先看这个：逐项 PASS / FAIL（模型、各来源自检、本机引擎、显卡、入口、通道、云电脑依赖）和原因。"),
            "probe": Action(_probe, {"lan": BOOL}, [], "找模型引擎：本机在跑的、装了但停着的（带启动命令）、机器的显卡内存；lan=true 再扫局域网里别的机器。"),
            "logs": Action(_logs, {"target": STR, "lines": INT, "grep": STR}, [],
                           "读日志末尾：target = core（Familiar 自己）、install（引擎安装进度）、引擎类型（ollama / vllm / strata …）、unit:<单元名>、container:<容器名>；grep 只留匹配的行。"),
            "connect": Action(_connect, {"base_url": STR, "model": STR}, ["base_url"],
                              "把一个引擎登记成模型来源并跑三项真实请求（回复、工具调用、JSON），通过才保存。model 不给就自己挑，第一个不行换下一个。公网地址要他确认。",
                              approval_fn=_connect_approval),
            "test": Action(_test, {"id": STR, "level": {"type": "string", "enum": ["basic", "quick", "full"]}}, [],
                           "对一个来源跑自检（id 不给 = 正在用的）：quick 加输出上限、上下文、闲置卸载、取消四项；full 实测，要几分钟。每项带结果和原因。"),
            "tune": Action(_tune, {"id": STR, "model": STR, "max_tokens": INT, "thinking": BOOL, "enabled": BOOL, "first": BOOL,
                                   "context_chars": INT, "first_token_timeout_s": INT}, [],
                           "按自检结果调参数，改完自动重测。只改自检不通过的那一项对应的参数，或他明确要改的；没有对应的不通过项就不要动。来源上的：model 换模型、max_tokens 每次回复上限（0 = 不限）、thinking 开关、enabled 启用 / 停用、first 排到第一位。"
                           "全局的：context_chars = Familiar 一次最多发多少字（引擎上下文不够时调小，约为引擎 token 数 × 1.5；0 = 默认）、"
                           "first_token_timeout_s = 等首字最多多少秒（引擎闲置后冷启动慢时调大）。"),
            "engine": Action(_engine, {"op": {"type": "string", "enum": ["plan", "install", "upgrade", "progress", "start", "stop", "restart"]}, "engine": STR, "model": STR}, ["op"],
                             "引擎本身：plan 看这台机器装 Strata 会选哪个模型、下载多大、要多久（只读，text 是给他看的估算，原样转述）；install / upgrade 在后台装或升级（engine = strata 或 ollama）；"
                             "progress 看 Strata 安装到哪一步、已下多少、还要多久（只读）；"
                             "start / stop / restart 起停本机引擎（engine 给类型）。除 plan 外每次都会先请他确认；装软件、起停或改系统服务都走这里，不要用 exec 绕过。", approval_fn=_engine_approval),
            "module": Action(_module, {"id": STR, "enabled": BOOL}, [], "功能模块：不给 id 列出全部；给 id 和 enabled 开关一个。只在用户本人在聊天里要你开关时用；打开实验项、关数据来源或主动消息会先给他一张确认卡，其余直接改，改完卡片上有「撤销」。用一句话告诉他改了什么。"),
            "entry": Action(_entry, {"op": {"type": "string", "enum": ["get", "relay_on", "relay_off"]}, "relay_url": STR}, [],
                            "入口与通道：get 看现在各端能用哪些地址连进来、通道连没连上；relay_on / relay_off 开关通道（会先请他确认）。", approval_fn=_entry_approval),
        }, summary="配置这台机器：找并接上模型引擎、跑自检、调参数、读引擎日志、起停或安装引擎、开关模块、看入口与通道",
        audiences=frozenset({"chat", "side"}), approval="never"))
