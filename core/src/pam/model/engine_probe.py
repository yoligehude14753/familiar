# 引擎自检的后五项（models.test 第 4–8 项，MVP A1「引擎自检」）：输出上限、上下文真实大小、闲置卸载、tool call 后超时取消、提前停止率。
# 每项给 state（pass 通过 / fail 不通过 / na 不适用 / unknown 没测出）和一句人话 detail（不通过时 error 是同一句）；都是 required=false，不影响 ok。
# 档位：quick（「测试」默认）只发小请求、读引擎自报的接口，几秒内完成；full（「完整测试」）真生成到配置的上限、用 Core 一次最多会发的长输入实测上下文、
#   Ollama 先卸载再实测冷启动，几十秒到两三分钟。付费来源不做长输入实测（按 token 计费）。
# 引擎接口只读、短超时、读不到就当没有：<base>/models（meta.n_ctx / max_model_len / context_length）、<root>/props、/slots、/health、/metrics
#   （Strata、llama.cpp、vLLM），<root>/api/ps（Ollama）。full 档对 Ollama 发一次 keep_alive=0 让它卸载（下一次请求会自己加载回来）。
from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

import httpx

from ..base.model_ports import probe_messages
from .tokens import estimate_budget, estimate_text_budget

CHARS_PER_TOKEN = 1.5  # 估算用：Core 发的中文为主的上下文大约每 token 1.5 字；full 档用长输入实测后按回包的 prompt_tokens 校准
QUICK_CAP = 24  # quick 档的输出上限探测：要 24 个 token，看引擎是否按上限停下并报 finish_reason=length
FULL_CAP = 2048  # full 档没配置上限时按这个实测
CANCEL_WAIT = {"quick": 30.0, "full": 60.0}  # 等模型开始吐 tool call 的时间，等不到这一项判「没测出」
CANCEL_HOLD = 1.0  # 收到 tool call 后再连着这么久才断开：引擎这时正在生成参数
STOP_WAIT = 5.0  # 取消后等引擎停下这次请求的时间
INFO_TIMEOUT = 3.0
COUNT_PROMPT = "从 1 开始往下数，一行一个数字，一直数到 5000，中间不要停，不要写别的内容。"
NOTE_TOOL = {"type": "function", "function": {"name": "save_note", "description": "把一段文字存成笔记",
                                              "parameters": {"type": "object", "properties": {"title": {"type": "string"}, "content": {"type": "string"}},
                                                             "required": ["title", "content"]}}}
# 短提示 + tool_choice 指定 save_note + 本机引擎关思考：Strata 上 0.1 s 内就出 tool call（「写 3000 字文章」那版要先思考 18–46 s）；参数要写很长，断开时还远没写完
CANCEL_PROMPT = "调用 save_note：title 写「数数」，content 写从 1 数到 3000 的阿拉伯数字，用逗号隔开。"
FORCE_NOTE = {"type": "function", "function": {"name": "save_note"}}
NO_THINK = {"chat_template_kwargs": {"enable_thinking": False}}
FILLER = "第{i}段：今天记了一些日常琐事，天气不错，中午吃了面，路上看见一只猫在晒太阳。Notes {i}: errands, weather, lunch.\n"
FILLER_TAIL = "\n\n上面这些只是测试用的填充。只回答一个字：好。"
REQUEST_FIELDS_ALLOWANCE = 256  # 长输入实测时给请求里 model / stream / max_tokens / 模型选项这些字段留的 token
EARLY_RUNS = {"quick": 3, "full": 10}  # 提前停止率：同一道题发几次
EARLY_N = 40
EARLY_CAP = 800  # 40 行平方约 330 token，留足余量：写到上限算「没测出」而不是提前停
EARLY_SYS_CHARS = 8000
EARLY_PROMPT = "依次写出 1 到 {n} 每个整数的平方，每行一个，格式「n² = 值」，不要别的内容，不要调用工具。"
SQUARE_LINE = re.compile(r"^\s*(\d+)\s*²\s*=\s*(\d+)\s*$", re.M)
CTX_ERR = re.compile(r"context|too long|too many tokens|maximum|exceed|n_ctx|length", re.I)

Run = Callable[..., Awaitable[tuple[Any, "str | None", float]]]


@dataclass
class Probe:
    """test() 交给四项探测的东西：同一个临时 LLMClient 的 run()、原始 HTTP（取消探测和读引擎接口用）、配置值和前三项的计时。"""
    run: Run
    http: httpx.AsyncClient
    base: str
    headers: dict
    wire_model: str
    opts: dict
    level: str
    local: bool
    paid: bool
    first_ms: int
    warm_ms: int
    first_token_s: float
    budget_tokens: int  # 这个模型一次最多会发的 token 数（context_budget.budget_for(...).hard，和对话请求发送前的裁剪同一条线）
    max_tokens: int | None = None
    raw_error: Callable[[str], str] = lambda _cid: ""  # 某项最近一次失败的原始错误（HTTP 状态 + 上游回包），判「上下文超了」用
    error_kind: Callable[[str], str] = lambda _cid: ""  # 某项最近一次失败的分类（model_errors.explain 的 kind）；too_long = Core 本地没发出去
    chat_opts: dict | None = None  # 对话时真正追加的请求字段（config 的 model_options，如 Qwen 关 thinking）；None = 同 opts
    set_opts: Callable[[dict], None] = lambda _o: None  # 换 run() 追加的请求字段
    gate_run: Callable[[Callable[[], Awaitable[Any]]], Awaitable[Any]] | None = None  # 直连请求过模型门：gate_run(call) 排到名额再调 call()；None = 直接调（单测、脱离 Core 时）
    timeout_s: float | None = None  # 直连流的超时（engine.probe 的 kind 配置 params.timeout_s）；None = 现状（等 tool call 的时间 + 15 s）
    pre_send: Callable[[], bool] | None = None  # 直连流/取消探针发送前核对目标身份仍属于本次测试（目标变了就不发）
    info: dict = field(default_factory=dict)
    lang: str = "zh"

    def probe_text(self, zh: str, en: str) -> str:
        return en if self.lang == "en" else zh

    @property
    def root(self) -> str:
        return re.sub(r"/v1/?$", "", self.base.rstrip("/"))


