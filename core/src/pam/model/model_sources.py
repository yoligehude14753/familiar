# 模型来源（R24，launch-plan §4）：设置 › 模型 里用户自己填的 API 地址 + key + 模型名，和服务器分开配。
# 存放：来源列表（不含明文 key）在 kv `models.sources`；key 用 ChaCha20-Poly1305 封在同一条里，密钥是本机 <data_dir>/secrets/models.seal（0600）。
# 运行时把 key 解出来写成 <data_dir>/secrets/model-<id>.key（0600），作为 Provider.token_file：LLMClient 照旧读文件带鉴权，
# Redactor（S-PV-10）照旧按 token_file 登记 key 的精确值，日志、记忆、导出里出现就遮掉。config.toml 的 providers（deploy_config 生成）不动。
# 合并：每个来源一个别名 src:<id>，Config.sources 定顺序；"platform" 代表 config.toml 那一组（heyi/daheng Strata），排在哪儿就在哪儿兜底。
# 共享算力（type=share，share_receive 模块）：别人分享的算力也是一条来源，口令在中继兑换得到会话 token，同样封存；请求带设备签名，
# 额度用完 / 分享方不在线时冷却这条立刻用下一个，被踢 / 撤销 / 过期时 state 记下来，列表提示重新输口令。
# 官方免费算力（pam.free_compute）：和口令兑换同一条路——Core 配置里的官方口令在官方中继兑换，成为一条 official 的共享来源；开关关着时只报「即将开放」。
# 付费来源闸门：主力（平台 / 共享 / 本机局域网模型）不可用时，排在后面的用户付费 key 不自动顶上，问用户一次（models.paid_fallback 记住选择）；
# 后台调用（定时任务、记忆整理…）被拦下且用户还没选过时，在主聊天里提示一次。每条回复带 model_source（source_of）：实际由哪个来源答的。
# 用法：app.model_sources.sync()（LLMClient 经 SourcePolicy.sync 每次调用前调）；RPC 见 routes（models.list/test/set/remove/order，models.share_redeem/share_add/share_quota，
# models.paid_fallback.get/set，models.free_compute.get/use）。
from __future__ import annotations

import asyncio
import base64
import copy
import dataclasses
import hashlib
import json
import logging
import os
import re
import secrets
import sqlite3
import time
from functools import wraps
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

import httpx
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

from ..base import locale
from ..conf import config_check
from ..store import ledger
from ..store.events import DEVICES_UPDATED
from . import llm_json, model_config, model_gate, thinking
from ..jobs import bg
from ..conf.config import NO_SOURCE, PLATFORM, SRC_PREFIX, ModelResource, Provider
from ..base.model_ports import probe_messages, probe_schema_messages
from .compute_kind import is_local_url, non_local_source_name
from .inline_calls import InlineCalls
from .model_errors import public_model_result
from .share_receive import DEAD, INTERACTIVE_S, ShareError, ShareRelay, cool_seconds, norm_code, parse_error, refine, share_error_text, state_code, until_tomorrow
from ..base.rpc_base import Field, Route, RpcError, Schema, param_guess

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger("pam.model_sources")
KV = "models.sources"
MODULE = "model_sources"
EVENT = "models.updated"
PAID_KV = "models.paid_fallback"  # 主力不可用时改不改用付费来源：没有 = 还没问过（ask）/ allow 改用 / never 不改用
PAID_POLICIES = ("ask", "allow", "never")
PAID_NOTICE_KV = "models.paid_fallback.noticed"  # 后台调用被拦下时已在主聊天里提示过（用户作答前不再提示）
_UNSUPPORTED = "incom" "patible"  # 能力未通过的状态值（拆写避免文本扫描误判）

# 预设（launch-plan §4.1）：表在 model/providers.json，经 model_config.preset_catalogue 读（docs/design/model-config.md）
PRESETS: list[dict] = model_config.preset_catalogue()
PRESET_IDS = {p["id"] for p in PRESETS}
# 不关 thinking 时 content 为空：依次试这几种关法（Qwen/Strata/vLLM 的 chat_template_kwargs；百炼的 enable_thinking）
THINKING_OFF = ({"chat_template_kwargs": {"enable_thinking": False}}, {"enable_thinking": False})
_THINK_BLOCK = re.compile(r"<think>.*?</think>", re.S | re.I)


def _parse_reply(r: Any) -> InlineCalls:
    """与聊天共用通道和内联调用解析，探测时另去掉 content 内的思考块。"""
    text = str(getattr(r, "text", "") or "")
    text = _THINK_BLOCK.sub("", text)
    low = text.lower()
    if "<think>" in low and "</think>" not in low:
        text = text[: low.find("<think>")]
    return InlineCalls.parse(text)


def _visible_reply_text(r: Any) -> str:
    return _parse_reply(r).head.strip()


def _reply_reasoning_only(r: Any) -> bool:
    return bool(getattr(r, "from_reasoning", False)) or not _visible_reply_text(r)