def check(cid: str, state: str, detail: str, ms: int = 0, **extra) -> dict:
    return {"id": cid, "ok": state in ("pass", "na"), "state": state, "ms": ms, "detail": detail,
            "error": detail if state == "fail" else None, "error_kind": None, "error_detail": None, "required": False, **extra}


def secs(ms: float) -> str:
    return f"{ms / 1000:.1f} s"


# ---------- 读引擎接口 ----------
async def _get(p: Probe, url: str) -> Any:
    return await _fetch(p.http, p.headers, url)


def _pos_int(n: Any) -> int | None:
    return n if isinstance(n, int) and not isinstance(n, bool) and n > 0 else None


def _min_ctx(*vals: Any) -> int | None:
    xs = [int(v) for v in vals if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0]
    return min(xs) if xs else None


def _is_sglang_info(sinfo: Any) -> bool:
    """SGLang /get_server_info 的强身份字段；只有 context_length 不足以认成 SGLang。"""
    return isinstance(sinfo, dict) and any(k in sinfo for k in ("model_path", "tokenizer_path", "max_running_requests"))


def _model_rows(payload: Any) -> list[dict]:
    """从 /v1/models 回包取模型行：标准 data 列表优先，缺失时回退 models 列表。"""
    if not isinstance(payload, dict):
        return []
    raw = payload.get("data")
    if not isinstance(raw, list):
        raw = payload.get("models")
    if not isinstance(raw, list):
        return []
    rows: list[dict] = []
    for item in raw:
        if isinstance(item, str) and item:
            rows.append({"id": item})
        elif isinstance(item, dict):
            rows.append(item)
    return rows


def _models_ctx(models_payload: Any, wire_model: str | None = None) -> int | None:  # default-ok: None = 未指定目标模型，只在只返回一个模型时采用其上下文
    rows = _model_rows(models_payload)
    if not rows:
        return None
    if wire_model:
        hit = [d for d in rows if d.get("id") == wire_model]
        rows = hit or (rows if len(rows) == 1 else [])
    elif len(rows) != 1:
        return None
    vals: list[int] = []
    for d in rows:
        n = (d.get("meta") or {}).get("n_ctx") if isinstance(d.get("meta"), dict) else None
        n = n or d.get("max_model_len") or d.get("context_length") or d.get("max_context_length")
        if isinstance(n, (int, float)) and not isinstance(n, bool) and n > 0:
            vals.append(int(n))
    return min(vals) if vals else None


def ollama_same_model(a: Any, b: Any) -> bool:
    """Ollama 模型名按完整 tag 比较（未写 tag 等同 :latest），不能让不同量化 / 尺寸 tag 互相碰撞。"""
    def norm(v: Any) -> tuple[str, str]:
        s = str(v or "").strip().lower()
        if not s:
            return "", ""
        slash = s.rfind("/")
        colon = s.rfind(":")
        if colon > slash:
            return s[:colon], s[colon + 1:]
        return s, "latest"

    na, nb = norm(a), norm(b)
    return bool(na[0]) and na == nb


def _ollama_num_ctx(payload: Any) -> int | None:
    """Ollama /api/show / 运行态里真实的上下文大小：parameters 里运行配置的 num_ctx 优先，其次顶层 / model_info。"""
    if not isinstance(payload, dict):
        return None
    vals: list[int] = []
    n = payload.get("num_ctx")
    if isinstance(n, (int, float)) and not isinstance(n, bool) and n > 0:
        vals.append(int(n))
    params = payload.get("parameters")
    if isinstance(params, str):
        for m in re.finditer(r"(?m)^\s*num_ctx\s+(\d+)\s*$", params):
            vals.append(int(m.group(1)))
    elif isinstance(params, dict):
        n = params.get("num_ctx")
        if isinstance(n, (int, float)) and not isinstance(n, bool) and n > 0:
            vals.append(int(n))
    info = payload.get("model_info")
    if isinstance(info, dict):
        for k, v in info.items():
            if str(k).lower().endswith("context_length") or str(k).lower() == "context_length":
                if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0:
                    vals.append(int(v))
    if isinstance(payload.get("context_length"), (int, float)) and not isinstance(payload.get("context_length"), bool) \
            and payload["context_length"] > 0:
        vals.append(int(payload["context_length"]))
    return min(vals) if vals else None


def _ollama_ps_row(ps: Any, wire_model: str | None) -> dict | None:
    rows = [m for m in (ps.get("models") or []) if isinstance(m, dict)] if isinstance(ps, dict) else []
    if not rows:
        return None
    if wire_model:
        return next((m for m in rows if ollama_same_model(m.get("name") or m.get("model"), wire_model)), None)
    return rows[0] if len(rows) == 1 else None


async def _ollama_show(http: httpx.AsyncClient, headers: dict, root: str, model: str) -> Any:
    """读 Ollama /api/show（POST）：真实 num_ctx 和模型信息只有这个接口给。只读、短超时，读不到返回 None。"""
    if not model:
        return None
    url = root.rstrip("/") + "/api/show"
    try:
        r = await http.post(url, headers=headers, json={"model": model, "name": model}, timeout=INFO_TIMEOUT)
        if r.status_code != 200:
            return None
        ct = r.headers.get("content-type", "")
        return r.json() if "json" in ct or r.text.lstrip().startswith(("{", "[")) else None
    except (httpx.HTTPError, ValueError):
        return None


def _lmstudio_rows(v0: Any) -> list[dict]:
    if not isinstance(v0, dict) or not isinstance(v0.get("data"), list):
        return []
    return [d for d in v0["data"] if isinstance(d, dict) and isinstance(d.get("id"), str) and d.get("id")]


def _lmstudio_ctx(v0: Any, wire_model: str | None) -> int | None:
    rows = _lmstudio_rows(v0)
    if not rows:
        return None
    if wire_model:
        hit = [d for d in rows if d.get("id") == wire_model]
        rows = hit or (rows if len(rows) == 1 else [])
    elif len(rows) != 1:
        return None
    vals: list[int] = []
    for d in rows:
        n = d.get("max_context_length") or ((d.get("meta") or {}).get("n_ctx") if isinstance(d.get("meta"), dict) else None)
        if isinstance(n, (int, float)) and not isinstance(n, bool) and n > 0:
            vals.append(int(n))
    return min(vals) if vals else None