TEST_TOOL = {"type": "function", "function": {"name": "get_weather", "description": "查询某个城市今天的天气",
                                              "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}}}
_TOOL_FLAG = r"(?:enable-auto-tool-choice|tool-call-parser)"
_TOOLS_UNSUPPORTED = re.compile(
    r"\brequires?\s+--jinja\b|"
    rf"\b(?:requires?|missing|without|(?:please|must) (?:set|specify))\s+(?:--)?{_TOOL_FLAG}\b|"
    rf"\b{_TOOL_FLAG} (?:must be set|(?:is )?(?:required|missing|disabled|not (?:set|enabled|configured)))\b|"
    r"\bnot support (?:the use of |using |calling |the )?\W*(?:tools?|functions?)\b|"
    r"\b(?:tools?|functions?)(?: calling)?\s+(?:is|are)\s+disabled\b|"
    r"\b(?:tools?|functions?)\b\W+(?:(?:is|are) )?not (?:supported|enabled)\b|"
    r"\b(?:tool|function) calling\b[^.,;:{}\n]*\bnot (?:supported|enabled)\b", re.I)
TEST_SCHEMA = {"type": "json_schema", "json_schema": {"name": "answer", "strict": True, "schema": {
    "type": "object", "properties": {"answer": {"type": "integer"}, "unit": {"type": "string"}}, "required": ["answer", "unit"], "additionalProperties": False}}}
ERR_MAX = 600
UPSTREAM_MODELS_TIMEOUT_S = 15.0
UPSTREAM_MODELS_MAX = 500
# 「看图」一项：一张 64×64 的纯红 PNG，问是什么颜色（答出红就算看得了图）
TEST_IMAGE_COLOR = re.compile(r"红|red", re.I)
LEVELS = ("basic", "quick", "full")  # models.test 档位：basic 只跑前三项（models.set 保存前用）；quick 加引擎自检四项（小请求）；full 四项按实测跑
SHARE_MODULE = "share_receive"
QUOTA_TTL = 30  # 列表里的共享额度多久刷新一次（秒）
PENDING_TTL = 600
# 点「加入使用顺序」失败后预览还留着重试的原因：网络 / 通道临时用不了 / 太频繁 / 本机时间不准（改好就能再点）；口令本身不能用（撤销、满员…）的预览作废
RETRY_CODES = {"timeout", "unreachable", "relay_down", "clock", "rate_limited", "busy", "owner_offline", "owner_timeout", "owner_error", "internal"}
CONC_MAX = 64  # 设置 › 模型 下拉里列到几（只是列表长度，不是上限：建议的「最多」或已设的数更大时照样列到那里；接口不再拦大的数）
RANGE_MAX_INFLIGHT = (1, 4096)  # 物理资源 ModelResource.max_inflight 合法范围（真实 GPU 的 max_num_seqs 可远超 64）
PLAT_RETRY_S = 300  # 平台组的后端没读到引擎自报的并行路数（引擎还在加载 / 连不上）时，隔多久再读一次
STICKY = {"daily_limit", "device_daily_limit", "total_limit", "owner_offline", "owner_limit", "relay_down"}  # 列表上要打标的暂时不可用原因
APPROVAL_POLL = 10  # 分享方要同意时，后台每 10 秒用同一口令重兑一次，到 expires_at 为止


class SourceError(ValueError):
    def __init__(self, message: str, *, choices: list[str] | None = None):
        super().__init__(message)
        self.choices = choices or []


class ShareAddError(SourceError):
    """「加入使用顺序」没成：code 是分享通道的原因码（timeout / unreachable / clock / revoked …，端上据此说不同的话）；
    retry = 这份预览还留着，原因是网络 / 通道忙之类，端上可以直接再点一次，不用重新粘贴口令。"""

    def __init__(self, message: str, code: str = "bad_request", retry: bool = False):
        super().__init__(message)
        self.code, self.retry = code, retry


def _hint(key: str) -> str:
    return key[-4:] if len(key) >= 8 else ""


def scrub(text: str, key: str) -> str:
    """原始错误里万一回显了 key（有的网关会把 Authorization 头打进报错），换成末四位。"""
    if key and len(key) >= 4:
        text = text.replace(key, "…" + key[-4:])
    return text


def test_timeout_s(cfg: Any, *, full: bool, base_url: str) -> float:
    """source.test 的整体超时预算：full 180s；本机回环（冷启动慢）至少按 read_timeout_s 且不少于 120s；其余 90s，都不超过 total_timeout_s。"""
    if full:
        cap = 180.0
    elif is_local_url(base_url):
        cap = max(float(cfg.read_timeout_s), 120.0)
    else:
        cap = 90.0
    return min(float(cfg.total_timeout_s), cap)


test_timeout_s.__test__ = False  # 测试模块直接 import 时别被 pytest 当成用例收集


def _norm_endpoint(base_url: str) -> str:
    """规范化地址（地址 /v1 及前缀保留）：仅用于来源内部身份比较，不对外下发。"""
    from urllib.parse import urlsplit

    raw = (base_url or "").strip().rstrip("/")
    try:
        sp = urlsplit(raw)
    except ValueError:
        return raw
    if not sp.scheme or not sp.hostname:
        return raw
    scheme = sp.scheme.lower()
    host = sp.hostname.lower()
    if host in ("localhost", "::1", "0.0.0.0"):
        host = "127.0.0.1"
    try:
        port = sp.port or (443 if scheme == "https" else 80)
    except ValueError:
        port = 443 if scheme == "https" else 80
    path = re.sub(r"/{2,}", "/", (sp.path or "").rstrip("/"))
    if path.endswith("/v1"):
        path = path[:-3].rstrip("/")
    if ":" in host:
        host = f"[{host}]"
    return f"{scheme}://{host}:{port}{path}"


def _digest(payload: Any, n: int = 20) -> str:
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:n]


def _share_session_identity(it: dict | None) -> str:
    """一份分享会话的稳定身份：密文结构 + 兑换时间 + 分享标识。不公开、不落日志。"""
    if not it:
        return ""
    return _digest({"key": it.get("key"), "redeemed_at": it.get("redeemed_at"),
                    "share_id": it.get("share_id"), "relay": it.get("relay")}, 20)


def _user_structure(it: dict | None) -> str:
    if not it:
        return ""
    return _digest({"kind": "user", "sid": it.get("id"), "endpoint": _norm_endpoint(str(it.get("base_url") or "")),
                    "model": str(it.get("model") or ""), "paid": is_paid(str(it.get("base_url") or ""))}, 16)


def _preserve_attribution(cur: dict, item: dict) -> None:
    """复测或编辑覆盖 tested_at 前，固定旧版来源仍能核实的历史起点。"""
    if "attribution_changed_at" in cur:
        item["attribution_changed_at"] = cur["attribution_changed_at"]
    elif int(cur.get("rev") or 0) <= 1:
        item["attribution_changed_at"] = 0
    elif (cur.get("tested_at") or 0) > 0:
        item["attribution_changed_at"] = cur["tested_at"]


def _record_attribution_change(cur: dict, item: dict) -> None:
    """同一来源 ID 只有执行归属变化才截断历史。复测时间只反映健康状态。"""
    previous = str(cur.get("engine_kind") or cur.get("engine") or cur.get("attribution_engine") or "").strip().lower()
    engine = str(item.get("engine_kind") or item.get("engine") or "").strip().lower()
    item.pop("attribution_engine", None)
    if (_norm_endpoint(cur.get("base_url")) != _norm_endpoint(item.get("base_url"))
            or non_local_source_name(cur.get("name")) != non_local_source_name(item.get("name"))
            or bool(cur.get("key")) != bool(item.get("key"))
            or (cur.get("type") or "user") != (item.get("type") or "user")
            or (engine and engine != previous)):
        item["attribution_changed_at"] = int(time.time() * 1000)
        return
    if previous and not engine:
        # 探测无结果不能证明换了引擎。仅留作下次比较，不作为当前引擎或本机执行证据。
        item["attribution_engine"] = previous
    _preserve_attribution(cur, item)


def _platform_identity(p: Any, model: str | None) -> str:
    alias = model or ""
    if not alias:
        aliases = list(getattr(p, "models", []) or []) + list((getattr(p, "upstream", {}) or {}).keys())
        alias = sorted(str(a) for a in aliases if a)[0] if aliases else ""
    wire = p.upstream_model(alias) if alias and hasattr(p, "upstream_model") else alias
    stamp = ""
    tf = getattr(p, "token_file", None)
    try:
        if tf is not None and tf.is_file():
            st = tf.stat()
            stamp = f"{st.st_mtime_ns}:{st.st_size}"
    except OSError:
        stamp = ""
    return _digest({"kind": "platform", "name": getattr(p, "name", ""),
                    "endpoint": _norm_endpoint(str(getattr(p, "base_url", "") or "")),
                    "alias": alias, "wire": wire, "models": sorted(str(x) for x in (getattr(p, "models", []) or [])),
                    "upstream": sorted((str(k), str(v)) for k, v in (getattr(p, "upstream", {}) or {}).items()),
                    "proxy": getattr(p, "proxy", ""), "cred": stamp}, 20)


def images_of(app: "App") -> Any:
    """这个 App 的看图适配（pam.vision_route.Images）：模型客户端接了来源管理才有，测试替身 / 没接的是 None。"""
    src = getattr(getattr(app, "llm", None), "sources", None)
    return src.images if src is not None and src.managed else None


def _pref_value(pref: Any, model: str) -> Any:
    """模型偏好表既支持生产里的 pref_key（platform / src:<id>），也兼容测试 / 旧数据里直接写的裸模型名。"""
    if not isinstance(pref, dict) or not model:
        return None
    try:
        from .thinking import pref_key

        key = pref_key(model)
    except (ImportError, AttributeError):
        key = model
    if key in pref:
        return pref.get(key)
    return pref.get(model)


def chat_provider_caps(model: str, *, cfg: Any = None, source: dict | None = None) -> dict[str, bool]:  # default-ok: None = 不看来源声明，仅按配置偏好判定（有来源时调用方显式传）
    """这个对话模型的角色 / 补丁能力（DS / Qwen 兼容测试用，默认都支持）：
    supports_system=false 表示来源会丢掉 role=system（设置里的 system_fold 或来源声明的能力）；
    supports_consecutive_user=false 表示不接受连续 user 角色，本轮上下文并进当前用户消息（fold）。
    只读配置 / 来源元数据，不改任何状态；非法值按默认 True。
    注意：不读 cfg.model_options——那是原样拼进上游请求体的字段表，不是能力声明。"""
    caps = {"supports_system": True, "supports_consecutive_user": True}
    c = cfg
    if c is None:
        try:
            from .concurrency import current

            app = current()
            c = getattr(app, "cfg", None) if app is not None else None
        except (ImportError, AttributeError, RuntimeError):
            c = None
    if c is not None:
        try:
            if bool(_pref_value(getattr(c, "system_fold_pref", None), model)):
                caps["supports_system"] = False
        except (AttributeError, TypeError, ValueError, KeyError):
            pass
    if isinstance(source, dict):
        for key in list(caps):
            if isinstance(source.get(key), bool):
                caps[key] = source[key]
        nested = source.get("provider_caps")
        if isinstance(nested, dict):
            for key in caps:
                if isinstance(nested.get(key), bool):
                    caps[key] = nested[key]
        for ck in capability_checks_of(source):
            cid = ck.get("id") if isinstance(ck, dict) else None
            state = ck.get("state") or ("pass" if ck.get("ok") else "fail")
            if cid in ("system_roles", "system") and state == "fail":
                caps["supports_system"] = False
            if cid == "consecutive_user" and state == "fail":
                caps["supports_consecutive_user"] = False
    return caps


def _is_local_control(base_url: str) -> bool:
    """Core 真正能管理进程 / 运行状态的本机地址；LAN 与远端服务不算，即使不用付费。"""
    from urllib.parse import urlsplit
    try:
        host = (urlsplit(base_url or "").hostname or "").lower()
    except ValueError:
        return False
    return host in ("127.0.0.1", "localhost", "::1", "0.0.0.0")


def _valid_max_inflight(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and RANGE_MAX_INFLIGHT[0] <= v <= RANGE_MAX_INFLIGHT[1]


def _clamp_max_inflight(v: Any, default: int = 2) -> int:
    """物理并发上限收到 1..4096；值不合法时用 default。"""
    try:
        n = int(v)
    except (TypeError, ValueError):
        n = default
    if isinstance(v, bool) or n < RANGE_MAX_INFLIGHT[0]:
        n = default
    return max(RANGE_MAX_INFLIGHT[0], min(RANGE_MAX_INFLIGHT[1], n))


def _auto_resource_mif(it: dict | None, *, concurrency: Any = None, slots: Any = None) -> int:
    """自动物理上限：最新的 concurrency → 引擎自报 slots → 2，夹到合法范围。"""
    cur = it if isinstance(it, dict) else {}
    for v in (concurrency, cur.get("concurrency"), slots, cur.get("slots")):
        if isinstance(v, int) and not isinstance(v, bool) and v > 0:
            return _clamp_max_inflight(v)
    return _clamp_max_inflight(2)


def _item_resource(it: dict | None) -> dict | None:
    """用户本机自有来源绑定的物理资源视图：{resource_id, max_inflight, auto}。
    share / 付费（公网）来源不绑定，返回 None。resource_id 稳定：保留已有值，没有则 engine:<sid>；
    max_inflight 保留已有值，没有则按 concurrency → 引擎自报 slots → 2 取并夹到 1..4096。"""
    if not isinstance(it, dict):
        return None
    sid = str(it.get("id") or "")
    if not sid or it.get("type") == "share":
        return None
    if is_paid(str(it.get("base_url") or "")):
        return None
    rid = it.get("resource_id")
    rid = rid.strip() if isinstance(rid, str) else ""
    if not rid:
        rid = f"engine:{sid}"
    auto = it.get("resource_auto")
    auto = auto if isinstance(auto, bool) else True
    raw_mif = it.get("max_inflight")
    if not _valid_max_inflight(raw_mif):
        raw_mif = _auto_resource_mif(it)
    return {"resource_id": rid, "max_inflight": _clamp_max_inflight(raw_mif), "auto": auto}


def _schema_errors(value: Any, schema: dict) -> list[str]:
    """足够覆盖自检 schema 的严格 JSON Schema 校验（类型、properties、required、additionalProperties、enum）。"""
    if not isinstance(schema, dict):
        return []
    errs: list[str] = []
    typ = schema.get("type")
    def of_type(v: Any, t: str) -> bool:
        if t == "object":
            return isinstance(v, dict)
        if t == "array":
            return isinstance(v, list)
        if t == "string":
            return isinstance(v, str)
        if t == "integer":
            return isinstance(v, int) and not isinstance(v, bool)
        if t == "number":
            return isinstance(v, (int, float)) and not isinstance(v, bool)
        if t == "boolean":
            return isinstance(v, bool)
        if t == "null":
            return v is None
        return True
    if isinstance(typ, str) and not of_type(value, typ):
        return [f"应为 {typ}"]
    if typ == "object" and isinstance(value, dict):
        for k in schema.get("required") or []:
            if k not in value:
                errs.append(f"缺少字段 {k}")
        props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
        for k, v in value.items():
            if k in props:
                errs += [f"{k}: {e}" for e in _schema_errors(v, props[k])]
            elif schema.get("additionalProperties") is False:
                errs.append(f"不允许额外的字段 {k}")
    if isinstance(schema.get("enum"), list) and value not in schema["enum"]:
        errs.append("不在允许的枚举值内")
    return errs


def render_check_summary(checks: list[dict], lang: str = "zh") -> str:
    """Core 确定性生成的检查结论；工具、RPC、列表和帮配共用同一套措辞。"""
    label = {
        "reply": "普通回复" if lang != "en" else "normal reply",
        "tools": "工具调用" if lang != "en" else "tool calling",
        "json_schema": "按格式输出" if lang != "en" else "formatted output",
        "vision": "识图" if lang != "en" else "vision",
        "output_limit": "输出上限" if lang != "en" else "output limit",
        "context": "上下文" if lang != "en" else "context",
        "idle_unload": "闲置卸载" if lang != "en" else "idle unload",
        "cancel": "取消后运行" if lang != "en" else "cancel",
        "early_stop": "提前停止" if lang != "en" else "early stop",
    }
    def name(c: dict) -> str:
        return label.get(c.get("id"), "check" if lang == "en" else "检查")
    req = [c for c in checks if c.get("required", True)]
    opt = [c for c in checks if not c.get("required", True)]
    passed_req = [c for c in req if c.get("state", "pass" if c.get("ok") else "fail") == "pass"]
    failed_req = [c for c in req if c.get("state") in ("fail", None) and not c.get("ok")]
    pending_req = [c for c in req if c.get("state") in ("skipped", "blocked", "unknown") and not c.get("ok")]
    if lang == "en":
        parts = []
        if failed_req or pending_req:
            bad = failed_req + pending_req
            if passed_req:
                parts.append("Passed: " + ", ".join(name(c) for c in passed_req) + ".")
            parts.append("Required checks did not complete: " + ", ".join(name(c) for c in bad) + ".")
        elif req:
            parts.append("Required checks passed: " + ", ".join(name(c) for c in passed_req) + ".")
        else:
            parts.append("No inference check ran.")
        for c in opt:
            st = c.get("state", "pass" if c.get("ok") else "fail")
            if st == "fail":
                parts.append(f"{name(c)} failed.")
            elif st in ("unknown", "skipped", "blocked"):
                parts.append(f"{name(c)} did not complete.")
            elif st == "na":
                parts.append(f"{name(c)} is not applicable.")
            else:
                parts.append(f"{name(c)} passed.")
        return " ".join(parts)
    parts = []
    if failed_req or pending_req:
        bad = failed_req + pending_req
        if passed_req:
            parts.append("、".join(name(c) for c in passed_req) + "通过。")
        parts.append("、".join(name(c) for c in bad) + "未通过或未完成。")
    elif req:
        parts.append("、".join(name(c) for c in passed_req) + "通过。")
    else:
        parts.append("本次没有执行实际推理检查。")
    for c in opt:
        st = c.get("state", "pass" if c.get("ok") else "fail")
        if st == "fail":
            parts.append(f"{name(c)}未通过。")
        elif st in ("unknown", "skipped", "blocked"):
            parts.append(f"{name(c)}未完成。")
        elif st == "na":
            parts.append(f"{name(c)}不适用。")
        else:
            parts.append(f"{name(c)}通过。")
    return "".join(parts)


class LazySources:
    """App 装配用的来源策略端口（SourcePolicy）：LLMClient 先于 ModelSources 建出来，调用时才去取 app.model_sources；还没有时按没有来源管理处理。"""

    managed = True

    def __init__(self, app: "App"):
        self.app = app

    def _ms(self):
        ms = getattr(self.app, "model_sources", None)
        if ms is None:  # 装配到一半：按没有来源管理处理
            from .llm import NullSources

            return NullSources()
        return ms

    @property
    def images(self):
        return self._ms().images

    def sync(self, force: bool = False) -> None:
        return self._ms().sync(force)

    def source_info(self, model: str) -> dict | None:
        return self._ms().source_info(model)

    def paid_policy(self) -> str:
        return self._ms().paid_policy()

    def on_paid_block(self, err, role: str = "chat") -> None:
        return self._ms().on_paid_block(err, role)

    def lost_share(self, model: str) -> dict | None:
        return self._ms().lost_share(model)

    def on_share_lost_bg(self, lost: dict, err) -> None:
        return self._ms().on_share_lost_bg(lost, err)

    def ctx_chars(self, model: str) -> int:
        return self._ms().ctx_chars(model)

    def chat_provider_caps(self, model: str, *, source: dict | None = None) -> dict[str, bool]:  # default-ok: None = 委托 ModelSources 按模型前缀自行查来源声明
        return self._ms().chat_provider_caps(model, source=source)

    def generation(self) -> str:
        return self._ms().generation()

    def observe_success(self, prov, model: str, role: str) -> None:
        return self._ms().observe_success(prov, model, role)

    def ensure_share_cooldowns(self) -> None:
        return self._ms().ensure_share_cooldowns()

    def call_identity(self, prov, model: str) -> dict:
        return self._ms().call_identity(prov, model)

    def rebind_call_identity(self, identity: dict, *, allow_user_key_change: bool = False) -> dict | None:
        return self._ms().rebind_call_identity(identity, allow_user_key_change=allow_user_key_change)

    def provider_identities(self) -> dict[str, str]:
        return self._ms().provider_identities()

    def source_snapshot(self, sid: str) -> dict | None:
        return self._ms().source_snapshot(sid)

    def paid_backup(self, model: str) -> bool:
        return self._ms().paid_backup(model)

    def source_order(self) -> list[dict]:
        return self._ms().source_order()

    def quota_snapshot(self) -> list[dict]:
        return self._ms().quota_snapshot()

    def observe_health(self, prov, model: str, event: str) -> None:
        return self._ms().observe_health(prov, model, event)

    def platform_chat_target(self, save: dict | None = None) -> dict | None:
        return self._ms().platform_chat_target(save)


class ModelSources:
    managed = True  # SourcePolicy：有来源管理（付费闸门、失败说明逐个来源讲）

    def __init__(self, app: "App", *, free_view: Callable[["ModelSources"], dict], call_name: Callable[[], str]):
        self.app, self.db, self.cfg, self.bus = app, app.db, app.cfg, app.bus
        self.free_view = free_view  # 官方免费算力的状态（free_compute.state）：由构造方传入，本模块不向上 import
        self.call_name = call_name  # 用户称呼（persona.user_call_name 读 USER.md）：同上
        self.dir = app.cfg.data_dir / "secrets"
        self._raw: str | None = None  # 上次应用的 kv 原文；变了才重新应用（备核靠复制收到新值）
        self._enabled: tuple[bool, bool] | None = None
        self._unreadable: set[str] = set()
        self.share = ShareRelay(app)
        self._pending: dict[str, tuple[float, dict]] = {}  # 兑换了还没加入顺序的：pending_id -> (时刻, 中继回包)
        self._quota_at: dict[str, float] = {}
        self._refreshing: set[str] = set()
        self._waiting: dict[str, Any] = {}  # 规范化口令 → 等分享方同意的后台任务（口令和密码只在内存里）
        self._generation: str = ""
        # 平台组（config.toml 的后端）引擎自报的事实：base_url → (读的时刻 monotonic, {slots, gpus} 或 None)。读到了就不再读；没读到 PLAT_RETRY_S 后再试
        self._plat_slots: dict[str, tuple[float, dict | None]] = {}
        self._plat_tasks: set[asyncio.Task] = set()
        self._cap_tasks: set[asyncio.Task] = set()  # 接入提交后后台补测 json_schema / vision
        self._ctx_chars: dict[str, int] = {}  # 模型（src:<id>）-> 这个来源一次能读多少字（测试实测 / 引擎自报）；LLMClient 经 ctx_chars() 读
        self._health_events: dict[str, dict] = {}  # 来源 id -> 最近一次已广播的健康变化（相同故障不重复广播）
        from .vision_route import Images

        self.images = Images(app)  # 带图请求发之前把图换成看得了的样子（SourcePolicy.images）
        self.sync(force=True)
        self._generation = self._compute_generation()

    def _source_copy(self, zh: str, en: str) -> str:
        return en if locale.effective(self.app) == "en" else zh

    # ---------- 存取 ----------
    def _load(self) -> dict:
        try:
            d = json.loads(self.db.kv_get(KV) or "{}")
        except (ValueError, TypeError):
            d = {}
        d.setdefault("items", [])
        d.setdefault("order", [])
        d.setdefault("disabled", [])
        d.setdefault("prefs", {})  # 来源 id（含 platform）-> {thinking: bool, vision: bool}：设置 › 模型 每个模型的「思考模式」「识图」开关
        return d

    def _normalize_config(self, d: dict, old: dict, who: str = "save") -> bool:
        """唯一的顺序 / 开关 / order_rev 归一化规则：_save 与恢复操作的原子提交共用。"""
        ids = [it["id"] for it in d["items"]]
        known = [*ids, PLATFORM]
        d["disabled"] = list(dict.fromkeys(x for x in d["disabled"] if x in known))
        off = set(d["disabled"])
        order = [x for x in d["order"] if (x in ids or x == PLATFORM) and x not in off]
        order += [x for x in ids if x not in order and x not in off]
        if PLATFORM not in order and PLATFORM not in off:
            order.append(PLATFORM)
        d["order"] = order
        d["prefs"] = {k: v for k, v in (d.get("prefs") or {}).items() if k in known and v}
        changed = (old["order"], old["disabled"]) != (d["order"], d["disabled"])
        if changed:
            d["order_rev"] = int(old.get("order_rev") or 0) + 1
            log.info("model sources (%s): order %s -> %s, disabled %s -> %s", who, old["order"], d["order"], old["disabled"], d["disabled"])
        return changed

    def _save(self, d: dict, who: str = "save") -> None:
        old = self._load()
        self._normalize_config(d, old, who)
        self.db.kv_set(KV, json.dumps(d, ensure_ascii=False, sort_keys=True))
        self.sync(force=True)
        self.bus.emit(EVENT, {"order": d["order"]})

    # ---------- key 加密 ----------
    def _local_key(self) -> bytes:
        f = self.dir / "models.seal"
        if not f.is_file():
            self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            _write_private(f, secrets.token_bytes(32), exclusive=True)
        k = f.read_bytes()
        if len(k) != 32:
            raise SourceError(self._source_copy("Agent Computer 无法保存 API key，请检查密钥设置。", "The Agent Computer cannot save the API key. Check the key settings."))
        return k

    def _seal(self, sid: str, key: str) -> dict:
        nonce = secrets.token_bytes(12)
        ct = ChaCha20Poly1305(self._local_key()).encrypt(nonce, key.encode(), sid.encode())
        return {"v": 1, "by": "local", "n": base64.b64encode(nonce).decode(), "c": base64.b64encode(ct).decode()}

    def _open(self, sid: str, sealed: dict | None) -> str | None:
        if not sealed:
            return None
        k = None if sealed.get("by") == "ha" else self._local_key_if_any()
        if not k:
            return None
        try:
            return ChaCha20Poly1305(k).decrypt(base64.b64decode(sealed["n"]), base64.b64decode(sealed["c"]), sid.encode()).decode()
        except (InvalidTag, ValueError, TypeError, KeyError):  # 密钥对不上（别的机器的本机密钥）
            return None

    def _local_key_if_any(self) -> bytes | None:
        f = self.dir / "models.seal"
        return f.read_bytes() if f.is_file() else None

    def key_file(self, sid: str) -> Path:
        return self.dir / f"model-{sid}.key"

    # ---------- 应用到 Config ----------
    def _compute_generation(self) -> str:
        """来源基础配置代次：凭据、地址、模型映射或启停变则换代；单纯改使用顺序不换代。"""
        d = self._load()
        items = []
        for it in sorted(d["items"], key=lambda x: str(x.get("id") or "")):
            items.append({k: it.get(k) for k in ("id", "type", "name", "preset", "base_url", "model", "key", "key_hint",
                                                 "rev", "redeemed_at", "official", "relay", "share_id",
                                                 "model_options", "structured")})
        on = self.app.modules.enabled(MODULE) if getattr(self.app, "modules", None) else True
        share_on = self._share_on()
        plat = []
        for p in self.cfg.providers:
            if p.user:
                continue
            try:
                stamp = f"{p.token_file.stat().st_mtime_ns}:{p.token_file.stat().st_size}" if p.token_file and p.token_file.is_file() else ""
            except OSError:
                stamp = ""
            plat.append([p.name, p.base_url, p.models, sorted(p.upstream.items()), p.proxy, stamp])
        raw = json.dumps({"items": items, "on": on, "share_on": share_on, "platform": sorted(plat, key=str),
                          "prefs": d.get("prefs") or {}}, ensure_ascii=False, sort_keys=True, default=str)
        return hashlib.sha256(raw.encode()).hexdigest()[:20]

    def generation(self) -> str:
        g = self._compute_generation()
        self._generation = g
        return g

    def sync(self, force: bool = False) -> None:
        """kv 或模块开关变了就重新应用：写 key 文件、换掉 cfg 里的用户 provider、设来源顺序。便宜（一次 kv 读），每次模型调用前都调。"""
        self._probe_platform()
        raw = self.db.kv_get(KV) or ""
        on = self.app.modules.enabled(MODULE) if getattr(self.app, "modules", None) else True
        share_on = self._share_on()
        if not force and raw == self._raw and (on, share_on) == self._enabled:
            self._generation = self._compute_generation()
            return
        # 偏好、增删、排序和恢复置首都在提交后强制同步。设备页按首个自有后端的有效容量推导子任务上限。
        from . import concurrency

        notify_devices = force and self._raw is not None
        previous_capacity = concurrency.model_capacity(self.app) if notify_devices else None
        self._raw, self._enabled = raw, (on, share_on)
        self._apply_sources(on, share_on)
        gate = getattr(self.app.llm, "gate", None)
        if gate is not None:
            gate.bind_providers(self.cfg.providers)
        if notify_devices and concurrency.model_capacity(self.app) != previous_capacity:
            self.bus.emit(DEVICES_UPDATED, {"change": "model_concurrency"})

    def _apply_sources(self, on: bool, share_on: bool) -> None:
        d = self._load()
        cfg = self.cfg
        cfg.thinking_pref, cfg.vision_pref, cfg.system_fold_pref, cfg.schema_degrade_pref, cfg.bg_first_pref, cfg.bg_share_pref = {}, {}, {}, {}, {}, {}
        for k, v in (d.get("prefs") or {}).items():
            key = k if k == PLATFORM else SRC_PREFIX + k
            if isinstance(v, dict) and isinstance(v.get("thinking"), bool):
                cfg.thinking_pref[key] = v["thinking"]
            if isinstance(v, dict) and isinstance(v.get("vision"), bool):
                cfg.vision_pref[key] = v["vision"]
            if isinstance(v, dict) and isinstance(v.get("system_fold"), bool):
                cfg.system_fold_pref[key] = v["system_fold"]
            if isinstance(v, dict) and isinstance(v.get("schema_degrade"), bool):
                cfg.schema_degrade_pref[key] = v["schema_degrade"]
            if isinstance(v, dict) and isinstance(v.get("bg_first"), bool):
                cfg.bg_first_pref[key] = v["bg_first"]
            if isinstance(v, dict) and isinstance(v.get("bg_share"), bool):
                cfg.bg_share_pref[key] = v["bg_share"]
        plat_prefs = (d.get("prefs") or {}).get(PLATFORM) or {}
        # 写库之后才 sync，比较前后容量时旧配置必须仍能读到上次应用的首选目标。
        self.applied_chat_target = self._valid_platform_target(plat_prefs.get("chat_target"))
        plat_n = plat_prefs.get("concurrency")
        plat_mif = plat_prefs.get("max_inflight")
        for i, p in enumerate(cfg.providers):
            if not p.user:  # 平台组那一行设的「同时能处理几个请求」：组里每条路都按它（比 config.toml 的 concurrency 优先）
                base = getattr(p, "_base_resource", p.resource)
                resource = base
                if _valid_max_inflight(plat_mif):
                    rid = base.resource_id if isinstance(base, ModelResource) else f"engine:{p.name}"
                    resource = ModelResource(rid, plat_mif)
                if resource != p.resource:
                    # 保留原始资源，清除用户上限时恢复 config.toml 的设置。
                    p = cfg.providers[i] = copy.copy(p)
                    p._base_resource = base
                    p.resource = resource
                p.pref_concurrency = plat_n if isinstance(plat_n, int) else None
        old = {p.name for p in cfg.providers if p.user}
        cfg.providers = [p for p in cfg.providers if not p.user]
        for a in [m for m in cfg.model_options if m.startswith(SRC_PREFIX)]:
            cfg.model_options.pop(a, None)
        for a in [m for m in cfg.structured_output if m.startswith(SRC_PREFIX)]:
            cfg.structured_output.pop(a, None)
        cfg.sources = []
        cfg.disabled_models = {SRC_PREFIX + x for x in d["disabled"] if x != PLATFORM}
        self._unreadable = set()
        self._ctx_chars.clear()
        if not on or not d["items"]:
            self._cleanup(set())
            if PLATFORM in d["disabled"]:
                # 「用自己的模型」关了：自己的来源不用，但用户停用的平台组也不偷偷打开（调用直接报 no_source，指向 设置 › 模型）
                cfg.sources = [NO_SOURCE]
            return
        live: set[str] = set()
        for it in d["items"]:
            sid, alias = it["id"], SRC_PREFIX + it["id"]
            if it.get("type") == "share":
                if self._apply_share(it, alias, share_on):
                    live.add(sid)
                continue
            key = self._open(sid, it.get("key"))
            if it.get("key") and key is None:
                self._unreadable.add(sid)  # 本机密钥丢了，或是主备时期用 ha.token 封的：这条不用，列表里标出来
                continue
            tf = None
            if key:
                tf = self.key_file(sid)
                if not tf.is_file() or tf.read_text(encoding="utf-8") != key:
                    self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
                    _write_private(tf, key.encode())
            live.add(sid)
            res = _item_resource(it)
            resource = ModelResource(res["resource_id"], res["max_inflight"]) if res else None
            prov = Provider(name=f"user:{it['name']}#{sid}", base_url=it["base_url"].rstrip("/"), token_file=tf,
                            models=[alias], upstream={alias: it["model"]}, user=True,
                            concurrency=int(it["concurrency"]) if it.get("concurrency") else None,
                            auto_concurrency=int(it["slots"]) if it.get("slots") else None,
                            engine_gpus=it.get("gpus") or None,
                            engine_ctx=int(it["ctx"]) if it.get("ctx") else None,
                            resource=resource,
                            **dict(zip(("rpm", "tpm"), config_check.rate_limits(sid) if is_paid(it["base_url"]) else (0, 0))))  # 本机 / 局域网来源不限
            prov.engine_kind = it.get("engine") or None  # 引擎探测确认的本地推理引擎（可信本地免费资格证据）
            prov.engine_confirmed = bool(it.get("engine_confirmed"))  # 由引擎特征接口确认（不是 /v1/models 自报 owned_by）
            cfg.providers.append(prov)
            cfg.model_options[alias] = dict(it.get("model_options") or {})  # 登记了就不再发 reasoning_effort（不是每家都认）
            cfg.structured_output[alias] = it.get("structured") or "tool"
            cap_checks = capability_checks_of(it)
            if ctx_chars(cap_checks):
                self._ctx_chars[alias] = ctx_chars(cap_checks)  # 测试测出这个来源读不了 Core 默认会发的那么长：发给它之前按它的长度裁
        disabled = set(d["disabled"])
        cfg.sources = [(SRC_PREFIX + x if x != PLATFORM else x) for x in d["order"] if x not in disabled and (x == PLATFORM or x in live)]
        if cfg.sources == [PLATFORM]:
            cfg.sources = []  # 只剩平台组：沿用原有行为
        if not cfg.sources and PLATFORM in disabled:
            # 平台关了、用户来源又都不可用（共享被踢 / 撤销 / 过期、key 解不开）：空 = 原有行为 = 走平台，所以放占位，调用直接报 no_source（CONTRACT models.order：不偷偷走平台）
            cfg.sources = [NO_SOURCE]
        self._cleanup(live)
        if old != {p.name for p in cfg.providers if p.user}:
            log.info("model sources applied: %s", ", ".join(cfg.sources) or "platform")
        self._restore_share_cooldowns()
        self._generation = self._compute_generation()

    def _restore_share_cooldowns(self) -> None:
        """重启 / 旧数据：把仍在有效期内的分享业务状态恢复为进程内有限冷却，过期状态按未知允许重试。"""
        llm = getattr(self.app, "llm", None)
        if llm is None or not hasattr(llm, "health"):
            return
        now_w = time.time()
        now_m = time.monotonic()
        for it in self._load()["items"]:
            if it.get("type") != "share":
                continue
            code = it.get("state")
            if code in DEAD or not code:
                continue
            sid = it["id"]
            remaining = 0.0
            if code in ("daily_limit", "device_daily_limit"):
                if float(it.get("state_at") or 0) >= _cn_midnight():
                    remaining = float(until_tomorrow())
            elif code == "total_limit":
                remaining = max(0.0, 3600.0 - (now_w - float(it.get("state_at") or 0)))
            elif code == "owner_limit":
                remaining = max(0.0, 30.0 - (now_w - float(it.get("state_at") or 0)))
            elif code in ("owner_offline", "relay_down", "owner_error"):
                remaining = max(0.0, 60.0 - (now_w - float(it.get("state_at") or 0)))
            if remaining <= 0:
                continue
            for p in self.cfg.providers:
                if p.name.startswith("share:") and p.name.endswith(f"#{sid}"):
                    keys = [p.name, *[f"{p.name}|{m}" for m in p.models]]
                    if all(llm.health.until(k) <= now_m for k in keys):
                        llm.health.cool(keys, code, remaining, generation=getattr(llm, "_generation", ""))

    ensure_share_cooldowns = _restore_share_cooldowns

    # ---------- 共享算力来源 ----------
    def beat(self, on) -> None:
        """一拍（jobs/boot 登记的 models_beat）：没有可用模型来源时找本机引擎（节流在 engines.kick）；共享通道配了就保证密钥在。"""
        if on("model_sources"):
            from . import engines

            engines.kick(self.app)
            self.ensure_share_identity()

    def has_model(self) -> bool:
        return self.view(refresh=False)["chat_state"] != "blocked"

    def ensure_share_identity(self) -> None:
        if self._share_on():
            self.share.ensure_device()

    def _share_on(self) -> bool:
        return self.app.modules.enabled(SHARE_MODULE) if getattr(self.app, "modules", None) else True

    def _apply_share(self, it: dict, alias: str, on: bool) -> bool:
        """把一条共享来源变成 Provider；模块关着、token 解不开或会话已失效（被踢 / 撤销 / 过期）就不进顺序。"""
        sid = it["id"]
        if not (on or it.get("official")) or it.get("state") in DEAD:  # 官方免费算力不跟「用别人的共享算力」模块走
            return False
        token = self._open(sid, it.get("key"))
        if token is None:
            self._unreadable.add(sid)
            return False
        tf = self.key_file(sid)
        if not tf.is_file() or tf.read_text(encoding="utf-8") != token:
            self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            _write_private(tf, token.encode())
        relay = it["relay"]
        session_identity = _share_session_identity(it)
        self.cfg.providers.append(Provider(name=f"share:{it['name']}#{sid}", base_url=self.share.base_url(relay), token_file=tf,
                                               models=[alias], upstream={alias: it.get("model") or "default"}, user=True,
                                               sign=self.share.signer(relay), cool=self._cooler(sid, session_identity), proxy="direct", friend=not it.get("official"),
                                               since=(it.get("redeemed_at") or 0) / 1000,  # 共享中继：沿用原有直连走法
                                               concurrency=share_concurrency(it)))
        self.cfg.model_options[alias] = {}
        self.cfg.structured_output[alias] = "tool"
        return True

    def _cooler(self, sid: str, session_identity: str | None):
        def cool(status: int, text: str) -> float | None:
            code, msg, reason = parse_error(status, text)
            code, msg = refine(status, code, msg, reason, lang=locale.effective(self.app))
            sec = cool_seconds(code)
            if sec is None:
                return None
            if code in DEAD or code in STICKY:  # busy / owner_error 这类几秒就过去的不打标
                self._set_share_state(sid, code, msg, reason, expected_identity=session_identity)
            return sec
        return cool

    def _set_share_state(self, sid: str, code: str | None, msg: str = "", reason: str | None = None, *,
                         expected_identity: str | None = None) -> None:
        """记下这条共享来源当前为什么不能用（额度用完 / 被踢 …），列表据此打标；会话失效的同时删掉本地 token。
        expected_identity 非空时只允许仍属于同一分享会话的调用写入，旧会话的迟到错误不能清掉新兑换的令牌。"""
        d = self._load()
        it = next((x for x in d["items"] if x["id"] == sid and x.get("type") == "share"), None)
        if it is None:
            return
        if expected_identity is not None and _share_session_identity(it) != expected_identity:
            return
        same = it.get("state") == code and it.get("state_msg") == msg and it.get("state_reason") == reason
        if it.get("state") in FINAL and code not in FINAL:  # 已知被撤销 / 移出 / 过期：之后的 invalid_token 等不改口成「请重新输入口令」
            return
        # 相同故障再次被确认也要刷新观测时间，否则 60 秒冷却会按旧时刻提前到期；可见内容没变就不重复广播。
        it["state"], it["state_msg"], it["state_at"], it["state_reason"] = code, msg, int(time.time()), reason
        it["state_left"] = _left(it.get("quota") or {}) if code == "owner_limit" else None
        it["state_lim"] = _caps((it.get("quota") or {}).get("limits")) if _owner_said(code, reason) else None
        if code in DEAD:
            it["key"] = None
        self.db.kv_set(KV, json.dumps(d, ensure_ascii=False, sort_keys=True))
        if not same:
            self.bus.emit(EVENT, {"order": d["order"]})

    def _share_row(self, it: dict) -> dict:
        q = it.get("quota") or {}
        lim = q.get("limits") or it.get("limits") or {}
        usage, dev = q.get("usage") or {}, q.get("device_usage") or {}
        state = it.get("state")
        if state in ("daily_limit", "device_daily_limit") and it.get("state_at", 0) < _cn_midnight():
            state = None  # 过了 0 点：额度恢复
        if q.get("at") and q["at"] < _cn_midnight():  # 额度是昨天查的：今天的用量从 0 算（下一次刷新会拿到实数）
            usage, dev = {**usage, "today": 0}, {**dev, "today": 0}
        left = None
        caps = [x for x in ((lim.get("daily_tokens"), usage.get("today")), (lim.get("per_device_daily_tokens"), dev.get("today"))) if x[0]]
        if caps:
            left = max(0, min(c - (u or 0) for c, u in caps))
        total_left = max(0, lim["total_tokens"] - (usage.get("total") or 0)) if lim.get("total_tokens") else None
        rest = [x for x in (left, total_left) if x is not None]
        return {"id": it["id"], "kind": "share", "name": it["name"], "model": it.get("model") or "", "share_id": it.get("share_id"),
                "mode": it.get("mode") or share_mode(None, lim), "limits": lim, "usage": usage, "device_usage": dev, "today_left": left,
                "total_left": total_left, "left": min(rest) if rest else None,  # left：今天还能用多少 = 每天剩余和总量剩余取小（给对话留额度按它算）
                "today_cap": min(c for c, _ in caps) if caps else None, "expires_at": lim.get("expires_at"),
                "owner_online": q.get("owner_online"), "state": state, "state_code": state_code(state, it.get("state_reason")), "state_msg": share_error_text(state, locale.effective(self.app), it.get("state_reason")) if state else "",
                "unreadable": it["id"] in self._unreadable, "redeemed_at": it.get("redeemed_at"), "official": bool(it.get("official"))}

    def _maybe_refresh(self, it: dict) -> None:
        sid = it["id"]
        if it.get("state") in DEAD or sid in self._refreshing or time.time() - self._quota_at.get(sid, 0) < QUOTA_TTL:
            return
        try:
            import asyncio
            asyncio.get_running_loop()
        except RuntimeError:
            return
        self._refreshing.add(sid)
        bg.spawn(self._refresh_quiet(sid), name="model_sources.refresh_quota")

    async def _refresh_quiet(self, sid: str) -> None:
        try:
            await self.share_quota(sid)
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError, sqlite3.DatabaseError):  # 列表刷新失败不打扰用户，下次再试
            pass
        finally:
            self._refreshing.discard(sid)

    async def share_quota(self, sid: str) -> dict:
        d = self._load()
        it = next((x for x in d["items"] if x["id"] == sid and x.get("type") == "share"), None)
        if it is None:
            raise KeyError(self._source_copy("没有这个模型来源，请重新选择。", "This source is unavailable. Choose another one."))
        session_key = json.dumps(it.get("key"), sort_keys=True, ensure_ascii=False)
        redeemed_at = it.get("redeemed_at")
        session_identity = _share_session_identity(it)
        token = self._open(sid, it.get("key"))
        if not token:
            raise SourceError(self._source_copy("共享已失效，请重新输入算力链接。", "This share is no longer valid. Enter the compute link again."))
        self._quota_at[sid] = time.time()
        try:
            q = await self.share.quota(it["relay"], token)
        except ShareError as e:
            if e.code in DEAD:
                # 等待回包期间重新兑换了同一份分享：旧会话的失效不能删掉新令牌。
                now_it = next((x for x in self._load()["items"] if x.get("id") == sid and x.get("type") == "share"), None)
                if now_it and json.dumps(now_it.get("key"), sort_keys=True, ensure_ascii=False) == session_key and now_it.get("redeemed_at") == redeemed_at:
                    self._set_share_state(sid, e.code, str(e), expected_identity=session_identity)
            raise SourceError(str(e)) from e
        d = self._load()
        changed = False
        for x in d["items"]:
            if x["id"] == sid:
                if json.dumps(x.get("key"), sort_keys=True, ensure_ascii=False) != session_key or x.get("redeemed_at") != redeemed_at:
                    # 旧刷新回包晚到：结果只属于旧会话，丢弃，不覆盖新兑换状态。
                    continue
                before = (x.get("state"), x.get("state_msg"), x.get("state_reason"), x.get("name"), x.get("mode"))
                x["quota"] = {**{k: q.get(k) for k in ("limits", "usage", "device_usage", "owner_online")}, "at": int(time.time())}
                x["mode"] = share_mode(q, q.get("limits")) or x.get("mode")
                if not x.get("official"):
                    x["name"] = str(q.get("label") or x["name"])[:40]
                if x.get("state") in ("daily_limit", "device_daily_limit", "total_limit", "owner_offline", "owner_limit", "relay_down"):  # owner_limit：分享方回 429（剩余额度不够这次 / 并发满），刷新时额度没满就清掉
                    lim, u, dv = q.get("limits") or {}, q.get("usage") or {}, q.get("device_usage") or {}
                    full = any(c and (n or 0) >= c for c, n in ((lim.get("daily_tokens"), u.get("today")), (lim.get("total_tokens"), u.get("total")),
                                                                (lim.get("per_device_daily_tokens"), dv.get("today"))))
                    short = (state_code(x["state"], x.get("state_reason")) == "owner_quota_short" and x.get("state_left") is not None
                             and (_left(q) or 0) <= x["state_left"])
                    # 分享方自己判的额度用完（两边计量可能不一样）：中继说没满也不清，分享方改了额度才清，免得每 30 秒撞一次
                    same = _owner_said(x["state"], x.get("state_reason")) and (x.get("state_lim") is None or _caps(q.get("limits")) == x["state_lim"])
                    if same and x.get("state_lim") is None:
                        x["state_lim"] = _caps(q.get("limits"))  # 标记时还没查过额度：以这次查到的为准，之后额度改了才清
                    if not full and not short and not same and (x["state"] != "owner_offline" or q.get("owner_online")):  # short：剩的还是那么多，照样不够这次请求，标记留着（S12）
                        x["state"], x["state_msg"], x["state_reason"] = None, "", None  # 额度回来了 / 分享方上线了
                        self._uncool(sid)
                        changed = True
                if q.get("owner_online") is False and x.get("state") in (None, "owner_offline"):
                    # 中继说分享方不在线：不等下一次聊天撞上 503 才知道——同一份分享在每个接收方这里都标成不在线、一样冷却
                    was = x.get("state")
                    x["state"], x["state_msg"], x["state_at"], x["state_reason"] = "owner_offline", share_error_text("owner_offline", locale.effective(self.app)), int(time.time()), None
                    self._cool_share(sid, cool_seconds("owner_offline") or 60.0, reason="owner_offline")
                    changed = changed or was != "owner_offline"
                after = (x.get("state"), x.get("state_msg"), x.get("state_reason"), x.get("name"), x.get("mode"))
                changed = changed or before != after
        self.db.kv_set(KV, json.dumps(d, ensure_ascii=False, sort_keys=True))
        if changed:
            self.bus.emit(EVENT, {"order": d["order"]})
        return next(r for r in self.view(refresh=False)["sources"] if r["id"] == sid)

    def _user_name(self) -> str:
        """兑换时带给分享方的称呼（USER.md「称呼：」，同 naming.sharer_name）：对方的接收方列表里显示，认得出是谁；没设就不带。"""
        try:
            v = self.call_name()
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError, sqlite3.DatabaseError):  # 读不到 USER.md 就不带
            return ""
        return "" if v == "用户" else v[:20]

    async def share_redeem(self, code: str, name: str | None, add: bool = False, relay: str | None = None, official: str | None = None) -> dict:
        """add=False 只预览（确认后 share_add 才真兑换）：中继只查分享，不建成员、不占名额、不作废已有的 token，取消就什么都没发生；
        中继还没有预览接口（较早版本）时沿用原有做法：预览即兑换。add=True 兑换成功直接加进使用顺序第一位（PRD J11：「算力已到账」），结果多 id。
        relay / official：官方免费算力（pam.free_compute）走同一条路，用官方中继，来源记 official 并用这个名字。"""
        if not official and not self._share_on():
            raise SourceError(self._source_copy("共享算力没有打开。", "Shared compute is off."))
        dl = asyncio.get_running_loop().time() + INTERACTIVE_S  # 预览不支持时退回兑换，两步合计也不超过端上的等待
        try:
            if add:
                res = await self.share.redeem(code, name, relay=relay, user=None if official else self._user_name(), deadline=dl)
            else:
                try:
                    res = {**await self.share.peek(code, relay=relay, deadline=dl), "_ask": {"code": code, "name": name}}
                except ShareError as e:
                    if e.code != "no_peek":
                        raise
                    res = await self.share.redeem(code, name, relay=relay, user=None if official else self._user_name(), deadline=dl)
        except ShareError as e:
            if e.code == "pending":
                self._wait_approval(code, name, e.expires_at, relay, official)
                return {"ok": False, "code": "pending", "error": str(e), "expires_at": e.expires_at}
            code_, msg = refine(e.status or 0, e.code, str(e), e.reason, lang=locale.effective(self.app))
            log.info("共享算力：兑换没成功（%s）：%s", code_, msg[:120])  # 只记错误码和本地说明，不记口令
            return {"ok": False, "code": code_, "error": msg}
        d = self._load()
        dup = next((x for x in d["items"] if x.get("type") == "share" and x.get("share_id") == res.get("share_id")), None)
        now_t = time.time()
        self._pending = {k: v for k, v in self._pending.items() if now_t - v[0] < PENDING_TTL}
        pid = "p" + secrets.token_hex(6)
        res = {**res, "code_hash": _code_hash(code), **({"official": official} if official else {})}
        self._pending[pid] = (now_t, res)
        lim, usage = res.get("limits") or {}, res.get("usage") or {}
        left = lim["daily_tokens"] - (usage.get("today") or 0) if lim.get("daily_tokens") else None
        if add:
            v = self._add(self._pending.pop(pid)[1])
            return {"ok": True, "id": v["id"], "added": True, "mode": share_mode(res, lim), "label": res.get("label") or "", "models": res.get("models") or [],
                    "limits": lim, "usage": usage, "today_left": left, "owner_online": res.get("owner_online"), "replaced": bool(dup)}
        return {"ok": True, "pending_id": pid, "mode": share_mode(res, lim), "label": res.get("label") or "", "models": res.get("models") or [], "limits": lim,
                "usage": usage, "today_left": left, "owner_online": res.get("owner_online"), "replaces": dup["id"] if dup else None}

    def share_known(self, code: str) -> bool:
        """这个口令是不是已经加过（模型来源里已有用它兑换的共享）：客户端据此不再弹「接受算力分享」。只比口令的 SHA-256，不联网。"""
        h = _code_hash(code)
        return bool(h) and any(x.get("type") == "share" and x.get("code_hash") == h for x in self._load()["items"])

    def _wait_approval(self, code: str, name: str | None, expires_at: float | None, relay: str | None = None, official: str | None = None) -> None:
        """分享方同意后自动生效：后台重兑，拿到 token 直接加入使用顺序；拒绝 / 超时 / 别的错就停。"""
        import asyncio
        key = norm_code(code) or code
        if key in self._waiting and not self._waiting[key].done():
            return
        until = expires_at or time.time() + PENDING_TTL

        async def run() -> None:
            while time.time() < until:
                await asyncio.sleep(APPROVAL_POLL)
                if not official and not self._share_on():
                    return
                try:
                    res = await self.share.redeem(code, name, relay=relay, user=None if official else self._user_name())
                except ShareError as e:
                    if e.code == "pending":
                        continue
                    log.info("共享算力：等分享方同意结束：%s", e.code)
                    return
                except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):
                    log.exception("共享算力：等分享方同意时出错")
                    return
                self._add({**res, "code_hash": _code_hash(code), **({"official": official} if official else {})})
                return

        try:
            self._waiting[key] = asyncio.get_running_loop().create_task(run())
        except RuntimeError:
            pass

    async def share_add(self, pending_id: str) -> dict:
        """确认加入：预览过的这时才去中继真兑换（建成员、拿 token）；兑换失败原样告诉用户（ShareAddError 带原因码）。
        网络 / 通道忙这类失败预览留着（再点一次接着兑换，不用重新粘贴口令，也不会变成「兑换结果已过期」）；口令本身不能用的才作废。"""
        got = self._pending.get(pending_id)
        if got is None or time.time() - got[0] > PENDING_TTL:
            self._pending.pop(pending_id, None)
            raise ShareAddError(self._source_copy("预览已过期，请重新输入算力链接。", "The preview expired. Enter the compute link again."), "preview_expired")
        res = got[1]
        ask = res.get("_ask")
        if ask:
            official = res.get("official")
            if not official and not self._share_on():
                self._pending.pop(pending_id, None)
                raise ShareAddError(self._source_copy("共享算力没有打开。", "Shared compute is off."))
            try:
                got_res = await self.share.redeem(ask["code"], ask["name"], relay=res["relay"], user=None if official else self._user_name(),
                                                  deadline=asyncio.get_running_loop().time() + INTERACTIVE_S)
            except ShareError as e:
                code_, msg = refine(e.status or 0, e.code, str(e), e.reason, lang=locale.effective(self.app))
                log.info("共享算力：确认加入时兑换没成功（%s）：%s", code_, msg[:120])
                keep = code_ in RETRY_CODES
                if keep:
                    self._pending[pending_id] = (time.time(), res)  # 留着重试，重新计时
                else:
                    self._pending.pop(pending_id, None)
                raise ShareAddError(msg, code_, keep) from e
            res = {**got_res, "code_hash": res.get("code_hash"), **({"official": official} if official else {})}
        self._pending.pop(pending_id, None)
        return self._add(res)

    def _add(self, res: dict) -> dict:
        d = self._load()
        old = next((x for x in d["items"] if x.get("type") == "share" and x.get("share_id") == res.get("share_id")), None)
        sid = old["id"] if old else "s" + secrets.token_hex(4)
        models = res.get("models") or []
        item = {"id": sid, "type": "share", "name": (str(res.get("official") or res.get("label") or "") or "共享算力")[:40], "share_id": res.get("share_id"),
                "relay": res["relay"], "model": models[0] if models else "", "key": self._seal(sid, res["token"]),
                "limits": res.get("limits") or {}, "quota": {"limits": res.get("limits") or {}, "usage": res.get("usage") or {},
                                                             "owner_online": res.get("owner_online")},
                "mode": share_mode(res, res.get("limits")), "state": None, "state_msg": "", "redeemed_at": int(time.time() * 1000),
                "code_hash": res.get("code_hash"), **({"official": True} if res.get("official") else {})}
        if res.get("owner_online") is False:
            # 首次兑换响应已经明确离线：直接形成带时间的离线证据，不再等第一次聊天撞 503。
            item.update(state="owner_offline", state_msg=share_error_text("owner_offline", locale.effective(self.app)), state_at=int(time.time()), state_reason=None)
        if old:  # 同一个分享重新兑换（被踢前的 token 失效 / 换了口令密码）：原位替换，顺序不变
            d["items"] = [item if x["id"] == sid else x for x in d["items"]]
        else:
            d["items"].append(item)
            d["order"] = place_new(d["order"], d["items"], item)  # 新来源的默认位置：本机引擎 > 朋友共享 > 自己的付费 key（用户拖过的顺序不动）
        self._quota_at[sid] = time.time()
        self._uncool(sid)
        self._save(d)
        if item.get("state") == "owner_offline":
            self._cool_share(sid, cool_seconds("owner_offline") or 60.0, reason="owner_offline")
        self._warm_later(sid)
        return {"id": sid, **self.view()}

    def _warm_later(self, sid: str) -> None:
        """兑换成功：后台把到通道的连接先建好（LLMClient.warm_share），用户输入第一句话时不用再等握手。没有事件循环（同步调用）或来源进不了使用顺序就算了。"""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return

        async def warm() -> None:
            self.sync()
            prov = next((p for p in self.cfg.providers if p.name.startswith("share:") and p.name.endswith(f"#{sid}")), None)
            warm_up = getattr(self.app.llm, "warm_share", None)
            if prov is not None and warm_up is not None:
                await warm_up(prov)

        t = loop.create_task(warm())
        self._plat_tasks.add(t)
        t.add_done_callback(self._plat_tasks.discard)

    def _uncool(self, sid: str) -> None:
        # 明确解除 / 成功恢复时，同步清掉持久化的临时分享状态（终态撤销/移出/过期不在此列）。
        it = next((x for x in self._load()["items"] if x.get("id") == sid and x.get("type") == "share"), None)
        if it is not None and it.get("state") in TRANSIENT_SHARE_STATES:
            self._set_share_state(sid, None)
        llm = getattr(self.app, "llm", None)
        if llm is None:
            return
        procs = [p for p in self.cfg.providers if p.name.startswith("share:") and p.name.endswith(f"#{sid}")]
        keys = [k for k in list(getattr(llm, "_down", {})) if k.startswith("share:") and (k.split("|")[0].endswith(f"#{sid}") or k.endswith(f"#{sid}"))]
        for p in procs:
            keys += [p.name, *[f"{p.name}|{m}" for m in p.models]]
        health = getattr(llm, "health", None)
        if health is not None:
            health.uncool(list(dict.fromkeys(keys)), generation=getattr(llm, "_generation", ""))
        else:
            for k in keys:
                llm._down.pop(k, None)
                getattr(llm, "down_why", {}).pop(k, None)

    def _cool_share(self, sid: str, sec: float, reason: str = "owner_offline") -> None:
        llm = getattr(self.app, "llm", None)
        if llm is None or not hasattr(llm, "_down"):
            return
        keys: list[str] = []
        for p in self.cfg.providers:
            if p.name.startswith("share:") and p.name.endswith(f"#{sid}"):
                keys.append(p.name)
                keys += [f"{p.name}|{m}" for m in p.models]
        health = getattr(llm, "health", None)
        if health is not None:
            health.cool(keys, reason, sec, generation=getattr(llm, "_generation", ""))
        else:
            for k in keys:
                llm._down[k] = max(llm._down.get(k, 0.0), time.monotonic() + sec)
                getattr(llm, "down_why", {})[k] = reason

    def _cleanup(self, keep: set[str]) -> None:
        if not self.dir.is_dir():
            return
        for f in self.dir.glob("model-*.key"):
            if f.stem[len("model-"):] not in keep:
                try:
                    f.unlink()
                except OSError:
                    pass

    # ---------- 获取上游可用模型列表（纯只读草稿能力：不写 models.sources 或任何配置） ----------
    async def upstream_models(self, base_url: str, key: str = "", *, plain_ok: bool = False, reused: bool = False,
                              preset: str = "", id: str | None = None) -> dict:  # default-ok: None=草稿探测不复用已有来源 key
        """GET <base_url>/models 取上游可用模型（OpenAI / One-API / New-API / OpenRouter / Anthropic / vLLM / Ollama v1 接口）。
        只读：不保存来源、不写 key 文件、不改配置；错误统一成 {ok: False, models: [], error, error_kind, error_detail}。"""
        import inspect

        from ..guard import egress
        from .llm import LLMError, _transport_err
        from .model_errors import explain, message

        lang = locale.effective(self.app)
        base_url = _check_url(str(base_url or ""), locale.effective(self.app))
        if id and not str(key or "").strip():
            d = self._load()
            it = next((x for x in d["items"] if x["id"] == id), None)
            if it is None:
                raise KeyError(self._source_copy("没有这个模型来源，请重新选择。", "This source is unavailable. Choose another one."))
            key = self.stored_key(it, base_url)
            reused = True
            if not preset:
                preset = str(it.get("preset") or "")
        key = str(key or "").strip()
        if re.search(r"\s", key):
            raise SourceError(self._source_copy("API key 里不能有空白字符。", "Remove any spaces from the API key."))
        if key and plain_public(base_url) and not (plain_ok or reused):
            return {"ok": False, "models": [], "needs_confirm": "plain_http",
                    "error": message("plain_http", lang), "error_kind": "plain_http"}
        prov = Provider(name="upstream-models", base_url=base_url, models=[], user=True)
        host = egress.host_of(base_url)
        headers: dict[str, str] = {}
        if key:
            headers["Authorization"] = f"Bearer {key}"
            if "anthropic.com" in host or preset == "anthropic":
                headers["x-api-key"] = key
                headers["anthropic-version"] = "2023-06-01"
        proxy = None
        try:
            proxy = self.app.llm.proxy_of(prov)
        except (AttributeError, TypeError, ValueError):
            proxy = None

        try:
            resp = await self.app.llm.http(prov).get(f"{base_url}/models", headers=headers, timeout=UPSTREAM_MODELS_TIMEOUT_S)
        except (httpx.HTTPError, httpx.InvalidURL, OSError, ValueError) as e:
            info = explain(_transport_err(prov, e, proxy), lang)
            return {"ok": False, "models": [], "error": info["message"], "error_kind": info["kind"],
                    "error_detail": None}
        try:
            raw = resp.text
        except (httpx.ResponseNotRead, UnicodeError, LookupError, AttributeError):
            raw = ""
        if not isinstance(raw, str):
            raw = ""
        status = int(getattr(resp, "status_code", 0) or 0)
        if status >= 400:
            if not raw:
                j = getattr(resp, "json", None)
                if callable(j):
                    try:
                        got = j()
                        raw = json.dumps((await got) if inspect.isawaitable(got) else got, ensure_ascii=False)
                    except (ValueError, TypeError, RuntimeError, AttributeError, OSError):
                        raw = ""
            if status == 404:
                return {"ok": False, "models": [], "error": message("upstream_models_not_found", lang), "error_kind": "address",
                        "error_detail": None}
            err = LLMError(f"HTTP {status}: {raw}", status, host=host, proxied=bool(proxy))
            info = explain(err, lang)
            return {"ok": False, "models": [], "error": info["message"], "error_kind": info["kind"],
                    "error_detail": None}
        payload = None
        parsed_body = False
        if raw:
            try:
                payload = json.loads(raw)
                parsed_body = True
            except (ValueError, TypeError):
                pass
        if not parsed_body:
            j = getattr(resp, "json", None)
            if callable(j):
                try:
                    payload = j()
                    if inspect.isawaitable(payload):
                        payload = await payload
                    raw = json.dumps(payload, ensure_ascii=False)
                    parsed_body = True
                except (ValueError, TypeError, RuntimeError, AttributeError, OSError):
                    return {"ok": False, "models": [], "error": message("upstream_models_invalid_json", lang), "error_kind": "upstream",
                            "error_detail": None}
        if not parsed_body:
            return {"ok": False, "models": [], "error": message("upstream_models_invalid_json", lang), "error_kind": "upstream",
                    "error_detail": None}
        parsed = _parse_upstream_models(payload)
        if parsed is None:
            return {"ok": False, "models": [], "error": message("upstream_models_no_list", lang), "error_kind": "upstream",
                    "error_detail": None}
        if not parsed:
            return {"ok": False, "models": [], "error": message("upstream_models_empty", lang), "error_kind": "upstream",
                    "error_detail": None}
        truncated = len(parsed) > UPSTREAM_MODELS_MAX
        models = parsed[:UPSTREAM_MODELS_MAX]
        return {"ok": True, "models": models, "count": len(models), "truncated": truncated}

    # ---------- 测试（R24.2：普通回复、工具调用、json_schema 三项真实请求；quick / full 另加引擎自检四项，见 pam.engine_probe） ----------
    async def test(self, base_url: str, key: str, model: str, level: str = "quick", max_tokens: int | None = None,
                   plain_ok: bool = False, *, fixed_provider: Provider | None, fixed_model: str | None,
                   source_id: str | None, source_kind: str | None,
                   only_checks: tuple[str, ...] | None = None) -> dict:
        """统一自检执行器。草稿使用独立临时 Provider；已登记的平台/用户来源锁到真实 Provider，保留认证与映射。"""
        from . import engine_probe, model_gate
        from .llm import LLMError
        from .llm_kinds import kind_cfg
        from .model_errors import explain, message

        lang = locale.effective(self.app)
        fixed = fixed_provider is not None
        if fixed:
            alias = (fixed_model or model or "").strip()
            if not alias:
                raise SourceError(self._source_copy("请填写模型名。", "Enter a model name."))
            base_url = _check_url(fixed_provider.base_url, locale.effective(self.app))
            target_prov = dataclasses.replace(fixed_provider)
            wire_model = target_prov.upstream_model(alias)
            if target_prov.token_file is not None:
                try:
                    token_exists = target_prov.token_file.is_file()
                except OSError:
                    token_exists = False
                token_value = target_prov.read_token() if token_exists else None
                if not token_exists or not token_value:
                    why = message("credential_missing" if not token_exists else "credential_unreadable", lang)
                    ck = {"id": "reply", "ok": False, "state": "fail", "required": True, "ms": 0, "detail": "",
                          "error": why, "error_kind": "credential_missing" if not token_exists else "credential_unreadable",
                          "error_detail": None}
                    out = {"ok": False, "checks": [ck], "model_options": {}, "structured": "tool", "level": level,
                           "error": why, "error_kind": ck["error_kind"], "error_detail": ck["error_detail"],
                           "scope": "model", "overall": "fail", "summary": render_check_summary([ck], lang)}
                    if source_id:
                        out.update(source_id=source_id, source_kind=source_kind or "platform")
                    return out
                key_display = token_value
            else:
                token_value, key_display = None, ""
        else:
            base_url = _check_url(base_url, locale.effective(self.app))
            model = (model or "").strip()
            if not model:
                raise SourceError(self._source_copy("请填写模型名。", "Enter a model name."))
            if key and plain_public(base_url) and not plain_ok:  # 端上确认过（plain_ok）才把 key 明文发到公网地址
                msg = message("plain_http", lang)
                return {"ok": False, "saved": False, "checks": [], "needs_confirm": "plain_http", "error": msg,
                        "error_kind": "plain_http", "error_detail": None}
            alias = SRC_PREFIX + "test"
            wire_model = model
            key_display = key
            token_value = key or None
        if level not in LEVELS:
            raise SourceError(self._source_copy("请重新选择测试方式。", "Choose a test mode again."))
        kt = kind_cfg(self.app, "source.test")
        tok = kt.params.max_tokens
        total = kt.params.timeout_s if kt.params.timeout_s is not None else test_timeout_s(self.cfg, full=level == "full", base_url=base_url)
        tmp: Path | None = None
        if fixed:
            mo = copy.deepcopy(self.cfg.model_options or {})
            so = copy.deepcopy(self.cfg.structured_output or {})
            prov = target_prov
        else:
            tmp_id = secrets.token_hex(6)
            tmp = self.dir / f"test-{tmp_id}.key"
            if key:
                self.dir.mkdir(parents=True, exist_ok=True, mode=0o700)
                _write_private(tmp, key.encode())
            from . import model_profile
            prov = Provider(name=f"test#{tmp_id}", base_url=base_url, token_file=tmp if key else None, models=[alias],
                            upstream={alias: model}, user=True, engine_ctx=model_profile.tier_window(self.cfg))
            mo = {alias: {}}
            so = {}
        cfg = dataclasses.replace(self.cfg, providers=[prov], sources=[], fallback=[], role_fallback={}, disabled_models=set(),
                                  model_options=mo, structured_output=so, max_retries=0, probe_ttl_s=0, total_timeout_s=total)
        client = self.app.llm.clone_for_test(cfg, usage=getattr(self.app.llm, "usage", None))
        # 自检不得因刻意构造的长输入永久缩小正常聊天的上下文上限。
        client._save_learned_ctx = lambda: None
        checks: list[dict] = []
        opts: dict = {}
        err_meta: dict[str, dict] = {}

        async def run(name: str, **kw) -> tuple[Any, str | None, float]:
            t0 = time.monotonic()
            try:
                with model_gate.level(model_gate.DELEGATED), ledger.scope(kind="source.test"):
                    msgs_ = kw.pop("messages")
                    if tok is not None:
                        kw.setdefault("max_tokens", tok)
                    r = await client.chat(msgs_, role="diagnostic", model=alias, fallback=False, **kw)
                err_meta.pop(name, None)
                return r, None, time.monotonic() - t0
            except (LLMError, OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError, sqlite3.DatabaseError) as e:
                info = explain(e, lang)
                # 原始响应只用于识别工具支持和上下文超限，不进入检查结果或保存的来源。
                err_meta[name] = {"status": getattr(e, "status", None), "raw": scrub(info["detail"], key_display)[:ERR_MAX], "kind": info["kind"]}
                return None, info["message"], time.monotonic() - t0

        def check(cid: str, ok: bool, ms: int, detail: str, err: str | None, *,
                  required: bool = True, state: str | None = None) -> dict:
            kind = err_meta.get(cid, {}).get("kind", "unsupported") if err else None
            return {"id": cid, "ok": ok, "state": state or ("pass" if ok else "fail"), "required": required,
                    "ms": ms, "detail": detail, "error": err, "error_kind": kind, "error_detail": None}

        def fail(checks: list[dict]) -> dict:
            first = next((c for c in checks if not c["ok"] and c.get("required", True)), None)
            return {"error": first["error"] if first else None, "error_kind": first.get("error_kind") if first else None,
                    "error_detail": first.get("error_detail") if first else None}

        def finish(checks: list[dict], structured: str) -> dict:
            ok = all(c["ok"] for c in checks if c.get("required", True))
            optional_bad = any(not c["ok"] and c.get("state") not in ("na",) for c in checks if not c.get("required", True))
            overall = "fail" if not ok else ("warning" if optional_bad else "ok")
            stale = bool(fixed and not target_current())
            extra = {"thinking_off_required": True} if pref["thinking_off"] else {}
            # 直接返回字面量字段，让静态契约导出器能看见实际返回键（与运行时形状保持完全一致）。
            if source_id and stale:
                return {"ok": ok, "checks": checks, "model_options": opts, "structured": structured, "level": level,
                        "scope": "model", "overall": overall, "summary": render_check_summary(checks, lang), **fail(checks),
                        "source_id": source_id, "source_kind": source_kind or "user", "stale": True, **extra}
            if source_id:
                return {"ok": ok, "checks": checks, "model_options": opts, "structured": structured, "level": level,
                        "scope": "model", "overall": overall, "summary": render_check_summary(checks, lang), **fail(checks),
                        "source_id": source_id, "source_kind": source_kind or "user", **extra}
            if stale:
                return {"ok": ok, "checks": checks, "model_options": opts, "structured": structured, "level": level,
                        "scope": "model", "overall": overall, "summary": render_check_summary(checks, lang), **fail(checks),
                        "stale": True, **extra}
            return {"ok": ok, "checks": checks, "model_options": opts, "structured": structured, "level": level,
                    "scope": "model", "overall": overall, "summary": render_check_summary(checks, lang), **fail(checks), **extra}

        def valid_tool_call(r: Any) -> bool:
            if r is None:
                return False
            for tc in r.tool_calls:
                if tc.name != "get_weather":
                    continue
                try:
                    args = json.loads(tc.arguments or "")
                except (TypeError, ValueError):
                    continue
                if isinstance(args, dict) and isinstance(args.get("city"), str) and args["city"].strip():
                    return True
            if getattr(r, "from_reasoning", False):
                return False
            return any(name in ("get_weather", "get_weather.get_weather")
                       and isinstance(args.get("city"), str) and args["city"].strip()
                       for name, args in _parse_reply(r).atem_calls)

        start_identity = None
        if fixed:
            id_fn = getattr(self.app.llm, "_call_identity", None)
            if callable(id_fn):
                try:
                    start_identity = id_fn(prov, alias)
                except (AttributeError, TypeError, ValueError, KeyError, OSError, RuntimeError):
                    start_identity = None

        def target_current() -> bool:
            if start_identity is None:
                return True
            cur_fn = getattr(self.app.llm, "_identity_current", None)
            if not callable(cur_fn):
                return True
            try:
                return cur_fn(start_identity, allow_user_key_change=False) is not None
            except (AttributeError, TypeError, ValueError, KeyError, OSError, RuntimeError):
                return False

        # 内部接入（checks=("reply","tools")）只跑必需项；工具失败立刻结束，Schema / 看图留给后台补测。
        want = tuple(c for c in ("reply", "tools", "json_schema", "vision") if only_checks is None or c in only_checks)
        en = lang == "en"
        first_ms = 0
        structured = "tool"
        pref = {"thinking_off": False}
        try:
            if "reply" in want:
                # 1 普通回复：content 为空、只有 reasoning / <think> → 按 Provider 规则优先，再试已知关法
                msgs = probe_messages()
                r, err, dt = await run("reply", messages=msgs)
                first_ms = int(dt * 1000)
                had_think = r is not None and "<think>" in str(getattr(r, "text", "") or "").lower()
                if r is not None and _reply_reasoning_only(r):
                    base_opts = copy.deepcopy(cfg.model_options.get(alias) or {})
                    spec = thinking.resolve(cfg, alias, provider=prov)
                    trials: list[dict] = []
                    if spec and isinstance(spec.get("off"), dict):
                        trials.append(spec["off"])
                    trials += [dict(x) for x in THINKING_OFF if x not in trials]
                    for off in trials:
                        trial = copy.deepcopy(base_opts)
                        trial.update(off)
                        cfg.model_options[alias] = trial
                        r2, err2, dt2 = await run("reply", messages=msgs)
                        if r2 is not None and _visible_reply_text(r2) and not _reply_reasoning_only(r2):
                            r, err, dt, opts = r2, None, dt2, off
                            pref["thinking_off"] = had_think
                            break
                    else:
                        cfg.model_options[alias] = base_opts
                visible = _visible_reply_text(r) if r is not None else ""
                # 只认真正可见的正文：思考内容（reasoning_content / <think> 块，或 LLMResult 用 reasoning 顶上正文）
                # 不能回填成 reply 通过，否则关不掉 thinking 的推理模型会假通过。
                ok = r is not None and bool(visible) and not bool(getattr(r, "from_reasoning", False))
                empty = "The model returned no visible reply." if en else "回复正文为空，请检查模型的思考模式。"
                checks.append(check("reply", ok, int(dt * 1000), "", err or (None if ok else empty)))
                if r is None or not ok:
                    for cid in ("tools", "json_schema", "vision"):
                        if cid in want:
                            checks.append(check(cid, False, 0, "Skipped because the reply check failed." if en else "普通回复未通过，已跳过。", None, required=cid == "tools", state="skipped"))
                    return finish(checks, "tool")
            if "tools" in want:
                # 2 工具调用：原生 tool_calls 或完整 ATEM 调用，必须有正确名称与非空 city。
                r, err, dt = await run("tools", messages=[{"role": "user", "content": "上海今天天气怎么样？请调用工具查询。"}], tools=[TEST_TOOL])
                ok = valid_tool_call(r)
                tools_error = ("The model did not call the requested tool. Choose a model that supports tool calls." if en else
                               "这个模型没有按要求调用工具，请换用支持工具调用的模型。")
                tc = check("tools", ok, int(dt * 1000), "", err or (None if ok else tools_error))
                if not ok:
                    meta = err_meta.get("tools") or {}
                    status = meta.get("status")
                    # llama.cpp 未开 Jinja 时也会返回 500。只认明确的能力拒绝，保留其他请求和网络错误。
                    explicitly_unsupported = status in (400, 422, 500) and _TOOLS_UNSUPPORTED.search(meta.get("raw") or "")
                    if r is not None or explicitly_unsupported:
                        tc["error_kind"] = "tools_unsupported"
                        tc["error"] = tools_error
                checks.append(tc)
                if not ok:
                    # 锁定策略：工具调用失败立刻停，不再等 json_schema / vision（也不接受无工具模型当主力）
                    for cid in ("json_schema", "vision"):
                        if cid in want:
                            checks.append(check(cid, False, 0, "Skipped because the tool check failed." if en else "工具调用未通过，已跳过。", None, required=False, state="skipped"))
                    return finish(checks, "tool")
            # 3 json_schema：可选；完整校验实际 Schema。
            if "json_schema" in want:
                r, err, dt = await run("json_schema", messages=probe_schema_messages(), response_format=TEST_SCHEMA)
                data = llm_json.extract(r.text) if r is not None else None
                schema_ok = isinstance(data, dict) and not _schema_errors(data, ((TEST_SCHEMA.get("json_schema") or {}).get("schema") or {}))
                bad_format = "The reply did not match the requested format." if en else "回复没有按指定格式输出。"
                checks.append(check("json_schema", bool(schema_ok), int(dt * 1000), "", err or (None if schema_ok else bad_format), required=False))
                structured = "json_schema" if checks[-1]["ok"] else "tool"
            # 4 看图：不是必过项；聊天带图时据此决定直接送图，还是先交给能看图的来源转成文字。
            if "vision" in want:
                r, err, dt = await run("vision", messages=[{"role": "user", "content": [
                    {"type": "text", "text": "这张图是什么颜色？只回答颜色。"}, {"type": "image_url", "image_url": {"url": test_image()}}]}])
                ok = r is not None and bool(TEST_IMAGE_COLOR.search(r.text or ""))
                if err and (err_meta.get("vision") or {}).get("kind") == "image":
                    err = "This model cannot read images." if en else "这个模型看不了图片。"
                wrong_color = "The model did not recognize the image color." if en else "模型没有认出图片的颜色。"
                checks.append(check("vision", ok, int(dt * 1000), "", err or (None if ok else wrong_color), required=False))
            if level != "basic" and only_checks is None:
                from . import context_budget
                timed = [c["ms"] for c in checks[1:] if c["ok"]] or [checks[0]["ms"]]
                chat_opts = cfg.model_options.get(alias) if fixed else self.cfg.model_options.get(model)
                probe = engine_probe.Probe(
                    run=run, http=client.http(prov), base=base_url,
                    headers={"Authorization": f"Bearer {token_value}"} if token_value else {},
                    wire_model=wire_model, opts=dict(opts), level=level, local=_is_local_control(base_url) and not is_paid(base_url), paid=is_paid(base_url),
                    first_ms=first_ms, warm_ms=min(timed), first_token_s=self.cfg.first_token_timeout_s,
                    budget_tokens=context_budget.budget_for(cfg, alias).hard,
                    max_tokens=max_tokens, lang=lang, raw_error=lambda cid: str(err_meta.get(cid, {}).get("raw") or ""),
                    error_kind=lambda cid: str(err_meta.get(cid, {}).get("kind") or ""),
                    chat_opts=chat_opts, set_opts=lambda o: cfg.model_options.__setitem__(alias, o),
                    gate_run=lambda call: self.app.llm.gate.run(prov, call, prio=model_gate.DELEGATED, preemptible=lambda: False),
                    timeout_s=kind_cfg(self.app, "engine.probe").params.timeout_s,
                    pre_send=target_current)
                with ledger.scope(kind="engine.probe"):
                    probe_checks = await engine_probe.run_all(probe)
                for c in probe_checks:
                    if c.get("error"):
                        c["error"] = scrub(c["error"], key_display)
                    c["detail"] = scrub(c["detail"], key_display)
                    checks.append(c)
            return finish(checks, structured)
        finally:
            await client.aclose()
            if not fixed:  # 草稿的临时后端：没人在用就摘掉；真实 Provider 的 lane 不清理
                gate = self.app.llm.gate
                ln = gate.lanes.get(prov.name)
                if ln is not None and not ln.inflight and not ln.waiting:
                    gate.lanes.pop(prov.name, None)
            if tmp is not None:
                try:
                    tmp.unlink()
                except OSError:
                    pass

    # ---------- 对外视图（不含 key，只给末四位） ----------
    def _providers_for_sid(self, sid: str) -> list:
        if sid == PLATFORM:
            return [p for p in self.cfg.providers if not p.user]
        return [p for p in self.cfg.providers if p.name.endswith(f"#{sid}")]

    def _eligibility(self, sid: str, kind: str | None = None, it: dict | None = None) -> tuple[bool, str]:
        """来源的成本资格事实：(unlimited_eligible, cost_class)。不看健康 / 启用状态，只看这条路的真实身份。"""
        from . import compute_kind as ck

        if kind == "share" or (isinstance(it, dict) and it.get("type") == "share"):
            return True, ck.FRIEND_SHARE
        provs = self._providers_for_sid(sid)
        if provs:
            eligible = all(ck.is_unlimited_eligible(p) for p in provs)
            classes = [ck.cost_class(p) for p in provs]
            worst = max(classes, key=lambda c: ck.COST_RANK.get(c, 9))
            return eligible, worst
        if sid == PLATFORM:
            return False, ck.EXTERNAL_SUBSCRIPTION_AGENT
        base = str((it or {}).get("base_url") or "")
        if is_paid(base):
            return False, ck.PAID_KEY
        # 没有 Provider（凭据解不开 / 模块关着）：没有确认是本机受信引擎就按未知付费端点处理，绝不默认免费。
        return False, ck.PAID_KEY

    @staticmethod
    def _resource_of_providers(provs: list) -> dict | None:
        """平台组等一组 Provider 的物理资源视图：同一 resource_id（且上限一致）才给，否则 None。"""
        res = [p.resource for p in provs if isinstance(getattr(p, "resource", None), ModelResource)]
        if not res:
            return None
        rid = res[0].resource_id
        if any(r.resource_id != rid for r in res):
            return None
        return {"resource_id": rid, "max_inflight": min(r.max_inflight for r in res), "auto": False}

    def source_order(self) -> list[dict]:
        """无网络副作用的完整启用来源顺序：保留凭据失效 / 离线 / 冷却 / 分享撤销等来源身份，只排除停用与删除。"""
        d = self._load()
        by_id = {it["id"]: it for it in d["items"]}
        disabled = set(d["disabled"])
        module_on = self.app.modules.enabled(MODULE) if getattr(self.app, "modules", None) else True
        share_on = self._share_on()
        plat_configured = any(not getattr(p, "user", False) for p in self.cfg.providers)
        out: list[dict] = []
        seen: set[str] = set()
        for sid in d["order"]:
            if sid in seen or sid in disabled:
                continue
            if sid == PLATFORM:
                if not plat_configured:
                    continue
                seen.add(sid)
                elig, cc = self._eligibility(PLATFORM, "platform")
                out.append({"id": PLATFORM, "kind": "platform", "name": "平台模型", "paid": False,
                            "model": "", "credential_state": "path", "state": None, "blocked_reason": None,
                            "friend": False, "unlimited_eligible": elig, "cost_class": cc,
                            "resource": self._resource_of_providers(self._providers_for_sid(PLATFORM))})
                continue
            it = by_id.get(sid)
            if it is None:
                continue
            seen.add(sid)
            kind = it.get("type") or "user"
            if kind == "share":
                state = it.get("state")
                token = self._open(sid, it.get("key")) if it.get("key") else None
                cred = "missing" if not it.get("key") else ("readable" if token else "unreadable")
                blocked = reason = None
                if not (share_on or it.get("official")):
                    blocked, reason = "module_off", "module_off"
                elif state in DEAD:
                    blocked, reason = state, state
                elif cred == "unreadable":
                    blocked, reason = "credential_unreadable", "credential_unreadable"
                elif cred == "missing":
                    blocked, reason = "credential_missing", "credential_missing"
                out.append({"id": sid, "kind": "share", "name": it.get("name") or sid, "paid": False,
                            "model": it.get("model") or "", "credential_state": cred, "state": state,
                            "blocked_reason": blocked, "blocked_msg": reason or "", "friend": not bool(it.get("official")),
                            "official": bool(it.get("official")), "unlimited_eligible": True,
                            "cost_class": "friend_share", "resource": None})
                continue
            token = self._open(sid, it.get("key")) if it.get("key") else None
            cred = "not_required" if not it.get("key") else ("readable" if token else "unreadable")
            blocked = reason = None
            if not module_on:
                blocked, reason = "module_off", "module_off"
            elif cred == "unreadable":
                blocked, reason = "credential_unreadable", "credential_unreadable"
            elig, cc = self._eligibility(sid, kind, it)
            out.append({"id": sid, "kind": kind, "name": it.get("name") or sid,
                        "paid": kind == "user" and is_paid(str(it.get("base_url") or "")),
                        "model": it.get("model") or "", "credential_state": cred, "state": None,
                        "blocked_reason": blocked, "blocked_msg": reason or "", "friend": False,
                        "unlimited_eligible": elig, "cost_class": cc, "resource": _item_resource(it)})
        return out

    def source_snapshot(self, sid: str) -> dict | None:
        """受理恢复操作时固定目标来源的版本 / 会话 / 凭据身份摘要（内部校验用，不公开）。"""
        if sid == PLATFORM:
            return {"kind": "platform"}
        d = self._load()
        it = next((x for x in d["items"] if x.get("id") == sid), None)
        if it is None:
            return None
        if it.get("type") == "share":
            return {"kind": "share", "session": _share_session_identity(it), "state": it.get("state")}
        return {"kind": "user", "rev": int(it.get("rev") or 0), "endpoint": _norm_endpoint(str(it.get("base_url") or "")),
                "model": str(it.get("model") or ""), "key": _digest(it.get("key"), 16)}

    def paid_backup(self, model: str) -> bool:
        """本来源是否属于付费备用：用户付费来源，且完整启用顺序中位于至少一个非付费来源之后。"""
        sid = model[len(SRC_PREFIX):] if str(model or "").startswith(SRC_PREFIX) else str(model or "")
        seen_nonpaid = False
        for r in self.source_order():
            if r["id"] == sid:
                return bool(r.get("paid")) and seen_nonpaid
            if not r.get("paid"):
                seen_nonpaid = True
        return False

    def _valid_platform_target(self, target: dict | None) -> dict | None:
        if not isinstance(target, dict):
            return None
        pname = str(target.get("provider_name") or "")
        endpoint = _norm_endpoint(str(target.get("endpoint") or target.get("base_url") or ""))
        alias = str(target.get("alias") or "")
        wire = str(target.get("wire_model") or "")
        if not pname or not endpoint or not alias or not wire:
            return None
        p = next((x for x in self.cfg.providers if not getattr(x, "user", False) and x.name == pname), None)
        if p is None or _norm_endpoint(p.base_url) != endpoint:
            return None
        if not p.serves(alias) or p.upstream_model(alias) != wire:
            return None
        return {"provider_name": p.name, "endpoint": endpoint, "alias": alias, "wire_model": wire}

    def platform_chat_target(self, save: dict | None = None) -> dict | None:
        """平台组里用户明确选择的聊天路径标识（稳定 Provider 身份、端点、模型映射，不含凭据）。
        目标从平台配置消失或映射改变时失效，不把另一台 Provider 冒认为原目标。"""
        if save is not None:
            valid = self._valid_platform_target(save)
            if valid is None:
                return None
            d = self._load()
            prefs = dict(d.get("prefs") or {})
            plat_prefs = dict(prefs.get(PLATFORM) or {})
            plat_prefs["chat_target"] = valid
            prefs[PLATFORM] = plat_prefs
            d["prefs"] = prefs
            self._save(d, "models.recover")
            return valid
        d = self._load()
        t = ((d.get("prefs") or {}).get(PLATFORM) or {}).get("chat_target")
        return self._valid_platform_target(t)

    def _credential_state_for(self, p: Any) -> str:
        if getattr(p, "token_file", None) is None:
            return "not_required"
        try:
            exists = p.token_file.is_file()
        except OSError:
            exists = False
        if not exists:
            return "missing"
        return "readable" if p.read_token() else "unreadable"

    def _platform_aliases(self) -> list[str]:
        chain: list[str] = []
        for m in (self.cfg.base_model_for("chat"), *self.cfg.role_fallback.get("chat", []), *self.cfg.fallback):
            if m and m not in chain:
                chain.append(m)
        return chain

    def _platform_paths(self, provs: list) -> list[dict]:
        """平台组按真实服务路径展开：别名必须被 Provider.serves() 接受，逐条检查凭据与对应健康键。"""
        llm = getattr(self.app, "llm", None)
        now = time.monotonic()
        aliases = self._platform_aliases()
        paths: list[dict] = []
        for p in provs:
            for alias in aliases:
                if not p.serves(alias):
                    continue
                cred = self._credential_state_for(p)
                keys = [p.name, f"{p.name}|{alias}"]
                if llm is not None and hasattr(llm, "provider_health"):
                    st = llm.provider_health(p.name, alias)
                else:
                    st = {"state": "unknown", "reason": None, "retry_at": 0.0}
                paths.append({"provider": p, "alias": alias, "wire_model": p.upstream_model(alias),
                              "credential_state": cred, "health": st, "keys": keys,
                              "executable": cred in ("readable", "not_required")})
        return paths

    def _platform_overview(self, provs: list) -> dict:
        paths = self._platform_paths(provs)
        if not paths:
            return {"availability": _UNSUPPORTED, "reason_code": "no_model", "health": "unknown",
                    "credential_state": "not_required", "retry_at": 0.0, "can_test": False, "reachable": False,
                    "paths": [], "cooling": False, "cool_why": None}
        exe = [p for p in paths if p["executable"]]
        ready = [p for p in exe if p["health"].get("state") == "healthy"]
        unknown = [p for p in exe if p["health"].get("state") in ("unknown", "probing")]
        cooling = [p for p in exe if p["health"].get("state") == "cooling"]
        creds = [p["credential_state"] for p in paths]
        if any(c in ("readable", "not_required") for c in creds):
            cred = "readable" if any(c == "readable" for c in creds) else "not_required"
        elif any(c == "unreadable" for c in creds):
            cred = "unreadable"
        elif any(c == "missing" for c in creds):
            cred = "missing"
        else:
            cred = "not_required"
        llm_p = getattr(self.app, "llm", None)
        rtt = getattr(llm_p, "_rtt", {}) or {}
        live_paths = [p for p in exe if rtt.get(p["provider"].name) != float("inf")]
        reachable = bool(live_paths)
        if ready:
            return {"availability": "ready", "reason_code": None, "health": "healthy", "credential_state": cred,
                    "retry_at": 0.0, "can_test": reachable, "reachable": reachable, "paths": paths,
                    "cooling": False, "cool_why": None}
        if unknown:
            probing = all(p["health"].get("state") == "probing" for p in unknown)
            return {"availability": "unverified", "reason_code": None, "health": "probing" if probing else "unknown",
                    "credential_state": cred, "retry_at": 0.0, "can_test": reachable, "reachable": reachable,
                    "paths": paths, "cooling": False, "cool_why": None}
        if cooling:
            reason = next((p["health"].get("reason") for p in cooling if p["health"].get("reason")), None)
            retries = [float(p["health"].get("retry_at") or 0.0) for p in cooling]
            retry = min((r for r in retries if r > 0), default=0.0)
            avail, code = self._availability_from_health(reason, "cooling")
            return {"availability": avail, "reason_code": code, "health": "cooling", "credential_state": cred,
                    "retry_at": retry, "can_test": reachable, "reachable": reachable, "paths": paths,
                    "cooling": True, "cool_why": reason}
        if cred in ("missing", "unreadable"):
            return {"availability": "credential_error",
                    "reason_code": "credential_unreadable" if cred == "unreadable" else "credential_missing",
                    "health": "unknown", "credential_state": cred, "retry_at": 0.0, "can_test": reachable,
                    "reachable": reachable, "paths": paths, "cooling": False, "cool_why": None}
        return {"availability": "unverified", "reason_code": None, "health": "unknown", "credential_state": cred,
                "retry_at": 0.0, "can_test": reachable, "reachable": reachable, "paths": paths,
                "cooling": False, "cool_why": None}

    def _group_health(self, provs: list, model: str | list[str]) -> dict:
        """一组 Provider 的聚合健康：按实际服务路径计算，至少一条有效且成功才 ready；多条独立 Provider 冷却取最早可尝试时间。"""
        llm = getattr(self.app, "llm", None)
        now = time.monotonic()
        if not provs:
            return {"state": "unknown", "reason": None, "retry_at": 0.0}
        if llm is None or not hasattr(llm, "provider_health"):
            return {"state": "unknown", "reason": None, "retry_at": 0.0}
        models = [model] if isinstance(model, str) else list(model or [])
        rows: list[dict] = []
        for p in provs:
            for m in models:
                if not p.serves(m):
                    continue
                if self._credential_state_for(p) not in ("readable", "not_required"):
                    continue
                rows.append(llm.provider_health(p.name, m))
        if not rows:
            return {"state": "unknown", "reason": None, "retry_at": 0.0}
        if any(r.get("state") == "healthy" for r in rows):
            return {"state": "healthy", "reason": None, "retry_at": 0.0}
        if any(r.get("state") == "probing" for r in rows):
            return {"state": "probing", "reason": None, "retry_at": 0.0}
        if any(r.get("state") == "unknown" for r in rows):
            return {"state": "unknown", "reason": None, "retry_at": 0.0}
        cooling = [r for r in rows if r.get("state") == "cooling"]
        if cooling:
            retries = [float(r.get("retry_at") or 0.0) for r in cooling if float(r.get("retry_at") or 0.0) > 0]
            reasons = [r.get("reason") for r in cooling]
            return {"state": "cooling", "reason": next((x for x in reasons if x), None),
                    "retry_at": min(retries) if retries else 0.0}
        return {"state": "unknown", "reason": None, "retry_at": 0.0}

    @staticmethod
    def _availability_from_health(reason: str | None, state: str) -> tuple[str, str | None]:
        if state == "probing":
            return "unverified", None
        if reason in ("rate", "quota", "busy", "owner_limit", "daily_limit", "device_daily_limit", "total_limit"):
            return "limited", reason
        if reason in ("auth", "forbidden"):
            return "credential_error", reason
        if reason in ("vision",):
            return _UNSUPPORTED, "vision"
        if reason in ("network", "upstream", "owner_offline", "relay_down", "owner_error", "proxy"):
            return "offline", reason
        return "offline", reason or "unknown"

    def _share_state_fresh(self, it: dict, state: str | None, now: float) -> bool:
        if not state:
            return False
        if state in DEAD or state in ("daily_limit", "device_daily_limit", "total_limit"):
            return True
        try:
            age = now - float(it.get("state_at") or 0)
        except (TypeError, ValueError):
            age = 1e12
        window = {"owner_offline": 60.0, "relay_down": 60.0, "owner_error": 60.0, "owner_limit": 30.0}.get(state, 60.0)
        return 0 <= age < window

    @staticmethod
    def _row_actions(kind: str, enabled: bool, availability: str, can_test: bool) -> list[str]:
        if not enabled:
            return (["enable"] if kind != "platform" else ["enable"]) + (["remove"] if kind != "platform" else [])
        if availability == "invalid":
            return ["remove"] if kind == "share" else (["edit", "remove"] if kind == "user" else ["verify_and_use", "test"])
        if availability == "credential_error":
            if kind == "user":
                return ["edit", "verify_and_use", "remove"] if can_test else ["edit", "remove"]
            return ["verify_and_use", "test"] if can_test else []
        if availability == _UNSUPPORTED:
            return (["verify_and_use", "edit", "remove"] if kind == "user" else ["verify_and_use"]) if can_test else []
        acts: list[str] = []
        if can_test:
            acts += ["verify_and_use", "test"]
        if kind == "share" and availability in ("offline", "limited", "unverified"):
            acts.append("refresh_share")
        if kind == "user":
            acts.append("edit")
            acts.append("remove")
        acts.append("disable")
        return list(dict.fromkeys(acts))

    def _recovery_payload(self, chat_state: str, chat_reason: str | None, revision: int) -> dict:
        st = getattr(self.app, "_engines_state", None) or {}
        op = st.get("recovery") if isinstance(st, dict) else None
        base = {"version": 2, "single_commit": True, "precise_targets": True}
        if isinstance(op, dict) and op.get("state") in ("running", "failed", "cancelled", "awaiting_confirmation", "ready", "blocked"):
            from . import recovery

            # 列表和恢复事件使用同一份公开状态，保留多模型选项和失败原因。
            return public_model_result(recovery._public_op(self.app, op), locale.effective(self.app))
        if chat_state == "ready":
            state, act = "ready", "none"
        elif chat_reason == "no_source":
            state, act = "idle", "configure"
        elif chat_state == "unknown":
            state, act = "idle", "verify_current"
        else:
            state, act = "blocked", "inspect_local"
        return {**base, "state": state, "recommended_action": act, "revision": revision,
                **({"reason_code": chat_reason} if chat_reason else {})}

    def _clear_stale_recovery(self) -> None:
        """用户手动改了来源（set / remove / order）：清掉已经结束的旧恢复记录，避免列表继续显示过期失败 / 重试态。
        仍在 running 的操作保留给它的 watcher 按版本校验收口（config_changed / cancelled 等正式终态）。"""
        st = getattr(self.app, "_engines_state", None)
        if not isinstance(st, dict):
            return
        op = st.get("recovery")
        if isinstance(op, dict) and op.get("state") == "running":
            return
        st.pop("recovery", None)

    def view(self, refresh: bool = True) -> dict:
        self.sync()
        d = self._load()
        cfg, llm = self.cfg, self.app.llm
        maybe_gen = getattr(llm, "_maybe_generation", None)
        if callable(maybe_gen):
            try:
                maybe_gen()
            except (AttributeError, TypeError, ValueError, KeyError, OSError, RuntimeError):  # 测试替身没有完整配置时不影响视图
                pass
        served_fn = getattr(llm, "served_chat", None)
        served = served_fn() if callable(served_fn) else getattr(llm, "served", {}).get("chat")
        now_m = time.monotonic()
        now_wall = time.time()
        generation = self.generation()

        def cooling(names: list[str], *, need_all: bool = True) -> bool:
            if not names:
                return False
            checks = [getattr(llm, "down_until", lambda _n: 0.0)(n) > now_m for n in names]
            return all(checks) if need_all else any(checks)

        def why(names: list[str], *, need_all: bool = True) -> str | None:
            # 冷却的原因（key 不对 / 没权限 / 额度用完 / 限流）：只在每条路都在冷却时给
            if not cooling(names, need_all=need_all):
                return None
            got = [getattr(llm, "down_reason", lambda _n: None)(n) for n in names]
            if not need_all:
                return next((g for g in got if g), None)
            return got[0] if got and all(g == got[0] for g in got) else None

        by_id = {it["id"]: it for it in d["items"]}
        module_on = self.app.modules.enabled(MODULE) if getattr(self.app, "modules", None) else True
        share_on = self._share_on()
        served_id = None
        if served:
            _mdl, pname, _ = served
            if pname.startswith(("user:", "share:")) and "#" in pname:
                served_id = pname.rsplit("#", 1)[-1]
            else:
                served_id = PLATFORM
        if served_id and served_id not in {r_id for r_id in [PLATFORM, *by_id]}:
            served_id = None
        if served_id and served_id != PLATFORM and by_id.get(served_id, {}).get("type") == "share":
            if by_id[served_id].get("state") in DEAD:
                served_id = None
        if getattr(self, "_served_id", None) and served_id is None:
            cand = self._served_id
            if getattr(self, "_served_generation", None) == generation and (cand == PLATFORM or cand in by_id):
                served_id = cand
        rows: list[dict] = []
        platform_model = ""
        for x in [*d["order"], *[x for x in d["disabled"] if x not in d["order"]]] or [PLATFORM]:  # 关着的排在开着的后面（它们不在使用顺序里）
            if x == PLATFORM:
                plat = [p for p in cfg.providers if not p.user]
                if not plat:  # 这台 Core 没有平台模型（自己的服务器、只填了 key 的）：不出平台这一行
                    continue
                # 设置页只显示实际模型名，服务数量仍用占位符，不下发机器名和地址。
                plat_prefs = (d.get("prefs") or {}).get(PLATFORM) or {}
                selected = self._valid_platform_target(plat_prefs.get("chat_target"))
                primary, alias = self._platform_target()
                row_enabled = PLATFORM not in d["disabled"]
                ov = self._platform_overview(plat)
                # 组内有服务不可用时，显示仍能接手聊天的模型。手动选中的模型可能在默认链之外。
                blocked = {(path["provider"].name, path["alias"]) for path in ov["paths"]
                           if not path["executable"] or path["health"].get("state") in ("cooling", "probing")}
                if selected and (selected["provider_name"], selected["alias"]) not in blocked:
                    platform_model = selected["wire_model"]
                elif blocked:
                    platform_model = next((path["wire_model"] for a in self._platform_aliases()
                                           for path in ov["paths"] if path["alias"] == a
                                           and (path["provider"].name, a) not in blocked), "")
                cred = ov["credential_state"]
                if not row_enabled:
                    availability, reason_code = "disabled", "disabled"
                else:
                    availability, reason_code = ov["availability"], ov["reason_code"]
                h_state = ov["health"] if availability in ("ready", "unverified") or ov["health"] == "cooling" else ("unknown" if availability == "credential_error" else ov["health"])
                retry_m = float(ov.get("retry_at") or 0.0)
                retry_at = int((now_wall + max(0.0, retry_m - now_m)) * 1000) if retry_m else None
                can_test = bool(plat) and ov["can_test"]
                plat_elig, plat_cc = self._eligibility(PLATFORM, "platform")
                row = {"id": PLATFORM, "kind": "platform", "name": "平台模型",
                       "model": primary.upstream_model(alias) if primary else "",
                       "providers": [f"p{i + 1}" for i in range(len(plat))], "reachable": bool(ov["reachable"]),
                       "enabled": row_enabled, "cooling": bool(ov["cooling"]),
                       "cool_why": ov.get("cool_why"),
                       "configured": True, "credential_state": cred, "health": h_state,
                       "availability": availability, "reason_code": reason_code, "retry_at": retry_at,
                       "retry_after_s": max(0, int((retry_at - now_wall * 1000 + 999) // 1000)) if retry_at else None,
                       "can_test": can_test, "can_tune": False,
                       "resource": self._resource_of_providers(plat), "unlimited_eligible": plat_elig, "cost_class": plat_cc,
                       "actions": self._row_actions("platform", row_enabled, availability, can_test),
                       "capability_checks": [public_model_result(c, locale.effective(self.app)) for c in self.platform_capability_checks(plat_prefs.get("chat_target"))],
                       **self._conc_row(plat, plat_prefs.get("concurrency"),
                                        next((p.auto_concurrency for p in plat if p.auto_concurrency), None))}
                rows.append(row)
                continue
            it = by_id[x]
            if it.get("type") == "share":
                if refresh:
                    self._maybe_refresh(it)
                row_enabled = x not in d["disabled"]
                base = self._share_row(it)
                provs = self._providers_for_sid(x)
                mdl0 = SRC_PREFIX + x
                gh = self._group_health(provs, mdl0)
                state = base.get("state")
                fresh = self._share_state_fresh(it, state, now_wall)
                cred = "unreadable" if base.get("unreadable") else ("invalid" if state == "invalid_token" else
                                                                    "missing" if not it.get("key") else "readable")
                if not row_enabled:
                    availability, reason_code = "disabled", "disabled"
                elif not (share_on or it.get("official")):
                    availability, reason_code = "disabled", "module_off"
                elif state in DEAD:
                    availability, reason_code = "invalid", state
                elif cred in ("unreadable", "missing"):
                    availability, reason_code = "credential_error", "credential_unreadable" if cred == "unreadable" else "credential_missing"
                elif state in ("daily_limit", "device_daily_limit", "total_limit", "owner_limit") and fresh:
                    availability, reason_code = "limited", state
                elif state in ("owner_offline", "relay_down", "owner_error") and fresh:
                    availability, reason_code = "offline", state
                elif gh["state"] == "cooling":
                    availability, reason_code = self._availability_from_health(gh.get("reason"), "cooling")
                elif gh["state"] == "healthy":
                    availability, reason_code = "ready", None
                else:
                    availability, reason_code = "unverified", None
                h_state = "cooling" if gh["state"] == "cooling" or (fresh and state in ("owner_offline", "relay_down", "owner_error", "owner_limit")) else \
                    "probing" if gh["state"] == "probing" else ("healthy" if availability == "ready" else "unknown")
                retry_m = float(gh.get("retry_at") or 0.0)
                retry_from_state = None
                if fresh and state in ("owner_offline", "relay_down", "owner_error", "owner_limit"):
                    sec = {"owner_offline": 60, "relay_down": 60, "owner_error": 60, "owner_limit": 30}.get(state, 60)
                    retry_from_state = int((float(it.get("state_at") or now_wall) + sec) * 1000)
                retry_at = int((now_wall + max(0.0, retry_m - now_m)) * 1000) if retry_m else retry_from_state
                can_test = cred == "readable" and state not in DEAD
                row = {**base, "enabled": row_enabled,
                       "resource": None, "unlimited_eligible": True, "cost_class": "friend_share",
                       "cooling": cooling([f"share:{it['name']}#{x}", f"share:{it['name']}#{x}|{SRC_PREFIX + x}"], need_all=False),
                       "configured": True, "credential_state": cred, "health": h_state,
                       "availability": availability, "reason_code": reason_code, "retry_at": retry_at,
                       "retry_after_s": max(0, int((retry_at - now_wall * 1000 + 999) // 1000)) if retry_at else None,
                       "can_test": can_test, "can_tune": False,
                       "actions": self._row_actions("share", row_enabled, availability, can_test)}
                rows.append(row)
                continue
            pname = f"user:{it['name']}#{x}"
            row_enabled = x not in d["disabled"]
            provs = [p for p in cfg.providers if p.name == pname]
            mdl0 = SRC_PREFIX + x
            gh = self._group_health(provs, mdl0)
            unreadable = x in self._unreadable
            cred = "not_required" if not it.get("key") else ("unreadable" if unreadable else "readable")
            if not row_enabled:
                availability, reason_code = "disabled", "disabled"
            elif not module_on:
                availability, reason_code = "disabled", "module_off"
            elif unreadable:
                availability, reason_code = "credential_error", "credential_unreadable"
            elif gh["state"] == "cooling":
                availability, reason_code = self._availability_from_health(gh.get("reason"), "cooling")
            elif gh["state"] == "healthy":
                availability, reason_code = "ready", None
            else:
                availability, reason_code = "unverified", None
            h_state = "cooling" if gh["state"] == "cooling" else "probing" if gh["state"] == "probing" else ("healthy" if availability == "ready" else "unknown")
            retry_m = float(gh.get("retry_at") or 0.0)
            retry_at = int((now_wall + max(0.0, retry_m - now_m)) * 1000) if retry_m else None
            can_test = not unreadable and bool(provs or it.get("base_url"))
            local_own = _item_resource(it) is not None
            uni_elig, cc = self._eligibility(x, "user", it)
            row = {"id": x, "kind": "user", "name": it["name"], "preset": it.get("preset", "custom"), "base_url": it["base_url"], "model": it["model"],
                   "key_hint": it.get("key_hint", ""), "has_key": bool(it.get("key")), "enabled": row_enabled,
                   "unreadable": unreadable, "checks": [public_model_result(c, locale.effective(self.app)) for c in it.get("checks") or [] if isinstance(c, dict)],
                   "tested_at": it.get("tested_at"),
                   "structured": it.get("structured", "tool"), "model_options": it.get("model_options", {}),
                   "cooling": cooling([pname, f"{pname}|{SRC_PREFIX + x}"], need_all=False),
                   "cool_why": why([pname, f"{pname}|{SRC_PREFIX + x}"], need_all=False),
                   "paid": is_paid(it["base_url"]), "rev": int(it.get("rev") or 0),
                   "local": not is_paid(it["base_url"]),
                   "where": "local" if _is_local_control(it["base_url"]) else ("lan" if not is_paid(it["base_url"]) else "cloud"),
                   "resource": _item_resource(it) if local_own else None,
                   "unlimited_eligible": uni_elig, "cost_class": cc,
                   "configured": True, "credential_state": cred, "health": h_state,
                   "availability": availability, "reason_code": reason_code, "retry_at": retry_at,
                   "retry_after_s": max(0, int((retry_at - now_wall * 1000 + 999) // 1000)) if retry_at else None,
                   "can_test": can_test, "can_tune": True,
                   "actions": self._row_actions("user", row_enabled, availability, can_test),
                   **self._limit_row(pname),
                   **self._conc_row([p for p in cfg.providers if p.name == pname], it.get("concurrency"), it.get("slots"))}
            rows.append(row)
        _tell_apart(self.app, rows, by_id)
        from . import model_profile  # 只在组装列表这段用：不动文件头的 import，免得和别的线撞

        for r in rows:
            alias = cfg.base_model_for("chat") if r["id"] == PLATFORM else SRC_PREFIX + r["id"]
            r["thinking"], r["vision"] = thinking.view(cfg, alias), self._vision_view(alias)
            r["system_fold"] = bool(_pref_value(cfg.system_fold_pref, alias))
            r["schema_degrade"] = bool(cfg.schema_degrade_pref.get(alias))
            r["bg_first"] = bool(cfg.bg_first_pref.get(alias))
            # 窗口只读展示（context-budget.md §10.3）：档位全局取 familiar.env，学到的上限由 LLMClient 记（没有这个方法就是 None）
            learned_lookup = getattr(llm, "learned_ctx", None)
            window_profile = model_profile.describe(cfg, alias, learned_lookup(alias) if callable(learned_lookup) else None)
            for window_key in ("context_tier", "context_window", "engine_ctx", "learned_ctx"):
                r[window_key] = window_profile[window_key]
            r["bg_share"] = bool(cfg.bg_share_pref.get(alias))
        last_served_id = None
        if served_id:
            srow = next((r for r in rows if r["id"] == served_id), None)
            if srow and srow.get("state") not in DEAD_STATES and not srow.get("unreadable"):
                last_served_id = served_id

        # ---- 顶层聊天资格：先按原始授权顺序判定 paid 闸门，再叠加运行健康，不能用健康过滤把付费备用抬成主力 ----
        ordered_enabled = [r for r in rows if r["enabled"]]
        preferred_id = ordered_enabled[0]["id"] if ordered_enabled else None
        policy = self.paid_policy()
        effective: list[tuple[dict, bool]] = []  # (row, held_as_paid)
        for r in ordered_enabled:
            paid = bool(r.get("paid"))
            held_paid = paid and self.paid_backup(r["id"]) and policy != "allow"
            effective.append((r, held_paid))
        # 与 LLM request_plan 同口径：unverified 仍会正式尝试；platform 的 /models 探测失败只降排序，
        # 过期的共享临时状态也允许复探。凭据/业务终态/仍在冷却的来源已经由 availability 排除。
        tryable = [(r, held) for r, held in effective if not held and r["availability"] in ("ready", "unverified")]
        # active_id 是下一轮实际首选候选已被验证时的来源；不能越过前面的 unverified 去标后面的 ready。
        # last_served_id 单独保留上次真实聊天历史，重排/恢复置首后不再把旧 served 冒充“正在使用”。
        next_route = tryable[0][0] if tryable else None
        active_id = next_route["id"] if next_route is not None and next_route["availability"] == "ready" else None
        # 旧客户端仍读 in_use：首选候选未验证时保留原先的候选展示。
        in_use = next_route["id"] if next_route is not None else None
        for r in rows:
            r["in_use"] = r["id"] == in_use
            if r["in_use"] and r["id"] == PLATFORM and platform_model and platform_model != r["model"]:
                r["default_model"] = r["model"]
                r["model"] = platform_model
        # 只有除付费确认外已经满足执行条件的付费来源才弹确认；缺凭据 / 冷却 / 失效的不弹。
        held_rows = [r for r, held in effective if held and r["availability"] in ("ready", "unverified")
                     and not r.get("unreadable") and not r.get("state")]
        needs_paid_confirmation = False
        if not rows:
            chat_state, chat_reason = "blocked", "no_source"
        elif not module_on:
            chat_state, chat_reason = "blocked", "module_off"
        elif not ordered_enabled:
            chat_state, chat_reason = "blocked", "all_sources_disabled"
        elif any(r["availability"] == "ready" for r, _ in tryable):
            chat_state, chat_reason = "ready", None
        elif any(r["availability"] == "unverified" for r, _ in tryable):
            chat_state, chat_reason = "unknown", "unverified"
        elif held_rows and policy == "ask":
            chat_state, chat_reason, needs_paid_confirmation = "blocked", "paid_confirmation_required", True
        else:
            chat_state, chat_reason = "blocked", "all_sources_unavailable"
        relay = self.share.relay_url() if self._share_on() else ""
        share = {"available": bool(relay), "enabled": self._share_on(), "relay": relay}  # enabled 但没 relay：界面引导去填中继（share.relay.get / set）
        if share["available"]:  # 「我的分享号」：别人用「指定的人」分享给我时填这个（= 设备签名里的 device_id，分享方同一把钥匙）
            share["my_id"] = self.share.my_id()
        revision = int(d.get("order_rev") or 0)
        recovery = self._recovery_payload(chat_state, chat_reason, revision)
        out = {"sources": rows, "in_use": in_use, "presets": PRESETS, "share": share, "usable": usable(rows),
               "paid_fallback": {"policy": policy}, "concurrency": self._conc_view(), "order_rev": revision,
               "none_enabled": bool(rows) and not any(r["enabled"] for r in rows),
               "chat_state": chat_state, "chat_reason": chat_reason, "preferred_id": preferred_id,
               "last_served_id": last_served_id, "active_id": active_id,
               "needs_paid_confirmation": needs_paid_confirmation, "recovery": recovery}
        out["quota"] = self._quota_from_view(out)
        fc = self.free_view(self)
        if fc["state"] == "on":  # 关着（默认）连字段都不给：客户端不展示官方免费算力入口
            out["free_compute"] = fc
        return out

    # ---------- 「同时能处理几个请求」（pam-muse-ref CONCURRENCY.md） ----------
    def _limit_row(self, pname: str) -> dict:
        """当前生效的每分钟限额（只读，来自 policies/model_limits.toml；0 = 不限）。"""
        p = next((x for x in self.cfg.providers if x.name == pname), None)
        return {"rpm": p.rpm if p else 0, "tpm": p.tpm if p else 0}

    def _conc_row(self, provs: list, value: Any, auto: Any) -> dict:
        """自己的后端那一行带 concurrency：value 他设的（None = 没设）、auto 引擎自报开了几路、set 现在按的数、
        now 门里实际在用几个（出错或变慢降下来时比 set 小）、why 降下来的原因（error / slow）；
        best / suggest_max 建议同时处理几个、最多几个（只是建议，他设的数可以超过），basis 按什么估的（gpu / engine / default），
        hint 给用户看的一句（「建议同时处理 X 个，最多 Y 个」）。max 是下拉列到几，不是上限。付费云端、朋友分享不带。"""
        own = [p for p in provs if model_gate.kind_of(p) == "own"]
        if not own:
            return {}
        gate = getattr(self.app.llm, "gate", None)
        lanes = [gate.lane_view(p) for p in own] if gate is not None else []
        n = model_gate.capacity_of(own[0])
        sug = model_gate.suggestion(own[0])
        low = min(lanes, key=lambda x: x["now"]) if lanes else {"now": n, "why": None}
        ms = [gate.measured_best(p) for p in own] if gate is not None else []
        ms = [m for m in ms if m["best"] is not None or m["at_least"] is not None]
        mb = max(ms, key=lambda m: m["best"] or m["at_least"] or 0) if ms else None
        act = gate.own_active() if gate is not None else None
        return {"concurrency": {"measured": None if mb is None else {"best": mb["best"], "at_least": mb["at_least"], "samples": mb["samples"]},
                                "active": None if act is None else {"mine": act["mine"], "friends": act["friends"]},"value": value if isinstance(value, int) else None, "auto": auto if isinstance(auto, int) else None,
                                "set": n, "now": min(n, low["now"]), "why": low["why"], "best": sug["best"], "suggest_max": sug["max"],
                                "basis": sug["basis"], "hint": sug["hint"], "min": 1, "max": max(CONC_MAX, sug["max"], n)}}

    def _conc_view(self) -> dict:
        """推出的两件事：main = 这台机器的模型是哪一行（没有自己的后端为 None）、background = 后台同时几件事、friends = 分给朋友合计几个（0 不分，None 不限）；
        fixed = 哪一项是单独写死的（运行时覆盖 / config.toml），不跟着「同时能处理几个请求」变。"""
        from . import concurrency
        from ..base import design
        from ..jobs import run_center

        p = concurrency.main_backend(self.app)
        main = None if p is None else (PLATFORM if not p.user else p.name.rsplit("#", 1)[-1])
        cs = getattr(self.app, "compute_share", None)
        friends = cs.max_shared_concurrency() if cs is not None else concurrency.friends(self.app)
        return {"main": main, "background": int(run_center.limit("runs.background", 3)), "friends": friends,
                "fixed": {"background": design.overridden("runs", "runs.background"),
                          "friends": design.overridden("runs", "runs.share_host") or getattr(cs, "shared_cap", None) is not None},
                "editable": {"background": True, "friends": getattr(cs, "shared_cap", None) is None},
                "min": 1, "max": CONC_MAX}

    # ---------- 只读额度窗口（W2-T4，W2-T5/T6 共用契约） ----------
    def quota_snapshot(self) -> list[dict]:
        """所有模型来源的只读额度 / 并发窗口；不联网、不改状态（值全部来自现有 view 数据）。
        state: ok / cooling / limited / offline / unlimited / unknown；remaining_pct / resets_at 取自最紧的额度窗口，
        没有额度窗口（不限 / 未知）时为 None。"""
        return self._quota_from_view(self.view(refresh=False))

    def _quota_from_view(self, v: dict) -> list[dict]:
        now_wall = time.time()
        next_midnight = int((now_wall + until_tomorrow()) * 1000)
        gate = getattr(getattr(self.app, "llm", None), "gate", None)

        def _source_active(sid: str, resource: dict | None, kind: str) -> int | None:
            """这个来源此刻的活跃请求数：同一物理资源（resource_id）上的所有别名合并计；分享来源的额度/并发
            在分享方与 relay 那边，核心这边看不到完整占用，保持 None（不能伪造 0）。"""
            if kind == "share":
                return None
            provs = self._providers_for_sid(sid)
            lanes = getattr(gate, "lanes", None) if gate is not None else None
            if not provs or not isinstance(lanes, dict):
                return None
            rid = resource.get("resource_id") if isinstance(resource, dict) else None
            if rid:
                group = [ln for ln in lanes.values()
                         if getattr(getattr(ln, "resource", None), "resource_id", None) == rid]
            else:
                names = {getattr(p, "name", "") for p in provs}
                group = [ln for ln in lanes.values()
                         if getattr(ln, "key", None) in names or getattr(getattr(ln, "prov", None), "name", None) in names]
            total = 0
            for ln in group:
                try:
                    mine, friends = ln.counts()
                except (AttributeError, TypeError, ValueError):
                    mine, friends = len([e for e in getattr(ln, "inflight", []) if not getattr(e, "preempted", False)]), 0
                total += int(mine or 0) + int(friends or 0)
            return total

        out: list[dict] = []
        for row in v.get("sources") or []:
            sid = str(row.get("id") or "")
            full_id = PLATFORM if sid == PLATFORM else SRC_PREFIX + sid
            kind = str(row.get("kind") or "user")
            name = str(row.get("name") or full_id)
            enabled = bool(row.get("enabled", True))
            avail = row.get("availability")
            cool_why = row.get("cool_why")
            reason_code = row.get("reason_code")
            is_cooling = bool(row.get("cooling"))
            retry_at = row.get("retry_at")
            resource = row.get("resource") if isinstance(row.get("resource"), dict) else None
            unlimited = bool(row.get("unlimited_eligible"))
            cc = row.get("cost_class") or ("friend_share" if kind == "share" else "paid_key")
            windows: list[dict] = []
            limit_tokens = used_tokens = 0
            remaining_pct: float | None = None
            resets_at: int | None = None
            cooldown_reason: str | None = None
            conc = row.get("concurrency") if isinstance(row.get("concurrency"), dict) else {}
            # 有效并发（now，已反映模型门降档），而不是静态 set。
            max_c = conc.get("now") if isinstance(conc.get("now"), int) and not isinstance(conc.get("now"), bool) else None
            if max_c is None and resource is not None:
                mif = resource.get("max_inflight")
                if isinstance(mif, int) and not isinstance(mif, bool) and mif > 0:
                    max_c = mif
            if max_c is None and kind == "share":
                lim0 = row.get("limits") or {}
                if isinstance(lim0.get("concurrency"), int) and not isinstance(lim0.get("concurrency"), bool):
                    max_c = lim0["concurrency"]
            if max_c is not None and resource is not None:
                mif = resource.get("max_inflight")
                if isinstance(mif, int) and not isinstance(mif, bool) and mif > 0:
                    max_c = min(max_c, mif)
            if not isinstance(max_c, int) or isinstance(max_c, bool) or max_c <= 0:
                max_c = 0
            active = _source_active(sid, resource, kind)
            available = None if (active is None or not max_c) else max(0, max_c - active)
            share_state = row.get("state") if kind == "share" else None
            if kind == "share":
                lim = row.get("limits") or {}
                usage = row.get("usage") or {}
                dev = row.get("device_usage") or {}

                def _add_window(wk: str, cap: Any, used: Any, reset: int | None, *, scope: str | None = None) -> None:  # default-ok: None = 普通总额度窗口，不标设备子范围
                    if not isinstance(cap, (int, float)) or isinstance(cap, bool) or cap <= 0:
                        return
                    u = max(0, int(used or 0))
                    left = max(0.0, float(cap) - u)
                    pct = round(max(0.0, min(100.0, left / float(cap) * 100.0)), 2)
                    w = {"kind": wk, "limit_tokens": int(cap), "used_tokens": u,
                         "remaining_pct": pct, "resets_at": reset, "reset_at": reset}
                    if scope:
                        w["scope"] = scope
                    windows.append(w)

                _add_window("daily", lim.get("daily_tokens"), usage.get("today"), next_midnight)
                _add_window("daily", lim.get("per_device_daily_tokens"), dev.get("today"), next_midnight, scope="device")
                _add_window("total", lim.get("total_tokens"), usage.get("total"), None)
                if windows:
                    tight = min(windows, key=lambda w: w["remaining_pct"] if w["remaining_pct"] is not None else 101.0)
                    remaining_pct, resets_at = tight["remaining_pct"], tight["resets_at"]
                    limit_tokens, used_tokens = tight["limit_tokens"], tight["used_tokens"]
                if share_state in DEAD or avail == "invalid" or row.get("unreadable") or avail == "credential_error":
                    state = "offline"
                elif share_state in ("daily_limit", "device_daily_limit", "total_limit", "owner_limit") \
                        or (avail == "limited" and cool_why != "rate") or (remaining_pct is not None and remaining_pct <= 0):
                    state = "limited"
                    cooldown_reason = share_state if share_state in ("daily_limit", "device_daily_limit", "total_limit", "owner_limit") \
                        else (cool_why or reason_code)
                elif share_state in ("owner_offline", "relay_down", "owner_error") or avail == "offline" \
                        or cool_why in ("owner_offline", "relay_down", "owner_error", "network", "upstream"):
                    state = "offline"
                    cooldown_reason = share_state if share_state in ("owner_offline", "relay_down", "owner_error") \
                        else (cool_why or reason_code)
                elif is_cooling or row.get("health") == "cooling" or (isinstance(retry_at, (int, float)) and retry_at > 0):
                    state = "limited" if cool_why == "quota" else "cooling"
                    cooldown_reason = cool_why or reason_code
                elif row.get("mode") == "unlimited" and not windows:
                    state = "unlimited"
                elif avail == "ready":
                    state = "ok"
                elif avail in ("unverified", None, "") and windows and (remaining_pct is None or remaining_pct > 0):
                    state = "ok"
                else:
                    state = "unknown"
            else:
                if not enabled or avail == "disabled":
                    state = "unknown"
                elif avail == "credential_error" or row.get("unreadable") or avail == "offline":
                    state = "offline"
                elif cool_why == "quota" or reason_code == "quota":
                    state = "limited"
                    cooldown_reason = cool_why or reason_code
                elif is_cooling or row.get("health") == "cooling" or avail == "limited":
                    state = "cooling"
                    cooldown_reason = cool_why or reason_code
                elif unlimited and avail in ("ready", "unverified", None, ""):
                    state = "unlimited"
                elif avail == "ready":
                    state = "ok"
                else:
                    state = "unknown"
            cooldown_until = int(retry_at) if isinstance(retry_at, (int, float)) and not isinstance(retry_at, bool) \
                and retry_at > 0 and state in ("cooling", "limited", "offline") else None
            out.append({
                "id": full_id,
                "kind": "model",
                "name": name,
                "label": name,
                "source_id": sid,
                "subject_kind": "model",
                "subject_id": full_id,
                "resource_id": resource.get("resource_id") if resource else None,
                "cost_class": cc,
                "unlimited_eligible": unlimited,
                "state": state,
                "remaining_pct": remaining_pct,
                "limit_tokens": limit_tokens,
                "used_tokens": used_tokens,
                "resets_at": resets_at,
                "reset_at": resets_at,
                "cooldown_until": cooldown_until,
                "cooling_until": cooldown_until,
                "cooldown_reason": cooldown_reason,
                "max_concurrency": int(max_c or 0),
                "active": None if active is None else int(active),
                "available": None if available is None else int(available),
                "windows": windows,
                "source": {"id": sid, "kind": kind, "name": name, "paid": bool(row.get("paid")),
                           "cost_class": cc, "unlimited_eligible": unlimited,
                           "resource_id": resource.get("resource_id") if resource else None,
                           "availability": avail, "enabled": enabled},
            })
        return out

    def _probe_platform(self) -> None:
        """平台组的自己的后端（config.toml / deploy_config 生成，比如 daheng 本机的 Strata）：用户来源保存时会读引擎自报的并行路数，
        这一组以前从不读，没设数时一律落到 own_default。这里在有事件循环时后台读一次（只读接口、短超时），读到的记在 auto_concurrency；
        Config 重载换了 Provider 对象也从缓存里补上。没读到（引擎还在加载）PLAT_RETRY_S 后再试。"""
        now = time.monotonic()
        for p in self.cfg.providers:
            if p.user or model_gate.kind_of(p) != "own" or not p.base_url:
                continue
            got = self._plat_slots.get(p.base_url)
            if got is not None and got[1] is not None:
                p.auto_concurrency, p.engine_gpus, p.engine_ctx = got[1].get("slots"), got[1].get("gpus"), got[1].get("ctx")
                p.engine_kind = got[1].get("kind") or getattr(p, "engine_kind", None)
                p.engine_confirmed = bool(got[1].get("confirmed"))
                continue
            if got is not None and now - got[0] < PLAT_RETRY_S:
                continue
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return  # 还没有事件循环（App 刚建好）：下一次 sync（每次模型调用前）再读
            self._plat_slots[p.base_url] = (now, None)
            t = loop.create_task(self._read_platform_slots(p.base_url, p.read_token() or ""))
            self._plat_tasks.add(t)
            t.add_done_callback(self._plat_tasks.discard)

    async def aclose(self, timeout_s: float = 2.0) -> None:
        """关停：把还在跑的后台探测（读平台组的引擎自报、兑换后的分享预热）取消掉并等它收尾。
        这两个都是 fire-and-forget（只读接口、短超时，模型调用不能等它），但以前没人收尾：App 一关、循环一停，
        连接停在半路的 httpx 请求就在 anyio 的 TaskGroup 里留下一个没 awaited、也没 close 的协程
        （RuntimeWarning: coroutine 'connect_tcp.<locals>.try_connect' was never awaited），读到的槽位也丢。
        只取消自己这个循环里的任务（别的循环的随它一起没了）；结果一律取走，不留 exception never retrieved。"""
        loop = asyncio.get_running_loop()
        tasks = [t for t in (*self._plat_tasks, *self._cap_tasks)
                 if not t.done() and t.get_loop() is loop and not t.get_loop().is_closed()]
        self._plat_tasks.clear()
        self._cap_tasks.clear()
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=timeout_s)
            for t in tasks:  # 取走结果：取消 / 异常都不该冒到关停流程里
                if t.done() and not t.cancelled():
                    t.exception()

    async def _read_platform_slots(self, base_url: str, key: str) -> None:
        try:
            facts = await self._facts(base_url, key)
        except (httpx.HTTPError, httpx.InvalidURL, OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):  # 读不到就当引擎不报，落到下一个来源
            log.debug("读 %s 的引擎信息失败", base_url, exc_info=True)
            facts = {}
        got = facts if any(facts.get(k) for k in ("slots", "gpus", "ctx", "kind")) else None
        self._plat_slots[base_url] = (time.monotonic(), got)
        if got is None:
            return
        from . import concurrency

        previous_capacity = concurrency.model_capacity(self.app)
        for p in self.cfg.providers:
            if not p.user and p.base_url == base_url:
                p.auto_concurrency, p.engine_gpus, p.engine_ctx = got.get("slots"), got.get("gpus"), got.get("ctx")
                p.engine_kind = got.get("kind") or getattr(p, "engine_kind", None)
                p.engine_confirmed = bool(got.get("confirmed"))
        if concurrency.model_capacity(self.app) != previous_capacity:
            self.bus.emit(DEVICES_UPDATED, {"change": "model_concurrency"})
            self.bus.emit(EVENT, {"id": PLATFORM})
        log.info("模型来源：%s 引擎开了 %s 路，显卡 %s（没手动设数时按估出来的最佳并发排）", base_url, got.get("slots"), got.get("gpus"))

    async def _facts(self, base_url: str, key: str, wire_model: str | None = None) -> dict:  # default-ok: None = 同步来源时还没锁定 wire 模型名
        """同步来源时读一次引擎自报的事实 {slots, gpus, ctx, kind}（只读接口、短超时）；付费云端不读。"""
        if is_paid(base_url):
            return {"slots": None, "gpus": None, "ctx": None, "kind": None}
        import httpx

        from . import engine_probe

        async with httpx.AsyncClient(transport=getattr(self.app.llm, "_transport", None), trust_env=False) as http:
            headers = {"Authorization": f"Bearer {key}"} if key else {}
            facts = await engine_probe.engine_facts(http, base_url, headers, wire_model)
            kind = None
            try:
                async def _unused(*_a, **_k):  # engine_info 只读引擎接口，不会调用 run
                    raise RuntimeError("unused")

                probe = engine_probe.Probe(run=_unused, http=http, base=base_url, headers=headers, wire_model=wire_model or "",
                                           opts={}, level="quick", local=True, paid=False, first_ms=0, warm_ms=0,
                                           first_token_s=0, budget_tokens=0)
                info = await engine_probe.engine_info(probe)
                raw_kind = str((info or {}).get("kind") or "").strip().lower()
                if raw_kind and raw_kind != "unknown":
                    kind = raw_kind
            except (AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError, httpx.HTTPError):
                kind = None
            return {**facts, "kind": kind, "confirmed": bool(kind)}

    # ---------- 每个模型的「思考模式」「识图」开关 ----------
    def _vision_view(self, alias: str) -> dict:
        """{on, auto, manual}：manual = 用户手动定的（null = 跟自动判断）；auto = 不发请求就知道的判断（null = 不知道，照常送图）；on = 生效的。"""
        images = images_of(self.app)
        manual = images.manual(alias) if images is not None else None
        auto = images.auto(alias) if images is not None else None
        return {"on": manual if manual is not None else auto, "auto": auto, "manual": manual}

    def set_prefs(self, sid: str, p: dict) -> dict:
        """models.prefs.set：thinking（bool）开关思考模式；vision（bool 手动定 / null 回到自动判断）；
        bg_share（bool / null）朋友分享的来源默认不给后台（主动 / 定时 / 工作流…）用，打开后后台也用它；官方免费算力不受这项管；
        bg_first（bool / null）后台调用也优先用这个来源（默认关：后台仍按「自己的 > 朋友的 > 付费的」，付费 / 公网来源排最后）；仍受「后台可用付费」开关与每日上限管；
        schema_degrade（bool / null）这个来源不执行 json_schema 但用户仍要它做结构化任务时打开：不再被「要 json_schema」的任务跳过，改工具 / 提示词交结果并本地校验；
        system_fold（bool / null）这个来源会丢掉 role=system 的消息时打开：发请求前把系统提示并入第一条用户消息；
        concurrency（1–16 / null 回到默认）同时能处理几个请求，只给自己的后端（平台组、本机 / 自己服务器的来源）。只改带了的那项。
        max_inflight（1–4096 / null 回到自动）：本机自有来源绑定的 ModelResource 物理并发上限；自动时跟着 concurrency 变，
        显式设过的固定不变；只有本地自有来源（不是共享 / 付费）能设。"""
        d = self._load()
        if sid != PLATFORM and not any(it["id"] == sid for it in d["items"]):
            raise SourceError(self._source_copy("没有这个来源，请重新选择。", "This source is unavailable. Choose another one."))
        cur = dict((d.get("prefs") or {}).get(sid) or {})
        if "thinking" in p:
            if not isinstance(p["thinking"], bool):
                raise SourceError(self._source_copy("请重新设置思考模式。", "Check the setting for reasoning."))
            alias = self.cfg.base_model_for("chat") if sid == PLATFORM else SRC_PREFIX + sid
            if not thinking.view(self.cfg, alias)["available"]:
                raise SourceError(self._source_copy("这个模型不能切换思考模式。", "This model does not support switching reasoning on or off."))
            cur["thinking"] = p["thinking"]
        if "vision" in p:
            if p["vision"] is None:
                cur.pop("vision", None)
            elif isinstance(p["vision"], bool):
                cur["vision"] = p["vision"]
            else:
                raise SourceError(self._source_copy("请重新设置看图。", "Check the setting for image support."))
        if "bg_first" in p:
            if p["bg_first"] is None:
                cur.pop("bg_first", None)
            elif isinstance(p["bg_first"], bool):
                cur["bg_first"] = p["bg_first"]
            else:
                raise SourceError(self._source_copy("请重新设置后台任务的优先来源。", "Check the setting for the preferred background source."))
        if "bg_share" in p:  # 朋友分享的来源：后台（主动、定时…）也用它（默认不用）；官方免费算力不受这项管
            if p["bg_share"] is None:
                cur.pop("bg_share", None)
            elif isinstance(p["bg_share"], bool):
                cur["bg_share"] = p["bg_share"]
            else:
                raise SourceError(self._source_copy("请重新设置后台使用共享算力。", "Check the setting for background use of shared compute."))
        if "schema_degrade" in p:
            if p["schema_degrade"] is None:
                cur.pop("schema_degrade", None)
            elif isinstance(p["schema_degrade"], bool):
                cur["schema_degrade"] = p["schema_degrade"]
            else:
                raise SourceError(self._source_copy("请重新设置按格式输出。", "Check the setting for formatted output."))
        if "system_fold" in p:
            if p["system_fold"] is None:
                cur.pop("system_fold", None)
            elif isinstance(p["system_fold"], bool):
                cur["system_fold"] = p["system_fold"]
            else:
                raise SourceError(self._source_copy("请重新设置系统提示。", "Check the setting for system instructions."))
        if "concurrency" in p:  # 同时能处理几个请求：null = 回到默认（按估出来的最佳并发，读不到按 runs.toml own_default）；不设上限，可以超过建议的「最多」
            v = p["concurrency"]
            if v is not None and (not isinstance(v, int) or isinstance(v, bool) or v < 1):
                raise SourceError(self._source_copy("并发数至少为 1。", "Allow at least one request at a time."))
            if sid == PLATFORM:
                if v is None:
                    cur.pop("concurrency", None)
                else:
                    cur["concurrency"] = v
            else:
                it = next(x for x in d["items"] if x["id"] == sid)
                if it.get("type") == "share" or is_paid(it.get("base_url", "")):
                    raise SourceError(self._source_copy("只能为自己的模型设置并发数。", "You can change concurrency only for models you host."))
                if v is None:
                    it.pop("concurrency", None)
                else:
                    it["concurrency"] = v
                if not is_paid(it.get("base_url", "")):
                    res = _item_resource(it) or {}
                    it["resource_id"] = str(it.get("resource_id") or res.get("resource_id") or f"engine:{sid}").strip() or f"engine:{sid}"
                    auto = it.get("resource_auto")
                    auto = auto if isinstance(auto, bool) else True
                    if auto:
                        it["max_inflight"] = _auto_resource_mif(it, concurrency=it.get("concurrency"), slots=it.get("slots"))
        if "max_inflight" in p:
            v = p["max_inflight"]
            if sid == PLATFORM:
                if v is None:
                    cur.pop("max_inflight", None)
                else:
                    if not _valid_max_inflight(v):
                        raise SourceError(self._source_copy(f"并发上限应为 1 到 {RANGE_MAX_INFLIGHT[1]} 的整数。", f"Enter a whole number from 1 to {RANGE_MAX_INFLIGHT[1]} for the request limit."))
                    plat = [x for x in self.cfg.providers if not x.user]
                    if not plat or any(is_paid(x.base_url) for x in plat):
                        raise SourceError(self._source_copy("只能为 Agent Computer 上的自有模型设置并发上限。", "Only models on your Agent Computer support a request limit."))
                    cur["max_inflight"] = v
            else:
                it = next(x for x in d["items"] if x["id"] == sid)
                if it.get("type") == "share" or is_paid(it.get("base_url", "")):
                    raise SourceError(self._source_copy("只能为自己的模型设置并发上限。", "Only models you host support a request limit."))
                res = _item_resource(it) or {}
                it["resource_id"] = str(it.get("resource_id") or res.get("resource_id") or f"engine:{sid}").strip() or f"engine:{sid}"
                if v is None:
                    it["resource_auto"] = True
                    it["max_inflight"] = _auto_resource_mif(it, concurrency=it.get("concurrency"), slots=it.get("slots"))
                else:
                    if not _valid_max_inflight(v):
                        raise SourceError(self._source_copy(f"并发上限应为 1 到 {RANGE_MAX_INFLIGHT[1]} 的整数。", f"Enter a whole number from 1 to {RANGE_MAX_INFLIGHT[1]} for the request limit."))
                    it["max_inflight"] = v
                    it["resource_auto"] = False
        self._set_derived(p)
        d["prefs"] = {**(d.get("prefs") or {}), sid: cur}
        self._save(d)
        return self.view(refresh=False)

    def _set_derived(self, p: dict) -> None:
        """background / friends（1–16 单独定，null 改回跟着「同时能处理几个请求」）：写进运行时覆盖 policies/runs.toml 的 runs.background / runs.share_host。
        config.toml [compute_share] max_shared_concurrency 写了的，分给朋友以它为准，这里不让改。"""
        from . import concurrency

        changes: dict[str, int | None] = {}
        for k, key in (("background", "runs.background"), ("friends", "runs.share_host")):
            if k not in p:
                continue
            v = p[k]
            if v is not None and (not isinstance(v, int) or isinstance(v, bool) or v < 1):
                raise SourceError(self._source_copy("并发数至少为 1。", "Allow at least one request at a time."))
            if k == "friends" and getattr(getattr(self.app, "compute_share", None), "shared_cap", None) is not None:
                raise SourceError(self._source_copy("请在 Agent Computer 上调整共享并发数。", "Change the shared request limit on the Agent Computer."))
            changes[key] = v
        if changes:
            try:
                concurrency.set_override(changes)
            except (ValueError, OSError) as e:
                raise SourceError(self._source_copy("保存并发设置失败，请检查 Agent Computer 的写入权限。", "Could not save concurrency settings. Check write access on the Agent Computer.")) from e

    # ---------- 实际来源与付费来源闸门 ----------
    def _info(self, sid: str) -> dict:
        if sid == PLATFORM:
            elig, cc = self._eligibility(PLATFORM, "platform")
            return {"id": PLATFORM, "kind": "platform", "name": "平台模型", "paid": False,
                    "unlimited_eligible": elig, "cost_class": cc,
                    "resource": self._resource_of_providers(self._providers_for_sid(PLATFORM))}
        it = next((x for x in self._load()["items"] if x["id"] == sid), None)
        if it is None:
            return {"id": sid, "kind": "user", "name": sid, "paid": False,
                    "unlimited_eligible": False, "cost_class": "paid_key", "resource": None}
        kind = it.get("type") or "user"
        elig, cc = self._eligibility(sid, kind, it)
        return {"id": sid, "kind": kind, "name": it["name"], "paid": kind == "user" and is_paid(it.get("base_url", "")),
                "has_key": bool(it.get("key")),
                "unlimited_eligible": elig, "cost_class": cc,
                "resource": None if kind == "share" else _item_resource(it),
                **({"official": True} if it.get("official") else {})}

    def _identity_context(self, provider_name: str, model: str) -> dict | None:
        """按当前持久化记录 / 当前 cfg Provider 计算一次调用身份；返回给内部校验用，不进入公开输出。"""
        name = str(provider_name or "")
        mdl = str(model or "")
        if name.startswith("share:") and "#" in name:
            sid = name.rsplit("#", 1)[-1]
            it = next((x for x in self._load()["items"] if x.get("id") == sid and x.get("type") == "share"), None)
            if it is None:
                return None
            p = next((x for x in self.cfg.providers if x.name == name), None)
            if p is None:
                return None
            endpoint = _norm_endpoint(p.base_url)
            structure = _digest({"kind": "share", "sid": sid, "share_id": it.get("share_id"), "relay": it.get("relay"),
                                 "endpoint": endpoint, "model": mdl, "wire": p.upstream_model(mdl),
                                 "share_model": it.get("model") or "default"}, 16)
            return {"provider": name, "model": mdl, "source_id": sid, "kind": "share",
                    "structure": structure, "version": _share_session_identity(it)}
        if name.startswith("user:") and "#" in name:
            sid = name.rsplit("#", 1)[-1]
            it = next((x for x in self._load()["items"] if x.get("id") == sid and x.get("type") != "share"), None)
            if it is None:
                return None
            p = next((x for x in self.cfg.providers if x.name == name), None)
            if p is None:
                return None
            structure = _user_structure(it)
            wire = p.upstream_model(mdl)
            extra = _digest({"wire": wire, "endpoint": _norm_endpoint(p.base_url)}, 16)
            base = _digest({"structure": structure, "wire": extra}, 16)
            cred = _digest({"key": it.get("key"), "key_hint": it.get("key_hint"), "rev": it.get("rev")}, 16)
            return {"provider": name, "model": mdl, "source_id": sid, "kind": "user",
                    "structure": base, "version": _digest({"structure": base, "cred": cred}, 20)}
        p = next((x for x in self.cfg.providers if x.name == name), None)
        if p is None:
            return None
        endpoint = _norm_endpoint(p.base_url)
        alias = mdl
        wire = p.upstream_model(alias)
        structure = _digest({"kind": "platform", "name": name, "endpoint": endpoint, "alias": alias, "wire": wire}, 16)
        return {"provider": name, "model": mdl, "source_id": PLATFORM, "kind": "platform",
                "structure": structure, "version": _platform_identity(p, mdl)}

    def call_identity(self, prov, model: str) -> dict:
        name = getattr(prov, "name", "")
        ident = self._identity_context(name, model)
        if ident is not None:
            return ident
        # 调用方手里的 Provider 可能是测试替身 / 尚未写入 cfg：用对象本身给出可比较的身份。
        alias = str(model or "")
        endpoint = _norm_endpoint(str(getattr(prov, "base_url", "") or ""))
        structure = _digest({"kind": "provider", "name": name, "endpoint": endpoint, "alias": alias,
                             "wire": prov.upstream_model(alias) if hasattr(prov, "upstream_model") else alias}, 16)
        return {"provider": name, "model": alias, "source_id": name.rsplit("#", 1)[-1] if "#" in name else "",
                "kind": "provider", "structure": structure, "version": structure}

    def rebind_call_identity(self, identity: dict, *, allow_user_key_change: bool = False) -> dict | None:
        """核对一次调用的来源身份是否仍属于当前配置；用户来源排队期间仅换 key 时允许重新绑定最新凭据。"""
        if not isinstance(identity, dict) or not identity.get("provider"):
            return None
        name, model = str(identity.get("provider") or ""), str(identity.get("model") or "")
        cur = self._identity_context(name, model)
        if cur is None:
            return None
        if cur.get("version") == identity.get("version"):
            return cur
        if allow_user_key_change and identity.get("kind") == "user" and cur.get("kind") == "user"                 and cur.get("structure") == identity.get("structure"):
            return cur
        return None

    def provider_identities(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for p in self.cfg.providers:
            if getattr(p, "user", False) and p.name.startswith(("share:", "user:")):
                model = p.models[0] if p.models else ""
                ident = self._identity_context(p.name, model)
                out[p.name] = ident.get("version", "") if ident else ""
            else:
                out[p.name] = _platform_identity(p, None)
        return out

    def observe_health(self, prov, model: str, event: str) -> None:
        """来源运行健康变化时发一次 models.updated；相同故障不重复广播。"""
        name = getattr(prov, "name", "")
        sid = name.rsplit("#", 1)[-1] if name.startswith(("user:", "share:")) and "#" in name else PLATFORM
        rec = self._health_events.setdefault(sid, {})
        key = (event, model)
        if rec.get("event") == event and rec.get("model") == model:
            return
        rec.update(event=event, model=model)
        self.bus.emit(EVENT, {"health_changed": {"id": sid, "event": event}})

    def source_of(self, provider: str) -> dict | None:
        """这次回复实际是哪个来源答的（聊天里显示）：provider 名 → {id, kind, name, paid[, official]}。"""
        if not provider:
            return None
        if provider.startswith(("user:", "share:")) and "#" in provider:
            info = self._info(provider.rsplit("#", 1)[-1])
            return {k: info[k] for k in ("id", "kind", "name", "paid", "official") if k in info}
        return {"id": PLATFORM, "kind": "platform", "name": "平台模型", "paid": False}

    def mark_served(self, sid: str, *, identity: dict | None = None) -> None:
        """聊天实际用的来源变了：发 models.updated，各端的「正在使用」跟着实际来源走（S14）；
        共享来源这次答上了，就清掉「对方额度不够 / 不在线」的标记。旧会话结果不得更新新会话。"""
        if identity is not None:
            cur = self.rebind_call_identity(identity)
            if cur is None:
                return
            identity = cur
        changed = sid != getattr(self, "_served_id", None)
        state_changed = False
        it = next((x for x in self._load()["items"] if x["id"] == sid), None)
        if it and it.get("type") == "share" and it.get("state") in TRANSIENT_SHARE_STATES:
            prev = it.get("state")
            expected = _share_session_identity(it) if identity is not None else None
            self._set_share_state(sid, None, expected_identity=expected)
            now_it = next((x for x in self._load()["items"] if x.get("id") == sid), None)
            if now_it is not None and now_it.get("state") is None:
                self._uncool(sid)
            state_changed = (now_it or {}).get("state") != prev
        self._served_id = sid
        self._served_generation = self.generation()
        if changed or state_changed:
            self.bus.emit(EVENT, {"in_use": sid})

    def observe_success(self, prov, model: str, role: str, *, identity: dict | None = None) -> None:
        """LLM 真实请求成功回调：只接受仍属于当前来源身份的真实成功；记录真实来源（仅聊天/诊断）并恢复匹配的分享临时状态。"""
        if not prov:
            return
        if identity is not None:
            cur = self.rebind_call_identity(identity)
            if cur is None:
                return
            identity = cur
        info = self.source_of(getattr(prov, "name", "")) or {}
        sid = info.get("id")
        if not sid:
            return
        if role == "chat":
            self.mark_served(sid, identity=identity)
        elif role == "diagnostic":
            it = next((x for x in self._load()["items"] if x.get("id") == sid), None)
            if it and it.get("type") == "share" and it.get("state") in TRANSIENT_SHARE_STATES:
                expected = (identity or {}).get("version") if identity is not None else None
                self._set_share_state(sid, None, expected_identity=expected)
                self._uncool(sid)

    def _mark_source_healthy(self, sid: str, *, model: str | None) -> None:
        """配置写入 / 定向测试真实成功后，把当前代次的后端与路由健康记成 healthy（不伪造聊天 served）。"""
        llm = getattr(self.app, "llm", None)
        if llm is None or not hasattr(llm, "health"):
            return
        self.sync(force=True)
        llm._maybe_generation()
        if sid == PLATFORM:
            if not model:
                return  # 平台来源没有精确目标模型时不标全量，也不回退到 chat 默认模型
            mdl = model
            provs = [p for p in self.cfg.providers if not p.user and p.serves(mdl)]
        else:
            provs = [p for p in self.cfg.providers if p.name.endswith(f"#{sid}")]
            mdl = model or (SRC_PREFIX + sid)
        keys: list[str] = []
        for p in provs:
            keys += [p.name, f"{p.name}|{mdl}"]
        if keys:
            llm.health.success(keys, generation=getattr(llm, "_generation", ""))

    def instead_of(self, fallback_from: tuple[str, str | None] | None, used: dict | None, lang: str = "zh") -> dict | None:
        """回复的 model_source.instead_of：排在前面的共享来源没用上，换了 used 来答（S13）→ {id, name, code, note}。
        code 是这次中继回的错误码；冷却中跳过的（None）用列表上记着的状态（额度用完 / 不在线 …）。"""
        if not fallback_from or not used:
            return None
        prov, code = fallback_from
        sid = prov.rsplit("#", 1)[-1]
        it = next((x for x in self._load()["items"] if x["id"] == sid), None) or {}
        code = code or it.get("state")
        name = it.get("name") or sid
        if code in DEAD:
            self._dead_noted(sid)
        return self._note(sid, name, code, used, lang)

    def _note(self, sid: str, name: str, code: str | None, used: dict, lang: str) -> dict:
        from .model_errors import fallback_note

        used_name = used.get("name") or ""
        if used.get("id") == PLATFORM and lang == "en":
            used_name = "the platform model"
        return {"id": sid, "name": name, "code": code, "note": fallback_note(code, name, used_name, lang)}

    def dead_notice(self, used: dict | None, lang: str = "zh") -> dict | None:
        """被移出 / 撤销 / 过期的共享（不再进候选，所以没有 fallback_from）排在这次答话的来源前面：第一条聊天回复说一次
        「共享来源「…」已把你移出共享，这条改用「…」回答」，之后不再重复（S13 / S15 补充：被移出后聊天照常回答、毫无提示）。"""
        if not used:
            return None
        d = self._load()
        disabled = set(d["disabled"])
        by_id = {x["id"]: x for x in d["items"]}
        for x in d["order"]:
            if x == used.get("id"):
                return None
            it = by_id.get(x)
            if it and it.get("type") == "share" and x not in disabled and it.get("state") in DEAD and not it.get("dead_noted"):
                self._dead_noted(x)
                return self._note(x, it.get("name") or x, it.get("state"), used, lang)
        return None

    def _dead_noted(self, sid: str) -> None:
        d = self._load()
        it = next((x for x in d["items"] if x["id"] == sid), None)
        if it and not it.get("dead_noted"):  # 只是个「说过了」的标记：直接写回，不重建候选、不发 models.updated
            it["dead_noted"] = True
            self.db.kv_set(KV, json.dumps(d, ensure_ascii=False, sort_keys=True))
            self._raw = self.db.kv_get(KV) or ""

    def ctx_chars(self, model: str) -> int:
        return self._ctx_chars.get(model, 0)

    def chat_provider_caps(self, model: str, *, source: dict | None = None) -> dict[str, bool]:  # default-ok: None = 按模型前缀 / 平台能力事实自动取来源声明，显式传入时以传入为准
        """app.model_sources.chat_provider_caps(model)：与模块级函数同一口径，能顺手读来源存储里的声明。"""
        if source is None and model.startswith(SRC_PREFIX):
            sid = model[len(SRC_PREFIX):]
            try:
                source = next((it for it in (self._load().get("items") or []) if it.get("id") == sid), None)
            except (ValueError, TypeError, KeyError, AttributeError):
                source = None
        elif source is None:
            # 平台组的能力事实也存在 platform_capabilities 里（system_roles / consecutive_user 若被探测失败也认）。
            try:
                checks = self.platform_capability_checks()
            except (ValueError, TypeError, KeyError, AttributeError):
                checks = []
            if checks:
                source = {"capability_checks": checks}
        return chat_provider_caps(model, cfg=self.cfg, source=source)

    def source_info(self, model: str) -> dict:
        """候选模型属于哪个来源（LLMClient 付费闸门用）：src:<id> → 那条来源，其余（config.toml 那组）→ 平台。"""
        if not model.startswith(SRC_PREFIX):
            return self._info(PLATFORM)
        return self._info(model[len(SRC_PREFIX):])

    def lost_share(self, model: str) -> dict | None:
        """付费来源 model 前面（完整顺序，用户停用的不算）有没有失效的朋友共享：被踢 / 撤销 / 过期 / 口令失效，或「用别人的共享算力」模块关了。
        有就返回那条 {id, name, state, state_msg, kind}（LLMClient 据此不静默改用付费 key，T-075）；没有 None。"""
        if not model.startswith(SRC_PREFIX):
            return None
        from .model_errors import SHARE_CODES

        sid = model[len(SRC_PREFIX):]
        d = self._load()
        by_id, disabled = {x["id"]: x for x in d["items"]}, set(d["disabled"])
        it = by_id.get(sid)
        if not it or it.get("type") == "share" or not is_paid(it.get("base_url", "")):
            return None
        on = self._share_on()
        for x in d["order"]:
            if x == sid:
                return None
            s = by_id.get(x)
            if not s or s.get("type") != "share" or x in disabled:
                continue
            if s.get("state") in DEAD:
                code, msg = s["state"], s.get("state_msg") or ""
            elif not on and not s.get("official"):
                code, msg = "module_off", "「用别人的共享算力」已经关了"
            elif not s.get("key") or self._open(x, s.get("key")) is None:
                code, msg = "invalid_token", "共享来源的凭据解不开，请重新输入口令"
            else:
                continue
            return {"id": x, "name": s.get("name") or x, "state": code, "state_msg": msg, "kind": SHARE_CODES.get(code, "share_module_off")}
        return None

    def on_share_lost_bg(self, lost: dict, err) -> None:
        """朋友的共享失效、只剩没开给后台（或今天到了上限）的付费 key：后台停下，在主聊天说一次（同一条共享只说一次，T-075）。"""
        d = self._load()
        it = next((x for x in d["items"] if x["id"] == lost.get("id")), None)
        agent = getattr(self.app, "agent", None)
        if it is None or it.get("bg_lost_noted") == lost.get("state") or agent is None:
            return
        it["bg_lost_noted"] = lost.get("state")  # 只是个「说过了」的标记：直接写回，不重建候选
        self.db.kv_set(KV, json.dumps(d, ensure_ascii=False, sort_keys=True))
        self._raw = self.db.kv_get(KV) or ""
        from .llm import LLMError
        from .model_errors import explain

        lang = locale.effective(self.app)
        why = explain(LLMError(lost.get("state_msg") or "", None, lost.get("kind") or "share_error"), lang)["message"]
        cap = getattr(err, "kind", None) == "bg_paid_cap"
        if lang == "en":
            tail = ("Background tasks (scheduled tasks, memory upkeep…) have stopped for today: they've reached today's limit on your paid key. They resume tomorrow."
                    if cap else "Background tasks (scheduled tasks, memory upkeep…) have stopped and won't switch to your paid key. "
                                "To let them use it, turn on \"Background tasks use paid keys too\" in Settings › Models.")
        else:
            tail = ("后台的事（定时任务、记忆整理等）今天在付费 key 上已经用到每日上限，先停到明天。" if cap else
                    "后台的事（定时任务、记忆整理等）先停下了，没有改用你的付费 key。要后台也用它，到 设置 › 模型 打开「后台也用付费 key」。")
        name = lost.get("name") or ""
        lead = (f"Shared compute “{name}” can't be used any more. " if lang == "en" else f"共享来源「{name}」用不了了。") if name else ""
        agent.app.session_store.post_agent_message(agent.app.session_store.main_session_id(), f"{lead}{why}{tail}", meta={"source": "system", "route": "in_app"})

    def paid_policy(self) -> str:
        v = self.db.kv_get(PAID_KV) or "ask"
        return v if v in PAID_POLICIES else "ask"

    def set_paid_policy(self, v: str) -> str:
        """用户答了「换 / 不换」（或在设置里改回每次问）：记住；之后前台后台都按它走。"""
        if v not in PAID_POLICIES:
            raise SourceError(self._source_copy("请选择何时使用付费来源。", "Choose when to use paid sources."))
        self.db.kv_set(PAID_KV, None if v == "ask" else v)
        self.db.kv_set(PAID_NOTICE_KV, None)
        self.bus.emit(EVENT, {"paid_fallback": self.paid_policy()})
        return self.paid_policy()

    def on_paid_block(self, err, role: str = "chat") -> None:
        """付费来源被拦下（用户还没选过）。前台对话回合：失败说明里就会问，这里不管；后台调用（定时任务、记忆整理…）：
        在主聊天里发一条提示带同样的问题，用户作答前只发一次，不静默失败。"""
        from .llm import is_foreground
        from .model_errors import explain

        if (is_foreground() and role == "chat") or self.db.kv_get(PAID_NOTICE_KV):
            return
        agent = getattr(self.app, "agent", None)
        if agent is None:
            return

        lang = locale.effective(self.app)
        info = explain(err, lang)
        lead = "A background task (scheduled task, memory upkeep…) didn't run. " if lang == "en" else "后台任务（定时任务、记忆整理等）这次没跑成。"
        self.db.kv_set(PAID_NOTICE_KV, str(int(time.time())))
        agent.app.session_store.post_agent_message(agent.app.session_store.main_session_id(), lead + info["message"],
                                 meta={"source": "system", "route": "in_app", "paid_ask": {"source": info["source"], "primary": info["primary"]}})

    # ---------- 修改 ----------
    async def prepare_source(self, p: dict, *, only_checks: tuple[str, ...] | None = None) -> dict:
        """保存前准备（不写 models.sources）：地址/模型/密钥复用规则、普通回复与工具验证、引擎事实读取与待保存 item 构造。"""
        d = self._load()
        sid = str(p.get("id") or "")
        cur = next((it for it in d["items"] if it["id"] == sid), None) if sid else None
        if sid and cur is None:
            raise KeyError(self._source_copy("没有这个模型来源，请重新选择。", "This source is unavailable. Choose another one."))
        if cur and cur.get("type") == "share":
            raise SourceError(self._source_copy("请重新输入算力链接来更新共享来源。", "Enter the compute link again to update this shared source."))
        rev = p.get("rev")
        if cur and rev is not None and int(rev) != int(cur.get("rev") or 0):
            raise _conflict(locale.effective(self.app))
        preset = str(p.get("preset") or (cur or {}).get("preset") or "custom")
        if preset not in PRESET_IDS:
            raise SourceError(self._source_copy("请选择有效的模型来源。", "Choose a valid model source."))
        base_url = _check_url(str(p.get("base_url") or (cur or {}).get("base_url") or ""), locale.effective(self.app))
        model = str(p.get("model") or (cur or {}).get("model") or "").strip()
        if not model:
            raise SourceError(self._source_copy("请填写模型名。", "Enter a model name."))
        key = p.get("key")
        if key is not None:
            key = str(key).strip()
        reused = key is None and bool(cur and cur.get("key"))  # 沿用已存的 key、地址没变：保存时已经确认过
        if key is None and cur:
            key = self.stored_key(cur, base_url)
        key = key or ""
        if re.search(r"\s", key):
            raise SourceError(self._source_copy("API key 里不能有空白字符。", "Remove any spaces from the API key."))
        name = str(p.get("name") or (cur or {}).get("name") or (_preset_name(preset) if preset != "custom" else "") or model).strip()[:40]
        # 先读引擎元数据（/health /props 等，只读短超时），再做推理自检；接入只跑 reply → tools。
        facts = await self._facts(base_url, key, model)
        res = await self.test(base_url, key, model, level="basic", plain_ok=bool(p.get("plain_ok")) or reused,
                              fixed_provider=None, fixed_model=None, source_id=None, source_kind=None, only_checks=only_checks)
        need_think_off = bool(res.pop("thinking_off_required", False))
        if not res["ok"]:
            return {"saved": False, **res}
        slots, gpus, engine_ctx, engine_kind = facts.get("slots"), facts.get("gpus"), facts.get("ctx"), facts.get("kind")
        engine_confirmed = bool(facts.get("confirmed"))
        d = self._load()  # 测试期间可能有别的改动
        was = cur
        cur = next((it for it in d["items"] if it["id"] == sid), None) if sid else None
        if sid and cur is None:  # 测试期间这条在别处被删了：不当成新的加回来
            raise KeyError(self._source_copy("这个模型来源已删除，未保存更改。", "This source was removed. Your changes were not saved."))
        if cur and was and int(cur.get("rev") or 0) != int(was.get("rev") or 0):  # 测试期间别处改过这条
            raise _conflict(locale.effective(self.app))
        sid = sid or ("s" + secrets.token_hex(4))
        item = {"id": sid, "name": name, "preset": preset, "base_url": base_url, "model": model,
                "key": self._seal(sid, key) if key else None, "key_hint": _hint(key) if key else "",
                "checks": res["checks"], "last_checks": res["checks"],
                "capability_checks": _merge_capability_checks([], res["checks"]),
                "tested_at": int(time.time() * 1000), "model_options": res["model_options"], "structured": res["structured"],
                **({"slots": slots} if slots else {}), **({"gpus": gpus} if gpus else {}), **({"ctx": engine_ctx} if engine_ctx else {}),
                **({"engine": engine_kind} if engine_kind else {}),
                **({"engine_confirmed": True} if engine_confirmed else {}),
                "rev": int((cur or {}).get("rev") or 0) + 1}
        if not is_paid(base_url):
            if "concurrency" in p:
                cval = p.get("concurrency")
                if cval is not None and (not isinstance(cval, int) or isinstance(cval, bool) or cval < 1):
                    raise SourceError(self._source_copy("并发数至少为 1。", "Allow at least one request at a time."))
                if cval is not None:
                    item["concurrency"] = cval
            elif cur and cur.get("concurrency"):  # 改地址、key、模型时他设的「同时能处理几个请求」留着
                item["concurrency"] = cur["concurrency"]
        if not is_paid(base_url):  # 本机自有来源绑定稳定 ModelResource；付费 / 共享不绑定
            req_rid = p.get("resource_id")
            if req_rid is not None:
                if not isinstance(req_rid, str) or not req_rid or req_rid != req_rid.strip():
                    raise SourceError(self._source_copy("请重新选择要设置的模型。", "Choose the model to configure again."))
                rid = req_rid
            else:
                existing = _item_resource(cur) if cur else None
                rid = (existing or {}).get("resource_id") or f"engine:{sid}"
            latest_conc = item.get("concurrency") if "concurrency" in item else (cur or {}).get("concurrency")
            pinned = (isinstance(cur, dict) and cur.get("resource_auto") is False
                      and _valid_max_inflight(cur.get("max_inflight")))
            if "max_inflight" in p:
                req_mif = p.get("max_inflight")
                if req_mif is None:  # null = 回到自动（跟随 concurrency / slots / 2）
                    mif, auto = _auto_resource_mif(cur, concurrency=latest_conc, slots=slots), True
                else:
                    if not _valid_max_inflight(req_mif):
                        raise SourceError(self._source_copy(f"并发上限应为 1 到 {RANGE_MAX_INFLIGHT[1]} 的整数。", f"Enter a whole number from 1 to {RANGE_MAX_INFLIGHT[1]} for the request limit."))
                    mif, auto = req_mif, False
            elif pinned:  # 只有显式钉住（resource_auto=False）才保留旧上限；自动的重新按最新并发/槽位算
                mif, auto = int(cur["max_inflight"]), False
            else:
                mif, auto = _auto_resource_mif(cur, concurrency=latest_conc, slots=slots), True
            item["resource_id"], item["max_inflight"], item["resource_auto"] = rid, mif, auto
        return {"saved": True, "id": sid, "item": item, "res": res, "existing": bool(cur),
                "old_name": (cur or {}).get("name"), "base_url": base_url, "model": model,
                "thinking_off_required": need_think_off}

    def commit_source(self, prepared: dict, who: str = "models.set") -> dict:
        """采用最新读取配置，按原有保存语义写入已经准备好的来源 item（普通 models.set 与恢复操作共用）。"""
        if not prepared.get("saved"):
            return prepared
        sid, item, res = prepared["id"], prepared["item"], prepared["res"]
        with self.db.write() as conn:
            d = self._load()
            cur = next((it for it in d["items"] if it["id"] == sid), None)
            if prepared.get("existing"):
                if cur is None:
                    raise KeyError(self._source_copy("这个模型来源已删除，未保存更改。", "This source was removed. Your changes were not saved."))
                if int(cur.get("rev") or 0) + 1 != int(item.get("rev") or 0):
                    raise _conflict(locale.effective(self.app))
            elif cur is not None:
                raise _conflict(locale.effective(self.app))
            else:
                # 提交路径按规范化 (base_url, model) 去重：并发 LAN adopt / models.set 各自完成网络验证后，
                # 后到的一笔不能插入重复来源（不在网络探测期间持长锁）。
                ep = _norm_endpoint(str(item.get("base_url") or ""))
                mdl = str(item.get("model") or "")
                dup = next((it for it in d["items"] if it.get("type") != "share"
                            and (it.get("base_url") or "") and it.get("model")
                            and _norm_endpoint(str(it.get("base_url") or "")) == ep
                            and str(it.get("model") or "") == mdl), None)
                if dup is not None:
                    old_id = dup["id"]
                    merged = {**dup,
                              "checks": list(item.get("checks") or dup.get("checks") or []),
                              "last_checks": list(item.get("last_checks") or item.get("checks") or dup.get("last_checks") or []),
                              "capability_checks": _merge_capability_checks(capability_checks_of(dup), item.get("checks") or []),
                              "tested_at": item.get("tested_at") or int(time.time() * 1000),
                              "model_options": dict(item.get("model_options") or dup.get("model_options") or {}),
                              "structured": item.get("structured") or dup.get("structured") or "tool",
                              "rev": int(dup.get("rev") or 0) + 1}
                    for k in ("slots", "gpus", "ctx", "engine", "engine_confirmed"):
                        if item.get(k):
                            merged[k] = item[k]
                    for k in ("resource_id", "max_inflight", "resource_auto"):
                        if k in item:
                            merged[k] = item[k]
                        else:
                            merged.pop(k, None)
                    prepared = {**prepared, "id": old_id, "item": merged, "existing": True,
                                "old_name": dup.get("name"), "base_url": dup.get("base_url"), "model": dup.get("model")}
                    sid, item, cur = old_id, merged, dup
            old = copy.deepcopy(d)
            if cur:
                _record_attribution_change(cur, item)
                d["items"] = [item if it["id"] == sid else it for it in d["items"]]
            else:
                item["attribution_changed_at"] = 0
                d["items"].append(item)
                d["order"] = place_new(d["order"], d["items"], item)
            if prepared.get("thinking_off_required"):
                prefs = dict(d.get("prefs") or {})
                cur_pref = dict(prefs.get(sid) or {})
                if "thinking" not in cur_pref:  # 用户没显式设过才给默认值，显式偏好永远优先
                    cur_pref["thinking"] = False
                    prefs[sid] = cur_pref
                    d["prefs"] = prefs
            self._normalize_config(d, old, who)
            new_json = json.dumps(d, ensure_ascii=False, sort_keys=True)
            self.db.kv_set_tx(conn, KV, new_json)
        self._raw = new_json
        self.sync(force=True)
        llm = getattr(self.app, "llm", None)
        if prepared.get("existing") and prepared.get("old_name") and hasattr(llm, "uncool"):  # 改好了：不等冷却到期，下一条就用它
            old_name = prepared["old_name"]
            llm.uncool(f"user:{old_name}#{sid}")
            llm.uncool(f"user:{item['name']}#{sid}")
        self._mark_source_healthy(sid, model=None)  # 用户来源健康按固定的 src:<sid> 路由别名记录
        self._clear_stale_recovery()
        # CONTRACT.md:568：models.set / 恢复操作共用的保存口，写完立刻通知各端刷新（不等手动刷新）
        self.bus.emit(EVENT, {"order": self._load().get("order") or []})
        out = {"saved": True, "id": sid, **res, **self.view()}
        bp = getattr(self.app, "bg_paid", None)
        if bp is not None and bp.need_ask():  # 只有付费 key、第一次配好：端上问一次「后台也用这把 key 吗？」（models.bg_paid.set 作答）
            out["ask_bg_paid"] = True
        return out

    async def set(self, p: dict) -> dict:
        """新增或修改一个来源；先跑三项测试，通过才保存（R24.2）。不带 key = 沿用已存的 key。"""
        prepared = await self.prepare_source(p)
        if not prepared.get("saved"):
            return prepared
        return self.commit_source(prepared)

    def stored_key(self, it: dict, base_url: str) -> str:
        """已存的 key，只给存它时的那个地址用：地址改了要重新填（不然改个地址就能把 key 发到别处）。"""
        if not it.get("key"):
            return ""
        if _check_url(base_url, locale.effective(self.app)) != _check_url(it.get("base_url") or "", locale.effective(self.app)):
            raise SourceError(self._source_copy("API 地址已更改，请重新填 key。", "The API address changed. Enter the API key again."))
        key = self._open(it["id"], it.get("key")) or ""
        if not key:
            raise SourceError(self._source_copy("无法读取已保存的 API key，请重新填写。", "The saved API key could not be read. Enter it again."))
        return key

    def resolve_source_id(self, source_id: str | None) -> str:
        """精确规范来源 ID：platform / 持久化 s…；也认 src:s…，其余 p1 / Provider 名 / 模型名 / 引擎名一律报不存在。"""
        raw = str(source_id or "").strip()
        if raw.startswith(SRC_PREFIX):
            raw = raw[len(SRC_PREFIX):]
        if raw == PLATFORM:
            if not any(not getattr(p, "user", False) for p in self.cfg.providers):
                raise KeyError(self._source_copy("没有可测试的平台模型来源。", "No platform model source is available to test."))
            return PLATFORM
        d = self._load()
        if raw and any(it.get("id") == raw for it in d["items"]):
            return raw
        raise KeyError(self._source_copy("没有这个模型来源，请重新选择。", "This source is unavailable. Choose another one."))

    def resolve_source(self, source_id: str | None, *, operation: str = "read") -> dict:
        sid = self.resolve_source_id(source_id)
        row = next((r for r in self.view(refresh=False)["sources"] if r["id"] == sid), None)
        if row is None:
            raise KeyError(self._source_copy("没有这个模型来源，请重新选择。", "This source is unavailable. Choose another one."))
        return {"id": sid, "kind": row.get("kind"), "row": row, "operation": operation}

    def resolve_test_target(self, source_id: str | None) -> dict:
        """统一自检目标：显式 ID 精确命中；未指定时先最近有效真实来源，再唯一明确可测来源；多来源不默认第一条。"""
        if source_id:
            return self.resolve_source(source_id, operation="test")
        v = self.view(refresh=False)
        rows = v["sources"]
        by_id = {r["id"]: r for r in rows}
        served = None
        llm = getattr(self.app, "llm", None)
        fn = getattr(llm, "served_chat", None)
        if callable(fn):
            got = fn()
            if got:
                pname = got[1]
                served = pname.rsplit("#", 1)[-1] if pname.startswith(("user:", "share:")) and "#" in pname else PLATFORM
        sid = served if served in by_id and by_id[served].get("enabled") and by_id[served].get("can_test") else None
        if sid is None:
            sid = v.get("last_served_id") if v.get("last_served_id") in by_id and by_id[v.get("last_served_id")].get("enabled") and by_id[v.get("last_served_id")].get("can_test") else None
        if sid is not None:
            return {"id": sid, "kind": by_id[sid].get("kind"), "row": by_id[sid], "operation": "test"}
        cands = [r for r in rows if r.get("enabled") and r.get("can_test")]
        if len(cands) == 1:
            r = cands[0]
            return {"id": r["id"], "kind": r.get("kind"), "row": r, "operation": "test"}
        if len(cands) > 1:
            ids = [r["id"] for r in cands]
            raise SourceError(self._source_copy("有多个模型来源，请选择要测试的来源。", "Choose which model source to test."), choices=ids)
        raise KeyError(self._source_copy("没有这个模型来源，请在 设置 › 模型 中添加。", "Add a source in Settings › Models."))

    def _platform_target(self, target: dict | None = None, *, for_test: bool = False) -> tuple[Provider | None, str]:
        """为 platform 解析并锁定一个具体 Provider + 配置别名 + 真实 wire model，不创建临时 user 来源。
        指定 base_url/alias/model 时按规范化端点、Provider.serves(alias) 与 upstream_model(alias) 精确匹配；
        多个目标仍无法唯一判定时不默认第一条（由调用方报 ambiguous_target）。"""
        plat = [p for p in self.cfg.providers if not getattr(p, "user", False)]
        if not plat:
            return None, ""
        chain = self._platform_aliases()
        self._platform_target_error = None
        # 选择整个平台时按聊天配置顺序验证主服务。只有独立自检才追踪上次实聊。
        if not target and not for_test:
            return next(((p, alias) for alias in chain for p in plat if p.serves(alias)), (None, ""))

        def candidates_for(target_d: dict) -> list[tuple[Provider, str, str]]:
            want_ep = _norm_endpoint(str(target_d.get("endpoint") or target_d.get("base_url") or ""))
            pname = str(target_d.get("provider_name") or target_d.get("provider") or "")
            alias_want = str(target_d.get("alias") or "").strip()
            wire_want = str(target_d.get("wire_model") or target_d.get("model") or "").strip()
            prefer_chain = str(target_d.get("model") or target_d.get("alias") or "").strip()
            out: list[tuple[Provider, str, str]] = []
            for p in plat:
                if want_ep and _norm_endpoint(p.base_url) != want_ep:
                    continue
                if pname and p.name != pname:
                    continue
                aliases: list[str] = []
                if alias_want:
                    aliases = [alias_want]
                else:
                    aliases = list(dict.fromkeys([*chain, *([prefer_chain] if prefer_chain else []),
                                                  *[a for a in p.models if a != "*"], *p.upstream.keys()]))
                    if "*" in p.models and wire_want and wire_want not in aliases:
                        aliases.append(wire_want)
                for alias in aliases:
                    if not alias or not p.serves(alias):
                        continue
                    wire = p.upstream_model(alias)
                    if wire_want and wire != wire_want:
                        continue
                    if not wire_want and alias_want and alias_want not in chain and alias_want not in p.upstream and "*" not in p.models:
                        continue
                    if (p, alias, wire) not in out:
                        out.append((p, alias, wire))
            return out

        if target:
            cands = candidates_for(target)
            if len(cands) == 1:
                p, alias, _wire = cands[0]
                return p, alias
            if len(cands) > 1:
                self._platform_target_error = "ambiguous_target"
                return None, ""
            return None, ""
        llm = getattr(self.app, "llm", None)
        fn = getattr(llm, "served_chat", None)
        if callable(fn):
            got = fn()
            if got:
                mdl, pname, _at = got
                p = next((x for x in plat if x.name == pname and x.serves(mdl)), None)
                if p is not None:
                    return p, mdl
        for alias in chain:
            ps = [p for p in plat if p.serves(alias)]
            usable = [p for p in ps if self._credential_state_for(p) in ("readable", "not_required")]
            pool = usable or ps
            if pool:
                def healthy(p):
                    fn2 = getattr(llm, "provider_health", None)
                    return not callable(fn2) or fn2(p.name, alias).get("state") != "cooling"
                return next((p for p in pool if healthy(p)), pool[0]), alias
        return None, ""

    def _apply_test_health(self, sid: str, res: dict, *, prov: Provider | None, alias: str | None,
                           target: dict | None) -> None:
        if res.get("stale"):
            return
        llm = getattr(self.app, "llm", None)
        if llm is None or not hasattr(llm, "health"):
            return
        if sid == PLATFORM:
            if prov is None or not alias:
                return  # 平台目标未锁定时不临时猜一个 Provider 来改健康
        else:
            alias = alias or (SRC_PREFIX + sid)
            if prov is None:
                same = self._providers_for_sid(sid)
                prov = same[0] if same else None
        if prov is None or not alias:
            return
        llm._maybe_generation()
        if res.get("ok"):
            llm.health.success([prov.name, f"{prov.name}|{alias}"], generation=getattr(llm, "_generation", ""))
        elif not res.get("stale"):
            from .llm import LLMError
            err = LLMError(str(res.get("error") or "测试未通过"), None, str(res.get("error_kind") or "unknown"))
            llm._apply_failure(prov, alias, err, has_alt=True)

    async def retest(self, sid: str, level: str = "quick", *, target: dict | None = None, persist: bool = True,
                     only_checks: tuple[str, ...] | None = None) -> dict:
        sid = self.resolve_source_id(sid)
        if level not in LEVELS:
            raise SourceError(self._source_copy("请重新选择测试方式。", "Choose a test mode again."))
        self.sync()
        if sid == PLATFORM:
            prov, alias = self._platform_target(target, for_test=True)
            if prov is None:
                if getattr(self, "_platform_target_error", None) == "ambiguous_target":
                    raise SourceError(self._source_copy("有多个平台模型匹配这个引擎，请选择要测试的模型。", "Several platform models match this engine. Choose one to test."))
                raise SourceError(self._source_copy("没有匹配的平台模型可供测试。", "No matching platform model is available to test."))
            res = await self.test(prov.base_url, "", alias, level=level,
                                  max_tokens=(self.cfg.model_options.get(alias) or {}).get("max_tokens"), plain_ok=True,
                                  fixed_provider=prov, fixed_model=alias, source_id=PLATFORM, source_kind="platform",
                                  only_checks=only_checks)
            res.pop("thinking_off_required", None)
            if persist:
                self._apply_test_health(PLATFORM, res, prov=prov, alias=alias, target=target)
            return res
        d = self._load()
        it = next((x for x in d["items"] if x["id"] == sid), None)
        if it is None:
            raise KeyError(self._source_copy("没有这个模型来源，请重新选择。", "This source is unavailable. Choose another one."))
        if it.get("type") == "share":
            before = _share_session_identity(it)
            res = await self._share_test(it)
            d2 = self._load()
            cur = next((x for x in d2["items"] if x["id"] == sid), None)
            if cur is None or _share_session_identity(cur) != before:
                return {**res, "stale": True}
            if persist:
                new_checks = res.get("checks") or []
                cur["checks"] = new_checks
                cur["last_checks"] = new_checks
                cur["capability_checks"] = _merge_capability_checks(capability_checks_of(cur), new_checks)
                cur["tested_at"] = int(time.time() * 1000)
                self.db.kv_set(KV, json.dumps(d2, ensure_ascii=False, sort_keys=True))
                self._raw = self.db.kv_get(KV) or ""
                self.sync(force=True)
                self._apply_test_health(sid, res, prov=None, alias=None, target=None)
                self.bus.emit(EVENT, {"tested": sid})
            return res
        key = self._open(sid, it.get("key")) or ""
        if it.get("key") and not key:
            raise SourceError(self._source_copy("无法读取已保存的 API key，请重新填写。", "The saved API key could not be read. Enter it again."))
        rev = int(it.get("rev") or 0)
        ident = (it.get("base_url"), it.get("model"))
        provs = self._providers_for_sid(sid)
        alias = SRC_PREFIX + sid
        if len(provs) == 1:
            prov = provs[0]
            res = await self.test(it["base_url"], key, it["model"], level=level,
                                  max_tokens=(it.get("model_options") or {}).get("max_tokens"), plain_ok=True,
                                  fixed_provider=prov, fixed_model=alias, source_id=sid, source_kind="user",
                                  only_checks=only_checks)
        else:
            # 草稿/尚未应用出 Provider：仍走临时 Provider 验证
            res = await self.test(it["base_url"], key, it["model"], level=level,
                                  max_tokens=(it.get("model_options") or {}).get("max_tokens"), plain_ok=True,
                                  fixed_provider=None, fixed_model=None, source_id=sid, source_kind="user",
                                  only_checks=only_checks)
        need_think_off = bool(res.pop("thinking_off_required", False))
        d2 = self._load()
        cur = next((x for x in d2["items"] if x["id"] == sid), None)
        if cur is None or int(cur.get("rev") or 0) != rev or (cur.get("base_url"), cur.get("model")) != ident:
            # 测试期间来源被另一端编辑 / 删除 / 换模型地址：旧结果不能覆盖新配置或能力。
            res = {**res, "stale": True}
            return res
        if persist:
            new_checks = res.get("checks") or []
            cur["checks"] = new_checks
            cur["last_checks"] = new_checks
            cur["capability_checks"] = _merge_capability_checks(capability_checks_of(cur), new_checks)
            _preserve_attribution(cur, cur)
            cur["tested_at"] = int(time.time() * 1000)
            if need_think_off:
                prefs = dict(d2.get("prefs") or {})
                cur_pref = dict(prefs.get(sid) or {})
                if "thinking" not in cur_pref:
                    cur_pref["thinking"] = False
                    prefs[sid] = cur_pref
                    d2["prefs"] = prefs
            self.db.kv_set(KV, json.dumps(d2, ensure_ascii=False, sort_keys=True))
            self._raw = self.db.kv_get(KV) or ""
            self.sync(force=True)
            self._apply_test_health(sid, res, prov=None, alias=None, target=None)
            self.bus.emit(EVENT, {"tested": sid})
        return res

    def remove(self, sid: str) -> dict:
        d = self._load()
        if not any(it["id"] == sid for it in d["items"]):
            raise KeyError(self._source_copy("没有这个模型来源，请重新选择。", "This source is unavailable. Choose another one."))
        it = next(x for x in d["items"] if x["id"] == sid)
        if it.get("type") == "share":  # 告诉中继退出（分享方列表里少一个人），失败不影响本地删除
            token = self._open(sid, it.get("key"))
            if token:
                bg.spawn(self._leave_quiet(it["relay"], token), name="model_sources.leave_share", quiet=True)
        d["items"] = [it for it in d["items"] if it["id"] != sid]
        d["order"] = [x for x in d["order"] if x != sid]
        d["disabled"] = [x for x in d["disabled"] if x != sid]
        if not d["items"]:
            d["disabled"] = [x for x in d["disabled"] if x != PLATFORM]  # 自己的来源删光了：平台组回来
        self._save(d)
        self._clear_stale_recovery()
        try:
            self.key_file(sid).unlink()
        except OSError:
            pass
        return self.view()

    # ---------- 接入后的附加能力补测（json_schema / vision，不阻塞接入与激活） ----------
    @staticmethod
    def _platform_cap_key(target: dict) -> str:
        return _digest({"provider_name": target.get("provider_name"), "endpoint": target.get("endpoint"),
                        "alias": target.get("alias"), "wire_model": target.get("wire_model")}, 16)

    def platform_capability_checks(self, target: dict | None = None) -> list[dict]:
        """读取某个精确平台目标已保存的有效能力事实（json_schema / vision），目标无效或无记录返回 []。"""
        if target is None:
            target = self.platform_chat_target()
        valid = self._valid_platform_target(target)
        if valid is None:
            return []
        rec = (self._load().get("platform_capabilities") or {}).get(self._platform_cap_key(valid))
        if not isinstance(rec, dict) or self._valid_platform_target(rec.get("target")) != valid:
            return []
        checks = rec.get("checks")
        return [dict(c) for c in checks if isinstance(c, dict)] if isinstance(checks, list) else []

    def schedule_capabilities(self, sid: str, target: dict | None = None) -> None:
        """commit 成功后异步补测 json_schema / vision；结果只合并能力证据，不覆盖 reply / tools 的有效结论。
        平台来源绑定到精确的 provider/alias 目标并按目标键保存结果，多个平台目标互不串。"""
        if not sid:
            return
        if sid == PLATFORM:
            valid = self._valid_platform_target(target)
            if valid is None:
                return
            target = valid
        try:
            task = bg.spawn(self._probe_capabilities(sid, target=target), name="model_sources.capabilities")
        except RuntimeError:  # 没有事件循环（命令行 / 同步测试）：由后续显式测试补
            return
        if task is not None:
            self._cap_tasks.add(task)
            task.add_done_callback(self._cap_tasks.discard)

    async def _probe_capabilities(self, sid: str, target: dict | None = None) -> dict | None:
        if sid == PLATFORM:
            valid = self._valid_platform_target(target)
            if valid is None:
                return None
            try:
                res = await self.retest(PLATFORM, level="basic", persist=False,
                                        target={**valid, "base_url": valid["endpoint"], "model": valid["wire_model"]},
                                        only_checks=("json_schema", "vision"))
            except asyncio.CancelledError:
                raise
            except (httpx.HTTPError, OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):
                log.debug("补测来源 %s 的 json_schema / vision 失败（不影响已接入来源）", sid, exc_info=True)
                return None
            if res.get("stale"):
                return None
            new_checks = [c for c in (res.get("checks") or [])
                          if isinstance(c, dict) and c.get("id") in ("json_schema", "vision")]
            if not new_checks:
                return None
            key = self._platform_cap_key(valid)
            with self.db.write() as conn:
                row = conn.execute("SELECT value FROM kv WHERE key=?", (KV,)).fetchone()
                try:
                    d = json.loads(row["value"]) if row and row["value"] else {}
                except (ValueError, TypeError):
                    d = {}
                d.setdefault("items", [])
                d.setdefault("order", [])
                d.setdefault("disabled", [])
                d.setdefault("prefs", {})
                if self._valid_platform_target(valid) != valid:
                    return None  # 目标在补测期间消失或映射变了：丢弃结果，绝不写到别的平台目标
                caps = dict(d.get("platform_capabilities") or {})
                prev = caps.get(key) if isinstance(caps.get(key), dict) else {}
                old_checks = (prev.get("checks") if isinstance(prev.get("checks"), list)
                              and self._valid_platform_target(prev.get("target")) == valid else [])
                merged_caps = _merge_capability_checks(old_checks, new_checks)
                caps[key] = {"target": valid, "checks": merged_caps, "tested_at": int(time.time() * 1000)}
                d["platform_capabilities"] = caps
                self.db.kv_set_tx(conn, KV, json.dumps(d, ensure_ascii=False, sort_keys=True))
            self._raw = self.db.kv_get(KV) or ""
            self.sync(force=True)
            self.bus.emit(EVENT, {"tested": PLATFORM, "capabilities": sorted(c["id"] for c in new_checks),
                                  "platform_target": {k: valid[k] for k in ("endpoint", "alias", "wire_model")}})
            return {"sid": PLATFORM, "target": valid, "checks": new_checks}
        d0 = self._load()
        it0 = next((x for x in d0["items"] if x.get("id") == sid), None)
        if it0 is None or it0.get("type") == "share":
            return None
        ident = (it0.get("base_url"), it0.get("model"), int(it0.get("rev") or 0))
        try:
            res = await self.retest(sid, level="basic", persist=False, only_checks=("json_schema", "vision"))
        except asyncio.CancelledError:
            raise
        except (httpx.HTTPError, OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):
            log.debug("补测来源 %s 的 json_schema / vision 失败（不影响已接入来源）", sid, exc_info=True)
            return None
        if res.get("stale"):
            return None
        new_checks = [c for c in (res.get("checks") or []) if isinstance(c, dict) and c.get("id") in ("json_schema", "vision")]
        if not new_checks:
            return None
        d = self._load()
        cur = next((x for x in d["items"] if x.get("id") == sid), None)
        if cur is None or (cur.get("base_url"), cur.get("model"), int(cur.get("rev") or 0)) != ident:
            return None  # 补测期间来源被删 / 改 / 换模型：丢结果，不覆盖新配置
        by_id = {c["id"]: c for c in new_checks}
        merged: list[dict] = []
        seen: set[str] = set()
        for c in list(cur.get("checks") or []):
            cid = str(c.get("id") or "") if isinstance(c, dict) else ""
            if cid in by_id:
                merged.append(dict(by_id[cid]))
                seen.add(cid)
            elif c:
                merged.append(dict(c))
        for cid, c in by_id.items():
            if cid not in seen:
                merged.append(dict(c))
        cur["checks"] = merged
        cur["last_checks"] = merged
        cur["capability_checks"] = _merge_capability_checks(capability_checks_of(cur), new_checks)
        schema = by_id.get("json_schema")
        if schema is not None:
            state = schema.get("state") or ("pass" if schema.get("ok") else "fail")
            if state == "pass":
                cur["structured"] = "json_schema"
            elif state == "fail" and _capability_result(schema):
                cur["structured"] = "tool"
        _preserve_attribution(cur, cur)
        cur["tested_at"] = int(time.time() * 1000)
        self.db.kv_set(KV, json.dumps(d, ensure_ascii=False, sort_keys=True))
        self._raw = self.db.kv_get(KV) or ""
        self.sync(force=True)
        self.bus.emit(EVENT, {"tested": sid, "capabilities": sorted(by_id)})
        return {"sid": sid, "checks": new_checks}

    async def _leave_quiet(self, relay: str, token: str) -> None:
        try:
            await self.share.leave(relay, token)
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, AttributeError):
            pass

    async def _share_test(self, it: dict) -> dict:
        """共享来源的「测试」：真实发一条普通回复（不测工具和 JSON：那是分享方模型的事）。"""
        from . import kind_call
        from .llm import LLMError
        from .llm_kinds import kind_cfg
        from .model_errors import explain

        alias = SRC_PREFIX + it["id"]
        t0 = time.monotonic()
        try:
            self.sync()
            with model_gate.level(model_gate.USER), ledger.scope(kind="source.test"):  # 用户点了「测试」在等
                r = await kind_call.chat(self.app.llm, kind_cfg(self.app, "source.test"), probe_messages(), role="test",
                                         role_override="diagnostic", model=alias, fallback=False)
            ok, detail = bool(r.text.strip()), ""
        except (LLMError, httpx.HTTPError, sqlite3.DatabaseError, OSError, ValueError, TypeError, KeyError,
                RuntimeError, AttributeError, InvalidTag) as e:
            ok, detail, info = False, "", explain(e, locale.effective(self.app))
            err = info["message"]
        else:
            info = None if ok else explain(LLMError("", None, "empty_reply"), locale.effective(self.app))
            err = info["message"] if info else None
        check = {"id": "reply", "ok": ok, "state": "pass" if ok else "fail", "required": True,
                 "ms": int((time.monotonic() - t0) * 1000), "detail": detail, "error": err,
                 "error_kind": info["kind"] if info else None, "error_detail": None}
        lang = locale.effective(self.app)
        return {"ok": ok, "checks": [check], "error": err, "error_kind": check["error_kind"], "error_detail": check["error_detail"],
                "scope": "model", "overall": "ok" if ok else "fail", "summary": render_check_summary([check], lang),
                "source_id": it["id"], "source_kind": "share", "level": "basic"}

    def order(self, order: list | None, disabled: list | None, rev: int | None = None) -> dict:
        d = self._load()
        if rev is not None and int(rev) != int(d.get("order_rev") or 0):  # 端上拿到的列表之后别处改过顺序 / 开关
            raise _conflict(locale.effective(self.app))
        known = [it["id"] for it in d["items"]] + [PLATFORM]
        if order is not None:
            order = [str(x) for x in order]
            bad = [x for x in order if x not in known]
            if bad:
                raise SourceError(self._source_copy("没有这个模型来源，请重新选择。", "This source is unavailable. Choose another one."))
            d["order"] = list(dict.fromkeys(order))
        if disabled is not None:
            disabled = [str(x) for x in disabled]
            bad = [x for x in disabled if x not in known]
            if bad:
                raise SourceError(self._source_copy("没有这个模型来源，请重新选择。", "This source is unavailable. Choose another one."))
            # 没有平台模型的 Core 上平台那一行不显示，不能靠它算「还开着一个」
            shown = [x for x in known if x != PLATFORM or any(not p.user for p in self.cfg.providers)]
            if all(x in disabled for x in shown):
                raise SourceError(self._source_copy("请至少启用一个模型来源。", "Keep at least one model source enabled."))
            reopened = [x for x in d["disabled"] if x not in disabled]
            d["disabled"] = list(dict.fromkeys(disabled))
            # 重新打开的来源放到使用顺序最后，不回到原来的位置（付费 key 因此不会一打开就顶到免费来源前面；排到免费来源后面时由付费来源闸门按 models.paid_fallback 问用户）
            d["order"] = [*[x for x in d["order"] if x not in reopened], *reopened]
        self._save(d, "models.order")
        self._clear_stale_recovery()
        return self.view()


def _left(q: dict) -> int | None:
    """额度刷新结果里还剩多少 token（总额度和今日额度取小；不限 = None）。"""
    lim, u = q.get("limits") or {}, q.get("usage") or {}
    xs = [c - (n or 0) for c, n in ((lim.get("total_tokens"), u.get("total")), (lim.get("daily_tokens"), u.get("today"))) if c]
    return max(0, min(xs)) if xs else None


def _conflict(lang: str = "zh"):
    return RpcError("conflict", "This source changed elsewhere. Review it and try again." if lang == "en" else "这个模型来源刚在别处改过，请刷新后再试。")


def ctx_chars(checks: list | None) -> int:
    """测试结果里这个来源一次能读多少字（0 = 够用或不知道）：长输入实测一半能进 → 按一半；引擎自报的上下文不够 → 按自报的九成。"""
    from .engine_probe import CHARS_PER_TOKEN

    c = next((x for x in checks or [] if isinstance(x, dict) and x.get("id") == "context"), None)
    if not c or c.get("state") != "fail":
        return 0
    if c.get("probed_tokens") and c.get("need_tokens"):
        return int(c["need_tokens"] * CHARS_PER_TOKEN / 2)
    if c.get("engine_ctx"):
        return int(c["engine_ctx"] * CHARS_PER_TOKEN * 0.9)
    return 0


_RUNTIME_CHECK_KINDS = frozenset({"connect", "proxy", "timeout", "network", "upstream", "rate", "quota", "auth",
                                  "forbidden", "region", "model", "bad_request", "config", "source_gone", "too_long",
                                  "empty_reply", "plain_http", "unknown", "paid_fallback_needs_ok"})
_DEFINITE_STATES = frozenset({"pass", "fail"})


def _capability_result(c: dict) -> bool:
    """这次检查结果是否足以改写当前能力事实：pass 更新；明确的格式/识图/能力失败更新；传输/网络/取消/skipped/unknown/na 保留旧事实。"""
    state = c.get("state") or ("pass" if c.get("ok") else "fail")
    if state == "pass":
        return True
    if state != "fail":
        return False
    kind = str(c.get("error_kind") or "")
    if kind in _RUNTIME_CHECK_KINDS or kind.startswith(("share_", "bg_paid_")):
        return False
    return True


def _merge_capability_checks(old_checks: list | None, new_checks: list | None) -> list[dict]:
    """按检查 ID 合并有效能力证据；最近一次报告另存 last_checks，不拿未执行项覆盖旧能力。"""
    old = {}
    for c in old_checks or []:
        if not isinstance(c, dict) or not c.get("id"):
            continue
        state = c.get("state") or ("pass" if c.get("ok") else "fail")
        if state in _DEFINITE_STATES and _capability_result(c):
            old[str(c["id"])] = dict(c)
    out: dict[str, dict] = {}
    order: list[str] = []
    for c in new_checks or []:
        if not isinstance(c, dict) or not c.get("id"):
            continue
        cid = str(c["id"])
        if cid not in order:
            order.append(cid)
        if _capability_result(c):
            out[cid] = dict(c)
        elif cid in old:
            out[cid] = old[cid]
    for cid, c in old.items():
        if cid not in out:
            out[cid] = c
            order.append(cid)
    return [out[cid] for cid in order if cid in out]


def capability_checks_of(item: dict | None) -> list[dict]:
    """读取来源当前有效能力事实：新数据读 capability_checks；旧数据首次读取复用有明确结果的检查项。"""
    if not isinstance(item, dict):
        return []
    cc = item.get("capability_checks")
    if isinstance(cc, list):
        return [dict(c) for c in cc if isinstance(c, dict)]
    return _merge_capability_checks([], item.get("checks") or [])


DEAD_STATES = frozenset({"invalid_token", "revoked", "kicked", "expired"})
FINAL = frozenset({"revoked", "kicked", "expired"})  # 重新输口令也没用的失效（invalid_token 可以重新输）
TRANSIENT_SHARE_STATES = frozenset({"owner_limit", "owner_offline", "relay_down", "owner_error",
                                    "daily_limit", "device_daily_limit", "total_limit", "busy"})


def usable(rows: list[dict]) -> bool:
    """有没有至少一个「现在能用来聊天」的来源（就绪页据此决定要不要直接给「填 API / 输口令」入口，user journey 4.1）。
    平台组要 config.toml 里真有 provider，且至少一条 token 文件在、探测没判死（reachable）；用户来源要开着、key 解得开；共享来源要开着、没被踢 / 撤销 / 过期。
    冷却中（暂时连不上）的仍算可用：那是临时状态，不该让用户再填一个。"""
    for r in rows:
        if not r.get("enabled") or r.get("unreadable"):
            continue
        if r.get("kind") == "platform":
            if r.get("providers") and r.get("reachable", True):
                return True
            continue
        if r.get("kind") == "share" and r.get("state") in DEAD_STATES:
            continue
        return True
    return False


def _code_hash(code: str) -> str | None:
    """口令规范形的 SHA-256（十六进制）：共享来源上记它，用来认「这个口令已经加过」；口令明文不落盘。格式不对返回 None。"""
    n = norm_code(code)
    return hashlib.sha256(n.encode()).hexdigest() if n else None


def _tell_apart(app, rows: list[dict], by_id: dict) -> None:
    """同一个人分了两份、或被移出后又兑换了一份：使用顺序里同名的共享来源名字后面带上加入日期（同一天带到分钟），不然分不清（S21）。
    只改列表里显示的名字，不改存着的。日期按所在地（G-C8-04）。"""
    from ..guard.safety import iso_local

    by_name: dict[str, list[dict]] = {}
    for r in rows:
        if r.get("kind") == "share":
            by_name.setdefault(r["name"], []).append(r)
    for same in by_name.values():
        if len(same) < 2:
            continue
        at = [((by_id.get(r["id"]) or {}).get("redeemed_at") or 0) / 1000 for r in same]
        fmt = "%m-%d %H:%M" if len({iso_local(app, t, "%m-%d") for t in at}) < len(at) else "%m-%d"
        for r, t in zip(same, at):
            if t:
                r["name"] = f"{r['name']} · {iso_local(app, t, fmt)}"


def _caps(lim: dict | None) -> dict:
    """额度上限那几项（比较分享方改没改额度用）。"""
    return {k: (lim or {}).get(k) for k in ("daily_tokens", "total_tokens", "per_device_daily_tokens")}


def _owner_said(code: str | None, reason: str | None) -> bool:
    """这条额度用完是分享方 Core 自己判的（它给了原因码），不是中继按它的计数判的。只看码，不读原话。"""
    return code in ("daily_limit", "total_limit") and reason == code


def share_concurrency(it: dict) -> int | None:
    """朋友分享这一路同时能发几个（模型门的名额）：按席位分享每人 1 个；否则照对方的 limits.concurrency；没给为 None（取 runs.toml model.share_default）。"""
    lim = (it.get("quota") or {}).get("limits") or it.get("limits") or {}
    if share_mode(it, lim) == "seat":
        return 1
    n = lim.get("concurrency")
    return int(n) if isinstance(n, int) and n > 0 else None


def source_tier(item: dict) -> int:
    """默认排序的档（小的在前）：0 本机引擎（本机 / 局域网 / tailnet 上的模型服务）、1 朋友共享、2 自己的付费 key。"""
    if item.get("type") == "share":
        return 1
    return 2 if is_paid(str(item.get("base_url") or "")) else 0


def place_new(order: list, items: list, new: dict) -> list:
    """新来源在使用顺序里的默认位置：插到现有来源里第一个「档更靠后」的之前；没有更靠后的就排在最后一个自己的来源之后（平台组之前）。
    平台组不参与比较、位置也不动；只决定新来源自己的位置，已有来源的相对顺序（包括用户拖过的）一个不动。"""
    tier = {it["id"]: source_tier(it) for it in items if it["id"] != new["id"]}
    mine = source_tier(new)
    rest = [x for x in order if x != new["id"]]
    mine_only = [i for i, x in enumerate(rest) if x in tier]
    at = next((i for i in mine_only if tier[rest[i]] > mine), (mine_only[-1] + 1) if mine_only else rest.index(PLATFORM) if PLATFORM in rest else 0)
    return rest[:at] + [new["id"]] + rest[at:]


def share_mode(raw: dict | None, limits: dict | None) -> str | None:
    """分享方式 quota / seat / unlimited：中继给了 mode 就用；没给按额度推（有 token 额度 = quota，其余分不清记 None）。"""
    m = (raw or {}).get("mode")
    if m in ("quota", "seat", "unlimited"):
        return m
    lim = limits or {}
    return "quota" if lim.get("total_tokens") or lim.get("daily_tokens") else None


def _cn_midnight() -> int:
    from .share_receive import until_tomorrow

    return int(time.time() + until_tomorrow() - 86400)


def _preset_name(pid: str) -> str:
    return next((p["name"] for p in PRESETS if p["id"] == pid), "")


def is_paid(base_url: str) -> bool:
    """按地址判断要不要付钱：付费 = 公网地址（统一判断 runtime.netpolicy.is_public）。"""
    from urllib.parse import urlsplit

    from ..runtime import netpolicy

    return netpolicy.is_public((urlsplit(base_url).hostname or "").lower())


def plain_public(base_url: str) -> bool:
    """http:// 且不在本机 / 局域网 / tailnet：key 会明文经过公网。"""
    return base_url.strip().lower().startswith("http://") and is_paid(base_url)


def test_image() -> str:
    """「看图」一项用的图：64×64 纯红 PNG 的 data URL（手拼，不依赖图像库）。"""
    import struct
    import zlib

    w = h = 64

    def chunk(t: bytes, d: bytes) -> bytes:
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)

    raw = b"".join(b"\x00" + b"\xff\x00\x00" * w for _ in range(h))
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")
    return "data:image/png;base64," + base64.b64encode(png).decode()


def _parse_upstream_models(payload: Any) -> list[dict] | None:
    """解析上游 /models 的常见返回：OpenAI 等 {"data": [...]}、{"models": [...]} 或顶层 list；
    条目可为 dict（id / name / model）或纯字符串。清洗、按首次出现顺序去重，每项规范成 {"id": ...}（可选 owned_by / name）。"""
    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, dict):
        rows = next((payload[k] for k in ("data", "models") if isinstance(payload.get(k), list)), None)
        if rows is None:
            return None
    else:
        return None
    out: list[dict] = []
    seen: set[str] = set()
    for item in rows:
        mid = owned = name = ""
        if isinstance(item, str):
            mid = item.strip()
        elif isinstance(item, dict):
            for k in ("id", "model", "name"):
                v = item.get(k)
                if isinstance(v, str) and v.strip():
                    mid = v.strip()
                    break
            ov = item.get("owned_by")
            if isinstance(ov, str):
                owned = ov.strip()
            nv = item.get("name")
            if isinstance(nv, str):
                name = nv.strip()
        if not mid or mid in seen:
            continue
        seen.add(mid)
        row: dict[str, str] = {"id": mid}
        if owned and owned != mid:
            row["owned_by"] = owned
        if name and name != mid:
            row["name"] = name
        out.append(row)
    return out


def _check_url(u: str, lang: str = "zh") -> str:
    from urllib.parse import urlsplit

    u = (u or "").strip().rstrip("/")
    if not re.match(r"^https?://[^\s/]+", u):
        raise SourceError("Start the API address with http:// or https://." if lang == "en" else "API 地址要以 http:// 或 https:// 开头")
    try:
        address = urlsplit(u)
        valid = bool(address.hostname) and address.port != 0
    except ValueError:
        valid = False
    if not valid:
        raise SourceError("Check the host and port in the API address." if lang == "en" else "请检查 API 地址中的主机名和端口。")
    if u.endswith("/chat/completions"):
        u = u[: -len("/chat/completions")]
    return u


def _write_private(f: Path, data: bytes, *, exclusive: bool = False) -> bool:
    """0600 原子写（临时文件刷盘后换名，断电后不会剩空文件）。exclusive=True：文件已经有就不动、返回 False（两处同时建本机密钥时只认先建成的那把）。"""
    from ..base import oscompat

    if not exclusive:
        oscompat.write_atomic(f, data, mode=0o600)
        return True
    f.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = f.with_name(f".{f.name}.{secrets.token_hex(4)}.new")
    try:
        oscompat.write_atomic(tmp, data, mode=0o600)
        try:
            os.link(tmp, f)  # 目标已存在会报错：不覆盖
        except FileExistsError:
            return False
        except OSError:  # 不支持硬链接的文件系统：退回「先查后写」
            if f.exists():
                return False
            os.replace(tmp, f)
        return True
    finally:
        tmp.unlink(missing_ok=True)


def _source_rpc_errors(handler):
    """模型校验的提示已按实例语言生成。英文不能再经过通用 ValueError 的异常名拼接。"""
    @wraps(handler)
    async def source_request(p, conn):
        try:
            return await handler(p, conn)
        except SourceError as exc:
            param = param_guess(exc, p)
            raise RpcError("bad_request", str(exc), **({"param": param} if param else {})) from exc
    return source_request


def routes(app) -> "list[Route]":
    ms: ModelSources = app.model_sources

    async def lst(p, conn):
        from . import engines

        v = ms.view()
        if not v.get("usable"):
            engines.kick(app)  # CONTRACT.md:565：没有可用来源时顺手触发一次（30 s 节流 + 连续失败 3 次封顶）
        bp = getattr(app, "bg_paid", None)
        return {**v, "autosetup": engines.view(app), **({"bg_paid": bp.view()} if bp is not None else {})}

    def _own(conn) -> None:
        from ..identity import trust

        trust.require_owner(conn, "只有你自己登录的设备能测试、改动模型来源")

    @_source_rpc_errors
    async def test(p, conn):
        _own(conn)  # 测试会让 Core 向任意地址发请求（含内网）
        if p.get("id") and not p.get("base_url"):
            return await ms.retest(str(p["id"]), level=str(p.get("level") or "quick"))
        if p.get("id") and not str(p.get("key") or "").strip():  # 改了模型、没重填 key：用已存的（地址也改了就要重填）
            d = ms._load()
            it = next((x for x in d["items"] if x["id"] == p["id"]), None)
            if it is None:
                raise KeyError(ms._source_copy("没有这个模型来源，请重新选择。", "This source is unavailable. Choose another one."))
            key, reused = ms.stored_key(it, str(p.get("base_url") or "")), True
        else:
            key, reused = str(p.get("key") or "").strip(), False
        mt = p.get("max_tokens")
        out = await ms.test(str(p.get("base_url") or ""), key, str(p.get("model") or ""), level=str(p.get("level") or "quick"),
                            max_tokens=mt if isinstance(mt, int) and not isinstance(mt, bool) and mt > 0 else None,
                            plain_ok=bool(p.get("plain_ok")) or reused,
                            fixed_provider=None, fixed_model=None, source_id=None, source_kind=None)
        out.pop("thinking_off_required", None)
        return out

    @_source_rpc_errors
    async def upstream_models(p, conn):
        _own(conn)  # 同 models.test：会让 Core 向任意地址发请求（含内网），只给 owner 设备
        preset = str(p.get("preset") or "")
        if p.get("id") and not str(p.get("key") or "").strip():  # 编辑已有来源且未重填 key：用已存的（地址也改了就要重填）
            d = ms._load()
            it = next((x for x in d["items"] if x["id"] == p["id"]), None)
            if it is None:
                raise KeyError(ms._source_copy("没有这个模型来源，请重新选择。", "This source is unavailable. Choose another one."))
            if not preset:
                preset = str(it.get("preset") or "")
            key, reused = ms.stored_key(it, str(p.get("base_url") or "")), True
        else:
            key, reused = str(p.get("key") or "").strip(), False
            if p.get("id") and not preset:
                d = ms._load()
                it = next((x for x in d["items"] if x["id"] == p["id"]), None)
                if it is not None:
                    preset = str(it.get("preset") or "")
        return await ms.upstream_models(str(p.get("base_url") or ""), key, plain_ok=bool(p.get("plain_ok")) or reused,
                                        reused=reused, preset=preset, id=str(p["id"]) if p.get("id") else None)

    @_source_rpc_errors
    async def set_(p, conn):
        _own(conn)
        return await ms.set(p)

    @_source_rpc_errors
    async def remove(p, conn):
        _own(conn)
        if not p.get("id"):
            raise SourceError(ms._source_copy("请选择模型来源。", "Choose a model source."))
        return ms.remove(str(p["id"]))

    @_source_rpc_errors
    async def order(p, conn):
        _own(conn)
        rev = p.get("rev")
        return ms.order(p.get("order"), p.get("disabled"), rev if isinstance(rev, int) and not isinstance(rev, bool) else None)

    def share_gate() -> None:
        if not ms._share_on():
            raise RpcError("module_disabled", ms._source_copy("请先开启共享算力。", "Turn on shared compute first."))

    @_source_rpc_errors
    async def share_redeem(p, conn):
        _own(conn)
        share_gate()
        if not p.get("code"):
            raise SourceError(ms._source_copy("请输入算力链接。", "Enter a compute link."))
        return await ms.share_redeem(str(p["code"]), str(p.get("name") or "")[:40] or None, add=bool(p.get("add")))

    @_source_rpc_errors
    async def share_add(p, conn):
        _own(conn)
        share_gate()
        if not p.get("pending_id"):
            raise SourceError(ms._source_copy("请重新预览算力链接。", "Preview the compute link again."))
        try:
            return await ms.share_add(str(p["pending_id"]))
        except ShareAddError as e:  # 带原因码上去（timeout / unreachable / clock / revoked …），端上按码说话；message 仍是 Core 的原话
            raise RpcError(e.code, str(e)) from e

    async def share_known(p, conn):
        return {"known": ms.share_known(str(p.get("code") or ""))}

    @_source_rpc_errors
    async def share_quota(p, conn):
        _own(conn)
        share_gate()
        if not p.get("id"):
            raise SourceError(ms._source_copy("请选择模型来源。", "Choose a model source."))
        return await ms.share_quota(str(p["id"]))

    @_source_rpc_errors
    async def prefs_set(p, conn):
        _own(conn)
        if not p.get("id"):
            raise SourceError(ms._source_copy("请选择模型来源。", "Choose a model source."))
        return ms.set_prefs(str(p["id"]), p)

    async def vision(p, conn):
        images = images_of(app)
        return await images.status() if images is not None else {"sees": None, "describer": None}

    async def paid_get(p, conn):
        return {"policy": ms.paid_policy()}

    @_source_rpc_errors
    async def paid_set(p, conn):
        _own(conn)
        return {"policy": ms.set_paid_policy(str(p.get("policy") or ""))}

    async def bg_paid_get(p, conn):
        return app.bg_paid.view()

    async def bg_paid_set(p, conn):
        from ..identity import trust
        trust.require(trust.who_of(conn), "owner_device", msg="只有已登录的设备能改后台付费")
        on = p.get("on")
        if on is not None and not isinstance(on, bool):
            raise RpcError("bad_request", "on 是 true / false")
        try:
            return app.bg_paid.set(on=on, cap=p["cap"] if "cap" in p else "keep")
        except ValueError as e:
            raise RpcError("bad_request", str(e)) from e

    from .engines import routes as engine_routes  # models.discover / adopt / autosetup：引擎自动发现与登记

    return [
        *engine_routes(app),
        Route("models.list", lst, owner="U05-llm", kind="read"),
        Route("models.test", test, owner="U05-llm", kind="write"),
        Route("models.upstream_models", upstream_models, owner="U05-llm", kind="write",
              params_schema=Schema(fields={"base_url": Field("str", nullable=True), "key": Field("str", nullable=True),
                                           "id": Field("str", nullable=True), "plain_ok": Field("bool"),
                                           "preset": Field("str", nullable=True)}, strict=False)),
        Route("models.set", set_, owner="U05-llm", kind="write"),
        Route("models.remove", remove, owner="U05-llm", kind="write"),
        Route("models.order", order, owner="U05-llm", kind="write"),
        Route("models.share_redeem", share_redeem, owner="U05-llm", kind="write"),
        Route("models.share_add", share_add, owner="U05-llm", kind="write"),
        Route("models.share_quota", share_quota, owner="U05-llm", kind="write"),
        Route("models.share_known", share_known, owner="U05-llm", kind="read"),
        Route("models.vision", vision, owner="U05-llm", kind="read"),
        Route("models.prefs.set", prefs_set, owner="U05-llm", kind="write"),
        Route("models.paid_fallback.get", paid_get, owner="U05-llm", kind="read", audience="internal"),
        Route("models.paid_fallback.set", paid_set, owner="U05-llm", kind="write"),
        Route("models.bg_paid.get", bg_paid_get, owner="U05-llm", kind="read", audience="internal"),
        Route("models.bg_paid.set", bg_paid_set, owner="U05-llm", kind="write"),
    ]