def is_llama_props(props: Any) -> bool:
    """llama.cpp /props 的身份字段（标准 default_generation_settings，也认只给 n_ctx / total_slots 的版本）。"""
    if not isinstance(props, dict):
        return False
    return "default_generation_settings" in props or ("total_slots" in props and "n_ctx" in props)


async def engine_facts(http: httpx.AsyncClient, base: str, headers: dict, wire_model: str | None = None) -> dict:  # default-ok: None = 未指定 wire 模型名，读取时不挑模型
    """引擎自报的事实（同步来源时读一次，pam.model_sources）。只读、短超时，读不到的项为 None：
    slots：同时开了几路。Strata 取 /v1/status 的 concurrency.serving（= 启动参数 --parallel；显存不够时比 requested 少，所以取 serving），
      Strata 的 /slots 是会话前缀缓存的槽位，不当并行路数读；llama.cpp 取 /props 的 total_slots（= -np）。vLLM、Ollama 等不报。
    gpus：引擎跑在哪几张显卡上（Strata /v1/status machine.gpu.name，多卡用「 + 」连起来），给最佳并发按显存带宽估（model_gate.best_estimate）。"""
    root = re.sub(r"/v1/?$", "", base.rstrip("/"))
    out: dict = {"slots": None, "gpus": None, "ctx": None}
    models_payload, health, props, sinfo, ps, v0 = await asyncio.gather(
        _fetch(http, headers, base.rstrip("/") + "/models"),
        _fetch(http, headers, root + "/health"),
        _fetch(http, headers, root + "/props"),
        _fetch(http, headers, root + "/get_server_info"),
        _fetch(http, headers, root + "/api/ps"),
        _fetch(http, headers, root + "/api/v0/models"),
    )
    model_ctx = _models_ctx(models_payload, wire_model)
    if isinstance(health, dict) and health.get("service") == "strata":
        st = await _fetch(http, headers, root + "/v1/status")
        if isinstance(st, dict):
            conc = st.get("concurrency")
            out["slots"] = _pos_int(conc.get("serving")) if isinstance(conc, dict) else None
            gpu = (st.get("machine") or {}).get("gpu") if isinstance(st.get("machine"), dict) else None
            name = gpu.get("name") if isinstance(gpu, dict) else None
            out["gpus"] = name.strip() if isinstance(name, str) and name.strip() else None
            context = st.get("context")
            out["ctx"] = _pos_int(context.get("native")) if isinstance(context, dict) else None  # 单个请求的窗口（每路各自一份，见 docs/design/context-budget.md §4）
        out["ctx"] = _min_ctx(out["ctx"], model_ctx)
        return out
    if is_llama_props(props):
        out["slots"] = _pos_int(props.get("total_slots"))
        settings = props.get("default_generation_settings")
        nctx = _pos_int(settings.get("n_ctx")) if isinstance(settings, dict) and settings.get("n_ctx") else _pos_int(props.get("n_ctx"))
        out["ctx"] = nctx  # llama.cpp：这里的 n_ctx 已是每路的（总 -c 按 -np 均分后）
    elif _is_sglang_info(sinfo):
        # SGLang：/get_server_info 报 context_length / max_running_requests（不报就是 None，不猜）
        out["slots"] = _pos_int(sinfo.get("max_running_requests"))
        out["ctx"] = _pos_int(sinfo.get("context_length"))
    # Ollama：/api/ps 给运行中的模型（带 context_length），/api/show 给真实 num_ctx
    row = _ollama_ps_row(ps, wire_model)
    if isinstance(ps, dict) and isinstance(ps.get("models"), list):
        ollama_ctx = _pos_int((row or {}).get("context_length"))
        show_model = wire_model or str((row or {}).get("name") or (row or {}).get("model") or "")
        if not show_model:
            ps_rows = [m for m in ps.get("models") or [] if isinstance(m, dict) and (m.get("name") or m.get("model"))]
            show_model = str(ps_rows[0].get("name") or ps_rows[0].get("model")) if len(ps_rows) == 1 else ""
        if show_model:
            ollama_ctx = _min_ctx(ollama_ctx, _ollama_num_ctx(await _ollama_show(http, headers, root, show_model)))
        out["ctx"] = _min_ctx(out["ctx"], ollama_ctx)
    out["ctx"] = _min_ctx(out["ctx"], _lmstudio_ctx(v0, wire_model))
    out["ctx"] = _min_ctx(out["ctx"], model_ctx)
    return out


async def _fetch(http: httpx.AsyncClient, headers: dict, url: str) -> Any:
    try:
        r = await http.get(url, headers=headers, timeout=INFO_TIMEOUT)
        if r.status_code != 200:
            return None
        ct = r.headers.get("content-type", "")
        return r.json() if "json" in ct or r.text.lstrip().startswith(("{", "[")) else r.text
    except (httpx.HTTPError, ValueError):
        return None


async def engine_info(p: Probe) -> dict:
    """引擎类型、自报的上下文 / 输出上限、加载状态、能不能看到在跑的请求。云端只读 /models（OpenRouter 等会给 context_length）。"""
    models = await _get(p, p.base.rstrip("/") + "/models")
    info: dict = {"kind": "unknown", "n_ctx": None, "n_predict": None, "loaded": None, "sleeping": None, "busy_api": None, "ollama": None, "slots": None}
    rows = _model_rows(models)
    hit = [d for d in rows if d.get("id") == p.wire_model] or (rows if len(rows) == 1 else [])
    if hit:
        d = hit[0]
        n = (d.get("meta") or {}).get("n_ctx") or d.get("max_model_len") or d.get("context_length") or d.get("max_context_length")
        info["n_ctx"] = int(n) if isinstance(n, (int, float)) and n > 0 else None
        st = (d.get("status") or {}).get("value") if isinstance(d.get("status"), dict) else None
        if st:
            info["loaded"] = st == "loaded"
    if not p.local:
        return info
    props, health, slots, ps, sinfo, v0, metrics = await asyncio.gather(
        _get(p, p.root + "/props"), _get(p, p.root + "/health"), _get(p, p.root + "/slots"),
        _get(p, p.root + "/api/ps"), _get(p, p.root + "/get_server_info"),
        _get(p, p.root + "/api/v0/models"), _get(p, p.root + "/metrics"))
    # kind 只能由引擎自己的特征接口确认：/v1/models 的 owned_by 是自报字段，远端 / 私网代理可伪造，
    # 不能单独当作本地推理引擎（进而当作可信本地免费）的证据。
    if isinstance(health, dict) and health.get("service") == "strata":
        info["kind"] = "strata"
        info["loaded"] = health.get("loaded", info["loaded"])
        info["n_ctx"] = _min_ctx(info.get("n_ctx"), health.get("max_context"))
        act = await _get(p, p.base.rstrip("/") + "/status")  # Strata 的 /slots 看不到在跑的请求，/v1/status 的 activity 才是准的
        if isinstance(act, dict) and isinstance((act.get("activity") or {}).get("in_flight"), int):
            info["busy_api"] = "strata"
    if info["kind"] in ("unknown", "ollama") and isinstance(ps, dict) and isinstance(ps.get("models"), list):
        info["kind"] = "ollama"
        ps_rows = [m for m in ps["models"] if isinstance(m, dict)]
        row = _ollama_ps_row(ps, p.wire_model or None)
        info["ollama"] = {"loaded": row is not None, "expires_at": (row or {}).get("expires_at")}
        info["loaded"] = row is not None
        if row and row.get("context_length"):
            info["n_ctx"] = _min_ctx(info.get("n_ctx"), row["context_length"])
        show_model = p.wire_model or str((row or {}).get("name") or (row or {}).get("model") or "")
        if not show_model and len(ps_rows) == 1:
            show_model = str(ps_rows[0].get("name") or ps_rows[0].get("model") or "")
        if show_model:
            info["n_ctx"] = _min_ctx(info.get("n_ctx"), _ollama_num_ctx(await _ollama_show(p.http, p.headers, p.root, show_model)))
    if info["kind"] == "unknown" and _lmstudio_rows(v0):
        info["kind"] = "lmstudio"
        lm_rows = _lmstudio_rows(v0)
        lm_hit = [d for d in lm_rows if d.get("id") == p.wire_model] if p.wire_model else (lm_rows if len(lm_rows) == 1 else [])
        if lm_hit:
            st0 = str(lm_hit[0].get("state") or "").lower()
            if st0 in ("loaded", "not-loaded", "not_loaded"):
                info["loaded"] = st0 == "loaded"
        info["n_ctx"] = _min_ctx(info.get("n_ctx"), _lmstudio_ctx(v0, p.wire_model or None))
    if info["kind"] == "unknown" and is_llama_props(props):
        info["kind"] = "llama.cpp"
        info["slots"] = _pos_int(props.get("total_slots"))
    if info["kind"] == "unknown" and isinstance(metrics, str) and re.search(r"(?m)^\s*vllm:", metrics):
        info["kind"] = "vllm"
    # SGLang 只能认强身份字段，不能因为有 context_length 就把 vLLM / Strata / llama.cpp 改判成 SGLang。
    if _is_sglang_info(sinfo) and info["kind"] in ("unknown", "sglang"):
        info["kind"] = "sglang"
        info["n_ctx"] = _min_ctx(info.get("n_ctx"), sinfo.get("context_length"))
    if is_llama_props(props):
        gs = props.get("default_generation_settings") or {}
        if isinstance(gs, dict):
            info["n_ctx"] = _min_ctx(info.get("n_ctx"), gs.get("n_ctx") or props.get("n_ctx"))
        npred = (gs.get("params") or {}).get("n_predict", gs.get("n_predict")) if isinstance(gs, dict) else None
        info["n_predict"] = int(npred) if isinstance(npred, int) and npred > 0 else None
        if "is_sleeping" in props:
            info["sleeping"] = bool(props["is_sleeping"])
    if not info["busy_api"]:
        if isinstance(slots, list) and slots and isinstance(slots[0], dict) and "is_processing" in slots[0]:
            info["busy_api"] = "slots"
        elif info["kind"] == "vllm":
            info["busy_api"] = "vllm_metrics"
    return info


@dataclass(frozen=True)
class Busy:
    """引擎里在跑的请求。n=None：看不到。sigs：每个在跑请求的标识（slot id + 任务号 / 提示 token 数），引擎不给就空；
    total：引擎累计收到的请求数（Strata /v1/status），两次之间差几就是这段时间新开了几个请求。"""
    n: int | None = None
    sigs: frozenset = frozenset()
    total: int | None = None


async def busy(p: Probe) -> Busy:
    kind = p.info.get("busy_api")
    if kind == "strata":
        s = await _get(p, p.base.rstrip("/") + "/status")
        act = s.get("activity") if isinstance(s, dict) else None
        if isinstance(act, dict) and isinstance(act.get("in_flight"), int):
            tot = act.get("requests")
            return Busy(act["in_flight"], total=tot if isinstance(tot, int) else None)
    elif kind == "slots":
        s = await _get(p, p.root + "/slots")
        if isinstance(s, list):
            sigs = frozenset(f"{x.get('id', i)}:{x.get('id_task', x.get('n_prompt_tokens', ''))}"
                             for i, x in enumerate(s) if isinstance(x, dict) and x.get("is_processing"))
            return Busy(len(sigs), sigs)
    elif kind == "vllm_metrics":
        t = await _get(p, p.root + "/metrics")
        m = re.search(r"^vllm:num_requests_running\{[^}]*\}\s+([0-9.]+)", t or "", re.M) if isinstance(t, str) else None
        if m:
            return Busy(int(float(m.group(1))))
    return Busy()


# ---------- 4 输出上限 ----------
async def output_limit(p: Probe) -> dict:
    full = p.level == "full"
    cap = (p.max_tokens or p.info.get("n_predict") or FULL_CAP) if full else QUICK_CAP
    src = p.probe_text("配置的", "configured") if full and p.max_tokens else (
        p.probe_text("引擎报告的", "reported") if full and p.info.get("n_predict") else p.probe_text("要求的", "requested"))
    r, _, dt = await p.run("output_limit", messages=[{"role": "user", "content": COUNT_PROMPT}], max_tokens=cap)
    ms = int(dt * 1000)
    if r is None:
        return check("output_limit", "fail", p.probe_text(f"未能完成 {cap} token 的输出测试。", f"The {cap}-token output test failed."), ms, cap=cap)
    n = (r.usage or {}).get("completion_tokens")
    est = n is None
    if est:
        n = int(len(r.text) / CHARS_PER_TOKEN)
    fr = r.finish_reason
    extra = {"cap": cap, "tokens": n, "finish_reason": fr}
    approx = p.probe_text("约 ", "about ") if est else ""
    generated = f"{approx}{n} token" + ("" if n == 1 else "s")
    if n > cap + 4 and not est:
        return check("output_limit", "fail", p.probe_text(
            f"{src}上限是 {cap} token，实际生成了 {n} token。", f"The {src} limit was {cap} tokens, but the model generated {n}."), ms, **extra)
    if fr == "length":
        if full and n < cap * 0.9:
            return check("output_limit", "fail", p.probe_text(
                f"{src}上限是 {cap} token，回复在 {approx}{n} token 就被截断了。请调大引擎的输出上限。",
                f"The reply was cut off at {generated}, below the {src} limit of {cap}. Increase the engine’s output limit."), ms, **extra)
        return check("output_limit", "pass", p.probe_text(
            f"{src}上限是 {cap} token，回复在 {approx}{n} token 因长度上限截断。",
            f"The reply was cut off at {generated} with a {src} limit of {cap}."), ms, **extra)
    if n >= cap * 0.9:
        return check("output_limit", "fail", p.probe_text(
            f"回复接近 {cap} token 上限时停止，引擎没有说明是否截断，分不出回复是否完整。",
            f"The reply ended near the {cap}-token limit. The engine did not indicate whether it was cut off."), ms, **extra)
    return check("output_limit", "unknown", p.probe_text(
        f"回复在 {approx}{n} token 时已结束，未达到 {cap} token 上限。",
        f"The reply ended after {generated}, below the limit of {cap}."), ms, **extra)


# ---------- 5 上下文真实大小 ----------
async def context(p: Probe) -> dict:
    need = int(p.budget_tokens)
    n_ctx = p.info.get("n_ctx")
    tr = p.probe_text
    adjust = tr("请调大引擎的上下文或缩短输入。", "Increase the engine’s context window or shorten the input.")
    extra = {"engine_ctx": n_ctx, "need_tokens": need}
    reported = (tr(f"引擎报告的上下文为 {n_ctx} token。", f"The engine reports a context window of {n_ctx} tokens.")
                if n_ctx else tr("没读到引擎上下文大小。", "The engine did not report its context size."))
    if p.level != "full" or p.paid:
        detail = reported + tr(f"预计最多需要 {need} token。", f" Up to {need} tokens may be needed.")
        if n_ctx and n_ctx < need:
            detail += " " + adjust
        if p.paid:
            detail += tr("付费来源不做长输入实测。", " Long inputs are not tested on paid sources.")
        elif not n_ctx:
            detail += tr("可用完整测试验证长输入。", " Run a full test to check long inputs.")
        return check("context", ("pass" if n_ctx >= need else "fail") if n_ctx else "unknown", detail, **extra)
    t0 = time.monotonic()
    got = await _ctx_probe(p, filler_text(need))
    ms = int((time.monotonic() - t0) * 1000)
    if got[0] == "ok":
        pt = got[1]
        amount = str(pt) if pt else tr(f"约 {need}", f"about {need}")
        return check("context", "pass", tr(f"实测可接收 {amount} token 的输入。", f"The engine accepted {amount} input tokens."),
                     ms, **extra, probed_tokens=pt, answered_by="engine")
    if got[0] == "local":
        return _local_refusal(p, ms, extra)
    if got[0] == "error":
        return check("context", "unknown", tr("长输入测试没有完成。", "The long-input test did not finish. ") + reported,
                     ms, **extra, answered_by="engine")
    half = await _ctx_probe(p, filler_text(need // 2))
    ms = int((time.monotonic() - t0) * 1000)
    if half[0] == "local":
        return _local_refusal(p, ms, extra)
    claim = tr(f"引擎报告的 {n_ctx} token 和实测不符。", f"The reported limit of {n_ctx} tokens differs from the test result. ") if n_ctx and n_ctx >= need else ""
    if half[0] == "ok":
        amount = str(half[1]) if half[1] else tr(f"约 {need // 2}", f"about {need // 2}")
        return check("context", "fail", tr(f"实测能接收 {amount} token，约 {need} token 的输入被引擎拒绝。",
                     f"The engine accepted {amount} tokens but rejected about {need}. ") + claim + adjust,
                     ms, **extra, probed_tokens=half[1], answered_by="engine")
    rejected = need // 2 if half[0] == "rejected" else need
    return check("context", "fail", tr(f"约 {rejected} token 的输入被引擎拒绝。", f"The engine rejected about {rejected} input tokens. ") + claim + adjust,
                 ms, **extra, answered_by="engine")


def _local_refusal(p: Probe, ms: int, extra: dict) -> dict:
    return check("context", "unknown", p.probe_text("长输入超出 Familiar 的发送上限，没发给引擎。", "The test input exceeded Familiar’s limit and was not sent to the engine."),
                 ms, **extra, answered_by="local")


def filler_text(tokens: int) -> str:
    """按对话请求发送前裁剪用的同一套计量（tokens.estimate_budget）凑出约 tokens 个 token 的长输入；
    逐段累加的估算只会偏高（每段单独取整），再扣掉请求里 model / stream / max_tokens 等字段的余量，整份请求不会超过 tokens。"""
    target = tokens - REQUEST_FIELDS_ALLOWANCE
    total = estimate_budget([{"role": "user", "content": FILLER_TAIL}])
    parts: list[str] = []
    index = 0
    while True:
        index += 1
        segment = FILLER.format(i=index)
        cost = estimate_text_budget(json.dumps(segment, ensure_ascii=False)[1:-1]) + 1
        if total + cost > target:
            break
        parts.append(segment)
        total += cost
    return "".join(parts) + FILLER_TAIL


async def _ctx_probe(p: Probe, text: str) -> tuple[str, int | None, str]:
    """发长输入，max_tokens 很小。返回 (ok / rejected / error / local, prompt_tokens, 说明)；local = Familiar 本地没发出去。"""
    r, err, _dt = await p.run("context", messages=[{"role": "user", "content": text}], max_tokens=8)
    if r is not None:
        return "ok", (r.usage or {}).get("prompt_tokens"), ""
    raw = p.raw_error("context")
    if p.error_kind("context") == "too_long":
        return "local", None, raw or err or ""
    return ("rejected" if CTX_ERR.search(raw) and re.search(r"HTTP (400|413|422)|stream error", raw) else "error"), None, raw or err or ""


# ---------- 6 闲置卸载 ----------
async def idle_unload(p: Probe) -> dict:
    tr = p.probe_text
    if not p.local:
        return check("idle_unload", "na", tr("不适用，模型由服务商管理。", "The provider manages model loading."))
    kind = p.info.get("kind")
    extra = {"engine": kind, "first_ms": p.first_ms, "warm_ms": p.warm_ms, "first_token_s": p.first_token_s}
    first, warm = secs(p.first_ms), secs(p.warm_ms)
    cold = p.first_ms > max(3 * p.warm_ms, p.warm_ms + 2000)
    timing = tr(f"首次请求 {first}，后续 {warm}。", f"First request {first}, subsequent request {warm}.")
    if kind == "ollama":
        if p.level == "full":
            return await _ollama_cold(p, extra)
        until = str((p.info.get("ollama") or {}).get("expires_at") or "")[11:16]
        head = tr("Ollama 闲置后会卸载模型。", "Ollama unloads idle models. ")
        if re.fullmatch(r"[0-9]{2}:[0-9]{2}", until):
            head += tr(f"预计 {until} 卸载。", f"Scheduled to unload at {until}. ")
    elif p.info.get("sleeping") is not None:
        head = tr("引擎已开启闲置休眠。", "The engine sleeps when idle. ")
    elif kind in ("strata", "vllm", "sglang", "llama.cpp"):
        return check("idle_unload", "pass", tr("模型保持加载。", "The model stays loaded. ") + timing, **extra)
    elif not cold:
        return check("idle_unload", "unknown", tr("没测到闲置卸载。", "Could not determine whether idle models unload. ") + timing, **extra)
    else:
        head = tr("首次请求较慢，可能重新加载了模型。", "The slower first request may include model loading. ")
    if cold:
        return _judge_cold(p, p.first_ms, head + timing, extra)
    return check("idle_unload", "pass", head + timing, **extra)


def _judge_cold(p: Probe, ms: int, head: str, extra: dict) -> dict:
    limit = p.first_token_s
    if ms / 1000 <= limit:
        return check("idle_unload", "pass", head, **extra, cold_ms=ms)
    return check("idle_unload", "fail", head + p.probe_text(
        f"首次响应超过 {limit:.0f} s，请延长模型在内存中的保留时间。",
        f" The first response took longer than {limit:.0f} s. Keep the model loaded longer."), **extra, cold_ms=ms)


async def _ollama_cold(p: Probe, extra: dict) -> dict:
    try:
        await p.http.post(p.root + "/api/generate", json={"model": p.wire_model, "keep_alive": 0}, headers=p.headers, timeout=15)
    except httpx.HTTPError:
        return check("idle_unload", "unknown", p.probe_text("Ollama 未能卸载模型，无法测试重新加载。", "Ollama could not unload the model for the reload test."), **extra)
    for _ in range(40):
        ps = await _get(p, p.root + "/api/ps")
        if isinstance(ps, dict) and not any(ollama_same_model(m.get("name") or m.get("model"), p.wire_model)
                                            for m in ps.get("models") or [] if isinstance(m, dict)):
            break
        await asyncio.sleep(0.25)
    r, _, dt = await p.run("idle_unload", messages=probe_messages(), max_tokens=200)
    if r is None:
        return check("idle_unload", "fail", p.probe_text("Ollama 卸载模型后的首次请求失败。", "The first request after Ollama unloaded the model failed."), int(dt * 1000), **extra)
    return _judge_cold(p, int(dt * 1000), p.probe_text(
        f"实测：Ollama 卸载模型后第一次请求 {secs(dt * 1000)}（平时 {secs(p.warm_ms)}）。",
        f"First request after unloading in Ollama {secs(dt * 1000)}, normally {secs(p.warm_ms)}."), extra)


# ---------- 7 tool call 后超时取消 ----------
async def _cancel_stream(p: Probe, body: dict, wait: float) -> dict:
    """发带工具的流式请求，收到 tool call 后再连 CANCEL_HOLD 秒断开（= 客户端超时取消）；断开前记下引擎里在跑的请求。
    过模型门（p.gate_run）：这条直连请求和别的模型调用一样占后端名额、排档；请求本身一字不改。"""
    if p.gate_run is None:
        return await _cancel_stream_raw(p, body, wait)
    return await p.gate_run(lambda: _cancel_stream_raw(p, body, wait))


async def _cancel_stream_raw(p: Probe, body: dict, wait: float) -> dict:
    hdr = {**p.headers, "Content-Type": "application/json", "Accept": "text/event-stream"}
    out: dict = {"b0": await busy(p), "b1": Busy(), "b_hit": Busy(), "got_tool": False, "t_tool": None, "done": False, "err": None, "status": 0,
                 "first_args": "", "args_len": 0, "t_end": None}
    if p.pre_send is not None and not p.pre_send():
        out["target_gone"] = True
        return out
    t0 = time.monotonic()
    try:
        async with p.http.stream("POST", p.base.rstrip("/") + "/chat/completions", json=body, headers=hdr, timeout=p.timeout_s if p.timeout_s is not None else wait + 15) as resp:
            out["status"] = resp.status_code
            if resp.status_code >= 400:
                out["err"] = f"HTTP {resp.status_code}: {(await resp.aread())[:200].decode('utf-8', 'replace')}"
                return out
            hit = asyncio.Event()

            async def pump() -> None:
                async for line in resp.aiter_lines():
                    if line.strip() == "data: [DONE]":
                        out["done"] = True
                        break
                    if line.startswith("data:") and '"tool_calls"' in line:
                        args = _tool_args(line[5:])
                        out["args_len"] += len(args)
                        if not out["got_tool"]:
                            out["got_tool"], out["t_tool"], out["first_args"] = True, time.monotonic() - t0, args
                            hit.set()
                if out["got_tool"]:
                    out["t_end"] = time.monotonic() - t0
                hit.set()

            reader = asyncio.ensure_future(pump())  # 读流放后台：取消读到一半的流会让 httpx 立刻断开，「取消时」就量不到了
            try:
                try:
                    await asyncio.wait_for(hit.wait(), wait)
                except TimeoutError:
                    pass
                if out["got_tool"]:
                    out["b_hit"] = await busy(p)  # 刚收到 tool call：引擎若是生成完才吐，这时这次请求已经不在跑了
                    await asyncio.wait({reader}, timeout=CANCEL_HOLD)
                out["b1"] = await busy(p)  # 还连着：这时引擎里应该多出这一个
            finally:
                reader.cancel()
                await asyncio.gather(reader, return_exceptions=True)
        # 出了 async with，httpx 关掉这条没读完的连接 = 客户端超时取消
    except httpx.HTTPError as e:
        out["err"] = f"{type(e).__name__}: {e}"[:200]
    return out


def _tool_args(data: str) -> str:
    """一个流式分片里 tool call 的参数文字。"""
    try:
        d = json.loads(data)
    except ValueError:
        return ""
    calls = [c for ch in (d.get("choices") or []) if isinstance(ch, dict) for c in ((ch.get("delta") or {}).get("tool_calls") or [])]
    return "".join(str((c.get("function") or {}).get("arguments") or "") for c in calls if isinstance(c, dict))


def _buffered(r: dict, kind: str | None) -> str:
    """引擎是不是把整个工具调用生成完才一起吐出来（0.3.9.4 C1：Strata 不指定工具时 16–28 s 才出 tool call，那一刻请求已经结束）。
    是就返回依据；这种引擎上「工具调用进行中取消」不会发生。kind：Probe.info["busy_api"]。"""
    try:
        first = json.loads(r["first_args"]) if r["first_args"] else None
    except ValueError:
        first = None
    if isinstance(first, dict) and sum(len(str(v)) for v in first.values()) >= 20:
        return "第一个工具调用分片里参数就已经是完整的"
    b0, hit = r["b0"], r["b_hit"]
    if hit.n == 0 or (kind == "slots" and hit.n is not None and not (hit.sigs - b0.sigs)):
        return f"收到工具调用时引擎里已经没有这次请求（在跑的请求 {hit.n}）"
    if r["t_end"] is not None and r["args_len"] >= 200 and r["t_end"] - r["t_tool"] < 0.3:
        return f"{r['args_len']} 字的参数在收到工具调用后 {r['t_end'] - r['t_tool']:.2f} s 内就全部到齐"
    return ""


def _gone(b1: Busy, now: Busy, ours: str | None) -> bool:
    """取消后这次请求是不是已经不在跑了。认得出是哪个槽就看那个槽；只有个数时扣掉取消后别人新开的请求。"""
    if ours is not None:
        return ours not in now.sigs
    arrived = now.total - b1.total if now.total is not None and b1.total is not None else 0
    return now.n <= b1.n - 1 + max(arrived, 0)


async def cancel(p: Probe) -> dict:
    tr = p.probe_text
    if not p.local:
        # 云 API / LAN 服务看不到后端请求是否真的被中止，也没有权限代它终止；发送前就判不适用，零请求。
        return check("cancel", "na", tr("不适用，无法检查远程引擎是否已停止生成。", "Cannot check whether a remote engine stopped generating."), 0)
    wait = CANCEL_WAIT.get(p.level, 30.0)
    base = {"model": p.wire_model, "messages": [{"role": "user", "content": CANCEL_PROMPT}], "tools": [NOTE_TOOL], "stream": True, "max_tokens": 4000}
    tries = [(FORCE_NOTE, {**NO_THINK, **p.opts}), (FORCE_NOTE, p.opts), ("auto", p.opts)] if p.local else [(FORCE_NOTE, p.opts), ("auto", p.opts)]
    t0 = time.monotonic()
    for i, (choice, opts) in enumerate(tries):  # 引擎不认指定工具 / chat_template_kwargs 时退一步再发
        r = await _cancel_stream(p, {**base, "tool_choice": choice, **opts}, wait)
        if not (r["status"] in (400, 422) and i < len(tries) - 1):
            break
    t_cut = time.monotonic()
    ms = int((t_cut - t0) * 1000)
    b0, b1, got_tool = r["b0"], r["b1"], r["got_tool"]
    if r.get("target_gone"):
        return check("cancel", "na", tr("来源已变更，未发送取消测试。", "The source changed before the cancellation test started."), ms)
    if r["err"]:
        return check("cancel", "unknown", tr("工具请求失败，未能测试取消。", "The tool request failed before cancellation could be tested."), ms)
    extra = {"got_tool": got_tool, "busy_before": b0.n, "busy_during": b1.n}
    if not got_tool:
        return check("cancel", "unknown", tr("模型没有调用工具，没测出取消效果。", "The model did not call a tool, so cancellation could not be tested."), ms, **extra)
    why = _buffered(r, p.info.get("busy_api"))
    if why:
        return check("cancel", "na", tr(f"不适用：这个引擎生成完工具调用才返回，中途取消无从发生（{why}）",
                     "The engine returned the complete tool call at once, before it could be cancelled."), ms, **extra, buffered=True)
    if r["done"]:
        return check("cancel", "unknown", tr("回复在取消前已完成。", "The reply finished before cancellation."), ms, **extra)
    if b0.n is not None and b1.n is not None:
        new = b1.sigs - b0.sigs
        others = b1.total - b0.total - 1 if b1.total is not None and b0.total is not None else None
        if len(new) > 1 or (others or 0) > 0:
            n_new = len(new) if len(new) > 1 else others + 1
            return check("cancel", "unknown", tr(f"同时新开了 {n_new} 个请求，分不清哪一个已停止。请在引擎空闲时再测。", f"{n_new} requests started together. Test again when the engine is idle."), ms, **extra)
        if (p.info.get("busy_api") == "slots" and not new) or b1.n < 1:
            return check("cancel", "unknown", tr("在运行中的请求里没找到本次测试，无法确认是否已停止。", "The test request could not be identified among running requests."), ms, **extra)
        ours = next(iter(new)) if new else None
        seen, now = [], b1
        for _ in range(int(STOP_WAIT / 0.25)):
            now = await busy(p)
            if now.n is not None:
                seen.append(now)
                if _gone(b1, now, ours):
                    dt = time.monotonic() - t_cut
                    return check("cancel", "pass", tr(f"取消后 {dt:.1f} s 内已停止，运行中的请求 {b1.n} → {now.n}。", f"Stopped within {dt:.1f} s. Active requests {b1.n} → {now.n}."),
                                 ms, **extra, stop_s=round(dt, 2))
            await asyncio.sleep(0.25)
        late = [s for s in seen if s.total is not None and b1.total is not None and s.total > b1.total]
        sure = ours is not None or (b1.total is not None and not late) or (b1.n == b0.n + 1 and all(s.n == b1.n for s in seen))
        if not sure:  # 只有个数、取消后又有别人进出：在跑的数没降下来不一定是这次的
            return check("cancel", "unknown", tr("其他请求也在变化，分不清本次请求是否已停止。", "Other requests changed during the test, so cancellation could not be confirmed."), ms, **extra)
        return check("cancel", "fail", tr(f"取消 {STOP_WAIT:.0f} s 后，引擎仍没中止这次请求。",
                                          f"The engine was still running the request {STOP_WAIT:.0f} s after cancellation."), ms, **extra)
    t1 = time.monotonic()
    r, _, _dt = await p.run("cancel", messages=probe_messages(), max_tokens=200)
    follow = int((time.monotonic() - t1) * 1000)
    if r is None:
        return check("cancel", "fail", tr("取消后的下一次请求失败。", "The next request after cancellation failed."), ms, **extra)
    if follow <= max(3 * p.warm_ms, p.warm_ms + 3000):
        return check("cancel", "pass", tr(f"引擎不报在跑的请求，取消后的下一次请求在 {secs(follow)} 内正常返回。",
                                          f"The engine does not report active requests. The next request returned in {secs(follow)}."), ms, **extra, follow_ms=follow)
    return check("cancel", "fail", tr(f"取消后的下一次请求耗时 {secs(follow)}，平时为 {secs(p.warm_ms)}。",
                                      f"The next request took {secs(follow)} after cancellation, normally {secs(p.warm_ms)}."), ms, **extra, follow_ms=follow)


# ---------- 8 提前停止率 ----------
def _squares_done(text: str, n: int) -> bool:
    got = {int(a): int(b) for a, b in SQUARE_LINE.findall(text or "")}
    return all(got.get(i) == i * i for i in range(1, n + 1))


async def early_stop(p: Probe) -> dict:
    """带 Familiar 自己的 system 提示（旁聊那套，截前 EARLY_SYS_CHARS 字）连发同一道长清单题，数模型报 finish_reason=stop 却没写完的次数。
    daheng Strata 上的 Qwen 不带 system 时 28 次全写完，带上这套提示 15 次全在半行停（bugs-0.3.9.2 K6），所以必须带 system 测。"""
    from .. import prompts

    runs = EARLY_RUNS["quick"] if p.paid else EARLY_RUNS.get(p.level, 3)  # 付费来源按 token 计费：只发 quick 档的次数
    system = prompts.assemble("side_chat", {"identity_name": "Familiar"})[:EARLY_SYS_CHARS]
    msgs = [{"role": "system", "content": system}, {"role": "user", "content": EARLY_PROMPT.format(n=EARLY_N)}]
    t0, cut, done, other, ends, errs = time.monotonic(), 0, 0, 0, [], []
    opts = p.opts if p.chat_opts is None else p.chat_opts  # 开着 thinking 时这台模型几乎不提前停，按对话实际发的字段测
    p.set_opts(dict(opts))
    try:
        for _ in range(runs):
            r, err, _dt = await p.run("early_stop", messages=msgs, max_tokens=EARLY_CAP)
            if r is None:
                errs.append(err or "")
                continue
            if _squares_done(r.text, EARLY_N):
                done += 1
            elif r.finish_reason == "stop" and not r.tool_calls:
                cut += 1
                ends.append(r.text.rstrip()[-12:])
            else:
                other += 1  # 写到上限（length）或去调了工具：这次不算
    finally:
        p.set_opts(dict(p.opts))
    ms = int((time.monotonic() - t0) * 1000)
    tried = done + cut
    extra = {"runs": runs, "complete": done, "cut": cut, "other": other, "rate": round(cut / tried, 2) if tried else None, "ends": ends[:3],
             "opts": opts}
    if not tried:
        return check("early_stop", "unknown", p.probe_text(
            f"{runs} 次测试中有 {len(errs)} 次请求失败，未能判断是否提前停止。",
            f"Could not assess early stopping. {len(errs)} of {runs} requests failed."), ms, **extra)
    if not cut:
        return check("early_stop", "pass", p.probe_text(
            f"{tried} 次测试都完整写完了清单。", f"The model completed the list in all {tried} tests."), ms, **extra)
    return check("early_stop", "fail", p.probe_text(
        f"{tried} 次测试中有 {cut} 次提前停止，长回复可能不完整。",
        f"The model stopped early in {cut} of {tried} tests. Long replies may be incomplete."), ms, **extra)


async def run_all(p: Probe) -> list[dict]:
    p.info = await engine_info(p)
    out = [await output_limit(p), await context(p), await idle_unload(p), await cancel(p), await early_stop(p)]
    for c in out:
        c["engine"] = p.info.get("kind")
    return out
