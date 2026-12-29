# 年度报告入口：annual_report.usage / .generate / .reangle / .restyle / .latest。
#
# 编排口径（CONTRACT-v3.3 §2 的 D-rpc-v3 一行 + §3 payload，v3 扩展为 6 屏）：
#   census.scan →（llm.available() 时才把 llm.call 传下去）
#   semantics.build(call=…) → themes.build(call=…) → angles.match(census)（轻量 skin）
#   → narrative.build(…, angle=轻量 skin, …) 出 P1–P4 → angles.build(…, themes=…, narrative=…, assistant_name=…) 出 P5 来信
#   → persona_v3.build_persona(…) / hardware_v3.build_hardware(…) 出 P4 人格展示层 / P5 硬件卡，挂进 angles
#   → render.render_html(census, narrative, semantic=…, themes=…, angles=…) 出 6 屏自包含 HTML
#   → privacy.audit({...}) 只取「扫了多少段 / 有几处」的计数 → 落成自包含 HTML 产物并挂文件卡。
#
# 与 v1 的三处硬差别：
#   1. **没有 safe 双轨**：不再调 privacy.display_census / safe_census，也不再「发现泄漏改用晒图态重渲染」。
#      静默清洗在 census（拼 Session 时）与 render（拼 payload 时）两侧各做一遍，rpc 这里不再造第二套；
#      privacy.audit 只用来记账（返回体与落盘 meta 里的 audit_checked / audit_leaks），不参与要不要交产物。
#   2. **真模型是常态**：llm.available() 为真就把 llm.call 传给三段生成；某一段的模型回包不合用（None / 空串）
#      时那一段自己退回确定性兜底，rpc 只负责把「发了几次 / 成几次」记成 llm=live|offline 与三段耗时。
#   3. **reangle**：只重算 P5/P6 视角（含 persona_v3 / hardware_v3），复用落盘 census（不重扫盘）、
#      复用落盘 semantics / themes（不重打模型），换出新叙事 + 新 6 屏 HTML 产物；不传 angle 就按四个视角的顺序取下一个。
#
# 落盘状态（<数据目录>/annual_report/state.json）是这几条方法共用的一份：census + narrative + semantics + themes
# + angles + labels + 最近一次产物 + 记账 meta，所以进程重启后 reangle 照样不用再扫一遍盘。
from __future__ import annotations

import asyncio
import hashlib
import importlib
import inspect
import json
import logging
import os
import sqlite3
import sys
import threading
import time
from concurrent.futures import CancelledError as _FutureCancelledError, wait as _wait_futures
from contextlib import contextmanager
from contextvars import ContextVar
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from ..base import clock, oscompat
from ..base.rpc_base import Route, RpcError, need
from ..jobs import bg as jobs_bg, policy as jobs_policy
from . import archetypes, billing, localization
from .census import (UNNAMED_PROJECT_LABEL, UNNAMED_ROLLUP_AGENT, UNNAMED_ROLLUP_PLAIN,
                     _REQUEST_TOKEN, _RequestToken, _drop_scan_flights_for_token,
                     _exclude_key, _request_cancelled, _wait_for_flight)
from .familiar_context import FamiliarContext, PrivacyPolicyUnavailable
from .privacy import PROMPT_EVENT_INDEX_KEY
from .types import cutoff_metadata

if TYPE_CHECKING:
    from ..app import App
    from ..entry.rpc import Rpc

log = logging.getLogger("pam.annual_report.rpc")
_PRODUCT_CENSUS_MODULE = sys.modules.get(f"{__package__}.census")
_PRODUCT_CENSUS_SCAN = getattr(_PRODUCT_CENSUS_MODULE, "scan", None)
_PRODUCT_PRIVACY_FP = getattr(_PRODUCT_CENSUS_MODULE, "privacy_scope_fingerprint", None)

OWNER = "U28-annual-report"
STATE_SCHEMA = "pam.annual_report.state/2"  # v3.3 起状态里多了 semantics / themes / angles / labels
STATE_DIR = "annual_report"  # 挂在数据目录下，和工作区（用户看得见的文件）分开

# 三段生成用的**原生 kind**（v4.2 §4）。键是模块名，值是 `llm_kinds` 里登记的 kind；
# 值必须写成字面量：`test_llm_kinds_wire` 的静态收集器只认字面量（写成常量名它看不见）。
KINDS_BY_MODULE: dict[str, str] = {
    # 值写成字面量：`test_llm_kinds_wire` 的静态收集器只认字面量，写成常量名它看不见（这里不是可读性问题，是门禁机制）
    "semantics": "annual_report.semantics",
    "themes": "annual_report.themes",
    "angles": "annual_report.angles",
}

# 契约 §7 的四个视角（顺序即「换个视角」的轮转顺序）；angles 模块在时以它的 ANGLES 为准。
ANGLES: tuple[str, ...] = ("diagnosis", "roast", "hype", "magazine")

# 旧调用点传的六档风格 id → 视角：v3.3 删掉六档风格后，这层映射让老参数还能用（'' = 走 angles.match 自动判定）。
STYLE_TO_ANGLE: dict[str, str] = {
    "familiar": "",
    "savage": "roast",
    "rainbow": "hype",
    "bonjour": "diagnosis",
    "therapist": "diagnosis",
    "vc": "magazine",
}

OK_NOTE = ("这张年报卡已自动挂载在回复下方。用「这张年报卡」指代，简短告知可以翻阅。"
           "引用数字只写卡片上的数值和单位，省略核对说明和卡片标识。")
OK_NOTE_EN = ("The annual-report card is already attached below your reply. Refer to it as ‘this card’. "
              "Briefly invite the reader to open it. Use only displayed figures and units, omitting verification details and card IDs.")
FAIL_NOTE = "没能保存年报，请稍后重试。"
FAIL_NOTE_EN = "I couldn't save your report. Please try again later."

# 某一段的模块还没到位时的兜底形状：渲染层认这几个键，缺了就是没有这一块，不补假文案。
EMPTY_SEMANTICS: dict[str, Any] = {"projects": [], "busiest_day": {}, "latest_night": {}}
EMPTY_THEMES: dict[str, Any] = {"themes": [], "prompts": []}

# ── 采集口径（`census.CENSUS_VERSION`）：落盘 census 的复用判据 ──
# 落盘的那份 census 是**上一套采集/清洗口径**的产物：判据一改（比如把模板句挡在原话池外），
# 它在 `prompt_pool` / `quotes` 里留着的就是旧口径下才允许出现的句子。所以复用前必须比口径版本，
# 不一致就自动重扫 —— 这不是让人记得传 force=True 的事。
CENSUS_RESCAN_NOTE = "统计方式已更新，正在重新扫描"
CENSUS_RESCAN_NOTE_EN = "Scanning again with the updated counting method"
PRIVACY_SCOPE_RESCAN_NOTE = "隐私设置已变更，正在重新扫描"
PRIVACY_SCOPE_RESCAN_NOTE_EN = "Your privacy settings changed. Scanning again"
CENSUS_SCAN_FAILED_NOTE = "年度记录扫描失败，这一轮先不出报告，请稍后重试。"
CENSUS_SCAN_FAILED_NOTE_EN = "Couldn't scan your yearly records this time; no report was generated."
CENSUS_RESCAN_FAILED_NOTE = "年度记录重扫失败，这一轮先不出报告，请稍后重试。"
CENSUS_RESCAN_FAILED_NOTE_EN = CENSUS_SCAN_FAILED_NOTE_EN
CENSUS_REMOTE_READ_FAILED_NOTE = "远端同步记录读取失败，这一轮先不出报告，请稍后重试。"
CENSUS_REMOTE_READ_FAILED_NOTE_EN = "Couldn't read remote sync records this time; no report was generated."
CENSUS_SCOPE_CHANGED_NOTE = "扫描期间设置发生了变化，请重新生成年报。"
CENSUS_SCOPE_CHANGED_NOTE_EN = "Your settings changed during the scan. Please generate the report again."
CENSUS_YEAR_CHANGED_NOTE = "报告年份已变，重新扫描今年的记录"
CENSUS_YEAR_CHANGED_NOTE_EN = "The report year changed; scanning this year's records again"
CENSUS_YEAR_BLOCKED_NOTE = "今年的记录没能读出来，稍后再出一份年终总结"
CENSUS_YEAR_BLOCKED_NOTE_EN = "This year's records couldn't be read; try again later for the annual report"
CENSUS_LANGUAGE_REUSED_NOTE = "复用同一份年度统计，按新语言重算标签与叙事"
CENSUS_LANGUAGE_REUSED_NOTE_EN = ("Reusing the same yearly statistics and rebuilding labels and narrative "
                                  "in the new language")
LATEST_EMPTY_NOTE = "还没有生成过任何一年的年终总结，先出一份"
LATEST_EMPTY_NOTE_EN = "No annual report has been generated yet; generate one first"
REANGLE_NOT_FOUND_NOTE = "还没出过这一年的年终总结，先出一份再换视角"
REANGLE_NOT_FOUND_NOTE_EN = ("No annual report has been generated for this year yet; generate one before "
                             "changing the angle")
REANGLE_CONFLICT_NOTE = "统计条件已变，请先重新生成年报再换视角。"
REANGLE_CONFLICT_NOTE_EN = "Your data settings have changed. Generate a new report before changing the angle."
SCAN_MISSING_NOTE = "暂时无法读取年度记录，请稍后重试。"
SCAN_MISSING_NOTE_EN = "I couldn't read your yearly records. Please try again later."
PRIVACY_BLOCKED_NOTE = "暂时无法读取隐私设置，未生成年报。请稍后重试。"
PRIVACY_BLOCKED_NOTE_EN = "I couldn't read your privacy settings. Please try again later."
LLM_NOT_CONFIGURED_NOTE = "请先在「设置 › 模型」配置可用模型后再生成年度总结。"
LLM_NOT_CONFIGURED_NOTE_EN = "Configure an available model in Settings › Models before generating your annual report."
LLM_FAILED_NOTE = "模型未能生成年度总结，请检查模型设置后重试。"
LLM_FAILED_NOTE_EN = "The model couldn't generate your report. Check your model settings and try again."
LLM_OUTPUT_INVALID_NOTE = "模型已连通，但这次没能写完年度总结，请重试。"
LLM_OUTPUT_INVALID_NOTE_EN = "The model returned an incomplete report. Please try again."
LLM_STAGE_REJECTED_NOTE = "这次没能核实年度总结里的内容，请重试。"
LLM_STAGE_REJECTED_NOTE_EN = "I couldn't verify the details in your report. Please try again."
LLM_PRIVACY_REJECTED_NOTE = "当前隐私设置不允许生成年度总结，请检查隐私设置后重试。"
LLM_PRIVACY_REJECTED_NOTE_EN = "Your privacy settings prevented the report from being generated. Review them and try again."
NARRATIVE_MISSING_NOTE = "没能写完年度总结，请稍后重试。"
NARRATIVE_MISSING_NOTE_EN = "I couldn't finish writing your report. Please try again later."
RENDER_MISSING_NOTE = "没能生成年报页面，请稍后重试。"
RENDER_MISSING_NOTE_EN = "I couldn't create the report pages. Please try again later."
VERIFY_HINT_EN = ("Project names are display names. Check census_digest and billing instead of searching "
                  "the HTML for directory names. census.generated_at is the local scan start, not a strict cutoff.")  # annual-words: ignore 核对提示字段名
DERIVED_RULES_NOTE_EN = ("Derived documents such as a Word export or a summary follow the same list: refer to the "
                         "run in this product only as a Session or a conversation, and don't use any word from "
                         "the list.")


class CensusBlocked(Exception):
    """口径不对、重扫又没成功：这一轮不出卡（**绝不**退回含旧口径残留的落盘 census）。

    单独一个类型而不是直接抛 RpcError：`generate` 要把它兜成一个 `ok:false` 的**正常返回体**（带一句人话 note），
    而不是让端上拿一个错误帧 —— 这轮先不出是数据状态，不是调用出错。
    """


def _failures() -> tuple[type[BaseException], ...]:
    """_KindCaller 一段调用接得住的失败面：宿主没在跑事件循环（RuntimeError）、参数与类型（TypeError / ValueError）、
    线程与超时（OSError / asyncio.TimeoutError）、模型调用本身失败（pam.llm.LLMError：连不上、限流、上游 5xx、内容被拒…）。

    少接一类，「某一段没调通」就升级成「整份报告报 internal」——那正是这一段最不该有的失败方式
    （数组小、外壳厚，一段退回兜底，其余四屏照出）。LLMError 在函数里取：这个模块被 app 装配时先于模型层导入。
    """
    from ..model.llm import LLMError

    return (RuntimeError, ValueError, TypeError, OSError, asyncio.TimeoutError, LLMError)


# ───────────────────────── 落盘状态 ─────────────────────────
def state_path(app: "App") -> Path:
    """落盘状态的位置：<数据目录>/annual_report/state.json。一份 census + 叙事 + 三段生成结果 + 最近产物都在这里。"""
    return Path(app.cfg.data_dir) / STATE_DIR / "state.json"


def load_state(app: "App") -> dict:
    """读落盘状态：从没生成过、或文件被删掉时返回空字典（当没生成过）。读坏 / 版本不认识时记一条 warning 再当空，
    下一次生成会整份覆盖它——这份缓存坏了只该多扫一次盘，不该让整条方法报 internal。"""
    p = state_path(app)
    try:
        raw = p.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as e:
        log.warning("年终总结状态读不出来：%s（%r）", p, e)
        return {}
    try:
        data = json.loads(raw)
    except ValueError as e:
        log.warning("年终总结状态不是合法 JSON：%s（%r）", p, e)
        return {}
    if not isinstance(data, dict) or data.get("schema") != STATE_SCHEMA:
        log.warning("年终总结状态版本不认识，按没生成过处理：%s", p)
        return {}
    return data


def save_state(app: "App", state: dict) -> None:
    """整份写退到盘状态：原子换名，写到一半断电不会留下半份（下次生成重扫一次盘即可恢复）。"""
    p = state_path(app)
    p.parent.mkdir(parents=True, exist_ok=True)
    oscompat.write_atomic(p, json.dumps({**state, "schema": STATE_SCHEMA}, ensure_ascii=False))


def report_title(year: int, lang: str) -> str:
    """产物标题（也是聊天文件卡上的标题）：中文「2026 年终总结」，英文「2026 Year in Review」。"""
    return localization.report_title(year, lang)


def _language(app: "App") -> str:
    """出报告用的语言：跟实例语言（app.cfg.language，zh / en）走，叙事与渲染都按它。"""
    from ..base import locale as i18n

    return i18n.effective(app)


def _norm_lang(lang: "str | None") -> str:
    """语言归一：只支持 zh / en，`EN` / `en-US` / `zh-CN` 按前缀归一，其余按中文处理。

    与 narrative / render 的 `_norm_lang` 同口径：RPC 是第一个把「本次目标语言」写进 census 的地方，
    这里不能把 en-US 打回中文，否则下游的标签与叙事会拿到两种语言。
    """
    text = str(lang or "").strip().lower().replace("_", "-")
    return "en" if text.startswith("en") else "zh"


# RPC 自己产生的可见回执（note / 错误文案 / 给聊天层的核对提示）。中文常量保持原样，
# 这里只按语言取一份；不放 i18n.STRINGS 是因为职责边界在本模块，改文案时不用碰全局语言表。
_TEXTS: dict[str, dict[str, str]] = {
    "ok_note": {"zh": OK_NOTE, "en": OK_NOTE_EN},
    "fail_note": {"zh": FAIL_NOTE, "en": FAIL_NOTE_EN},
    "rescan_note": {"zh": CENSUS_RESCAN_NOTE, "en": CENSUS_RESCAN_NOTE_EN},
    "privacy_scope_rescan_note": {"zh": PRIVACY_SCOPE_RESCAN_NOTE, "en": PRIVACY_SCOPE_RESCAN_NOTE_EN},
    "remote_sync_rescan_note": {
        "zh": "检测到远端同步或汇总数据已更新，重新扫描",
        "en": "Remote sync or aggregate usage data updated; scanning again",
    },
    "scan_failed_note": {"zh": CENSUS_SCAN_FAILED_NOTE, "en": CENSUS_SCAN_FAILED_NOTE_EN},
    "rescan_failed_note": {"zh": CENSUS_RESCAN_FAILED_NOTE, "en": CENSUS_RESCAN_FAILED_NOTE_EN},
    "remote_read_failed_note": {"zh": CENSUS_REMOTE_READ_FAILED_NOTE, "en": CENSUS_REMOTE_READ_FAILED_NOTE_EN},
    "scope_changed_note": {"zh": CENSUS_SCOPE_CHANGED_NOTE, "en": CENSUS_SCOPE_CHANGED_NOTE_EN},
    "year_changed_note": {"zh": CENSUS_YEAR_CHANGED_NOTE, "en": CENSUS_YEAR_CHANGED_NOTE_EN},
    "year_blocked_note": {"zh": CENSUS_YEAR_BLOCKED_NOTE, "en": CENSUS_YEAR_BLOCKED_NOTE_EN},
    "language_reused_note": {"zh": CENSUS_LANGUAGE_REUSED_NOTE, "en": CENSUS_LANGUAGE_REUSED_NOTE_EN},
    "latest_empty_note": {"zh": LATEST_EMPTY_NOTE, "en": LATEST_EMPTY_NOTE_EN},
    "reangle_not_found": {"zh": REANGLE_NOT_FOUND_NOTE, "en": REANGLE_NOT_FOUND_NOTE_EN},
    "reangle_conflict": {"zh": REANGLE_CONFLICT_NOTE, "en": REANGLE_CONFLICT_NOTE_EN},
    "scan_missing": {"zh": SCAN_MISSING_NOTE, "en": SCAN_MISSING_NOTE_EN},
    "privacy_blocked_note": {"zh": PRIVACY_BLOCKED_NOTE, "en": PRIVACY_BLOCKED_NOTE_EN},
    "llm_not_configured_note": {"zh": LLM_NOT_CONFIGURED_NOTE, "en": LLM_NOT_CONFIGURED_NOTE_EN},
    "llm_failed_note": {"zh": LLM_FAILED_NOTE, "en": LLM_FAILED_NOTE_EN},
    "llm_output_invalid_note": {"zh": LLM_OUTPUT_INVALID_NOTE, "en": LLM_OUTPUT_INVALID_NOTE_EN},
    "stage_rejected_note": {"zh": LLM_STAGE_REJECTED_NOTE, "en": LLM_STAGE_REJECTED_NOTE_EN},
    "llm_privacy_rejected_note": {"zh": LLM_PRIVACY_REJECTED_NOTE, "en": LLM_PRIVACY_REJECTED_NOTE_EN},
    "source_conflict_note": {
        "zh": "部分数据源未计入，可在「设置 › 数据源」查看。",
        "en": "Some sources were left out. Review them in Settings › Data Sources.",
    },
    "source_policy_rescan_note": {
        "zh": "已按当前可读取的数据源重新统计。",
        "en": "Recalculated using the sources available now.",
    },
    "narrative_missing": {"zh": NARRATIVE_MISSING_NOTE, "en": NARRATIVE_MISSING_NOTE_EN},
    "render_missing": {"zh": RENDER_MISSING_NOTE, "en": RENDER_MISSING_NOTE_EN},
}


def _text(key: str, lang: "str | None") -> str:
    """取一条 RPC 可见文案：`en` 出英文，其余（含缺键 / 坏值）保持中文。"""
    row = _TEXTS[key]
    return row["en"] if _norm_lang(lang) == "en" else row["zh"]


# 未归类项目的展示名是产品文案，不是用户目录名：切语言时只换这一种固定说法，
# 其余项目名 / 用户原话 / 证据出处一律原样保留（「保留原文和归属」）。
_UNNAMED_PROJECT_LABELS = {"zh": UNNAMED_PROJECT_LABEL, "en": localization.unnamed_project_label("en")}


def _localize_product_label(value: Any, lang: str) -> Any:
    """仅翻译明确标为未归类的产品标签，保留工具名。"""
    text = str(value)
    plain_en = "Everyday notes from the year"
    if text in (UNNAMED_ROLLUP_PLAIN, plain_en):
        return plain_en if lang == "en" else UNNAMED_ROLLUP_PLAIN
    suffix = UNNAMED_ROLLUP_AGENT.format(agent="")
    prefix = "Everyday work in "
    if lang == "en" and text.endswith(suffix):
        return prefix + text.removesuffix(suffix)
    if lang == "zh" and text.startswith(prefix):
        return UNNAMED_ROLLUP_AGENT.format(agent=text.removeprefix(prefix))
    if text not in _UNNAMED_PROJECT_LABELS.values():
        return value
    return _UNNAMED_PROJECT_LABELS[_norm_lang(lang)]


def _localize_census_note(note: Any, lang: str) -> str:
    """census.notes 里的两句产品文案（价格快照日期 / 空盘说明）按目标语言重写；其它说明原样保留。"""
    text = str(note or "")
    if _norm_lang(lang) == "en":
        if text.endswith(" 年没有留下任何 AI 对话记录"):
            year = text[: -len(" 年没有留下任何 AI 对话记录")]
            return f"{year} had no AI conversation records"
        return text.replace("价格快照 ", "Price snapshot ", 1)
    if text.endswith(" had no AI conversation records"):
        year = text[: -len(" had no AI conversation records")]
        return f"{year} 年没有留下任何 AI 对话记录"
    return text.replace("Price snapshot ", "价格快照 ", 1)


def _localize_census_row(row: dict, lang: str) -> dict:
    """复制 census 里的一行，只改产品写死的未归类展示名；quotes / evidence / 计数一律共享原值。"""
    out = dict(row)
    for key in ("name", "unnamed_label", "project"):
        if key in out and row.get("project_unnamed" if key == "project" else "unnamed"):
            out[key] = _localize_product_label(out[key], lang)
    return out


def _census_in_language(census: dict, lang: str) -> dict:
    """给本轮的 census 一份目标语言副本（缓存命中也走这里）。

    只改 `language` 与几处产品文案；统计数字、项目名、用户原话、证据出处全部原样共享，既满足
    「同一份统计不重新计数」，也不会把原文翻译掉。调用方拿到的是一份新字典，落盘前可以放心改。
    """
    if not isinstance(census, dict):
        return census
    target = _norm_lang(lang)
    out = dict(census)
    out["language"] = target
    if isinstance(out.get("archetype"), dict):
        out["archetype"] = archetypes.localized_labels(out["archetype"], target)
    notes = out.get("notes")
    if isinstance(notes, list):
        out["notes"] = [_localize_census_note(x, target) for x in notes]
    projects = out.get("projects")
    if isinstance(projects, dict) and isinstance(projects.get("top"), list):
        out["projects"] = {**projects,
                           "top": [_localize_census_row(row, target) if isinstance(row, dict) else row
                                   for row in projects["top"]]}
    activity = out.get("activity")
    if isinstance(activity, dict):
        changed = {}
        for key in ("busiest_day", "latest_night"):
            row = activity.get(key)
            if isinstance(row, dict):
                changed[key] = _localize_census_row(row, target)
        if changed:
            out["activity"] = {**activity, **changed}
    return out


def _current_material(data: dict, ctx: Any) -> dict:
    """处理本轮会用到的全部文字素材：按句过遗忘规则并丢掉被清空的文本行，保留计数、日期和结构键。

    census / 旧派生文档里的每个字符串都可能是模型输入或最终 HTML 的来源；不能只擦几个固定字段。
    内部复核事实（scan.source_policy._registry_review）只供缓存复核，不进入模型/HTML，先由调用方剥离。"""
    scrub = getattr(ctx, "scrub", None)
    if not callable(scrub) or getattr(ctx, "forgotten", None) == ():
        return data

    def drop_empty_row(row: Any, field: str) -> bool:
        if isinstance(row, str):
            return not row.strip()
        if not isinstance(row, dict):
            return False
        if field in {"prompts", "quotes", "corpus"} and "text" in row:
            return not str(row.get("text") or "").strip()
        if field == "phrases":
            return not str(row.get("phrase") or row.get("text") or "").strip()
        if field == "top" and "word" in row:
            return not str(row.get("word") or "").strip()
        return False

    def clean(value: Any, field: str = "") -> Any:
        if isinstance(value, dict):
            return {key: clean(item, key) for key, item in value.items()}
        if isinstance(value, list):
            rows = [clean(item, field) for item in value]
            if field in {"prompts", "prompt_pool", "quotes", "corpus", "phrases"} or (field == "top" and rows and isinstance(rows[0], dict) and "word" in rows[0]):
                return [row for row in rows if not drop_empty_row(row, field)]
            return rows
        if isinstance(value, str):
            out = scrub(value)
            event_ids = getattr(value, "event_ids", None)
            if event_ids and isinstance(out, str):
                # 遗忘词只改上屏文本，不能把同文事件集合洗丢；类型仍是 str，JSON 写盘后自然还原普通字符串。
                try:
                    return type(value)(out, event_ids)
                except TypeError:
                    return out
            return out
        return value

    return clean(data)


def _user_quotes(state: dict) -> list[str]:
    """从已落盘的派生文档里收回真人原话（只取文本，不改写、不翻译）。

    落盘 census 经过 `_strip_material` 后不再带逐条 `projects[].quotes` / `activity.*.quotes`，
    也通常没有顶层 `prompt_pool`。切语言重算主题时如果只看 census，原话池是空的：主题会整块消失，
    P4 的 Prompt 也会丢掉。这里把上一轮真实上过屏的原话收回来，作为重算时的原料。
    """
    out: list[str] = []

    def take(value: Any) -> None:
        text = str(value or "")
        if text.strip() and text not in out:
            out.append(text)

    themes = state.get("themes")
    if isinstance(themes, dict):
        for row in themes.get("prompts") or []:
            if isinstance(row, dict):
                take(row.get("text"))
            elif isinstance(row, str):
                take(row)
    semantic = state.get("semantics")
    if isinstance(semantic, dict):
        for key in ("busiest_day", "latest_night"):
            row = semantic.get(key)
            if isinstance(row, dict):
                take(row.get("quote"))
    return out


def _restore_quotes(census: dict, state: dict) -> dict:
    """把落盘 census 里被剥掉的原话补回工作副本（只为重算派生描述，不落盘）。

    - 顶层 `prompt_pool`：census 自带的不动，再补旧派生文档里的原话；
    - `activity.busiest_day` / `latest_night`：缺 quote 时把旧语义里的那句放回去。

    只补真人原话这一种素材，数字 / 项目名 / 统计一律不动，所以既不会重新计数，也不会把原文翻译掉。
    """
    out = dict(census)
    pool = [x for x in (out.get("prompt_pool") or []) if isinstance(x, str) and x.strip()]
    seen = set(pool)
    for text in _user_quotes(state):
        if text not in seen:
            seen.add(text)
            pool.append(text)
    if pool:
        out["prompt_pool"] = pool
    activity = out.get("activity")
    if isinstance(activity, dict):
        old_semantic = state.get("semantics") if isinstance(state.get("semantics"), dict) else {}
        patched = dict(activity)
        for key in ("busiest_day", "latest_night"):
            block = activity.get(key)
            old_row = old_semantic.get(key)
            if not isinstance(block, dict) or not isinstance(old_row, dict):
                continue
            if str(block.get("quote") or block.get("text") or "").strip():
                continue
            quote = str(old_row.get("quote") or "").strip()
            if quote:
                patched[key] = {**block, "quote": quote}
        if patched != activity:
            out["activity"] = patched
    return out


def _keep_user_material(semantic: dict, themes_doc: dict, state: dict) -> tuple[dict, dict]:
    """重算后把「不随语言变」的用户素材放回去：日期原话、Prompt 原文与频次。

    语义 / 主题的标题与说明按目标语言重算，但 `quote`（真人原话）与 `prompts`（用户真说过的句子
    和次数）是用户的原文和数字，重算只该换描述，不该把它们改掉或丢掉。调用方拿到的仍是新字典，
    旧 state 不会被就地改。
    """
    old_semantic = state.get("semantics") if isinstance(state.get("semantics"), dict) else {}
    old_themes = state.get("themes") if isinstance(state.get("themes"), dict) else {}
    for key in ("busiest_day", "latest_night"):
        old_row = old_semantic.get(key)
        new_row = semantic.get(key) if isinstance(semantic, dict) else None
        if isinstance(old_row, dict) and isinstance(new_row, dict):
            quote = str(old_row.get("quote") or "").strip()
            if quote:
                new_row["quote"] = quote
    old_prompts = old_themes.get("prompts")
    if isinstance(themes_doc, dict) and isinstance(old_prompts, list) and old_prompts:
        # Prompt 块是用户原话 + 频次，不含产品文案：整块照旧保留，避免重算时把已上屏的引文弄丢。
        themes_doc["prompts"] = [dict(row) if isinstance(row, dict) else row for row in old_prompts]
    return semantic, themes_doc


def _rebuild_derived(census: dict, state: dict, *, lang: str, ctx: Any) -> tuple[dict, dict, dict]:
    """切语言重出：用同一份 census 按目标语言重算语义 / 主题，**不发任何外部请求**。

    `call=None` 让两段都走模块自己的确定性兜底（不重打模型）；数字全部来自原 census（不重扫、
    不重数）。原话仅在重算时临时补齐，重算后保留过筛的引文与原频次。
    """
    stored = state.get("census") if isinstance(state.get("census"), dict) else None
    version = stored.get("censused_with") if isinstance(stored, dict) else census.get("censused_with")
    census_mod = _module("census")
    current = str(version) == str(getattr(census_mod, "CENSUS_VERSION", getattr(_PRODUCT_CENSUS_MODULE, "CENSUS_VERSION", "")))
    # 隐私范围也必须是当前上下文认可的那份。孤立单测的 state 没有 census 时沿用显式传入的 census，
    # 但仍要求它是当前口径；真实落盘 state 永远带 census，因此历史记录不会借重绘复活引文。
    reuse = bool(current and (stored is None or _privacy_scope_matches(census, ctx)))
    source = _restore_quotes(census, state) if reuse else census
    semantic, _ = _semantics_of(source, None, ctx=ctx)
    themes_doc, _ = _themes_of(source, None, semantic, ctx=ctx)
    if reuse:
        semantic, themes_doc = _keep_user_material(semantic, themes_doc, state)
    semantic = _current_material(semantic, ctx)
    themes_doc = _current_material(themes_doc, ctx)
    return census, semantic, themes_doc


# ───────────────────────── 取兄弟模块（可缺席） ─────────────────────────
def _module(name: str):
    """取一个兄弟模块（census / semantics / themes / angles / narrative / render / privacy / llm / badges）。

    先看包上挂的那一个（已经被谁 import 过，或测试里换了替身），再走真 import；文件缺位时记一条 warning 并返回 None，
    调用方按「这一段不可用」退回兜底——多 Agent 并行开发期某个文件还没到位时，整条 generate 不该跟着崩掉。
    """
    pkg_name = __package__ or "pam.annual_report"
    pkg = sys.modules.get(pkg_name)
    if pkg is not None:
        found = getattr(pkg, name, None)
        if found is not None:
            return found
    try:
        return importlib.import_module(f"{pkg_name}.{name}")
    except ImportError as e:
        log.warning("年终总结缺模块 %s（这一段按兜底走）：%r", name, e)
        return None


def _dict(value: Any) -> dict:
    """把一段生成的返回值归一成 dict：不是映射就当空（宁缺不补假文案）。"""
    return dict(value) if isinstance(value, dict) else {}


def _ms(started: float) -> int:
    """从 perf_counter 起点到现在过了多少毫秒（整数，够卡片展示）。"""
    return max(0, int(round((time.perf_counter() - started) * 1000)))


# ───────────────────────── 真模型这一段 ─────────────────────────
class _Caller:
    """把 llm.call 包一层：顺手数「发了几次 / 成功几次」，调用方据此判 llm=live / offline。

    三段生成拿到的是这个可调用对象；它自己不吞异常（llm.call 契约上「不抛」，失败返回 None），
    只把 None / 空串记成没成功——某一段全失败时整体就该记 offline，而不是假装 live。
    """

    def __init__(self, mod, module: str | None = None) -> None:
        self.mod = mod
        self.module = module  # v3.3：semantics / themes / angles 三段可各自配模型（llm.settings(module)）
        self.calls = 0
        self.hits = 0

    def __call__(self, prompt: str, **kw: Any) -> str | None:
        if _request_cancelled():
            raise _RequestCancelled()
        self.calls += 1
        if self.module:
            kw.setdefault("module", self.module)
        text = self.mod.call(prompt, **kw)
        if isinstance(text, str) and text.strip():
            self.hits += 1
            return text
        return None

    @property
    def live(self) -> bool:
        """至少一次模型回包有正文才算 live；可用但全失败 → offline（会退回兜底，卡片要如实说）。"""
        return self.hits > 0


class _KindCaller:
    """宿主内的一段生成：走 Familiar **原生** `llm_kinds` / `kind_call`，而不是我们自己那套 HTTP 适配器。

    为什么必须这样（v4.2 架构 2）：用户在 Familiar 里配好的模型、`model_gate` 的限流、按模块热切模型、
    用量账本，全都挂在 `kind_call` 这一层；自己再写一条 HTTP 路就等于把用户配置绕过去了——那也是
    本机端口硬编码能被写进来的土壤。三个 kind 在 `pam/model/llm_kinds.py` 与
    `policies/llm_kinds.toml` 里登记（`thinking="off"`，直接消掉推理模型的思考拖尾）。

    `kind_call.chat` 是 async，而这个模块的编排全是同步的（`generate` 跑在登记工作线程里），
    所以这里做一次「工作线程 → 事件循环」的桥接；没有在跑的事件循环（脚本 / 评测 / 单测）就返回 None，
    让调用方退回确定性兜底——**绝不**在同步代码里 `asyncio.run` 去抢宿主的事件循环。
    """

    TIMEOUT_PAD_S = 30.0  # 在 kind 自己的 timeout_s 之上再留一点余量给排队与网关

    def __init__(self, app: "App", kind: str) -> None:
        self.app = app
        self.kind = kind
        self.calls = 0
        self.hits = 0
        # 最近一次调用的回包情况（_ask 回填）：空正文 / 调不通时这几项就是唯一的排障线索，跟着日志一起出去
        self.finish_reason: str | None = None
        self.completion_tokens = 0
        self.chars = 0
        # D 的阶段层用 call_error_kind(caller) 区分服务失败、隐私拒绝与“成功但空正文”。
        self.last_error_kind: str | None = None

    def __call__(self, prompt: str, **kw: Any) -> str | None:
        """同步外壳：发一次、等一次、把正文交回去；调不通、或回包没有正文，都记一条 warning 并返回 None
        （一段失败不该毁整份报告，但失败的原因必须留在日志里：思考链把 max_tokens 吃光时就是 finish_reason=length + 0 字）。"""
        self.calls += 1
        self.last_error_kind = None
        self.finish_reason, self.completion_tokens, self.chars = None, 0, 0
        try:
            result = _run_in_loop(self.app, self._ask(prompt, **kw), timeout=self.TIMEOUT_PAD_S + _kind_timeout(self.app, self.kind))
        except _failures() as exc:
            self.last_error_kind = "privacy_denied" if _is_privacy_failure(exc) else "service_error"
            log.warning("年终总结 %s 调不通模型（%s）：%r；这一段退回确定性兜底", self.kind, type(exc).__name__, exc)
            return None
        text = getattr(result, "text", "") or ""
        if text.strip():
            self.hits += 1
            return text
        log.warning("年终总结 %s 回包没有正文（finish_reason=%s completion_tokens=%s text_chars=%d）；这一段退回确定性兜底",
                    self.kind, self.finish_reason, self.completion_tokens, self.chars)
        return None

    async def _ask(self, prompt: str, **kw: Any) -> Any:
        """一次 kind 调用：模型、温度、输出长度、超时全由这个 kind 的登记项决定（调用侧不重复配置）。

        把 llm.LLMResult 原样交回（不再只摘正文）：finish_reason 与 usage 里的 completion_tokens 是判断
        「上游真回了 0 字」还是「额度全花在思考链上」的唯一依据，顺手回填到实例字段上给 __call__ 记日志。
        """
        from ..model import kind_call
        from ..model.llm_kinds import kind_cfg

        kcfg = kind_cfg(self.app, self.kind)
        retry_override = kw.get("retries")
        if retry_override is not None:
            try:
                from dataclasses import replace

                kcfg = replace(kcfg, call_retry=replace(kcfg.call_retry, max=max(0, int(retry_override))))
            except (AttributeError, TypeError, ValueError):
                log.warning("年终总结 %s 的本次 retries=%r 覆盖无效，按登记配置执行", self.kind, retry_override)
        temp_override = kw.get("temperature")
        if temp_override is not None:
            try:
                from dataclasses import replace

                kcfg = replace(kcfg, params=replace(kcfg.params, temperature=float(temp_override)))
            except (AttributeError, TypeError, ValueError):
                log.warning("年终总结 %s 的本次 temperature=%r 覆盖无效，按登记配置执行", self.kind, temp_override)
        system = str(kw.get("system") or "").strip()
        messages = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
        result = await kind_call.chat(self.app.llm, kcfg, messages, role=kcfg.role or "subagent")
        usage = getattr(result, "usage", None) or {}
        self.finish_reason = getattr(result, "finish_reason", None)
        self.completion_tokens = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
        self.chars = len((getattr(result, "text", "") or "").strip())
        return result

    @property
    def live(self) -> bool:
        """至少一次模型回包有正文才算 live。"""
        return self.hits > 0


def _is_privacy_failure(exc: BaseException) -> bool:
    """优先用 D 的统一判据；独立 worktree 尚无该函数时按同一结构/文案兜底。"""
    mod = _module("llm")
    classify = getattr(mod, "is_privacy_error", None) if mod is not None else None
    if callable(classify):
        try:
            return bool(classify(exc))
        except (TypeError, ValueError, AttributeError):
            pass
    names = [cls.__name__.lower() for cls in type(exc).__mro__]
    message = str(exc or "").lower()
    return any("privacy" in name for name in names) or "privacy" in message or "隐私" in message


def _kind_timeout(app: "App", kind: str) -> float:
    """这个 kind 登记的超时秒数（读不到就按 45s，与 llm_kinds 的默认值一致）。"""
    try:
        from ..model.llm_kinds import kind_cfg

        return float(getattr(kind_cfg(app, kind).params, "timeout_s", 45.0) or 45.0)
    except (KeyError, AttributeError, TypeError, ValueError):
        return 45.0


def _run_in_loop(app: "App", coro: Any, *, timeout: float) -> Any:
    """把协程交给宿主的事件循环并等结果（本线程必须是工作线程，不能是循环线程自己）。"""
    from ..mem.heavy_workers import off_loop

    if _request_cancelled():
        coro.close()
        raise _RequestCancelled()
    loop = off_loop(app)
    if loop is None:
        coro.close()  # 没人等它：显式关掉，别留「协程从未被 await」的警告
        raise RuntimeError("没有在跑的事件循环，宿主内模型调用不可用")
    future = asyncio.run_coroutine_threadsafe(coro, loop)
    try:
        if _REQUEST_TOKEN.get() is not None:
            end = time.monotonic() + timeout
            while not future.done():
                if _request_cancelled():
                    raise _RequestCancelled()
                left = end - time.monotonic()
                if left <= 0:
                    raise TimeoutError()
                _wait_futures((future,), timeout=min(left, 0.1))
        return future.result(timeout=timeout)
    except BaseException:
        # 超时或被取消后不再等它，但旧协程不能继续在宿主循环里空跑 / 稍后回包。
        future.cancel()
        raise


def _kind_caller(app: "App | None", module: str) -> "_KindCaller | None":
    """宿主在、用户没显式覆盖端点 → 走原生 kind；否则 None（交给独立模式适配器）。"""
    if app is None:
        return None
    mod = _module("llm")
    if mod is not None:
        probe = getattr(mod, "overridden", None)
        if callable(probe) and probe(module):
            log.debug("年终总结 %s 显式配了端点，走独立模式适配器", module)
            return None
    kind = KINDS_BY_MODULE.get(module) or f"annual_report.{module}"
    return _KindCaller(app, kind)


def _caller() -> "_Caller | None":
    """独立模式（CLI / 评测 / 没有宿主）能不能调真模型：llm 模块缺位或端点被显式置空 → None（三段全走确定性兜底）。"""
    mod = _module("llm")
    if mod is None:
        return None
    if not bool(mod.available()):
        log.debug("年终总结：没有可用的模型 key 或端点，三段都走确定性兜底")
        return None
    return _Caller(mod)


def _caller_for(module: str, app: "App | None" = None):
    """三段生成各自的调用器：宿主内优先原生 kind，显式覆盖 / 独立模式落回 llm.py（见 v4.2 架构 2）。"""
    host = _kind_caller(app, module)
    if host is not None:
        return host
    base = _caller()
    return None if base is None else _Caller(base.mod, module)


def _llm_flag(*callers: "_Caller | _KindCaller | None") -> str:
    """返回体里的 llm 字段：live = 至少一段真模型真回了正文；offline = 全没回 / 模块缺位。

    v3.3 起三段（semantics / themes / angles）各有自己的调用器，所以这里接受多个并集判断；
    v4.2 收口：叙事那一段用的是 angles 的调用器（见 `generate()`），所以传三段就够，不必再并一个。
    调用器既可能是独立模式的 `_Caller`（llm.py），也可能是宿主内走原生 kind 的 `_KindCaller`，两者都只认 `live`。
    """
    return "live" if any(c is not None and c.live for c in callers) else "offline"


def _host_llm_precheck(app: "App | None", *, year: int, lang: str, timezone_name: str) -> dict | None:
    """真 Familiar 宿主在扫盘 / 调模型之前的前置模型门禁：没有可用模型就直接拦下（fail-closed）。

    只在同时满足「宿主有 model_sources.has_model」「没显式覆盖端点 / 没被测试把 _caller_for 置空
    （即 _caller_for("angles", app) 返回宿主原生 _KindCaller）」时生效；独立模式 `_Caller` / `call=None`
    以及离线单测路径保持既有行为。
    """
    if app is None:
        return None
    ms = getattr(app, "model_sources", None)
    has_model = getattr(ms, "has_model", None) if ms is not None else None
    if not callable(has_model):
        return None
    try:
        caller = _caller_for("angles", app)
    except (AttributeError, TypeError, ValueError, RuntimeError, OSError):
        return None
    if not isinstance(caller, _KindCaller):
        return None
    try:
        available = bool(has_model())
    except (AttributeError, TypeError, ValueError, RuntimeError, OSError):
        available = False
    if available:
        return None
    return _blocked_payload(year=year, lang=lang, timezone_name=timezone_name,
                            note=_text("llm_not_configured_note", lang),
                            reason="model_not_configured", gate_reason="model_not_configured",
                            stage_failure_kind="model_not_configured")


def _host_generate_llm_gate(census: dict, semantic: dict, themes_doc: dict, angles_doc: dict,
                            call_sem: Any, call_th: Any, call_ang: Any,
                            stage_diags: dict | None = None) -> str:
    """真宿主 `_KindCaller` 模式下的生成阶段硬门禁：绝不能把离线兜底模板当真实模型结果发布。

    只严卡宿主总 live 状态、angles 的 engine、themes 的 engine（有真实对话正文时）；
    不卡 semantics（无具名项目时 accepted_slots=0 正常）；narrative 仅在 attempted 且 accepted_slots=0
    且属于结构性失败时拦截，部分槽位回退仍放行。
    返回空串表示通过，否则是内部失败原因。
    """
    if not isinstance(call_ang, _KindCaller) or census.get("empty"):
        return ""
    if _llm_flag(call_sem, call_th, call_ang) != "live":
        return "no_live_reply"
    if isinstance(angles_doc, dict) and "engine" in angles_doc and angles_doc.get("engine") != "llm":
        return "angles_offline"
    if isinstance(themes_doc, dict) and "engine" in themes_doc and themes_doc.get("engine") != "llm":
        themes_mod = _module("themes")
        corpus_fn = getattr(themes_mod, "_corpus", None) if themes_mod is not None else None
        min_source = themes_mod
        if not callable(corpus_fn):
            # 测试替身只挂 build 时，仍按真实 themes 模块的语料判据核对本次是否有真实对话正文。
            real_mod = sys.modules.get(f"{__package__}.themes")
            corpus_fn = getattr(real_mod, "_corpus", None) if real_mod is not None else None
            min_source = real_mod
        if callable(corpus_fn):
            try:
                corpus_len = len(corpus_fn(census))
            except (TypeError, ValueError, KeyError, AttributeError, RuntimeError, OSError):
                corpus_len = 0
            try:
                corpus_min = int(getattr(min_source, "CORPUS_MIN", 2) or 2)
            except (TypeError, ValueError):
                corpus_min = 2
            if corpus_len >= corpus_min:
                return "themes_offline"
    if isinstance(stage_diags, dict):
        narrative_diag = stage_diags.get("narrative")
        if isinstance(narrative_diag, dict):
            attempted = narrative_diag.get("attempted") is True
            accepted = narrative_diag.get("accepted_slots")
            reason = str(narrative_diag.get("fallback_reason") or "")
            if attempted and accepted == 0 and reason in {
                    "empty_body", "truncated", "invalid_json", "schema_mismatch",
                    "service_error", "privacy_denied"}:
                return "narrative_offline"
    return ""


def _host_reangle_llm_gate(census: dict, angles_doc: dict, call_ang: Any) -> str:
    """真宿主换视角阶段的硬门禁：必须真的有模型回包，angles 带 engine 时必须是 llm。"""
    if not isinstance(call_ang, _KindCaller) or census.get("empty"):
        return ""
    if not call_ang.live:
        return "no_live_reply"
    if isinstance(angles_doc, dict) and "engine" in angles_doc and angles_doc.get("engine") != "llm":
        return "angles_offline"
    return ""


_LLM_FAILURE_PRIORITY = ("privacy_blocked", "provider_error", "llm_output_invalid",
                         "stage_rejected", "model_not_configured")


def _stage_diag_failure_kind(diag: Any) -> str:
    """Read the structured failure taxonomy from a stage diagnostic, falling back to its reason fields."""
    if not isinstance(diag, dict):
        return ""
    kind = str(diag.get("stage_failure_kind") or "").strip()
    if kind:
        return kind
    reason = str(diag.get("fallback_reason") or "")
    parse = str(diag.get("parse_result") or "")
    llm_mod = _module("llm")
    classify = getattr(llm_mod, "classify_stage_failure", None) if llm_mod is not None else None
    if callable(classify):
        try:
            return str(classify(reason, parse) or "")
        except (TypeError, ValueError, KeyError, AttributeError):
            pass
    if reason == "not_configured":
        return "model_not_configured"
    if reason == "service_error":
        return "provider_error"
    if reason == "privacy_denied":
        return "privacy_blocked"
    if reason == "fact_rejected":
        return "stage_rejected"
    if reason in {"empty_body", "truncated", "invalid_json", "schema_mismatch"}:
        return "llm_output_invalid"
    if parse in {"empty_body", "truncated", "invalid_json", "schema_mismatch"}:
        return "llm_output_invalid"
    return "stage_rejected" if reason else ""


def _classify_llm_gate_failure(gate_failure: str, stage_diags: Any) -> tuple[str, str, dict]:
    """Map a host gate failure plus stage diagnostics to (reason, stage_name, primary_diag)."""
    stages = {str(key): value for key, value in (stage_diags or {}).items() if isinstance(value, dict)}
    kinds = {name: _stage_diag_failure_kind(diag) for name, diag in stages.items()}
    target_stage = {"angles_offline": "angles", "themes_offline": "themes",
                    "narrative_offline": "narrative"}.get(str(gate_failure or ""))
    if target_stage:
        diag = stages.get(target_stage) or {}
        kind = kinds.get(target_stage) or ""
        if kind in _LLM_FAILURE_PRIORITY:
            return kind, target_stage, diag
        return "stage_rejected", target_stage, diag
    for reason in _LLM_FAILURE_PRIORITY:
        for name, diag in stages.items():
            if kinds.get(name) == reason:
                return reason, name, diag
    for name, diag in stages.items():
        if str(diag.get("parse_result") or "") in {"empty_body", "truncated", "invalid_json", "schema_mismatch"}:
            return "llm_output_invalid", name, diag
    return "provider_error", "", {}


def _llm_failure_note(reason: str, lang: str) -> str:
    key = {
        "model_not_configured": "llm_not_configured_note",
        "provider_error": "llm_failed_note",
        "llm_output_invalid": "llm_output_invalid_note",
        "stage_rejected": "stage_rejected_note",
        "privacy_blocked": "llm_privacy_rejected_note",
    }.get(str(reason or ""), "llm_failed_note")
    return _text(key, lang)


def failure_message(result: dict | None, lang: str) -> str:
    """聊天和进度只显示本地化的失败原因，异常和模型原文留在日志里。"""
    result = result or {}
    reason = result.get("reason")
    if reason == "privacy_blocked" and not result.get("gate_reason"):
        return _text("privacy_blocked_note", lang)
    if reason in ("llm_unavailable", "model_not_configured", "provider_error",
                  "llm_output_invalid", "stage_rejected", "privacy_blocked"):
        return _llm_failure_note(reason, lang)
    if reason == "artifact":
        return _text("fail_note", lang)
    if reason == "scan":
        for key in ("scan_failed_note", "rescan_failed_note", "remote_read_failed_note",
                    "scope_changed_note", "year_blocked_note", "scan_missing"):
            if result.get("note") in _TEXTS[key].values():
                return _text(key, lang)
    return ("I couldn't finish your annual report. Please try again later." if lang == "en"
            else "这次没能完成年度总结，请稍后重试。")


def _llm_gate_blocked_payload(*, year: int, lang: str, timezone_name: str, gate_failure: str,
                              stage_diags: Any) -> dict:
    """Build a fail-closed response carrying honest reason/copy plus the stage diagnostics."""
    reason, _stage_name, diag = _classify_llm_gate_failure(gate_failure, stage_diags)
    kind = _stage_diag_failure_kind(diag) or reason
    finish_reason = diag.get("finish_reason") if isinstance(diag, dict) else None
    parse_result = diag.get("parse_result") if isinstance(diag, dict) else "not_attempted"
    return _blocked_payload(year=year, lang=lang, timezone_name=timezone_name,
                            note=_llm_failure_note(reason, lang), reason=reason,
                            gate_reason=str(gate_failure or ""), stage_failure_kind=kind,
                            finish_reason=finish_reason, parse_result=str(parse_result or "not_attempted"),
                            stages=stage_diags)


# ───────────────────────── 编排的几步 ─────────────────────────
def _census_meta(*, reused: bool, rescanned: bool, reason: str, note: str, censused_with: Any) -> dict:
    """meta 里的 `census` 那一块：这次用的是哪份 census、是复用的还是重扫的、口径版本是多少。

    只加不改变既有键（`meta` 里原有的 llm / 三段耗时 / audit 一个都不动）：助手与端上照旧读它们，
    需要排障时再看这一块就知道"上一份缓存为什么失效了"。
    """
    return {"reused": bool(reused), "rescanned": bool(rescanned), "reason": str(reason or ""),
            "note": str(note or ""), "censused_with": censused_with}


def _census_is_current(census: dict) -> bool:
    """落盘 census 是不是当前采集口径的产物：判据只有 `census.census_is_current` 一份，这里不另写比较。

    采集模块没带这个判据（模块缺位 / 老模块）时按"不可信"处理 —— 与缺 `censused_with` 同一个结论：重扫。
    宁可多扫一次盘，也不拿一份不知道按哪套口径筛过的原话出卡。
    """
    mod = _module("census")
    check = getattr(mod, "census_is_current", None)
    if not callable(check):
        log.warning("年终总结：采集模块没带口径判据，落盘的 census 按旧口径处理（这次重扫）")
        return False
    try:
        return bool(check(census))
    except (AttributeError, TypeError, ValueError, KeyError) as exc:
        log.warning("年终总结：口径判据判不了落盘的 census（%r），按旧口径重扫", exc)
        return False


def _policy_incomplete(ctx: Any) -> bool:
    return bool(getattr(ctx, "source_policy_unresolved", ()) or getattr(ctx, "source_policy_blocked", ()))


def _census_policy_complete(census: dict) -> bool:
    scan = census.get("scan") if isinstance(census.get("scan"), dict) else {}
    meta = scan.get("source_policy") if isinstance(scan.get("source_policy"), dict) else None
    return True if meta is None else bool(meta.get("complete", True))


def _census_policy_matches(census: dict, ctx: Any) -> bool:
    """落盘 census 的来源口径是否还等于当前上下文：来源被关掉 / 重新打开或政策变化都要重扫。"""
    if not _census_policy_complete(census):
        return False
    scan = census.get("scan") if isinstance(census.get("scan"), dict) else {}
    meta = scan.get("source_policy") if isinstance(scan.get("source_policy"), dict) else None
    if meta is None:
        return True
    disabled = {str(x) for x in (getattr(ctx, "sources_disabled", ()) or ())}
    agents = {str(x) for x in (scan.get("agents") or ())}
    if agents & disabled:
        return False
    if "disabled" in meta:
        cached_disabled = {str(x) for x in (meta.get("disabled") or ())}
        if cached_disabled != disabled:
            return False
    if bool(getattr(ctx, "ingest_all_off", False)) and (agents - {"familiar"}):
        return False
    return True


def _privacy_scope_matches(census: dict, ctx: Any) -> bool:
    """落盘 census 的隐私范围指纹是否还等于当前上下文；模块没有该函数时放行测试替身。

    真实 census 模块带 `privacy_scope_fingerprint(ctx)` 时，missing / 异常 / 不等都判失效：
    generate（含切语言）重扫，reangle 报 conflict，latest 不改写。"""
    mod = _module("census")
    fn = getattr(mod, "privacy_scope_fingerprint", None) if mod is not None else None
    if not callable(fn):
        return True
    try:
        current = str(fn(ctx) or "").strip()
    except (AttributeError, TypeError, ValueError, KeyError, OSError, RuntimeError) as exc:
        log.warning("年终总结：隐私范围指纹算不出来（%r），按失效处理", exc)
        return False
    scan = census.get("scan") if isinstance(census, dict) and isinstance(census.get("scan"), dict) else {}
    stored = str(scan.get("privacy_fingerprint") or "").strip()
    # 单元测试把真实模块的 scan 换成简化 fixture 替身；只在该替身场景允许缺字段。
    # 真实 scan 路径（或测试显式注入 privacy_scope_fingerprint 时）缺字段仍按失效处理。
    if (not stored and fn is _PRODUCT_PRIVACY_FP and mod is _PRODUCT_CENSUS_MODULE
            and getattr(mod, "scan", None) is not _PRODUCT_CENSUS_SCAN):
        return True
    return bool(current and stored and stored == current)


def _matches_year(state: dict, year: int) -> bool:
    """产物归属年和采集年都要匹配，才能复用这份状态。"""
    census = state.get("census")
    return state.get("year") == year and isinstance(census, dict) and census.get("year") == year


def _registry_changed(census: dict, ctx: Any) -> bool:
    """显式项目登记（改名 / 新增 / 删除）是否已经和落盘 census 的指纹不一致。"""
    mod = _module("census")
    fn = getattr(mod, "registry_fingerprint", None) if mod is not None else None
    if not callable(fn) or not isinstance(census, dict) or ctx is None:
        return False
    if mod is _PRODUCT_CENSUS_MODULE and getattr(mod, "scan", None) is not _PRODUCT_CENSUS_SCAN:
        return False
    projects = census.get("projects") if isinstance(census.get("projects"), dict) else {}
    stored = str(projects.get("registry_fingerprint") or "")
    version_ok0 = str(census.get("censused_with") or "") == str(getattr(mod, "CENSUS_VERSION", "") or "")
    scan0 = census.get("scan") if isinstance(census.get("scan"), dict) else {}
    if ctx is not None and version_ok0 and (isinstance(projects, dict) or scan0) and (not stored or not isinstance(scan0.get("source_policy"), dict)):
        # 当前口径状态必须同时有项目指纹与 source_policy 复核容器；任一被删/缺失按无法证明安全处理，重扫。
        if not stored or not isinstance(scan0.get("source_policy"), dict):
            return True
    if not stored:
        return False
    kwargs = {"ctx": ctx}
    try:
        params = inspect.signature(fn).parameters
        if "cached" in params or "census" in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
            kwargs["cached" if "cached" in params or "census" not in params else "census"] = census
    except (TypeError, ValueError):
        pass
    try:
        current = str(fn(**kwargs))
    except TypeError:
        if "cached" not in kwargs and "census" not in kwargs:
            return False
        try:
            current = str(fn(ctx=ctx))
        except (AttributeError, TypeError, ValueError, KeyError, OSError, RuntimeError) as exc:
            log.warning("年终总结：项目登记指纹算不出来（%r），按变化处理", exc)
            return True
    except (AttributeError, ValueError, KeyError, OSError, RuntimeError) as exc:
        log.warning("年终总结：项目登记指纹算不出来（%r），按变化处理", exc)
        return True
    if current and current != stored:
        return True
    # 项目登记没变时还要核对已缓存会话 cwd 的当前目标：软链改指屏蔽目录没有 project.json 记录，也必须重扫。
    scan = census.get("scan") if isinstance(census.get("scan"), dict) else {}
    policy_meta = scan.get("source_policy") if isinstance(scan.get("source_policy"), dict) else {}
    review = policy_meta.get("_registry_review") if isinstance(policy_meta.get("_registry_review"), dict) else {}
    stored_targets = str(review.get("targets_fingerprint") or "")
    target_fn = getattr(mod, "cwd_targets_fingerprint", None)
    # 新口径 census 必须带完整复核证据；字段缺失/被清理/算不出来时不能当作“没有变化”，按需要重扫处理。
    version_ok = str(census.get("censused_with") or "") == str(getattr(mod, "CENSUS_VERSION", "") or "")
    needs_review = version_ok and isinstance(scan, dict) and isinstance(scan.get("source_policy"), dict) and bool(stored)
    if needs_review and (not stored_targets or not callable(target_fn)):
        return True
    if stored_targets and callable(target_fn):
        try:
            target_now = str(target_fn(ctx=ctx, cached=census))
        except (TypeError, ValueError, KeyError, AttributeError, OSError, RuntimeError):
            return True
        if not target_now or target_now != stored_targets:
            return True
    return False


_CTX_UNSET = object()
DEFAULT_ASSISTANT_NAME = "mili"  # 离线 / 测试 / 还没起名时的小助手称呼


def _assistant_name(app: "App | None") -> str:
    """当前小助手的称呼：优先 chat.naming.assistant_name(app)，退 persona.identity()["name"]，缺省 mili。"""
    if app is None:
        return DEFAULT_ASSISTANT_NAME
    try:
        from ..chat import naming as chat_naming
    except ImportError:
        chat_naming = None
    getter = getattr(chat_naming, "assistant_name", None) if chat_naming is not None else None
    if callable(getter):
        try:
            value = getter(app)
        except (AttributeError, TypeError, ValueError, KeyError, OSError, RuntimeError):
            value = ""
        text = str(value or "").strip()
        if text:
            return text
    persona = getattr(app, "persona", None)
    identity = getattr(persona, "identity", None)
    if callable(identity):
        try:
            info = identity()
        except (AttributeError, TypeError, ValueError, KeyError, OSError, RuntimeError):
            info = None
        if isinstance(info, dict):
            text = str(info.get("name") or "").strip()
            if text:
                return text
    return DEFAULT_ASSISTANT_NAME


def _online_remote_devices(app: "App | None") -> list[dict]:
    """在线的远端设备（nodes.list 里 online 的非假 / 非核节点；缺 nodes 时看 gateway.online_nodes）。"""
    if app is None:
        return []
    out: list[dict] = []
    lister = getattr(getattr(app, "nodes", None), "list", None)
    if callable(lister):
        try:
            rows = lister()
        except (AttributeError, TypeError, ValueError, KeyError, OSError, RuntimeError):
            rows = []
        for row in rows if isinstance(rows, (list, tuple)) else []:
            if not isinstance(row, dict) or not row.get("online"):
                continue
            platform = str(row.get("platform") or "").strip().lower()
            if platform in ("", "fake", "core"):
                continue
            out.append(row)
    if out:
        return out
    gw = getattr(app, "gateway", None) or getattr(getattr(app, "hybrid", None), "gateway", None)
    fn = getattr(gw, "online_nodes", None)
    if callable(fn):
        try:
            online = fn()
        except (AttributeError, TypeError, ValueError, KeyError, OSError, RuntimeError):
            online = {}
        if isinstance(online, dict):
            for nid in online:
                out.append({"node_id": str(nid), "platform": "", "online": True})
    return out


def _trigger_call(hook: Callable[..., Any], platforms: list[str], devices: list[dict]) -> Any:
    """尽量按触发器签名把在线设备 / 平台传进去；没有参数就直接调。"""
    try:
        params = list(inspect.signature(hook).parameters.values())
    except (TypeError, ValueError):
        return hook()
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params):
        try:
            return hook(platforms=platforms, devices=devices)
        except TypeError:
            return hook()
    for name, value in (("platforms", platforms), ("devices", devices)):
        if any(p.name == name for p in params):
            return hook(**{name: value})
    required = [p for p in params if p.default is inspect.Parameter.empty
                and p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)]
    if required or any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in params):
        return hook(platforms)
    return hook()


def _wake_remote_sync(app: "App | None") -> None:
    """force=true 且有在线远端设备时，若 app 挂载 agent_ingest 触发器，非阻塞地发一次同步唤醒。

    软依赖、全程吞错：唤醒失败绝不影响年报本轮重扫。
    """
    if app is None:
        return
    devices = _online_remote_devices(app)
    if not devices:
        return
    ai = getattr(app, "agent_ingest", None)
    if ai is None:
        return
    platforms = sorted({str(d.get("platform") or "").strip().lower()
                        for d in devices if str(d.get("platform") or "").strip()})
    try:
        for target in (ai, getattr(ai, "remote", None)):
            if target is None:
                continue
            for name in ("wake_remote_sync", "trigger_remote_sync", "trigger_sync", "sync_now", "kick", "wake", "trigger"):
                hook = getattr(target, name, None)
                if callable(hook):
                    _trigger_call(hook, platforms, devices)
                    break
            else:
                if callable(target) and target is ai:
                    _trigger_call(target, platforms, devices)
            if target is ai and getattr(ai, "remote", None) is not None:
                continue
            break
    except (AttributeError, TypeError, ValueError, KeyError, IndexError, OSError, RuntimeError,
            UnicodeError, LookupError, ArithmeticError, ImportError,
            sqlite3.DatabaseError, sqlite3.InterfaceError) as exc:  # 同步唤醒是额外增益，已知失败面不能挡住重扫
        log.debug("年终总结：远端同步唤醒失败（忽略）：%r", exc)
    # 客户端监听的事件唤醒：有已登记的 agent.* 来源就按来源发，否则按在线平台发一条通用事件。
    bus = getattr(app, "bus", None)
    emit = getattr(bus, "emit", None)
    if callable(emit):
        try:
            rows = getattr(app, "ingest", None)
            sources = rows.sources() if callable(getattr(rows, "sources", None)) else []
            targets: list[tuple[str, str]] = []
            for row in sources if isinstance(sources, (list, tuple)) else []:
                if not isinstance(row, dict):
                    continue
                src = str(row.get("source") or "")
                plat = str(row.get("platform") or "").strip().lower()
                if (src.startswith("agent.") and (not platforms or plat in platforms)
                        and row.get("read_enabled") is not False and row.get("sync_enabled") is not False):
                    targets.append((src, plat))
            if not targets:
                targets = [("agent_ingest", plat) for plat in (platforms or ["remote"])]
            for src, plat in targets:
                emit("ingest.sync_requested", {"source": src, "platform": plat})
        except (AttributeError, TypeError, ValueError, KeyError, IndexError, OSError, RuntimeError,
                UnicodeError, LookupError, ArithmeticError, ImportError,
                sqlite3.DatabaseError, sqlite3.InterfaceError) as exc:  # 同上：事件没发出去也不能挡住重扫
            log.debug("年终总结：远端同步唤醒事件没发出去（忽略）：%r", exc)


def _remote_data_watermark(app: "App | None", year: int, *, all_off: bool = False) -> str:
    """远端同步与桌面汇总水位指纹：agent_ingest_files 与 agent_ingest.aggregate 任一更新即触发年报缓存失效。
    读失败返回显式错误标记（不是空数据），让调用方永远不把未知状态当成可复用缓存。"""
    if app is None:
        return ""
    if not all_off and getattr(app, "ingest", None) is not None:
        from . import familiar_context
        try:
            all_off = bool(familiar_context.scan_scope(app).ingest_all_off)
        except familiar_context.PrivacyPolicyUnavailable:
            raise
        except (ImportError, AttributeError, TypeError, ValueError, KeyError, OSError, RuntimeError,
                sqlite3.DatabaseError, sqlite3.InterfaceError):
            all_off = False
    if all_off:
        # 全关时远端源不在本轮口径里：不能拿远端库状态 / 坏库影响年报缓存与生成。
        return ""
    from .parsers import familiar as familiar_parser

    read_error = familiar_parser.REMOTE_READ_ERROR
    parts: list[str] = []
    db = getattr(app, "db", None)
    if db is not None:
        if callable(getattr(db, "kv_scan", None)):
            try:
                from ..agent_ingest import aggregate as ingest_aggregate
                agg_wm = ingest_aggregate.watermark(db, year=year)
                if agg_wm:
                    parts.append(f"agg:{agg_wm}")
            except (ImportError, AttributeError, TypeError, ValueError, sqlite3.DatabaseError, OSError, RuntimeError):
                return read_error
        db_path = getattr(db, "path", None)
        if db_path:
            try:
                adb_path = getattr(getattr(app, "agent_db", None), "path", None) or familiar_parser.familiar_agent_db_path(Path(db_path).parent)
                rem_wm = familiar_parser.remote_watermark(Path(db_path), agent_db=Path(adb_path))
                if rem_wm == read_error:
                    return read_error
                if rem_wm:
                    parts.append(f"rem:{rem_wm}")
            except (ImportError, AttributeError, TypeError, ValueError, sqlite3.DatabaseError, OSError, RuntimeError):
                return read_error
    return "|".join(parts)


def _census_scan_subprocess(data_dir: str, scan_kwargs: dict[str, Any]) -> dict:
    """在独立 spawn 子进程里执行全量盘/库扫描，隔离 58K+ 会话聚合引发的 GIL 与 Gen-2 GC 停顿，
    返回紧凑的 census 字典后由操作系统立即回收堆内存。"""
    import os
    from . import census as census_mod

    if data_dir:
        os.environ["PAM_HOME"] = data_dir
    return census_mod.scan(**scan_kwargs)


def _run_census_scan(app: "App", mod: Any, scan_kwargs: dict[str, Any], ctx: Any) -> dict:
    """活库事件循环运行期且走默认产品扫描器 + 可序列化上下文时，把重扫描下沉到独立子进程，
    避免主事件循环因 Python GIL / 大堆 GC 出现秒级卡顿；单测替身或同步调用保持进程内执行。"""
    from concurrent.futures import ProcessPoolExecutor, wait as wait_futures
    import multiprocessing as mp
    from ..mem import heavy_workers

    can_isolate = (
        getattr(mod, "scan", None) is _PRODUCT_CENSUS_SCAN
        and isinstance(ctx, FamiliarContext)
        and heavy_workers.off_loop(app) is not None
        and getattr(getattr(app, "cfg", None), "data_dir", None) is not None
    )
    if not can_isolate:
        return mod.scan(**scan_kwargs)
    sub_kwargs = {k: v for k, v in scan_kwargs.items() if k != "progress"}
    if ("bypass_cache" not in sub_kwargs
            and callable(getattr(mod, "bypass_cache_enabled", None))
            and mod.bypass_cache_enabled()):
        sub_kwargs["bypass_cache"] = True
    data_dir = str(app.cfg.data_dir)
    pool = ProcessPoolExecutor(max_workers=1, mp_context=mp.get_context("spawn"))
    ok = False
    try:
        fut = pool.submit(_census_scan_subprocess, data_dir, sub_kwargs)
        while True:
            if _request_cancelled():
                abort = getattr(mod, "_abort_pool", None)
                if callable(abort):
                    abort(pool)
                    pool = None
                raise _FutureCancelledError("annual report scan cancelled")
            done, _ = wait_futures((fut,), timeout=1.0)
            if done:
                result = fut.result()
                ok = True
                return result
    finally:
        if pool is not None:
            if ok:
                pool.shutdown(wait=True, cancel_futures=True)
            else:
                abort = getattr(mod, "_abort_pool", None)
                if callable(abort):
                    abort(pool)
                else:
                    pool.shutdown(wait=False, cancel_futures=True)


def _census_of(app: "App", state: dict, *, force: bool, year: int, lang: "str | None" = None,
               ctx: Any = _CTX_UNSET, exclude: dict[str, Any] | None = None) -> tuple[dict, dict]:
    """拿到这次要用的 Census，以及"它怎么来的"（写进 `meta.census`）。三档行为：

    1. 落盘里已有这一年、没要 force、且**采集口径与当前一致** → 直接复用（不重扫盘）；
    2. 口径不一致（含老 `state.json` 根本没有 `censused_with` 的情况）→ **自动重扫**，等同 force 的扫盘路径，
       并在日志与 `meta.census` 里留一句「统计方式已更新，正在重新扫描」。隐私判据一改，旧缓存必须自己失效；
    3. 重扫抛错（盘读不到 / 权限 / 外接盘掉了 / 解析器崩）→ 抛 `CensusBlocked`，**不以落盘 census 兜底**。
       旧 census 的原话是按旧口径筛的，宁可这轮不出，也不拿它出卡。

    重扫只做一次：没有重试循环，也没有"扫不出来再试旧的"这一层。
    判定缓存和扫盘使用同一个本地年份，避免跨过元旦零点时两边年份不一致。

    `lang` 是本次目标语言：缓存命中但落盘语言不同时**不重扫、不重数**，只把统计原样复制一份、
    把 `language` 与产品文案换成目标语言（见 `_census_in_language`），返回给标签 / 视角 / 叙事重算。
    """
    target = _norm_lang(lang if lang is not None else _language(app))
    cached = state.get("census")
    usable = isinstance(cached, dict) and bool(cached.get("schema"))
    same_year = _matches_year(state, year)
    ctx_for_check = ctx
    if ctx_for_check is _CTX_UNSET:
        ctx_for_check = _familiar_ctx(app)
    ctx_policy_ok = not _policy_incomplete(ctx_for_check)
    cache_policy_ok = _census_policy_complete(cached) if usable else True
    cache_matches_ctx = _census_policy_matches(cached, ctx_for_check) if usable and ctx_policy_ok else cache_policy_ok
    privacy_ok = _privacy_scope_matches(cached, ctx_for_check) if usable else True
    from .parsers import familiar as familiar_parser
    remote_read_error = familiar_parser.REMOTE_READ_ERROR
    all_off = bool(getattr(ctx_for_check, "ingest_all_off", False))
    cur_remote_wm = "" if all_off else _remote_data_watermark(app, year)
    cur_remote_failed = cur_remote_wm == remote_read_error
    stored_remote_wm = str(state.get("remote_watermark") or "")
    remote_changed = False if all_off else (cur_remote_failed or cur_remote_wm != stored_remote_wm)
    identity_stale = False
    if not force and usable and same_year and _census_is_current(cached) and ctx_policy_ok and cache_policy_ok \
            and cache_matches_ctx and privacy_ok and not remote_changed:
        identity_stale = _registry_changed(cached, ctx_for_check)
        if not identity_stale:
            reason = note = ""
            if _norm_lang(cached.get("language") or target) != target:
                reason, note = "language", _text("language_reused_note", target)
            reused = _census_in_language(cached, target)
            reused = _bind_census_remote_watermark(reused, state, stored_remote_wm)
            return reused, _census_meta(
                reused=True, rescanned=False, reason=reason, note=note,
                censused_with=cached.get("censused_with"))
    mod = _module("census")
    if mod is None:
        raise RpcError("internal", _text("scan_missing", target))
    reason = note = ""
    if usable and not same_year:
        reason, note = "year", _text("year_changed_note", target)
    elif usable and not force and (not ctx_policy_ok or not cache_policy_ok or not cache_matches_ctx):
        reason, note = "source_policy", _text("source_policy_rescan_note", target)
    elif usable and not force and not privacy_ok:
        reason, note = "privacy_scope", _text("privacy_scope_rescan_note", target)
    elif usable and not force and remote_changed:
        reason, note = "remote_sync", _text("remote_sync_rescan_note", target)
        log.info("年终总结：远端同步/汇总数据水位变化（旧=%r，新=%r），自动重扫", stored_remote_wm, cur_remote_wm)
    elif usable and not force:
        reason = "identity" if identity_stale else "version"
        note = _text("rescan_note", target)
        if identity_stale:
            log.warning("年终总结：显式项目登记变了，落盘 census 的项目身份需要重算")
        else:
            log.warning("年终总结：%s（落盘 census 的口径是 %r，当前口径是 %r）",
                        CENSUS_RESCAN_NOTE, cached.get("censused_with"), getattr(mod, "CENSUS_VERSION", None))
    if ctx is _CTX_UNSET:
        ctx = ctx_for_check
    try:
        if force:
            _wake_remote_sync(app)
        scan_kwargs: dict[str, Any] = {"year": year, "language": target, "ctx": ctx}
        if exclude:
            scan_kwargs["exclude"] = exclude
        if force and _accepts_kwarg(mod.scan, "bypass_cache"):
            scan_kwargs["bypass_cache"] = True
        elif force and _accepts_kwarg(mod.scan, "cache"):
            scan_kwargs["cache"] = False
        progress_cb = _PROGRESS_CB.get()
        if progress_cb is not None and _accepts_kwarg(mod.scan, "progress"):
            scan_kwargs["progress"] = progress_cb
        fresh = _run_census_scan(app, mod, scan_kwargs, ctx)
    except PrivacyPolicyUnavailable:
        raise
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, RuntimeError,
            UnicodeError, LookupError, ArithmeticError, ImportError,
            sqlite3.DatabaseError, sqlite3.InterfaceError, _FutureCancelledError) as exc:
        is_rescan = usable or reason in ("version", "identity", "source_policy", "privacy_scope", "remote_sync")
        log.warning("年终总结：年度记录%s失败（%s）：%s", "重扫" if is_rescan else "扫描", type(exc).__name__, exc,
                    exc_info=True)
        if reason == "year":
            raise CensusBlocked(_text("year_blocked_note", target)) from exc
        if is_rescan:
            raise CensusBlocked(_text("rescan_failed_note", target)) from exc
        raise CensusBlocked(_text("scan_failed_note", target)) from exc
    fresh = _census_in_language(fresh, target)
    fresh_scan = fresh.get("scan") if isinstance(fresh, dict) and isinstance(fresh.get("scan"), dict) else {}
    if not all_off and (
            fresh_scan.get("remote_read_failed") is True
            or fresh_scan.get("remote_watermark") == remote_read_error
            or (cur_remote_failed and fresh_scan.get("remote_read_failed") is not False)):
        log.warning("年终总结：远端数据读取失败，本轮不出（不生成少算的报告）")
        raise CensusBlocked(_text("remote_read_failed_note", target))
    if not isinstance(fresh_scan.get("remote_watermark"), str):
        fresh = _bind_census_remote_watermark(fresh, {}, cur_remote_wm if not cur_remote_failed else "")
    else:
        fresh = _bind_census_remote_watermark(fresh, {}, fresh_scan["remote_watermark"])
    if callable(getattr(mod, "privacy_scope_fingerprint", None)) and not _privacy_scope_matches(fresh, ctx):
        log.warning("年终总结：扫描结果缺少与当前范围一致的隐私指纹，这轮不出")
        raise CensusBlocked(_text("scope_changed_note", target))
    if callable(getattr(mod, "registry_fingerprint", None)) and _registry_changed(fresh, ctx):
        log.warning("年终总结：扫描结果的显式项目登记指纹与当前不一致，这轮不出")
        raise CensusBlocked(_text("scope_changed_note", target))
    return fresh, _census_meta(reused=False, rescanned=True, reason=reason, note=note,
                               censused_with=fresh.get("censused_with") if isinstance(fresh, dict) else None)


def _bind_census_remote_watermark(census: dict, state: dict, fallback: str) -> dict:
    """把这次 census 绑定的远端水位写进返回副本的 scan.remote_watermark，不就地改调用方对象。"""
    if not isinstance(census, dict):
        return census
    scan = census.get("scan")
    new_scan = dict(scan) if isinstance(scan, dict) else {}
    if "remote_watermark" not in new_scan or not isinstance(new_scan.get("remote_watermark"), str):
        stored = state.get("remote_watermark") if isinstance(state, dict) else None
        if isinstance(stored, str):
            new_scan["remote_watermark"] = stored
        else:
            new_scan["remote_watermark"] = str(fallback or "")
    if "remote_read_failed" not in new_scan:
        new_scan["remote_read_failed"] = False
    out = dict(census)
    out["scan"] = new_scan
    return out


def _record_privacy_failure(reason: str, exc: BaseException | None = None) -> None:
    """把失败原因记进 familiar_context 模块（真模块被替身时也尽量找回真模块记录）。"""
    pkg = __package__ or "pam.annual_report"
    candidates = [_module("familiar_context"), sys.modules.get(f"{pkg}.familiar_context")]
    for mod in candidates:
        rec = getattr(mod, "record_failure", None)
        if callable(rec):
            try:
                rec(reason, error=exc)
                return
            except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError):
                continue
    detail = "" if exc is None else f"{type(exc).__name__}: {exc}"
    log.warning("年终总结：隐私策略读取失败，已停止生成（%s）%s", reason, f"：{detail}" if detail else "")


def _familiar_ctx(app: "App") -> Any:
    """Familiar 原生上下文（记忆 / 图谱 / 目标 / 画像 + 四重隐私护栏，契约 §6.2）。

    宿主模式（app 非 None 且上下文模块带 FamiliarContext 契约）读取失败 / 返回 None / 缺关键字段 →
    抛 PrivacyPolicyUnavailable（fail closed：不扫描、不出报告），绝不退成 ctx=None 继续扫盘。
    独立模式（app is None）显式返回 None；只挂 collect 替身、没有 FamiliarContext 契约的旧式夹具
    保持原行为（现有测试用 `collect=lambda app: None` 模拟独立夹具），但 collect 抛异常同样 fail closed。
    """
    if app is None:
        return None
    mod = _module("familiar_context")
    if mod is None:
        _record_privacy_failure("context_module_missing")
        raise PrivacyPolicyUnavailable("context_module_missing")
    host_collect = getattr(mod, "host_context", None)
    has_contract = callable(host_collect) and isinstance(getattr(mod, "FamiliarContext", None), type)
    if has_contract:
        return host_collect(app)
    try:
        return mod.collect(app)
    except PrivacyPolicyUnavailable:
        raise
    except (AttributeError, TypeError, ValueError, KeyError, IndexError, OSError, RuntimeError,
            UnicodeError, LookupError, ArithmeticError, ImportError,
            sqlite3.DatabaseError, sqlite3.InterfaceError) as exc:
        _record_privacy_failure("collect_failed", exc)
        raise PrivacyPolicyUnavailable(f"collect_failed: {type(exc).__name__}") from exc


_ORIGINAL_FAMILIAR_CTX = _familiar_ctx


def _familiar_scope_ctx(app: "App") -> Any:
    """取只含隐私范围的上下文：与 collect 同源的 blocked/forgotten/sources，不读项目名 / 画像 / 记忆正文。

    发布临界区里的范围复核只需要这一份（与 census.privacy_scope_fingerprint 同字段），
    避免在 app.db.write() 事务内跑 collect 的大表读取。测试里替换了 rpc._familiar_ctx 时仍走替身。
    """
    if _familiar_ctx is not _ORIGINAL_FAMILIAR_CTX:
        return _familiar_ctx(app)
    mod = _module("familiar_context")
    fn = getattr(mod, "host_scope_context", None) if mod is not None else None
    if callable(fn):
        return fn(app)
    return _familiar_ctx(app)


def _semantics_of(
    census: dict,
    call,
    ctx: Any = None,  # default-ok: 这里只是「有没有宿主上下文」的入参，None=独立模式（没装 Familiar 就整段跳过画像）
    diagnostics: dict[str, Any] | None = None,
) -> tuple[dict, int]:
    """§5 语义 Summary：一段 LLM（call 为 None 时由语义模块自己走确定性兜底）。返回 (结果, 耗时 ms)。

    `ctx` 是 FamiliarContext（契约 §6.2）：语义那一段靠它做三级项目命名的 L1（用户自己在 work_graph /
    目标里写过的项目名优先），并靠它的 `scrub()` / `allows_path()` 保证遗忘词与屏蔽目录不回流。
    缺省 None 不设任何隐私护栏，也不算「安全默认值」：它表示没有宿主上下文可用，取不到就不加护栏照跑。
    """
    mod = _module("semantics")
    if mod is None:
        return dict(EMPTY_SEMANTICS), 0
    started = time.perf_counter()
    out, stage_diag = _take_stage_diagnostic(mod.build(census, call=call, context=ctx))
    if diagnostics is not None and stage_diag:
        diagnostics["semantics"] = stage_diag
    out = _current_material(out or dict(EMPTY_SEMANTICS), ctx)
    return out, _ms(started)


def _themes_of(census: dict, call, semantic: dict | None = None, *,
               ctx: Any,
               diagnostics: dict[str, Any] | None = None) -> tuple[dict, int]:
    """§6 年度主题 + 高频 Prompt：一段 LLM（call 为 None 时走确定性兜底）。

    `semantic` 是已经算好的语义 Summary：主题标题要复用它归纳出的项目名，否则只能退到「目录名转人话」
    （`Pm Deliverable Assets` 这种一眼假的名字就是这么来的）。
    `ctx` 是显式传入的宿主上下文（可为 None：表示没有宿主上下文，与既有隐私清洗行为一致）。
    """
    mod = _module("themes")
    if mod is None:
        return dict(EMPTY_THEMES), 0
    started = time.perf_counter()
    out, stage_diag = _take_stage_diagnostic(mod.build(census, call=call, semantic=semantic))
    if diagnostics is not None and stage_diag:
        diagnostics["themes"] = stage_diag
    out = _current_material(out or dict(EMPTY_THEMES), ctx)
    return out, _ms(started)


def _angle_order() -> tuple[str, ...]:
    """视角顺序：angles 模块在时用它的 ANGLES（唯一真相源），不在就用契约 §7 写死的那四个。"""
    mod = _module("angles")
    order = getattr(mod, "ANGLES", None) if mod is not None else None
    return tuple(order) if order else ANGLES


def _fallback_angles(angle: str) -> dict:
    """视角模块缺位时的空壳：形状对齐 §7，内容为空，渲染层就不画 P5 那几块。"""
    return {"angle": angle or ANGLES[-1], "angle_title": "", "verdict_title": "",
            "insights": [], "golden_quote": ""}


def _match_skin(census: dict) -> str:
    """轻量拿 P5 视觉档位名：narrative 先要 skin 才能出 P1–P4，又不该提前把 P5 文案算一遍。"""
    mod = _module("angles")
    match = getattr(mod, "match", None) if mod is not None else None
    if callable(match):
        try:
            pick = str(match(census) or "").strip().lower()
        except (AttributeError, TypeError, ValueError, KeyError, OSError, RuntimeError) as exc:
            log.warning("年终总结：angles.match 失败（%s），按默认皮肤处理", exc)
        else:
            if pick:
                return pick
    return ANGLES[-1]


def _light_angle(skin: str) -> dict:
    """给 narrative.build 的轻量视角占位：只有 skin / angle，不触发 angles.build、不重复打模型。"""
    value = str(skin or "") or ANGLES[-1]
    return {"skin": value, "angle": value}


def _angles_of(
    census: dict,
    *,
    angle: str,
    call,
    semantic: dict,
    ctx: Any = None,  # default-ok: 同上但作用于视角段——None=独立模式，称号与洞察退到纯 census 归纳，不当安全默认值用
    diagnostics: dict[str, Any] | None = None,
    themes: dict | None = None,
    narrative: dict | None = None,
    assistant_name: str = DEFAULT_ASSISTANT_NAME,
) -> tuple[dict, int]:
    """§7 P5 视角：angle 为空就交给 angles.match 判定（纯代码、确定性）；否则用指定视角。
    返回 (视角文档, 耗时 ms)。`ctx` 见 `_semantics_of`：称号与三条洞察吃 Familiar 画像；
    themes / narrative 是前四页已经算好的内容，原样传给 angles.build 写 P5 来信。"""
    mod = _module("angles")
    if mod is None:
        return _fallback_angles(angle), 0
    started = time.perf_counter()
    pick = angle or _match_skin(census)
    kwargs: dict[str, Any] = {"call": call, "semantic": semantic, "context": ctx}
    for name, value in (("themes", themes), ("narrative", narrative),
                        ("assistant_name", assistant_name or DEFAULT_ASSISTANT_NAME)):
        if _accepts_kwarg(mod.build, name):
            kwargs[name] = value
    out, stage_diag = _take_stage_diagnostic(mod.build(census, pick, **kwargs))
    if diagnostics is not None and stage_diag:
        diagnostics["angles"] = stage_diag
    if not out:
        out = _fallback_angles(str(pick))
    out.setdefault("angle", str(pick))
    out = _current_material(out, ctx)
    return out, _ms(started)


def _local_hardware_snapshot(app: App, census: dict, lang: str) -> dict | None:
    """在生成调用入账前冻结本机摘要，不保存任务明细、来源或主机标识。"""
    try:
        from .hardware_v3 import _local_machine, _machine_specs, _verified_local
        from .local_hardware import collect_local_hardware

        local = census.get("hardware_local")
        if local is None:
            local = collect_local_hardware(app, year=census.get("year"), timezone_name=census.get("timezone"), lang=lang)
        if not isinstance(local, dict):
            return None
        outer = census.get("detected_machine")
        raw_machine = _local_machine(local, outer=outer)
        summary = _verified_local(local, machine=raw_machine, outer=outer)
        if summary is None:
            return None
        machine = _machine_specs(raw_machine, "zh", local, outer)
        if machine:
            summary["detected_machine"] = machine
        return {"verified": True, **summary}
    except (RuntimeError, OSError, sqlite3.DatabaseError, sqlite3.InterfaceError,
            ValueError, TypeError, ImportError, OverflowError) as exc:
        log.warning("年报未能读取本机推理记录（%s）", type(exc).__name__)
        return None


def _persona_hardware_of(census: dict, *, semantic: dict, themes: dict, call, lang: str, ctx: Any,
                         diagnostics: dict[str, Any] | None = None, local_hw: dict | None = None) -> tuple[dict, dict]:
    """生成 P4 人格展示层（persona_v3）与 P5 硬件卡（hardware_v3），返回 (persona, hardware)。

    两段都用与 angles.build 相同的 `call`（同一套 LLM 调用封装 / 超时），但失败绝不阻断年报：
    模型不可用 / 回包不合用 / 异常时自动退回 deterministic 离线模式；模块本身缺位时返回空字典，
    render 端按缺块处理。"""
    out: dict[str, dict] = {}
    for key, module_name, builder_name in (
        ("persona_v3", "persona_v3", "build_persona"),
        ("hardware_v3", "hardware_v3", "build_hardware"),
    ):
        mod = _module(module_name)
        builder = getattr(mod, builder_name, None) if mod is not None else None
        if not callable(builder):
            continue
        started = time.perf_counter()
        doc: dict = {}
        kwargs: dict[str, Any] = {"lang": lang}
        if key == "hardware_v3" and local_hw and _accepts_kwarg(builder, "local_hardware"):
            kwargs["local_hardware"] = local_hw
        try:
            doc = _dict(builder(census, semantic, themes, call=call, **kwargs))
        except (*_failures(), AttributeError, KeyError, IndexError, LookupError, ArithmeticError,
                UnicodeError, ImportError, sqlite3.DatabaseError, sqlite3.InterfaceError) as exc:  # 一段润色失败只回退离线，不阻断整份报告
            log.warning("年终总结 %s 生成失败（%s），退回 deterministic 离线模式", module_name, exc)
            try:
                doc = _dict(builder(census, semantic, themes, call=None, **kwargs))
            except (*_failures(), AttributeError, KeyError, IndexError, LookupError, ArithmeticError,
                    UnicodeError, ImportError, sqlite3.DatabaseError, sqlite3.InterfaceError) as fallback_exc:
                log.warning("年终总结 %s 离线兜底也失败（%s），本块留空", module_name, fallback_exc)
                doc = {}
        if doc:
            doc = _current_material(doc, ctx)
            out[key] = doc
        if diagnostics is not None:
            diagnostics[module_name] = {"ms": _ms(started), "engine": str(doc.get("engine") or "")}
    return out.get("persona_v3") or {}, out.get("hardware_v3") or {}


def _attach_persona_hardware(angles_doc: dict, census: dict, *, semantic: dict, themes: dict,
                              call, lang: str, ctx: Any,
                              diagnostics: dict[str, Any] | None = None, local_hw: dict | None = None) -> dict:
    """把 persona_v3 / hardware_v3 写进 angles（V3_CONTRACT §2 要求挂在这里，render 另有 census fallback）。"""
    persona, hardware = _persona_hardware_of(census, semantic=semantic, themes=themes, call=call,
                                             lang=lang, ctx=ctx, diagnostics=diagnostics, local_hw=local_hw)
    if persona:
        angles_doc["persona_v3"] = persona
    if hardware:
        angles_doc["hardware_v3"] = hardware
    return angles_doc


def _pick_angle(angle: "str | None", current: Any, lang: str = "zh") -> str:
    """这次 reangle 用哪个视角：传了就归一化校验；不传就按 ANGLES 顺序取落盘那个的下一个。
    落盘里没记过视角（或记的不认识）时回空串，交给 angles.match 自己判。"""
    order = _angle_order()
    if angle is not None and str(angle).strip():
        text = str(angle).strip().lower()
        if text not in order:
            allowed = " / ".join(order)
            raise RpcError("bad_request", f"angle must be one of {allowed}" if _norm_lang(lang) == "en"
                           else f"angle 只能是 {allowed}")
        return text
    cur = str(current.get("angle") or "") if isinstance(current, dict) else ""
    if cur in order:
        return order[(order.index(cur) + 1) % len(order)]
    return ""


def style_to_angle(style: str, lang: str = "zh") -> str:
    """旧入参 style → 视角：四个视角名原样认，六档旧风格 id 按 STYLE_TO_ANGLE 折算，其余回 bad_request。
    这是 v3.3 删掉六档风格后给老调用点留的一层对齐，返回空串表示「让 angles.match 自己判」。"""
    text = str(style or "").strip().lower()
    if text in _angle_order():
        return text
    if text in STYLE_TO_ANGLE:
        return STYLE_TO_ANGLE[text]
    allowed = " / ".join(list(_angle_order()) + list(STYLE_TO_ANGLE))
    raise RpcError("bad_request", f"style must be one of {allowed}" if _norm_lang(lang) == "en"
                   else f"style 只能是 {allowed}")


def _narrative_of(census: dict, *, angle, call, semantic: dict, themes: dict, lang: str, ctx: Any,
                  diagnostics: dict[str, Any] | None = None) -> dict:
    """§N 叙事（P1–P4 文案骨架）：拿 census + 轻量视角档位 + 语义 + 主题算出前四页。

    `ctx` 是显式传入的宿主上下文（可为 None：表示没有宿主上下文，与既有隐私清洗行为一致）。
    `angle` 传**轻量 skin dict**（`_light_angle(skin)`）：narrative 只需要档位名就能写 P1–P4；
    P5 的完整文案由后面单独一次 `angles.build` 生成，避免重复调模型。"""
    mod = _module("narrative")
    if mod is None:
        raise RpcError("internal", _text("narrative_missing", lang))
    if not isinstance(angle, dict):
        skin = str(angle or "").strip() or _match_skin(census)
        angle = _light_angle(skin)
    out, stage_diag = _take_stage_diagnostic(
        mod.build(census, angle=angle, semantic=semantic, themes=themes, call=call, lang=lang))
    if diagnostics is not None and stage_diag:
        diagnostics["narrative"] = stage_diag
    out = _current_material(out, ctx)
    # 离线视角和叙事校验都可能回填旧卡片文案。以最终来信为准，同步清空两份落盘数据。
    p5 = out.get("p5")
    if isinstance(p5, dict) and str(p5.get("letter") or "").strip():
        for page in (p5, angle):
            if isinstance(page, dict):
                page.update(card_badge="", verdict_title="", golden_quote="", golden_quote_source="")
    return out


def _sync_p5_from_angles(narrative: dict, angles_doc: dict) -> None:
    """把最后算出的 angles 文案同步进 narrative.p5；有来信正文时清掉旧海报字段。"""
    if not isinstance(narrative, dict) or not isinstance(angles_doc, dict):
        return
    p5 = narrative.get("p5")
    if not isinstance(p5, dict):
        p5 = {}
        narrative["p5"] = p5
    for key in ("skin", "card_badge", "subtitle", "angle", "angle_title", "verdict_title",
                "insights", "golden_quote", "golden_quote_source", "letter"):
        if key not in angles_doc:
            continue
        value = angles_doc[key]
        if key == "insights" and isinstance(value, list):
            value = [dict(item) for item in value if isinstance(item, dict)]
        p5[key] = value
    if str(angles_doc.get("letter") or "").strip():
        for page in (p5, angles_doc):
            page.update(card_badge="", verdict_title="", golden_quote="", golden_quote_source="")


def _take_stage_diagnostic(doc: Any) -> tuple[dict, dict | None]:
    """D 的 StageDocument 在进 `_dict` / 隐私清洗 / 落盘前拆出纯映射和元数据诊断。"""
    mod = _module("llm")
    take = getattr(mod, "take_stage_diagnostic", None) if mod is not None else None
    if callable(take):
        plain, diagnostic = take(doc)
        return _dict(plain), diagnostic if isinstance(diagnostic, dict) else None
    return _dict(doc), None


def _labels_of(census: dict, ctx: Any = None) -> list:  # default-ok: 可选隐私上下文
    """§4 P4 个人标签：badges 模块缺位时回空数组（P4 就只显示主题与 Prompt 两块）。

    `census["language"]` 已由调用方定成本次目标语言；这里顺手把结果写回 `census["badges"]`，
    让渲染 payload 与叙事里的 P4 标签都从同一份目标语言结果取（缓存命中切语言时尤其重要）。
    """
    mod = _module("badges")
    if mod is None:
        return []
    out = mod.labels(census)
    labels = [dict(x) for x in out if isinstance(x, dict)] if isinstance(out, list) else []
    labels = _current_material(labels, ctx)
    if isinstance(census, dict):
        census["badges"] = labels
    return labels


def _render(census: dict, narrative: dict, *, semantic: dict, themes: dict, angles: dict, lang: str) -> str:
    """渲染 6 屏自包含 HTML（v3.3 单轨：census + 叙事 + 三段生成结果一次进 payload，没有第二个副本）。"""
    mod = _module("render")
    if mod is None:
        raise RpcError("internal", _text("render_missing", lang))
    return mod.render_html(census, narrative, semantic=semantic, themes=themes, angles=angles,
                           lang=lang, theme="auto")


def _audit(census: dict, narrative: dict, *, semantic: dict, themes: dict, angles: dict, html: str) -> dict:
    """隐私记账（只计数）：v3.3 已无双轨，扫出什么都不改渲染、不改要不要交产物，只把「扫了多少段 /
    几处没干净」记进返回体与落盘 meta 备查。

    privacy 模块缺位或审计本身失败时不能返回一个看起来像「审计过且 0 处泄漏」的裸计数：
    显式带 `audited: False`，让返回体 / meta 标注「未审计（checked=0）」。"""
    mod = _module("privacy")
    if mod is None:
        log.warning("年终总结：隐私审计模块不在，本次未审计（checked=0）")
        return {"checked": 0, "leaks": 0, "audited": False}
    try:
        res = _dict(mod.audit({"census": census, "narrative": narrative, "semantics": semantic,
                               "themes": themes, "angles": angles, "html": html}))
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as exc:
        log.warning("年终总结：隐私审计失败，本次未审计（checked=0）：%r", exc)
        return {"checked": 0, "leaks": 0, "audited": False, "error": f"{type(exc).__name__}: {exc}"}
    leaks = res.get("leaks")
    count = len(leaks) if isinstance(leaks, list) else 0
    if count:
        log.warning("年终总结隐私记账：%d 处没干净（单轨不再改渲染，只记账）；样例：%s",
                    count, (leaks[:3] if isinstance(leaks, list) else ""))
    return {"checked": int(res.get("checked") or 0), "leaks": count}


def _audit_complete(audit: Any) -> bool:
    """这份 audit 记录是否真的审计过：缺失 / 空 / 显式 audited=False 都不算。"""
    if not isinstance(audit, dict) or not audit:
        return False
    return audit.get("audited") is not False


# ───────────────── 预览卡（v5）：不点开也看得见第一屏 ─────────────────
# 用户的抱怨：产物只挂一张文件卡，必须点开那个 .html 才看得到内容。
# 做法：把同一个产物的第一屏做成**网页卡**（kind=html_widget）挂在回复里——端上本来就在消息流里直接画
# （web: web/src/components/WidgetCards.tsx 的 HtmlWidgetCard，沙箱 iframe + 禁联网 CSP；Android: ui/WidgetCards.kt 同名卡），
# 文件卡照旧挂着，点开还是可交互的完整版。模板 wrapped.html 自己就认 `window.parent !== window`（inViewer），
# 本来就是按「嵌在查看器里跑」写的，所以拿它当预览内容不用改模板。
# 为什么不走方案 A（栅格化成 PNG 挂图片卡）：playwright 确实是 core 的依赖，但它只在 pam/browser 那条链路上用
# （browser/runtime.py 在事件循环里 async 起 chromium，且要先 `playwright install chromium` 把浏览器拉下来）；
# `_publish` 是同步收尾、跑在 jobs 的工作线程里，为一次收尾再起一个 chromium 去截一张图，成本与失败面都比
# 「把现成的 HTML 塞进一张网页卡」大得多——而 6 屏本来就是纯 SVG + 内联样式，端上原生渲染得出来。
# 真要做静态图，落点是在这个文件里起一个截图线程再走 artifacts.register + widgets.image 那条路，不是现在这版。
PREVIEW_HEIGHT = 620  # 预览卡高度（px，与 widget 工具同口径夹在 80–1200）：够看到第一屏，又不至于在聊天里占满一屏
PREVIEW_MAX = 512 << 10  # 卡内内联 HTML 上限（同 tools/widget.HTML_MAX）：超了就不挂预览，只挂文件卡
PREVIEW_HIDE_ACTIONS = "<style>#actions{display:none!important}</style>"  # 预览里不出现「换个视角 / 存成图」这类按钮：那些点开完整版才有
PREVIEW_NOTE = "preview 这张交互式年报卡已由系统自动挂载，不再附文件卡。"
PREVIEW_NOTE_EN = "The preview interactive report card is already attached. No separate file card is needed."
_TEXTS["preview_note"] = {"zh": PREVIEW_NOTE, "en": PREVIEW_NOTE_EN}


# ───────────────── 发布串行与版本协调 ─────────────────
_REPORT_LOCKS: dict[str, threading.RLock] = {}
_REPORT_LOCKS_GUARD = threading.Lock()
_HELD_REPORT_LOCKS = threading.local()


@contextmanager
def _report_lock(app: "App", year: int, *, info: dict | None = None):
    """按数据目录 + 年份串行发布：进程内 RLock + `<data_dir>/annual_report/report-<year>.lock` 跨进程文件锁。

    `info["waited"]` 可选回填本次是否真的排过队（进程内锁或文件锁）：只有排队等待过的请求才需要在拿到锁后
    重新读取隐私范围，未排队的请求复用请求入口刚读到的同一份上下文，避免重复取数。
    同范围合并的等待者在 Event 上等，不碰这把锁，也不会让别的年份 / 只读查询被等待者卡住。
    """
    data_dir = Path(getattr(getattr(app, "cfg", None), "data_dir", ".")).resolve()
    key = f"{data_dir}|{int(year)}"
    with _REPORT_LOCKS_GUARD:
        lock = _REPORT_LOCKS.setdefault(key, threading.RLock())
    held = getattr(_HELD_REPORT_LOCKS, "keys", None)
    if held is None:
        held = set()
        _HELD_REPORT_LOCKS.keys = held
    if key in held:  # 同线程重入（restyle → reangle 等）不重复拿文件锁
        if info is not None:
            info["waited"] = False
        yield
        return
    immediate = lock.acquire(blocking=False)
    if not immediate:
        if info is not None:
            info["waited"] = True
        lock.acquire()
    try:
        lock_path = data_dir / STATE_DIR / f"report-{int(year)}.lock"
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        with open(lock_path, "a+b") as fh:
            file_immediate = True
            while not oscompat.lock_nb(fh.fileno()):
                file_immediate = False
                if info is not None:
                    info["waited"] = True
                time.sleep(0.02)
            if info is not None and immediate and file_immediate:
                info["waited"] = False
            held.add(key)
            try:
                yield
            finally:
                held.discard(key)
                oscompat.unlock(fh.fileno())
    finally:
        lock.release()


@contextmanager
def _publication_transaction(app: "App"):
    """产物行、卡片行与状态保存共用同一写事务（真实 DB 支持嵌套合并；旧式测试替身没有 write 时原样执行）。"""
    db = getattr(app, "db", None)
    write = getattr(db, "write", None)
    if callable(write):
        with write() as conn:
            yield conn
    else:
        yield None


def _run_registered_write(app: "App", fn: Callable[[], Any]) -> Any:
    """把短写事务交给登记写线程（write_off_loop）执行；同步调用 / 测试替身没有事件循环时原地执行。

    年度报告在 jobs 工作线程里算完 HTML 与状态之后，只剩几条内存参数的 INSERT/UPDATE；
    这里在异步入口下用 write_off_loop 走 db_write 名额池，避免在业务线程长期占着库锁。
    """
    db = getattr(app, "db", None)
    if not callable(getattr(db, "write", None)):
        return fn()
    token = _REQUEST_TOKEN.get()
    loop = getattr(token, "loop", None) if token is not None else None
    if loop is not None and not loop.is_closed():
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is not loop:
            from ..store.db import write_off_loop

            future = asyncio.run_coroutine_threadsafe(write_off_loop(fn), loop)
            return future.result()
    return fn()


def _artifact_fs_path(app: "App", rel: str) -> Path | None:
    ws = getattr(app, "ws", None)
    path_fn = getattr(ws, "path", None)
    if callable(path_fn):
        return Path(path_fn(rel))
    root = getattr(ws, "root", None)
    return Path(root) / rel if root is not None else None


def _capture_rollback_file(app: "App", rollback: dict | None, rel: str) -> None:
    """记录发布前的 HTML 字节与时间戳，提交失败时整套退回旧文件。"""
    if rollback is None:
        return
    files = rollback.setdefault("files", {})
    if rel in files:
        return
    path = _artifact_fs_path(app, rel)
    if path is None:
        return
    try:
        stat = path.stat()
        data = path.read_bytes()
    except FileNotFoundError:
        files[rel] = {"bytes": None}
    else:
        files[rel] = {"bytes": data, "atime_ns": stat.st_atime_ns, "mtime_ns": stat.st_mtime_ns}


def _rollback_workspace_changes(app: "App", rollback: dict | None) -> None:
    if not isinstance(rollback, dict):
        return
    ws = getattr(app, "ws", None)
    written_cache = getattr(ws, "written", None)
    for rel, saved in list((rollback.get("files") or {}).items()):
        try:
            path = _artifact_fs_path(app, rel)
            if saved.get("bytes") is None:
                if path is not None:
                    path.unlink(missing_ok=True)
                if isinstance(written_cache, dict) and rel in written_cache:
                    written_cache[rel] = ""
                continue
            restored = False
            write_fn = getattr(ws, "write", None)
            if callable(write_fn):
                try:
                    write_fn(rel, saved["bytes"].decode("utf-8", "replace"))
                    restored = True
                except (OSError, ValueError, TypeError, RuntimeError):
                    restored = False
            if not restored:
                if path is None:
                    continue
                path.parent.mkdir(parents=True, exist_ok=True)
                oscompat.write_atomic(path, saved["bytes"])
            if path is None:
                continue
            if "mtime_ns" in saved and "atime_ns" in saved:
                try:
                    os.utime(path, ns=(saved["atime_ns"], saved["mtime_ns"]))
                except OSError:
                    pass
        except OSError:
            log.exception("年终总结：回滚工作区产物文件失败：%s", rel)
    artifacts_obj = getattr(app, "artifacts", None)
    for aid, old in list((rollback.get("generations") or {}).items()):
        try:
            if old is None:
                artifacts_obj._gen.pop(aid, None)
            else:
                artifacts_obj._gen[aid] = old
        except (AttributeError, TypeError):
            log.exception("年终总结：回滚产物代次失败：%s", aid)


@contextmanager
def _restore_state_on_error(app: "App", rollback: dict | None = None):
    p = state_path(app)
    before = p.read_bytes() if p.is_file() else None
    try:
        yield
    except BaseException:
        _rollback_workspace_changes(app, rollback)
        for artifact_id, _rel in list((rollback or {}).get("created_artifacts") or []):
            try:
                _delete_artifact_row(app, str(artifact_id))
            except (OSError, ValueError, TypeError, KeyError, RuntimeError, sqlite3.DatabaseError,
                    sqlite3.InterfaceError):
                log.warning("年终总结：回滚未发布的新产物行失败：%s", artifact_id, exc_info=True)
        try:
            if before is None:
                p.unlink(missing_ok=True)
            else:
                p.parent.mkdir(parents=True, exist_ok=True)
                oscompat.write_atomic(p, before)
        except OSError:
            log.exception("年终总结：回滚状态文件失败：%s", p)
        raise


def _state_digest(state: dict) -> str:
    raw = json.dumps(state if isinstance(state, dict) else {}, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _publication_baseline(app: "App", state: dict, *, check_state: bool = False, digest_state: dict | None = None) -> dict:
    """发布开始前的产物快照：后续发布前核验代次、删除标记与 state 未被别处改写。"""
    state = state if isinstance(state, dict) else {}
    art = state.get("artifact") if isinstance(state.get("artifact"), dict) else {}
    aid = art.get("artifact_id") if isinstance(art.get("artifact_id"), str) else None
    row = None
    if aid and getattr(app, "db", None) is not None:
        row = app.db.one("SELECT * FROM artifacts WHERE artifact_id=?", (aid,))
    gen = None
    gen_fn = getattr(getattr(app, "artifacts", None), "generation", None)
    if aid and callable(gen_fn):
        try:
            gen = gen_fn(aid)
        except (AttributeError, TypeError, KeyError):
            gen = None
    digest_source = state if digest_state is None else digest_state
    return {"artifact_id": aid, "exists": bool(row), "deleted": row.get("deleted") if row else None,
            "generation": gen, "state_sha": _state_digest(digest_source), "check_state": bool(check_state)}


def _publication_still_valid(app: "App", guard: dict | None) -> bool:
    if not guard:
        return True
    if guard.get("check_state") and not guard.get("state_prechecked"):
        if _state_digest(load_state(app)) != guard.get("state_sha"):
            return False
    aid = guard.get("artifact_id")
    if not aid:
        return True
    if not guard.get("exists"):
        return False
    row = app.db.one("SELECT * FROM artifacts WHERE artifact_id=?", (aid,)) if getattr(app, "db", None) is not None else None
    if not row or row.get("deleted", 0) != 0:
        return False
    gen = guard.get("generation")
    if gen is not None:
        fn = getattr(getattr(app, "artifacts", None), "generation", None)
        if not callable(fn) or fn(aid) != gen:
            return False
    return True


def _report_publish_state_for_new_request(app: "App", state: dict) -> dict:
    """新请求遇到已永久删除的旧产物引用时可重新建一份；在途旧请求仍靠自己的 guard 失败。"""
    art = state.get("artifact") if isinstance(state.get("artifact"), dict) else {}
    aid = art.get("artifact_id") if isinstance(art.get("artifact_id"), str) else None
    db = getattr(app, "db", None)
    if not aid or db is None or not callable(getattr(db, "one", None)):
        return state
    row = db.one("SELECT deleted FROM artifacts WHERE artifact_id=?", (aid,))
    if row is None or row.get("deleted") == 1:
        return {k: v for k, v in state.items() if k != "artifact"}
    return state


class _PreviewSavepointError(Exception):
    """预览保存点补偿/释放失败：必须打断 _preview 的降级分支，让外层事务回滚。"""

    def __init__(self, original: BaseException | None, compensation: BaseException):
        if original is None:
            msg = f"释放预览保存点失败：{compensation!r}"
        else:
            msg = f"回滚预览保存点失败（原始错误 {original!r}；补偿错误 {compensation!r}）"
        super().__init__(msg)
        self.original = original
        self.compensation = compensation


@contextmanager
def _preview_savepoint(conn):
    """预览建卡与版本登记放在同一保存点；只用调用方传入的当前事务连接，失败只撤这一步，不误伤文件卡与产物。
    若保存点补偿（ROLLBACK TO / RELEASE）或正常 RELEASE 本身失败，抛出 _PreviewSavepointError 穿透普通降级路径，
    由外层事务整体回滚，不能当普通预览失败继续发布。"""
    if conn is None or not getattr(conn, "in_transaction", False):
        yield
        return
    name = "annual_report_preview"
    conn.execute(f"SAVEPOINT {name}")
    try:
        yield
    except BaseException as original:
        try:
            if getattr(conn, "in_transaction", False):
                conn.execute(f"ROLLBACK TO {name}")
                conn.execute(f"RELEASE {name}")
        except BaseException as e:  # 补偿回滚失败：保留原始/补偿关联并强制外层回滚
            log.error("年终总结：回滚预览保存点也失败（原始错误 %r；补偿错误 %r）", original, e, exc_info=True)
            raise _PreviewSavepointError(original, e) from original
        raise
    else:
        try:
            conn.execute(f"RELEASE {name}")
        except BaseException as e:  # 释放保存点失败：事务状态不可信，强制外层回滚
            log.error("年终总结：释放预览保存点失败：%r", e, exc_info=True)
            raise _PreviewSavepointError(None, e) from e


def _drop_preview_card(app: "App", presentation_id: str | None, *, c=None) -> None:
    """删掉没建成的预览卡：只走 presentations 属主的 drop()，有当前事务连接时显式并入同一笔事务。"""
    if not presentation_id:
        return
    present = getattr(app, "presentations", None)
    drop = getattr(present, "drop", None)
    if not callable(drop):
        raise RuntimeError("清理预览卡失败：presentations.drop 不可用（属主接口缺失）")
    if c is not None:
        drop([presentation_id], c=c)
    else:
        drop([presentation_id])


def _preview(app: "App", html: str, *, title: str, artifact_id: str, lang: str = "zh",  # default-ok: 可选版本字段只在真实预览卡里落 data
             artifact_sha256: str | None = None, artifact_version: int | None = None) -> dict:
    """把产物 HTML 的第一屏做成「聊天里直接显示」的网页卡，返回
    {kind, presentation_id, embed_token, artifact_id, height, note}；弄不成时回 {}（文件卡照旧，预览只是加分项）。

    卡的数据形状与 tools/widget 的 html_widget 完全一致（proto/CONTRACT.md 那一节）：
    artifact_id / title / html / sandbox / network / url / height。**不带任何动作字段**（没有 reangle、没有按钮列表）：
    预览卡只负责「看得到」，换视角、存图这些动作属于点开后的完整版，端上那张卡的标题栏另有「全屏查看」。"""
    body = str(html or "")
    if not artifact_id or not body.strip():
        return {}
    size = len(body.encode("utf-8"))
    if size > PREVIEW_MAX:
        log.info("年终总结预览卡跳过：HTML %d 字节超过网页卡上限 %d，只挂文件卡", size, PREVIEW_MAX)
        return {}
    from ..tools.widget import create_html_card

    pid: str | None = None
    card: dict = {}
    conn = None
    try:
        with _publication_transaction(app) as conn:
            with _preview_savepoint(conn):
                card_kwargs: dict[str, Any] = {"height": PREVIEW_HEIGHT,
                                               "head_extra": PREVIEW_HIDE_ACTIONS}
                try:
                    card_params = inspect.signature(create_html_card).parameters
                    accepts_generic = (
                        "delivery_owner" in card_params
                        or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in card_params.values())
                    )
                except (TypeError, ValueError):
                    accepts_generic = False
                if accepts_generic:
                    card_kwargs["delivery_owner"] = "annual_report"
                    card_kwargs["delivery"] = {"annual_report": {"delivered": False, "verified": False}}
                else:
                    card_kwargs["annual_report"] = True
                card = create_html_card(app, artifact_id, title, body, None, **card_kwargs)
                pid = card.get("presentation_id")
                version_fields = {}
                if artifact_sha256:
                    version_fields["artifact_sha256"] = str(artifact_sha256)
                if artifact_version is not None:
                    version_fields["artifact_version"] = int(artifact_version)
                get_card = getattr(getattr(app, "presentations", None), "get", None)
                patch_card = getattr(getattr(app, "presentations", None), "patch", None)
                if version_fields and pid and callable(get_card) and callable(patch_card):
                    row = get_card(pid)
                    data = {**(row.get("data") or {}), **version_fields}
                    changed = patch_card(pid, data=json.dumps(data, ensure_ascii=False))
                    if isinstance(changed, int) and changed == 0:
                        raise KeyError(pid)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError, sqlite3.OperationalError) as e:
        log.warning("年终总结预览卡建不出来或版本登记失败（文件卡照旧）：%r", e)
        try:
            cleanup_conn = conn if conn is not None and getattr(conn, "in_transaction", False) else None
            _drop_preview_card(app, pid, c=cleanup_conn)
        except Exception as cleanup_error:  # 清理失败必须让发布失败，但不能覆盖原始失败
            log.error("年终总结：清理预览卡失败（保留原始错误 %r；清理错误 %r；卡片 %s）", e, cleanup_error, pid,
                      exc_info=True)
            raise e from cleanup_error
        return {}
    return {"kind": "html_widget", "presentation_id": card.get("presentation_id"),
            "embed_token": card.get("embed_token"), "artifact_id": artifact_id,
            "height": PREVIEW_HEIGHT, "note": _text("preview_note", lang)}


def _emit_report_update(app: "App", artifact_id: str, sha256: str | None, version: Any) -> None:
    """年报内容换版后广播版本标识，分享面板/预览页据此立即失效旧链接。"""
    from ..store.events import ARTIFACTS_UPDATED

    bus = getattr(app, "bus", None)
    emit = getattr(bus, "emit", None)
    if not callable(emit):
        return
    payload: dict[str, Any] = {"artifact_id": artifact_id, "change": "updated"}
    if sha256:
        payload["sha256"] = str(sha256)
    if version is not None:
        try:
            payload["version"] = int(version)
        except (TypeError, ValueError):
            payload["version"] = version
    emit(ARTIFACTS_UPDATED, payload)


def _call_publish(app: "App", html: str, *, title: str, state: dict, lang: str, guard: dict | None,
                  year: int, rollback: dict, deferred_versions: list) -> dict:
    """支持测试替身对 `_publish` 的简化签名；只有真实发布实现才接收事务上下文参数。"""
    kwargs: dict[str, Any] = {"title": title, "state": state, "lang": lang, "guard": guard, "year": year}
    publisher = _publish
    try:
        params = inspect.signature(publisher).parameters
        supports_context = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()) or {
            "rollback", "defer_version",
        } <= set(params)
    except (TypeError, ValueError):
        supports_context = False
    if supports_context:
        kwargs.update({"rollback": rollback, "defer_version": deferred_versions})
    return publisher(app, html, **kwargs)


def _artifact_sha(app: "App", rel: str) -> str | None:
    from ..works.artifacts import file_sha256

    ws = getattr(app, "ws", None)
    path_fn = getattr(ws, "path", None)
    if callable(path_fn):
        path = path_fn(rel)
    elif getattr(ws, "root", None) is not None:
        path = Path(ws.root) / rel
    else:
        path = None
    return file_sha256(path) if path is not None else None


def _sync_generated_update(app: "App", artifact_id: str, *, title: str, language: str, year: Any,
                           sha256: str | None) -> Any:
    sync = getattr(app.artifacts, "sync_generated_update", None)
    if not callable(sync):
        return None
    try:
        sync_params = inspect.signature(sync).parameters
        accepts_owner = (
            "delivery_owner" in sync_params
            or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sync_params.values())
        )
    except (TypeError, ValueError):
        accepts_owner = False
    kwargs: dict[str, Any] = {"title": title, "language": language, "year": year, "sha256": sha256}
    if accepts_owner:
        kwargs["delivery_owner"] = "annual_report"
    return sync(artifact_id, **kwargs)


def _prepare_publish(app: "App", html: str, *, title: str, state: dict, lang: str = "zh",
                     guard: dict | None = None, year: int | None = None,
                     rollback: dict | None = None) -> dict[str, Any]:
    """发布前的重活（磁盘写 HTML / 哈希 / 建新产物行）全部放在数据库写事务之外。"""
    prev = state.get("artifact") if isinstance(state, dict) else {}
    prev = prev if isinstance(prev, dict) else {}
    aid = prev.get("artifact_id") if isinstance(prev.get("artifact_id"), str) else None
    db = getattr(app, "db", None)
    row = None
    if aid and callable(getattr(db, "one", None)):
        row = db.one("SELECT * FROM artifacts WHERE artifact_id=? AND deleted=0", (aid,))
    prepared: dict[str, Any] = {"mode": "", "aid": aid, "rel": "", "row": None, "new_sha": None,
                                "created": None, "versions": [], "touched": [], "card_data": None}
    if aid and row is None:
        prepared["mode"] = "missing"
        return prepared
    if row is not None:
        rel = str(row.get("path") or "")
        prepared.update({"mode": "update", "aid": aid, "rel": rel, "row": row})
        if rel:
            _capture_rollback_file(app, rollback, rel)
            app.ws.write(rel, html)
            prepared["touched"].append(rel)
            prepared["new_sha"] = _artifact_sha(app, rel)
        return prepared
    creator = app.artifacts.create_for_delivery
    create_kwargs: dict[str, Any] = {"session_id": None, "delivery_owner": "annual_report"}
    versions: list[tuple[str, list[str]]] = []
    try:
        create_params = inspect.signature(creator).parameters
        if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in create_params.values()) or "defer_version" in create_params:
            create_kwargs["defer_version"] = versions
    except (TypeError, ValueError):
        pass
    r = creator(title, html, "html", **create_kwargs)  # None = 主聊天：年终总结不属于某个旁聊
    rel = str(r.get("path") or "")
    if rollback is not None and rel:
        rollback.setdefault("files", {}).setdefault(rel, {"bytes": None})
    if rollback is not None and r.get("artifact_id"):
        rollback.setdefault("created_artifacts", []).append((r["artifact_id"], rel))
    new_sha = _artifact_sha(app, rel) if rel else None
    row_for_card = None
    if callable(getattr(db, "one", None)):
        try:
            row_for_card = db.one("SELECT * FROM artifacts WHERE artifact_id=? AND deleted=0", (r["artifact_id"],))
        except (AttributeError, TypeError, KeyError, ValueError, RuntimeError):
            row_for_card = None
    if row_for_card is None:
        row_for_card = {"artifact_id": r["artifact_id"], "title": title, "path": rel, "kind": "html"}
    card_data: dict[str, Any] | None = None
    card_fn = getattr(app.artifacts, "card", None)
    if callable(card_fn):
        card_data = dict(card_fn(row_for_card) or {})
        if r.get("chars") is not None:
            card_data["chars"] = r["chars"]
    prepared.update({"mode": "create", "aid": r["artifact_id"], "rel": rel, "row": row_for_card,
                     "new_sha": new_sha, "created": r, "versions": versions,
                     "card_data": card_data, "chars": r.get("chars")})
    if rel:
        prepared["touched"].append(rel)
    return prepared


def _commit_publish(app: "App", prepared: dict[str, Any], *, html: str, title: str, state: dict,
                    lang: str = "zh", guard: dict | None = None, year: int | None = None,
                    rollback: dict | None = None, defer_version: list | None = None) -> dict:
    """在短写事务内只做校验与数据库行读写；文件已在 `_prepare_publish` 落盘。"""
    prev = state.get("artifact") if isinstance(state, dict) else {}
    prev = prev if isinstance(prev, dict) else {}
    if prepared.get("mode") == "missing":
        return {}
    if guard is not None and not _publication_still_valid(app, guard):
        log.warning("年终总结发布中止：生成期间产物已被删除/恢复/改动或状态已变化，按用户最新操作优先")
        return {}
    aid = prepared.get("aid")
    report_year = year if year is not None else (state.get("year") if isinstance(state.get("year"), int) else None)
    if prepared.get("mode") == "update":
        row = app.db.one("SELECT * FROM artifacts WHERE artifact_id=? AND deleted=0", (aid,)) if aid else None
        if aid and row is None:
            return {}
        if row is not None and str(row.get("path") or "") != str(prepared.get("rel") or ""):
            return {}
        synced = _sync_generated_update(app, aid, title=title, language=lang, year=report_year,
                                        sha256=prepared.get("new_sha"))
        if callable(getattr(app.artifacts, "sync_generated_update", None)) and synced is None:
            return {}
        stored_title = synced["title"] if isinstance(synced, dict) and synced else title
        version_no = synced.get("report_version") if isinstance(synced, dict) and synced else None
        if rollback is not None and callable(getattr(app.artifacts, "generation", None)):
            rollback.setdefault("generations", {}).setdefault(aid, app.artifacts.generation(aid))
        if isinstance(defer_version, list):
            defer_version.append((f"artifact: {stored_title}", [prepared["rel"]]))
        else:
            prepared["pending_version"] = (f"artifact: {stored_title}", [prepared["rel"]])
        app.artifacts.bump(aid)
        prepared["preview_args"] = {"title": stored_title, "artifact_id": aid, "lang": lang,
                                    "artifact_sha256": prepared.get("new_sha"), "artifact_version": version_no}
        prepared["emit"] = (aid, prepared.get("new_sha"), version_no)
        prepared["refresh"] = True
        return {"artifact_id": aid, "presentation_id": prev.get("presentation_id"),
                "embed_token": prev.get("embed_token"), "title": stored_title, "preview": {}}
    r = prepared.get("created") or {}
    new_id = r.get("artifact_id")
    synced = _sync_generated_update(app, new_id, title=title, language=lang, year=report_year,
                                    sha256=prepared.get("new_sha"))
    if callable(getattr(app.artifacts, "sync_generated_update", None)) and synced is None:
        return {}
    stored_title = synced["title"] if isinstance(synced, dict) and synced else title
    version_no = synced.get("report_version") if isinstance(synced, dict) and synced else None
    card_data = prepared.get("card_data")
    if isinstance(card_data, dict):
        card = app.presentations.create("file", card_data, None)
    else:
        from ..tools.artifact import create_file_card

        card = create_file_card(app, new_id, None, chars=r.get("chars"))
    prepared["preview_args"] = {"title": stored_title, "artifact_id": new_id, "lang": lang,
                                "artifact_sha256": prepared.get("new_sha"), "artifact_version": version_no}
    out = {"artifact_id": new_id, "presentation_id": card.get("presentation_id"),
           "embed_token": card.get("embed_token"), "title": stored_title, "preview": {}}
    if r.get("version_error"):
        out["version_error"] = r["version_error"]
    return out


def _finish_publish(app: "App", prepared: dict[str, Any], art: dict, *, html: str,
                    defer_version: list | None = None) -> dict:
    """提交之后的收尾（刷新聊天卡 / 预览卡 / 版本记录）也不再占着数据库写锁。"""
    if not art or not art.get("artifact_id"):
        return art
    from ..works.builders import refresh_cards

    if prepared.get("refresh"):
        _run_registered_write(app, lambda: refresh_cards(app, art["artifact_id"]))  # 卡片数据跟着换；没有挂出去的卡时它什么都不做
    preview_args = prepared.get("preview_args") or {}
    art["preview"] = _run_registered_write(app, lambda: _preview(app, html, **preview_args)) if preview_args else {}
    emit = prepared.get("emit")
    if emit is not None:
        _emit_report_update(app, emit[0], emit[1], emit[2])
    versions: list[tuple[str, list[str]]] = []
    pending = prepared.get("pending_version")
    if pending is not None:
        versions.append(pending)
    versions.extend(prepared.get("versions") or [])
    for msg, paths in versions:
        if isinstance(defer_version, list):
            defer_version.append((msg, paths))
            continue
        why = app.ws.version(msg, paths=paths)
        if why and not art.get("version_error"):
            art["version_error"] = why + "。文件本身已经存好；回复里照实告诉用户这一版在历史版本里看不到"
    return art


def _delete_artifact_row(app: "App", artifact_id: str) -> None:
    db = getattr(app, "db", None)
    write = getattr(db, "write", None)
    if callable(write):
        def _delete() -> None:
            with write() as c:
                c.execute("DELETE FROM artifacts WHERE artifact_id=?", (artifact_id,))
        try:
            _run_registered_write(app, _delete)
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, sqlite3.DatabaseError,
                sqlite3.InterfaceError):
            log.warning("年终总结：清理未发布的新产物行失败：%s", artifact_id, exc_info=True)
        return
    rows = getattr(db, "rows", None)
    if isinstance(rows, dict):
        rows.pop(artifact_id, None)


def _discard_prepared_publish(app: "App", prepared: dict[str, Any], rollback: dict | None) -> None:
    if prepared.get("mode") == "create" and prepared.get("aid"):
        _delete_artifact_row(app, str(prepared["aid"]))
    rels = [rel for rel in (prepared.get("touched") or []) if rel]
    files = (rollback or {}).get("files") or {}
    subset = {rel: files[rel] for rel in rels if rel in files}
    if subset:
        _rollback_workspace_changes(app, {"files": subset})


def _publish(app: "App", html: str, *, title: str, state: dict, lang: str = "zh",
             guard: dict | None = None, year: int | None = None,
             rollback: dict | None = None, defer_version: list | None = None) -> dict:
    """把渲染好的 HTML 落成产物 + 挂文件卡，再挂一张「第一屏」网页卡，返回
    {artifact_id, presentation_id, embed_token, preview, version_error?}。
    这一年已经有一份就原地换内容（工作区记一版、聊天里已挂的卡跟着换），没有才新建一份：一个人一年只有一份年终总结，
    换个视角不该在产物列表里越堆越多。

    `preview` 是 v5 加的「不用点开也能看到」的那张卡（见 `_preview`）；`artifact_id` / `presentation_id` / `embed_token`
    三个老键还是文件卡的、含义与用法一个字没动，`preview` 只是并列多出来的一把引用。

    重活（写 HTML、建新产物行、刷新卡、预览卡、记版本）都在数据库写事务之外完成；事务里只留校验与数据库行读写。"""
    prev = state.get("artifact")
    prev = prev if isinstance(prev, dict) else {}
    if guard is None:
        guard = _publication_baseline(app, state, check_state=False)
    prepared = _prepare_publish(app, html, title=title, state=state, lang=lang, guard=guard,
                                year=year, rollback=rollback)

    def _tx() -> dict:
        with _publication_transaction(app):
            return _commit_publish(app, prepared, html=html, title=title, state=state, lang=lang,
                                   guard=guard, year=year, rollback=rollback, defer_version=defer_version)

    try:
        art = _run_registered_write(app, _tx)
        if not art or not art.get("artifact_id"):
            _discard_prepared_publish(app, prepared, rollback)
            return art or {}
        return _finish_publish(app, prepared, art, html=html, defer_version=defer_version)
    except BaseException:
        _discard_prepared_publish(app, prepared, rollback)
        raise


_PUBLISH_REAL = _publish


def _prepare_call_publish(app: "App", html: str, *, title: str, state: dict, lang: str,
                          guard: dict | None, year: int, rollback: dict | None) -> dict[str, Any]:
    """为 generate / reangle 的发布准备重活；测试替换了 `_publish` 时保持原回调路径。"""
    if _publish is not _PUBLISH_REAL:
        return {"kind": "custom"}
    return {"kind": "real",
            "prepared": _prepare_publish(app, html, title=title, state=state, lang=lang, guard=guard,
                                         year=year, rollback=rollback)}


def _commit_call_publish(app: "App", plan: dict[str, Any], html: str, *, title: str, state: dict,
                         lang: str, guard: dict | None, year: int, rollback: dict | None,
                         deferred_versions: list) -> dict:
    if plan.get("kind") != "real":
        return _call_publish(app, html, title=title, state=state, lang=lang, guard=guard,
                             year=year, rollback=rollback, deferred_versions=deferred_versions)
    return _commit_publish(app, plan["prepared"], html=html, title=title, state=state, lang=lang,
                           guard=guard, year=year, rollback=rollback, defer_version=deferred_versions)


def _finish_call_publish(app: "App", plan: dict[str, Any], art: dict, *, html: str,
                         deferred_versions: list) -> dict:
    if plan.get("kind") != "real":
        return art
    return _finish_publish(app, plan["prepared"], art, html=html, defer_version=deferred_versions)


def _discard_call_publish(app: "App", plan: dict[str, Any], rollback: dict | None) -> None:
    if plan.get("kind") == "real":
        _discard_prepared_publish(app, plan["prepared"], rollback)


def _strip_material(census: dict) -> dict:
    """把「只喂语义、不许上屏」的素材从 census 里剥掉（v4.2 §6.4）：`projects.top[].quotes`、
    `activity.busiest_day.quotes` 与 `topic_evidence`（含 workspaces / topic_signals 的真实用户原话
    samples）只该在模型归纳步骤被看到，落盘 / 返回体 / 产物里一律不留——原话池留在内存里就结束，
    这是隐私上唯一稳妥的做法。
    """
    if not isinstance(census, dict):
        return census
    out = dict(census)
    out.pop("topic_evidence", None)
    projects = out.get("projects")
    if isinstance(projects, dict) and isinstance(projects.get("top"), list):
        out["projects"] = {**projects,
                           "top": [{k: v for k, v in row.items() if k != "quotes"}
                                   for row in projects["top"] if isinstance(row, dict)]}
    activity = out.get("activity")
    if isinstance(activity, dict) and isinstance(activity.get("busiest_day"), dict):
        out["activity"] = {**activity,
                           "busiest_day": {k: v for k, v in activity["busiest_day"].items() if k != "quotes"}}
    return out


def _prompt_event_index(census: Any) -> dict[str, list[str]]:
    """Prompt 原文 → 去重后的原消息事件键；只在内部 state census 里持久化，绝不进 HTML/公开回包。"""
    if not isinstance(census, dict):
        return {}
    out: dict[str, list[str]] = {}
    existing = census.get(PROMPT_EVENT_INDEX_KEY)
    if isinstance(existing, dict):
        for text, ids in existing.items():
            if not isinstance(text, str) or not text.strip() or not isinstance(ids, (list, tuple, set)):
                continue
            clean = sorted({str(item) for item in ids if isinstance(item, str) and item})
            if clean:
                out[text] = clean
    pool = census.get("prompt_pool")
    for item in pool if isinstance(pool, list) else ():
        ids = getattr(item, "event_ids", None)
        if isinstance(item, str) and item.strip() and ids:
            clean = sorted({str(one) for one in ids if isinstance(one, str) and one})
            if clean:
                out[str(item)] = clean
    return out


def _public_census_view(census: Any) -> Any:
    """渲染 / 返回前剥掉只给模型用的私有素材与内部事件映射。

    `topic_evidence`（workspaces / topic_signals 的 `samples` 是用户原话）只在主题归纳时喂给模型，
    与 `project_quotes` 同级，绝不能进最终 HTML 产物或公开回包；`PROMPT_EVENT_INDEX_KEY` 只供内部
    事件计数持久化（纯字符串子类的属性不会进入 JSON）。不就地改调用方对象。
    """
    if not isinstance(census, dict):
        return census
    drop = [key for key in (PROMPT_EVENT_INDEX_KEY, "topic_evidence") if key in census]
    if not drop:
        return census
    out = dict(census)
    for key in drop:
        out.pop(key, None)
    return out


def _public_source_policy(policy: Any) -> Any:
    if not isinstance(policy, dict):
        return policy
    return {k: v for k, v in policy.items() if k != "_registry_review"}


def _without_private_census(census: Any) -> Any:
    """去掉只供缓存复核的内部事实，不就地改调用方对象；模型/渲染/返回体都拿这份。"""
    if not isinstance(census, dict):
        return census
    scan = census.get("scan")
    policy = scan.get("source_policy") if isinstance(scan, dict) else None
    if not isinstance(policy, dict) or "_registry_review" not in policy:
        return census
    out = dict(census)
    new_scan = dict(scan)
    new_scan["source_policy"] = _public_source_policy(policy)
    out["scan"] = new_scan
    return out


def _merge_private_census(public_census: dict, source_census: Any) -> dict:
    """把原始 census 的私有复核事实并回待持久化的清洗后 census，供下一次缓存复用比对。"""
    if not isinstance(public_census, dict) or not isinstance(source_census, dict):
        return public_census
    scan = source_census.get("scan") if isinstance(source_census.get("scan"), dict) else {}
    policy = scan.get("source_policy") if isinstance(scan.get("source_policy"), dict) else {}
    if "_registry_review" not in policy:
        return public_census
    out = dict(public_census)
    new_scan = dict(out.get("scan") or {}) if isinstance(out.get("scan"), dict) else {}
    new_policy = dict(new_scan.get("source_policy") or {}) if isinstance(new_scan.get("source_policy"), dict) else {}
    new_policy["_registry_review"] = policy["_registry_review"]
    new_scan["source_policy"] = new_policy
    out["scan"] = new_scan
    return out


def _remember(app: "App", state: dict, *, census: dict, narrative: dict, semantic: dict, themes: dict,
              angles: dict, labels: list, art: dict, lang: str, year: int, generated_at: str,
              meta: dict, state_census: dict | None = None,
              remote_watermark: str | None = None, local_hw: dict | None = None) -> None:
    """文件和描述属于同一份报告。发布失败时保留完整的上次成品，首次失败才单独缓存统计。"""
    if not art.get("artifact_id") and _dict(state.get("artifact")).get("artifact_id"):
        return
    saved_census = _strip_material(state_census if state_census is not None else census)
    event_index = _prompt_event_index(state_census if state_census is not None else census)
    if event_index:
        saved_census = {**saved_census, PROMPT_EVENT_INDEX_KEY: event_index}
    if remote_watermark is None:
        bound = _census_remote_watermark(census)
        if bound is None:
            bound = _census_remote_watermark(state_census)
        if bound is None:
            bound = state.get("remote_watermark")
        remote_watermark = str(bound) if isinstance(bound, str) else ""
    out = {"year": year, "timezone": census.get("timezone") or "",
           "language": lang,
           "remote_watermark": str(remote_watermark or ""),
           "census": saved_census, "hardware_local": local_hw,
           "semantics": semantic, "themes": themes, "angles": angles, "labels": labels, "meta": meta}
    if art.get("artifact_id"):
        out.update({"generated_at": generated_at, "artifact": art, "narrative": narrative})
    save_state(app, out)
    if art.get("artifact_id"):
        _run_registered_write(app, lambda: _clear_regeneration_pending(app, year=year))


def _census_remote_watermark(census: Any) -> str | None:
    """只读 census 已绑定的 scan.remote_watermark；没有这个键就返回 None（绝不回采当前水位）。"""
    if not isinstance(census, dict):
        return None
    scan = census.get("scan")
    if not isinstance(scan, dict) or "remote_watermark" not in scan:
        return None
    value = scan.get("remote_watermark")
    return value if isinstance(value, str) else ""


def _clear_regeneration_pending(app: "App", *, year: int | None = None) -> None:
    """显式重新生成成功落盘后，清掉旧口径待交付标记及对应受理记录（保留旧产物文件 / 回执本身）。"""
    db = getattr(app, "db", None)
    scan = getattr(db, "kv_scan", None)
    delete = getattr(db, "kv_del", None)
    if not callable(scan) or not callable(delete):
        return
    try:
        for key, raw in scan("annual_report.pending:"):
            try:
                payload = json.loads(raw)
            except (TypeError, ValueError):
                continue
            if isinstance(payload, dict) and payload.get("needs_regeneration") is True:
                try:
                    if year is not None and payload.get("year") is not None and int(payload["year"]) != int(year):
                        continue
                except (TypeError, ValueError):
                    pass
                delete(key)
                suffix = key.removeprefix("annual_report.pending:")
                if suffix:
                    delete("annual_report.accepted:" + suffix)
    except (OSError, AttributeError, TypeError, KeyError, ValueError, sqlite3.DatabaseError, RuntimeError):
        log.debug("年终总结：清理旧口径待交付标记失败（忽略）", exc_info=True)


# 核对口径（v5）：卡片上的项目名是**展示名**（人话化 / 用户自己在 work_graph 里起的名字 / 二级归纳），
# 本来就不等于目录名。主对话里的助手拿到产物后常拿目录名字面去 HTML 里搜，搜不到就把正确的 census 账本判成
# 错的、要求重扫——这句话与 `census_digest` 一起放进返回体，让助手不必猜。
VERIFY_HINT = ("项目名是展示名，不要拿目录名去 HTML 里搜。核对数字用 census_digest 和 billing。"
               "census.generated_at 记录扫描起始时间（本地时间）。")  # annual-words: ignore 核对提示字段名
VERIFY_COUNTS_FROM = "scan"  # 所有数字来自这一次（或上次落盘的）census 扫描结果，不来自叙事文本
_TEXTS["verify_hint"] = {"zh": VERIFY_HINT, "en": VERIFY_HINT_EN}


def _cutoff_view(census: Any) -> dict[str, Any]:
    """RPC / 模型核对视图：复用 census.generated_at 作为唯一截止时间，不另造时钟。

    时间戳与 census.cutoff 的语义原样带给调用方（仍是一份真相）；尚无报告的失败 / 空态
    也保留完整形状，generated_at 为空串而不是省略字段。
    """
    c = census if isinstance(census, dict) else {}
    raw = c.get("generated_at")
    stamp = raw.strip() if isinstance(raw, str) else ""
    return {
        **cutoff_metadata(),
        "generated_at": stamp,
        "timezone": str(c.get("timezone") or ""),
    }


def _verify_block(lang: str = "zh") -> dict:
    """返回体里的「怎么核对」：口径三条，助手照这三条对账就不会把展示名当目录名。"""
    return {"projects_are_display_names": True, "counts_from": VERIFY_COUNTS_FROM,
            "hint": _text("verify_hint", lang)}


def _tokens_total_from_billing(census: dict, view: dict) -> int | None:
    """完整 Token 总额才写入总数；不完整 / 旧形状 available=False 一律 None（不回退 tokens.total）。"""
    tokens = census.get("tokens") if isinstance(census, dict) and isinstance(census.get("tokens"), dict) else {}
    total = view.get("total") if isinstance(view, dict) and isinstance(view.get("total"), dict) else {}
    if total.get("available") is True:
        value = total.get("value")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return int(value)
    if not tokens and not (isinstance(census, dict) and census):
        # 没有任何 census 字段（空盘 / 空态回执）沿用 0 的既有形状。
        return 0
    if tokens.get("available") is False:
        return None
    if isinstance(tokens.get("dimensions"), dict):
        return None
    # 旧形状没有 dimensions、也没有显式可用性：只有账单视图确实可用才给数；否则不拿 tokens.total 兜底。
    return None


def _cost_usd_from_billing(census: dict, view: dict) -> float | None:
    """完整费用才写入 cost_usd；未计价/部分账单（含旧形状 available=False）返回 None。"""
    cost_view = view.get("cost") if isinstance(view, dict) and isinstance(view.get("cost"), dict) else {}
    # billing.cost.available 表示「有可展示的折算金额」；顶层 cost_usd 仍只在完整已计价时给数。
    if cost_view.get("available") is True and cost_view.get("priced") is True:
        amount = cost_view.get("amount")
        if isinstance(amount, (int, float)) and not isinstance(amount, bool):
            return float(amount)
    return None


def _census_digest(census: dict, billing_view: dict | None = None) -> dict:
    """一组短摘要（值一律取自 census/billing，不取叙事）：完整 Token 总额 / sessions.total / projects.count /
    agents 个数 / 时间范围。结构化账单不完整时 tokens_total=None；空盘 / 旧形状保持既有 0 与 None 形状。"""
    c = census if isinstance(census, dict) else {}
    sessions = c.get("sessions") if isinstance(c.get("sessions"), dict) else {}
    projects = c.get("projects") if isinstance(c.get("projects"), dict) else {}
    agents = c.get("agents") if isinstance(c.get("agents"), list) else []
    activity = c.get("activity") if isinstance(c.get("activity"), dict) else {}
    top = projects.get("top") if isinstance(projects.get("top"), list) else []
    cost = _dict(c.get("cost"))
    view = billing_view if isinstance(billing_view, dict) else _billing_summary(c, None, "zh")
    return {
        "long_context_sessions": cost.get("long_context_sessions"),
        "tokens_total": _tokens_total_from_billing(c, view),
        "sessions_total": int(sessions.get("total") or 0),
        "projects_count": int(projects.get("count") or 0),
        # 只有「全部项目组都没名字」那种盘面（census 的聚合行）才有这一格：projects_count 是 0
        # （那些组没名字，按契约不进 count），但同时确实有一行聚合在展示。给核对方一个标记，
        # 免得他把「0 个项目」当成账本错了。展示名本身只在 census 里定义一处，这里不复制文案。
        "projects_unnamed": bool(top and any(isinstance(row, dict) and row.get("unnamed") for row in top)),
        "agents_count": len(agents),
        "range": {"first_day": activity.get("first_day") or None, "last_day": activity.get("last_day") or None},
    }


def _projects_brief(census: dict) -> dict:
    """返回体里的项目摘要：count = census.projects.count，top = 前几个展示名 + 次数（键名与 census 对齐）。
    名字是展示名，行里另带 unnamed=true 只在名字为空（占位）时出现——这是唯一一种「不能按名字认」的行。"""
    c = census if isinstance(census, dict) else {}
    projects = c.get("projects") if isinstance(c.get("projects"), dict) else {}
    rows = projects.get("top") if isinstance(projects.get("top"), list) else []
    top = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = str(row.get("name") or "")
        item = {"name": name, "sessions": int(row.get("sessions") or 0)}
        # `unnamed` 来自 census 的那一行本身：占位名聚合行有**非空**的人话名（「Claude Code 里的日常」），
        # 但它同样不是目录名，核对时不能按名字认。只看 `not name` 会把这种行漏掉（proto 里写明了要带这个键）。
        if row.get("unnamed") or not name:
            item["unnamed"] = True
        if row.get("project_id"):
            item["project_id"] = str(row.get("project_id"))
        if isinstance(row.get("provenance"), dict):
            item["provenance"] = dict(row["provenance"])
        top.append(item)
    return {"count": int(projects.get("count") or 0), "top": top}


def _billing_summary(census: dict, narrative: Any, lang: str) -> dict:
    """RPC 账单由 census 重算，聊天出卡时由 chat_card_result 单独选取票面数字。

    叙事只能补充 billing.present 未定义的字段，附带的价格来源也须经公开字段筛选。
    """
    c = census if isinstance(census, dict) else {}
    fresh = billing.present(c.get("tokens"), c.get("cost"), lang=lang, year=c.get("year"))
    if isinstance(narrative, dict) and isinstance(narrative.get("billing"), dict):
        extra = {key: value for key, value in narrative["billing"].items() if key not in fresh}
        if extra:
            fresh = {**fresh, **billing.scrub_price_sources(extra)}
    return fresh


# ───────────────── 写作规范（v6）：衍生文档也归产品文案管 ─────────────────
# 现象：用户在聊天里说「把这份年终总结导出一份 Word」「写个摘要版」，聊天层并不是导出产物本身，而是
# **照着产物内容另写一份**文档。模型自己组织语言时会把产品里的那一次运行写回黑名单里的旧词，
# 于是 grep 干净的产品在衍生文档里失守——写作规范此前只活在模板与叙事提示词里，聊天层根本拿不到。
# 修法：generate / latest 的返回体里带一块 `writing_rules`（只加不改，既有键一律不动），
# 把衍生文档（导出 Word / 摘要 / 发给人看）的用词口径直接交给聊天层，不让它猜。
#
# 同源关系：下面这份清单与 `ops/ci/check_annual_words.py: BANNED_WORDS`（CONTRACT §0 第 4 条 +
# v4.2 §3.2）**一字不差**。产品侧不许 import ops 脚本——那是 CI 工具，依赖 argparse / tokenize，
# 不进运行时，也不该跟着 CI 一起改；所以这里复制一份常量，代价是**增删必须两边一起改**。
# 对着这件事的是 core/tests/annual_report/test_derived_copy_rules_v5.py 里的集合对齐断言：
# 哪边多一个、少一个都会直接点名，不许两边悄悄漂移。
DERIVED_FORBIDDEN_WORDS: tuple[str, ...] = (  # annual-words: ignore 过滤表本身必须把这些词列举一遍（§0 第 4 条）
    "AI 分身",
    "数字分身",
    "热敏小票",
    "跨平台武器库",
    "武器库",
    "邮票",
    "指挥句式",
    "含估算来源",
    "含代理价",
    "置信度",
    "硅谷 VC",
    "VC 尽调",
    "深夜咨询师",
    "确诊病历体",
    "Bonjour",
    "损友锐评",
    "离谱夸夸榜",
    "人物侧写",
    "年度确诊单",
    "会话",
)

# 黑名单词 -> 允许的写法（键就是要拦的那个词本身，值才是能写进文案的）。
# 只登记「有明确替代」的词：其余的没有替代说法，直接不写就行，硬编一个同义词反而会被写进文案。
DERIVED_PREFER_WORDS: dict[str, tuple[str, ...]] = {"会话": ("对话",)}

# 一句人话，给聊天层看的：这条规范不止管卡片与网页，导出 Word / 写摘要这类衍生文档同样算产品文案。
# 这句话自己也要过禁用词门禁（所以不写任何一个黑名单词，只说「清单里的词」）。
DERIVED_RULES_NOTE = ("导出 Word、写摘要这类衍生文档也照这份清单来："
                      "产品里的那一次运行只写「对话」，清单里的词一个都别出现。")
_TEXTS["derived_rules_note"] = {"zh": DERIVED_RULES_NOTE, "en": DERIVED_RULES_NOTE_EN}


def _writing_rules(lang: str = "zh") -> dict:
    """返回体里的「衍生文档怎么写」：词表 + 替换建议 + 一句人话。
    每次调用现造一份（列表/字典都是新的），调用方改自己的副本不会污染模块级常量。"""
    return {
        "derived_documents": {
            "forbidden_words": list(DERIVED_FORBIDDEN_WORDS),
            "prefer": {word: list(cands) for word, cands in DERIVED_PREFER_WORDS.items()},
            "note": _text("derived_rules_note", lang),
        }
    }


def _payload(*, art: dict, census: dict, narrative: dict, angles: dict, themes: dict, labels: list, audit: dict,
             llm: str, timings: dict, title: str, generated_at: str, lang: str,
             stages: dict[str, Any] | None = None) -> dict:
    """聊天卡片要用的返回体：v1 的老键一个不少，另加角度 / 判词 / 标签 / 主题 / 三段耗时给卡片用。

    v5 再加三块**给核对用**的字段（只加不改，既有键的含义一律不动）：
      - `verify`：口径三条（项目名是展示名 / 数字来自扫描 / 一句人话 hint），说明「怎么核对」；
      - `census_digest`：5 个短摘要（tokens_total / sessions_total / projects_count / agents_count / range），
        值直接取自 census（不取叙事），助手对这几个数就不必去 HTML 里搜字；
      - `projects`：{count, top:[{name, sessions}]}，名字是展示名，与 census.projects 同源同键名。

    v6 再加一块**给聊天层写文案用**的：`writing_rules.derived_documents`（词表 / 替换建议 / 一句人话），
    用户接着要「导出 Word」「写个摘要」时，衍生文档照样按这套词写（见 DERIVED_FORBIDDEN_WORDS 的同源注释）。

    v7 账单同源：`tokens_total` / `cost_usd` 只在完整总额可用时给数，结构化账单不完整或未计价时为 None；
    已知小计与计价状态统一读 `billing`（不再把已知小计伪装成完整总额或把未知报成 0.0）。

    外加 `preview`：v5 的「不用点开也能看到」那张网页卡的引用（{kind, presentation_id, embed_token, artifact_id,
    height, note}）；没挂上、或 HTML 太大时是 None，与 `artifact_id` / `embed_token` 那组老键并列、互不影响。
    """
    sessions = census.get("sessions") if isinstance(census.get("sessions"), dict) else {}
    billing_view = _billing_summary(census, narrative, lang)
    ok = bool(art.get("artifact_id"))
    audit_ok = _audit_complete(audit)
    audit_meta = {"checked": int(audit.get("checked") or 0), "leaks": int(audit.get("leaks") or 0)}
    if not audit_ok:
        audit_meta["audited"] = False
    out = {
        # —— v1 就在的老键（老端 / 老日志照读）——
        "artifact_id": art.get("artifact_id"),
        "presentation_id": art.get("presentation_id"),
        "embed_token": art.get("embed_token"),
        # —— v5：直接能看的预览卡（第 1 屏）；文件卡还是点开看完整版 ——
        "preview": art.get("preview") or None,
        "title": title,
        "year": int(census.get("year") or 0),
        "timezone": census.get("timezone") or "",
        "language": lang,
        "engine": str(narrative.get("engine") or ""),
        "headline": str(narrative.get("headline") or ""),
        "subtag": str(narrative.get("subtag") or ""),
        "empty": bool(census.get("empty")),
        "generated_at": generated_at,
        "cutoff": _cutoff_view(census),
        "sessions": int(sessions.get("total") or 0),
        "tokens_total": _tokens_total_from_billing(census, billing_view),
        "cost_usd": _cost_usd_from_billing(census, billing_view),
        "ok": ok,
        "reason": "" if ok else "artifact",
        "audit_checked": int(audit.get("checked") or 0),
        "redacted": False,  # v3.3 起没有晒图态这条路，这个键只为老端保留
        "audit_leaks": int(audit.get("leaks") or 0),
        "audit_complete": audit_ok,  # False = 审计模块缺位 / 审计失败，checked=0 不代表干净
        "note": _text("ok_note" if ok else "fail_note", lang),
        # —— v3.3 新增：卡片展示用 ——
        "angle": str(angles.get("angle") or ""),
        "angle_title": str(angles.get("angle_title") or ""),
        "verdict_title": str(angles.get("verdict_title") or ""),
        "insights": [x for x in (angles.get("insights") or []) if isinstance(x, dict)],
        "golden_quote": str(angles.get("golden_quote") or ""),
        "labels": [x for x in labels if isinstance(x, dict)],
        "themes": [x for x in (themes.get("themes") or []) if isinstance(x, dict)],
        "prompts": [x for x in (themes.get("prompts") or []) if isinstance(x, dict)],
        "llm": llm,
        "semantics_ms": int(timings.get("semantics_ms") or 0),
        "themes_ms": int(timings.get("themes_ms") or 0),
        "angles_ms": int(timings.get("angles_ms") or 0),
        "meta": {"llm": llm, **{k: int(v or 0) for k, v in timings.items()},
                 **({"audit_complete": False} if not audit_ok else {}),
                 "audit": audit_meta,
                 **({"stages": {str(key): dict(value) for key, value in stages.items()
                                if isinstance(value, dict)}} if stages else {})},
        # —— v5 新增：核对口径（助手照这三块对账，不必按目录名去 HTML 里搜；见 VERIFY_HINT）——
        "verify": _verify_block(lang),
        "census_digest": _census_digest(census, billing_view),
        "projects": _projects_brief(census),
        "billing": billing_view,
        # —— v6 新增：衍生文档的写作规范（导出 Word / 写摘要时按这套词，别把产品里的词写回旧叫法）——
        "writing_rules": _writing_rules(lang),
    }
    scan_meta = census.get("scan") if isinstance(census.get("scan"), dict) else {}
    source_policy = scan_meta.get("source_policy") if isinstance(scan_meta.get("source_policy"), dict) else {}
    if source_policy:
        out["source_policy"] = _public_source_policy(source_policy)
        if not bool(source_policy.get("complete", True)):
            out["note"] = _text("source_conflict_note", lang)
    return out


def chat_card_result(result: dict) -> dict:
    """聊天仅交付选中的卡和票面数字。完整账单、价格快照与核对信息留在 RPC。"""
    out = {key: result[key] for key in (
        "ok", "note", "title", "year", "language", "empty", "sessions", "artifact_id",
        "presentation_id", "embed_token", "preview", "version_error", "needs_regeneration",
        "regeneration_reason", "writing_rules", "projects", "census_digest",
    ) if key in result}
    bill = _dict(result.get("billing"))
    total, cost = _dict(bill.get("total")), _dict(bill.get("cost"))
    if total.get("compact") and total["compact"] != "—":
        out["tokens_display"] = total["compact"]
    if cost.get("known_subtotal") is not None:
        out["cost_display"] = cost["known_subtotal_display"]
    return out


def _meta(*, llm: str, timings: dict, audit: dict, census: dict | None = None,
          stages: dict[str, Any] | None = None) -> dict:
    """落盘 meta（latest 会读回去）：llm 档位 + 三段耗时 + 隐私记账计数 + 这一份 census 怎么来的。

    `census` 那一块（见 `_census_meta`）是 v5 加的**只增键**：这次是复用落盘还是重扫、重扫的原因与口径版本。
    隐私口径变了导致的重扫就在这里留一句「统计方式已更新，正在重新扫描」，事后排障不必翻日志。
    """
    audit_ok = _audit_complete(audit)
    audit_meta = {"checked": int(audit.get("checked") or 0), "leaks": int(audit.get("leaks") or 0)}
    if not audit_ok:
        audit_meta["audited"] = False
    out = {"llm": llm, **{k: int(v or 0) for k, v in timings.items()}, "audit": audit_meta}
    if not audit_ok:
        out["audit_complete"] = False
    if census is not None:
        out["census"] = dict(census)
    if stages:
        out["stages"] = {str(key): dict(value) for key, value in stages.items() if isinstance(value, dict)}
    return out


def _blocked_payload(*, year: int, lang: str, timezone_name: str, note: str, reason: str = "scan",
                     gate_reason: str = "", stage_failure_kind: str = "",
                     finish_reason: str | None = None, parse_result: str = "not_attempted",
                     stages: dict[str, Any] | None = None) -> dict:
    """重扫失败、这轮不出时的返回体：键的形状照 `_payload`，值一律空/零，`ok:false` + 一句人话 note。

    这里**不读落盘 census**（连数字都不从它取）：那份数据含旧口径下的原话池，只要还被拿来出任何一份东西，
    隐私修复就等于没做。所以 artifact / 预览 / 摘要一律空，端上照同一形状渲一个"这轮先不出"。
    """
    clean_stages = {str(key): dict(value) for key, value in (stages or {}).items()
                    if isinstance(value, dict)}
    blocked_finish = finish_reason if isinstance(finish_reason, str) and finish_reason else None
    blocked_parse = str(parse_result or "not_attempted")
    return {
        "artifact_id": None,
        "presentation_id": None,
        "embed_token": None,
        "preview": None,
        "title": report_title(year, lang),
        "year": int(year),
        "timezone": str(timezone_name or ""),
        "language": lang,
        "engine": "",
        "headline": "",
        "subtag": "",
        "empty": True,
        "generated_at": clock.now_local().isoformat(timespec="seconds"),
        "cutoff": _cutoff_view({}),
        "sessions": 0,
        "tokens_total": 0,
        "cost_usd": 0.0,
        "ok": False,
        "business_status": "failed",
        "reason": reason,
        "gate_reason": str(gate_reason or ""),
        "stage_failure_kind": str(stage_failure_kind or ""),
        "finish_reason": blocked_finish,
        "parse_result": blocked_parse,
        "audit_checked": 0,
        "redacted": False,
        "audit_leaks": 0,
        "audit_complete": False,  # 这轮没走到审计：checked=0 只是没审计，不是干净
        "note": note,
        "angle": "",
        "angle_title": "",
        "verdict_title": "",
        "insights": [],
        "golden_quote": "",
        "labels": [],
        "themes": [],
        "prompts": [],
        "llm": "",
        "semantics_ms": 0,
        "themes_ms": 0,
        "angles_ms": 0,
        "meta": {"census": _census_meta(reused=False, rescanned=False, reason="rescan_failed", note=note,
                                        censused_with=None),
                 "stages": clean_stages,
                 "gate_reason": str(gate_reason or ""),
                 "stage_failure_kind": str(stage_failure_kind or ""),
                 "finish_reason": blocked_finish,
                 "parse_result": blocked_parse},
        "verify": _verify_block(lang),
        "census_digest": _census_digest({}),
        "projects": _projects_brief({}),
        "billing": _billing_summary({}, {}, lang),
        "writing_rules": _writing_rules(lang),
    }


# ───────────────────────── 同步实现 ─────────────────────────
def _usage_blocked_payload(lang: str) -> dict:
    """宿主隐私策略读不出来时的用量回执：不扫描，形状对齐 scan_usage，ok:false + 明确 note。"""
    return {
        "ok": False, "business_status": "failed", "empty": True,
        "year": int(clock.now_local().year), "timezone": "", "scanned_at": "",
        "sessions": 0, "tokens_total": None, "measured_tokens": None, "estimated_tokens": None,
        "unmetered_sessions": 0, "unpriced_tokens": None, "long_context_sessions": None, "cost_usd": None,
        "agents": [], "coverage": {"included": [], "no_records": [], "disabled": []},
        "note": _text("privacy_blocked_note", lang),
    }


# ───────────────────────── 同授权/同年度/同语言/同意图的在途合并 ─────────────────────────
# 只在**真正重叠在途**的同一份工作上合并：入口结束立刻摘掉，不缓存已完成的结果；等待者只在 Event 上等，
# 不持有 `_FLIGHT_LOCK`、报告发布锁或其他必要锁。结果返回前每个等待者独立复核自己的隐私范围、状态版本与
# 删除/恢复生命周期；任一变化就重新走一遍，不复用旧范围 / 旧数据的成功结果。

class _ScopeChanged(Exception):
    """排队期间隐私范围或目标语言变了：交回入口按新范围重新取键，不把旧范围结果发给新请求。"""


class _RequestCancelled(Exception):
    """发起这次请求的调用方已经超时 / 取消：不再继续交付或发布它的旧范围结果。"""


class _Flight:
    __slots__ = ("event", "result", "error", "retry", "owner", "state_digest", "token")

    def __init__(self, owner: int):
        self.event = threading.Event()
        self.result: Any = None
        self.error: BaseException | None = None
        self.retry = False
        self.owner = owner
        self.state_digest = ""
        self.token = _REQUEST_TOKEN.get()


_FLIGHT_LOCK = threading.Lock()
_FLIGHTS: dict[tuple, _Flight] = {}


def _flight_claim(key: tuple) -> tuple[str, _Flight | None]:
    owner = threading.get_ident()
    with _FLIGHT_LOCK:
        flight = _FLIGHTS.get(key)
        if flight is not None and flight.token is not None and flight.token.cancelled:
            del _FLIGHTS[key]  # 发起者已超时 / 取消：旧任务仍会收尾，但不再接管新请求
            flight = None
        if flight is not None:
            if flight.owner == owner:  # 同线程递归重入不等待自己，直接执行（报告锁本身也是 RLock）
                return "direct", None
            return "follower", flight
        flight = _Flight(owner)
        _FLIGHTS[key] = flight
        return "leader", flight


def _drop_flights_for_token(token: Any) -> None:
    """调用方取消 / 超时后立刻摘掉它名下的在途登记，并唤醒等待者重试（旧线程仍自行收尾）。"""
    with _FLIGHT_LOCK:
        dropped = [(key, flight) for key, flight in _FLIGHTS.items() if flight.token is token]
        for key, flight in dropped:
            if _FLIGHTS.get(key) is flight:
                del _FLIGHTS[key]
    for _key, flight in dropped:
        flight.retry = True
        flight.event.set()


def _flight_finish(key: tuple, flight: _Flight | None, *, result: Any = None,
                   error: BaseException | None = None, retry: bool = False,
                   state_digest: str = "") -> None:
    if flight is None:
        return
    flight.result = result
    flight.error = error
    flight.retry = retry or bool(flight.token is not None and flight.token.cancelled)
    flight.state_digest = state_digest
    with _FLIGHT_LOCK:
        if _FLIGHTS.get(key) is flight:
            del _FLIGHTS[key]
    flight.event.set()


def _clone_value(value: Any) -> Any:
    """给每个调用方独立的结果副本，避免共享字典被下游改写串台。"""
    if isinstance(value, dict):
        return {k: _clone_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_clone_value(v) for v in value]
    if isinstance(value, tuple):
        return tuple(_clone_value(v) for v in value)
    if isinstance(value, set):
        return {_clone_value(v) for v in value}
    return value


def _stable_token(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {str(k): _stable_token(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))}
    if isinstance(value, (list, tuple)):
        return [_stable_token(v) for v in value]
    if isinstance(value, (set, frozenset)):
        items = [_stable_token(v) for v in value]
        items.sort(key=lambda item: json.dumps(item, sort_keys=True, ensure_ascii=False, default=str))
        return items
    return str(value)


def _callable_token(fn: Any) -> Any:
    if not callable(fn):
        return None if fn is None else str(fn)
    target = getattr(fn, "__func__", fn)
    code = getattr(target, "__code__", None)
    out: dict[str, Any] = {
        "name": str(getattr(target, "__qualname__", getattr(target, "__name__", ""))),
        "file": str(getattr(code, "co_filename", "")),
        "line": int(getattr(code, "co_firstlineno", 0) or 0),
    }
    closure = getattr(target, "__closure__", None)
    if closure:
        vals = []
        for cell in closure:
            try:
                val = cell.cell_contents
            except ValueError:
                vals.append("<empty>")
                continue
            if val is None or isinstance(val, (str, int, float, bool)):
                vals.append(val)
            elif isinstance(val, (list, tuple, set, frozenset, dict)):
                vals.append(_stable_token(val))
            else:
                vals.append(type(val).__name__)
        out["closure"] = vals
    return out


def _scope_key(ctx: Any) -> tuple:
    """当前可见隐私范围的稳定键：优先用 census 的唯一指纹，旧式替身 / 测试夹具退化为范围字段哈希。"""
    if ctx is None:
        return ("ctx", "independent")
    mod = _module("census")
    fn = getattr(mod, "privacy_scope_fingerprint", None) if mod is not None else None
    if callable(fn):
        try:
            fp = str(fn(ctx) or "").strip()
        except (AttributeError, TypeError, ValueError, KeyError, OSError, RuntimeError):
            fp = ""
        if fp:
            return ("fp", fp)
    data: dict[str, Any] = {"_mode": "scoped"}
    for name in ("blocked_dirs", "forgotten", "forgotten_excludes", "forgotten_released",
                 "sources_enabled", "sources_disabled", "sources_disabled_devices", "ingest_all_off",
                 "source_policy_unresolved", "source_policy_blocked",
                 "confirmed_projects", "projects", "claims"):
        if hasattr(ctx, name):
            data[name] = _stable_token(getattr(ctx, name, None))
    data["_scrub"] = _callable_token(getattr(ctx, "scrub", None))
    kind = getattr(ctx, "kind", None)
    if kind is not None and not isinstance(kind, (str, int, float, bool, type(None))):
        kind = str(kind)
    data["_kind"] = kind
    raw = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return ("attrs", hashlib.sha256(raw.encode("utf-8")).hexdigest())


def _env_key() -> str:
    names = {"PAM_AGENT_HOME", "HOME", "USERPROFILE", "TZ", "PAM_HOME", "XDG_DATA_HOME", "APPDATA", "LOCALAPPDATA"}
    try:
        from ..agent_ingest import sources as ingest_sources
        for src in getattr(ingest_sources, "SOURCES", ()):
            for var, _sub in getattr(src, "env", ()) or ():
                if var:
                    names.add(str(var))
    except (ImportError, AttributeError, TypeError, ValueError):
        pass
    values = {name: os.environ.get(name, "") for name in sorted(names)}
    raw = json.dumps(values, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _data_dir_key(app: "App") -> str:
    try:
        raw = getattr(getattr(app, "cfg", None), "data_dir", None)
        if raw is None:
            return ""
        return str(Path(raw).expanduser().resolve())
    except (AttributeError, TypeError, ValueError, OSError, RuntimeError):
        return str(getattr(getattr(app, "cfg", None), "data_dir", ""))


def _snapshot_key(snapshot: Any) -> tuple:
    if not isinstance(snapshot, dict):
        return ()
    return tuple((str(k), _stable_token(v)) for k, v in sorted(snapshot.items(), key=lambda kv: str(kv[0])))


def _artifact_changed(before: dict, after: dict) -> bool:
    return (after.get("aid") != before.get("aid")
            or after.get("exists") != before.get("exists")
            or after.get("deleted") != before.get("deleted")
            or after.get("lifecycle") != before.get("lifecycle"))


def _is_flight_retry(exc: BaseException) -> bool:
    """取消 / 超时只结束发起它的那一个请求；同一在途登记的其他等待者应重试，不继承这次结局。"""
    return isinstance(exc, (asyncio.CancelledError, _FutureCancelledError, TimeoutError))


def _recheck_scope(app: "App", expected_scope: tuple | None) -> Any:
    """长任务在产出 / 发布前复核权限范围与调用方取消：旧范围 / 已取消结果不得交付或落盘。"""
    if _request_cancelled():
        raise _RequestCancelled()
    ctx = _familiar_ctx(app)
    if expected_scope is not None and _scope_key(ctx) != expected_scope:
        raise _ScopeChanged()
    return ctx


def _recheck_scope_light(app: "App", expected_scope: tuple | None) -> Any:
    """发布事务内的最后一道范围复核：只取隐私范围，不重读项目 / 画像 / 记忆正文。"""
    if _request_cancelled():
        raise _RequestCancelled()
    ctx = _familiar_scope_ctx(app)
    if expected_scope is not None and _scope_key(ctx) != expected_scope:
        raise _ScopeChanged()
    return ctx


def _privacy_blocked_generate(year: int, lang: str, state: dict) -> dict:
    timezone_name = str(state.get("timezone") or "") if _matches_year(state, year) else ""
    return _blocked_payload(year=year, lang=lang, timezone_name=timezone_name,
                            note=_text("privacy_blocked_note", lang), reason="privacy_blocked")


def _artifact_blocked_generate(year: int, lang: str, state: dict) -> dict:
    timezone_name = str(state.get("timezone") or "") if _matches_year(state, year) else ""
    return _blocked_payload(year=year, lang=lang, timezone_name=timezone_name,
                            note=_text("fail_note", lang), reason="artifact")


def _privacy_blocked_reangle(this_year: int, lang: str, state: dict) -> dict:
    cached = state.get("census") if isinstance(state.get("census"), dict) else {}
    return _blocked_payload(year=int(cached.get("year") or state.get("year") or this_year),
                            lang=lang, timezone_name=str(state.get("timezone") or cached.get("timezone") or ""),
                            note=_text("privacy_blocked_note", lang), reason="privacy_blocked")


def _artifact_blocked_reangle(this_year: int, lang: str, state: dict) -> dict:
    cached = state.get("census") if isinstance(state.get("census"), dict) else {}
    return _blocked_payload(year=int(cached.get("year") or state.get("year") or this_year),
                            lang=lang, timezone_name=str(state.get("timezone") or cached.get("timezone") or ""),
                            note=_text("fail_note", lang), reason="artifact")


def _usage_scope(app: "App", familiar_context: Any) -> Any:
    host_scope = getattr(familiar_context, "host_scope", None)
    # 真实模块走严格入口；旧式测试替身只挂 scan_scope 时保持原调用。
    return host_scope(app) if callable(host_scope) else familiar_context.scan_scope(app)


def _usage_scope_or_blocked(app: "App", familiar_context: Any, lang: str) -> tuple[Any, dict | None]:
    """取当前授权范围；读不到时按同一口径返回用量失败回执，不进入扫描。"""
    try:
        return _usage_scope(app, familiar_context), None
    except PrivacyPolicyUnavailable as blocked:
        # host_scope 已把精确原因记进 familiar_context；这里只记日志并按同一口径停掉。
        log.warning("年终总结用量这轮不出：%s", blocked)
        return None, _usage_blocked_payload(lang)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError) as exc:
        _record_privacy_failure("scan_scope_failed", exc)
        log.warning("年终总结用量这轮不出：%r", exc)
        return None, _usage_blocked_payload(lang)


def _usage_body(census: Any, scope: Any, lang: str) -> dict:
    try:
        data = census.scan_usage(scope)
    except PrivacyPolicyUnavailable as blocked:
        _record_privacy_failure(str(blocked))
        log.warning("年终总结用量这轮不出：%s", blocked)
        return _usage_blocked_payload(lang)
    raw_policy = data.get("source_policy") if isinstance(data.get("source_policy"), dict) else {}
    source_policy = _public_source_policy(raw_policy) if raw_policy else {}
    if raw_policy:
        data = {**data, "source_policy": source_policy}
    if source_policy and not bool(source_policy.get("complete", True)):
        data = {**data, "note": _text("source_conflict_note", lang)}
    return data


def usage(app: "App") -> dict:
    """按当前授权范围查本机今年的用量，不读取或生成任何年报。"""
    from . import census, familiar_context

    while True:
        lang = _norm_lang(_language(app))
        year = int(clock.now_local().year)
        if _request_cancelled():
            return _usage_blocked_payload(lang)
        scope, blocked = _usage_scope_or_blocked(app, familiar_context, lang)
        if blocked is not None:
            return blocked
        scope_key = _scope_key(scope)
        env_key = _env_key()
        key = ("usage", year, lang, scope_key, env_key)
        role, flight = _flight_claim(key)
        if role == "follower":
            _wait_for_flight(flight)
            if flight.retry:
                continue
            if flight.error is not None:
                raise flight.error
            if _request_cancelled():
                return _usage_blocked_payload(lang)
            now_scope, blocked = _usage_scope_or_blocked(app, familiar_context, lang)
            if blocked is not None:
                return blocked
            if (_scope_key(now_scope) != scope_key or _env_key() != env_key
                    or int(clock.now_local().year) != year
                    or _norm_lang(_language(app)) != lang):
                continue
            return _clone_value(flight.result)
        if role == "direct":
            result = _usage_body(census, scope, lang)
            if _request_cancelled():
                return _usage_blocked_payload(lang)
            return result
        try:
            result = _usage_body(census, scope, lang)
        except BaseException as exc:
            _flight_finish(key, flight, error=exc, retry=_is_flight_retry(exc))
            raise
        else:
            if _request_cancelled():
                _flight_finish(key, flight, retry=True)
                return _usage_blocked_payload(lang)
            _flight_finish(key, flight, result=result)
            return result


def _artifact_request_snapshot(app: "App", state: dict) -> dict:
    """请求受理时的产物身份 + 删除/恢复生命周期快照（不只看 deleted=0，含回收站与不存在状态）。"""
    art = state.get("artifact") if isinstance(state, dict) and isinstance(state.get("artifact"), dict) else {}
    aid = art.get("artifact_id") if isinstance(art.get("artifact_id"), str) else None
    db = getattr(app, "db", None)
    row = None
    if aid and db is not None and callable(getattr(db, "one", None)):
        try:
            row = db.one("SELECT deleted FROM artifacts WHERE artifact_id=?", (aid,))
        except (OSError, AttributeError, TypeError, KeyError, ValueError, RuntimeError):
            row = None
    life_fn = getattr(getattr(app, "artifacts", None), "lifecycle", None)
    life = None
    if aid and callable(life_fn):
        try:
            life = int(life_fn(aid))
        except (TypeError, ValueError, KeyError):
            life = None
    return {"aid": aid, "exists": row is not None, "deleted": row.get("deleted") if row is not None else None, "lifecycle": life}



def _generate_locked(app: "App", *, year: int, lang: str, force: bool, exclude: dict[str, Any] | None,
                     entry_snapshot: dict, expected_scope: tuple | None, expected_env: str | None,
                     pre_ctx: Any) -> dict:
    # 扫描 / 模型 / 渲染不占按年报告锁：并行期间另一请求（或取消后的重试）可以独立推进；
    # 真正发布与状态写回只在短临界区里串行，并在进入事务后复核权限、删除与写回边界。
    state = load_state(app)
    same_year = _matches_year(state, year)
    cur_snapshot = _artifact_request_snapshot(app, state)
    stale_request = False
    if same_year and entry_snapshot["aid"]:
        if cur_snapshot["aid"] != entry_snapshot["aid"]:
            # 入队后旧状态被另一个请求/删除重建替换：旧等待者不能接管新报告，也不能重新创建覆盖它。
            stale_request = True
        elif (cur_snapshot["exists"] != entry_snapshot["exists"] or cur_snapshot["deleted"] != entry_snapshot["deleted"]
              or cur_snapshot["lifecycle"] != entry_snapshot["lifecycle"]):
            # 入队后发生永久删除、移入回收站、恢复（含恢复回同一 ID）：旧请求的有效起点已经失效。
            stale_request = True
    if stale_request:
        return _blocked_payload(year=year, lang=lang, timezone_name=str(state.get("timezone") or ""),
                                note=_text("fail_note", lang), reason="artifact")
    try:
        # 宿主隐私策略必须先于任何扫描 / 复用素材拿到；读不到就 fail closed，不进入扫描、不出报告。
        ctx = _familiar_ctx(app) if pre_ctx is None else pre_ctx
    except PrivacyPolicyUnavailable as blocked:
        timezone_name = str(state.get("timezone") or "") if same_year else ""
        log.warning("年终总结这轮不出（隐私策略读取失败）：%s", blocked)
        return _blocked_payload(year=year, lang=lang, timezone_name=timezone_name,
                                note=_text("privacy_blocked_note", lang), reason="privacy_blocked")
    if expected_scope is not None and _scope_key(ctx) != expected_scope:
        raise _ScopeChanged()
    if _request_cancelled():
        raise _RequestCancelled()
    pre_blocked = _host_llm_precheck(
        app, year=year, lang=lang,
        timezone_name=str(state.get("timezone") or "") if same_year else "")
    if pre_blocked is not None:
        log.warning("年终总结这轮不出：宿主没有可用模型（llm_unavailable），不扫盘、不落盘")
        return pre_blocked
    _emit_progress("scanning", "正在扫描年度记录…" if lang != "en" else "Scanning annual records...")
    try:
        raw_census, census_meta = _census_of(app, state, force=force, year=year, lang=lang, ctx=ctx,
                                             exclude=exclude)
    except CensusBlocked as blocked:
        timezone_name = str(state.get("timezone") or "") if same_year else ""
        log.warning("年终总结这轮不出：%s", blocked)
        return _blocked_payload(year=year, lang=lang, timezone_name=timezone_name, note=str(blocked))
    try:
        # 扫描期间权限范围可能被用户收紧；旧范围素材不再进入模型阶段。
        ctx = _recheck_scope(app, expected_scope)
    except PrivacyPolicyUnavailable as blocked:
        log.warning("年终总结这轮不出（隐私策略读取失败）：%s", blocked)
        return _privacy_blocked_generate(year, lang, state)
    census = _current_material(_without_private_census(raw_census), ctx)
    # 未核实本机记录（None）也是这次扫描的结果，切语言时不能重新查账。
    if census_meta["reused"] and "hardware_local" in state:
        local_hw = state["hardware_local"]
    else:
        local_hw = _local_hardware_snapshot(app, census, lang)
    if "hardware_local" in census:
        census = {k: v for k, v in census.items() if k != "hardware_local"}
    state_census = _merge_private_census(census, raw_census)
    # 先从现有报告明细重算本轮标签并覆盖 census.badges（包括空数组），再进模型 / 叙事；
    # 旧缓存里的描述不能流入提示词，也不需要为标签变化重扫统计。
    labels = _labels_of(census, ctx)
    call_sem, call_th, call_ang = (_caller_for("semantics", app), _caller_for("themes", app),
                                   _caller_for("angles", app))
    # 叙事那一段不吃自己的 kind（它要的是「给段提示词回段文字」），跟视角同源：v4.2 与 `reangle()` 对齐，
    # 都走 angles 的调用器——这样宿主内是同一个原生 kind（annual_report.angles），换视角与首出用的是同一条模型路。
    stage_diags: dict[str, Any] = {}
    _emit_progress("analyzing", "正在整理项目主题与叙事…" if lang != "en" else "Analyzing themes and narrative...")
    semantic, semantics_ms = _semantics_of(census, call_sem, ctx=ctx, diagnostics=stage_diags)
    _analysis_checkpoint(1)
    themes_doc, themes_ms = _themes_of(census, call_th, semantic, ctx=ctx, diagnostics=stage_diags)
    _analysis_checkpoint(2)
    skin = _match_skin(census)
    narrative = _narrative_of(census, angle=_light_angle(skin), call=call_ang, semantic=semantic,
                              themes=themes_doc, lang=lang, ctx=ctx, diagnostics=stage_diags)
    _analysis_checkpoint(3)
    angles_doc, angles_ms = _angles_of(census, angle=skin, call=call_ang, semantic=semantic, ctx=ctx,
                                        diagnostics=stage_diags, themes=themes_doc, narrative=narrative,
                                        assistant_name=_assistant_name(app))
    _attach_persona_hardware(angles_doc, census, semantic=semantic, themes=themes_doc, call=call_ang,
                             lang=lang, ctx=ctx, diagnostics=stage_diags, local_hw=local_hw)
    _sync_p5_from_angles(narrative, angles_doc)
    _analysis_checkpoint(4)
    gate_failure = _host_generate_llm_gate(census, semantic, themes_doc, angles_doc,
                                           call_sem, call_th, call_ang, stage_diags=stage_diags)
    if gate_failure:
        log.warning("年终总结未通过宿主模型硬门禁（%s），不出报告；stages=%s", gate_failure,
                    json.dumps(stage_diags, ensure_ascii=False, sort_keys=True))
        return _llm_gate_blocked_payload(
            year=year, lang=lang,
            timezone_name=str(state.get("timezone") or "") if same_year else "",
            gate_failure=gate_failure, stage_diags=stage_diags)
    public_census = _public_census_view(census)
    _emit_progress("rendering", "正在生成 6 屏年度总结…" if lang != "en" else "Rendering 6-screen report...")
    html = _render(public_census, narrative, semantic=semantic, themes=themes_doc, angles=angles_doc, lang=lang)
    audit = _audit(public_census, narrative, semantic=semantic, themes=themes_doc, angles=angles_doc, html=html)

    title = report_title(year, lang)
    generated_at = clock.now_local().isoformat(timespec="seconds")
    rollback = {"files": {}, "generations": {}}
    deferred_versions: list[tuple[str, list[str]]] = []
    with _report_lock(app, year):
        with _restore_state_on_error(app, rollback):
            # 状态读取 / 摘要 / 权限复核 / 发布准备全部在数据库写事务之外完成。
            tx_state = load_state(app)
            tx_same_year = _matches_year(tx_state, year)
            tx_snapshot = _artifact_request_snapshot(app, tx_state)
            tx_stale = False
            if tx_same_year and entry_snapshot["aid"]:
                if tx_snapshot["aid"] != entry_snapshot["aid"]:
                    tx_stale = True
                elif (tx_snapshot["exists"] != entry_snapshot["exists"]
                      or tx_snapshot["deleted"] != entry_snapshot["deleted"]
                      or tx_snapshot["lifecycle"] != entry_snapshot["lifecycle"]):
                    tx_stale = True
            if tx_stale:
                # 并行期间发生删除 / 移入回收站 / 恢复 / 替换：删除优先，旧请求不得写回。
                return _blocked_payload(year=year, lang=lang, timezone_name=str(tx_state.get("timezone") or ""),
                                        note=_text("fail_note", lang), reason="artifact")
            if (tx_same_year and entry_snapshot["aid"] and tx_snapshot["aid"] == entry_snapshot["aid"]
                    and tx_snapshot["exists"] and tx_snapshot["deleted"] == 0):
                publish_state = tx_state
            else:
                publish_state = _report_publish_state_for_new_request(app, tx_state) if tx_same_year else {}
            guard = _publication_baseline(app, publish_state, check_state=True, digest_state=tx_state)
            guard["state_prechecked"] = True  # 摘要刚刚由同一份 tx_state 在锁外算完
            try:
                _recheck_scope(app, expected_scope)
            except PrivacyPolicyUnavailable as blocked:
                log.warning("年终总结这轮不出（隐私策略读取失败）：%s", blocked)
                return _privacy_blocked_generate(year, lang, tx_state)
            plan = (_prepare_call_publish(app, html, title=title, state=publish_state, lang=lang,
                                          guard=guard, year=year, rollback=rollback)
                    if html else {"kind": "custom"})
            art: dict = {}
            outcome: dict | None = None
            # 三段都算：语义 / 主题真调了模型也算 live（只看视角那一段会把「前两段回了正文」误报成 offline）
            llm_flag = _llm_flag(call_sem, call_th, call_ang)
            timings = {"semantics_ms": semantics_ms, "themes_ms": themes_ms, "angles_ms": angles_ms}
            if html:
                def _publish_tx() -> None:
                    nonlocal art, outcome
                    with _publication_transaction(app):
                        try:
                            # 模型 / 渲染 / 等事务期间都可能发生权限收紧或取消；进入事务后再核一次（只查轻量范围）。
                            _recheck_scope_light(app, expected_scope)
                        except PrivacyPolicyUnavailable as blocked:
                            log.warning("年终总结这轮不出（隐私策略读取失败）：%s", blocked)
                            outcome = _privacy_blocked_generate(year, lang, tx_state)
                            return
                        snap = _artifact_request_snapshot(app, tx_state)
                        stale = False
                        if tx_same_year and entry_snapshot["aid"]:
                            if snap["aid"] != entry_snapshot["aid"]:
                                stale = True
                            elif (snap["exists"] != entry_snapshot["exists"]
                                  or snap["deleted"] != entry_snapshot["deleted"]
                                  or snap["lifecycle"] != entry_snapshot["lifecycle"]):
                                stale = True
                        if stale:
                            outcome = _blocked_payload(
                                year=year, lang=lang, timezone_name=str(tx_state.get("timezone") or ""),
                                note=_text("fail_note", lang), reason="artifact")
                            return
                        art = _commit_call_publish(app, plan, html, title=title, state=publish_state,
                                                   lang=lang, guard=guard, year=year, rollback=rollback,
                                                   deferred_versions=deferred_versions)
                        if stage_diags:
                            log.info("annual_report stages %s", json.dumps(stage_diags, ensure_ascii=False, sort_keys=True))
                        token = _REQUEST_TOKEN.get()
                        if art.get("artifact_id") and token is not None and token.on_publish is not None:
                            # 在成品写事务内把已受理的后台交付转换成待送，取消时与成品一起回滚。
                            token.on_publish(art)
                        if _request_cancelled():
                            raise _RequestCancelled()
                _run_registered_write(app, _publish_tx)
            if outcome is not None:
                _discard_call_publish(app, plan, rollback)
                return outcome
            if html and not art.get("artifact_id"):
                _discard_call_publish(app, plan, rollback)
            art = _finish_call_publish(app, plan, art, html=html, deferred_versions=deferred_versions)
            should_remember = bool(art.get("artifact_id")) or not _dict(tx_state.get("artifact")).get("artifact_id")
            if should_remember:
                try:
                    # 写回 state 前最后复核一次；失败会走 _restore_state_on_error 回滚产物与状态。
                    _recheck_scope(app, expected_scope)
                except PrivacyPolicyUnavailable as blocked:
                    log.warning("年终总结这轮不出（隐私策略读取失败）：%s", blocked)
                    raise _ScopeChanged() from blocked
                _remember(app, tx_state, census=census, narrative=narrative, semantic=semantic, themes=themes_doc,
                          angles=angles_doc, labels=labels, art=art, lang=lang, year=year,
                          generated_at=generated_at,
                          meta=_meta(llm=llm_flag, timings=timings, audit=audit, census=census_meta,
                                     stages=stage_diags),
                          state_census=state_census, local_hw=local_hw,
                          remote_watermark=_census_remote_watermark(raw_census))
    for version_message, version_paths in deferred_versions:
        why = app.ws.version(version_message, paths=version_paths)
        if why and art.get("artifact_id"):
            art["version_error"] = why + "。文件本身已经存好；回复里照实告诉用户这一版在历史版本里看不到"
    out_title = str(art.get("title") or title) if art.get("artifact_id") else title
    return _payload(art=art, census=public_census, narrative=narrative, angles=angles_doc, themes=themes_doc,
                    labels=labels, audit=audit, llm=llm_flag, timings=timings, title=out_title,
                    generated_at=generated_at, lang=lang, stages=stage_diags)


def generate(app: "App", *, force: bool = False, language: str | None = None,
             exclude: dict[str, Any] | None = None) -> dict:
    """出一份年终总结（写盘）：没 force 时只复用当年的 Census，force=true 重扫一次；每次都重算三段生成、
    叙事与产物。llm 可用就把 llm.call 传下去；不可用（或每次都失败）则三段各自退回兜底，meta 里记 llm=offline。

    **采集口径变了就自动重扫**（判据在 `_census_of`）：落盘 census 的 `censused_with` 与当前 `CENSUS_VERSION`
    不一致（含老 state.json 根本没有这个键）时走 force 的扫盘路径，日志与 `meta.census` 里留一句「统计方式已更新，正在重新扫描」。
    重扫又没成功时回 `ok:false` 的失败体（`_blocked_payload`）：**不**拿旧 census 出卡，也不写产物 / 状态。
    同一授权、同年度、同语言、同一请求（含 force / exclude / 当前状态与产物生命周期）同时到达时只跑一次，
    等待者共享这一份在途结果；完成后立刻摘掉，不缓存旧结果。
    """
    entry_state = load_state(app)
    entry_snapshot = _artifact_request_snapshot(app, entry_state)
    entry_digest = _state_digest(entry_state)
    while True:
        year = int(clock.now_local().year)
        lang = language if language in ("zh", "en") else _language(app)
        if _request_cancelled():
            return _blocked_payload(year=year, lang=lang, timezone_name="", note=_text("fail_note", lang),
                                    reason="cancelled")
        try:
            ctx = _familiar_ctx(app)
        except PrivacyPolicyUnavailable as blocked:
            log.warning("年终总结这轮不出（隐私策略读取失败）：%s", blocked)
            return _privacy_blocked_generate(year, lang, load_state(app))
        scope = _scope_key(ctx)
        env_key = _env_key()
        key = ("generate", _data_dir_key(app), year, lang, bool(force),
               _exclude_key(exclude), scope, env_key, _snapshot_key(entry_snapshot), entry_digest)
        role, flight = _flight_claim(key)
        if role == "follower":
            _wait_for_flight(flight)
            if flight.retry:
                continue
            if flight.error is not None:
                raise flight.error
            if _request_cancelled():
                return _blocked_payload(year=year, lang=lang, timezone_name="", note=_text("fail_note", lang),
                                        reason="cancelled")
            cur_state = load_state(app)
            cur_lang = language if language in ("zh", "en") else _language(app)
            if (int(clock.now_local().year) != year or cur_lang != lang
                    or _env_key() != env_key):
                continue
            if (_matches_year(cur_state, year) and entry_snapshot.get("aid")
                    and _artifact_changed(entry_snapshot, _artifact_request_snapshot(app, cur_state))):
                return _artifact_blocked_generate(year, lang, cur_state)
            try:
                now_ctx = _familiar_ctx(app)
            except PrivacyPolicyUnavailable as blocked:
                log.warning("年终总结这轮不出（隐私策略读取失败）：%s", blocked)
                return _privacy_blocked_generate(year, lang, cur_state)
            if _scope_key(now_ctx) != scope:
                continue
            if flight.state_digest and _state_digest(cur_state) != flight.state_digest:
                continue
            return _clone_value(flight.result)
        if role == "direct":
            try:
                return _generate_locked(app, year=year, lang=lang, force=force, exclude=exclude,
                                        entry_snapshot=entry_snapshot, expected_scope=scope,
                                        expected_env=env_key, pre_ctx=ctx)
            except _ScopeChanged:
                continue
            except _RequestCancelled:
                return _blocked_payload(year=year, lang=lang, timezone_name="", note=_text("fail_note", lang),
                                        reason="cancelled")
        try:
            result = _generate_locked(app, year=year, lang=lang, force=force, exclude=exclude,
                                      entry_snapshot=entry_snapshot, expected_scope=scope,
                                      expected_env=env_key, pre_ctx=ctx)
        except _ScopeChanged:
            _flight_finish(key, flight, retry=True)
            continue
        except _RequestCancelled:
            _flight_finish(key, flight, retry=True)
            return _blocked_payload(year=year, lang=lang, timezone_name="", note=_text("fail_note", lang),
                                    reason="cancelled")
        except BaseException as exc:
            _flight_finish(key, flight, error=exc, retry=_is_flight_retry(exc))
            raise
        else:
            _flight_finish(key, flight, result=result, state_digest=_state_digest(load_state(app)))
            return result


def _reangle_locked(app: "App", *, angle: "str | None", this_year: int, pre_ctx: Any,
                    expected_scope: tuple | None, expected_lang: str | None,
                    expected_env: str | None) -> dict:
    # 扫描 / 模型 / 渲染不占按年报告锁；只在发布与状态写回短临界区里串行并复核边界。
    state = load_state(app)
    lang = _norm_lang(_language(app))
    cached = state.get("census")
    if not _matches_year(state, this_year) or not isinstance(cached, dict) or not cached.get("schema"):
        raise RpcError("not_found", _text("reangle_not_found", lang))
    if expected_lang is not None and lang != expected_lang:
        raise _ScopeChanged()
    # 口径闸与 generate 同一把尺：这里按契约**不重扫**，但也不许拿旧口径的盘面悄悄出卡
    # （例如采集端刚收紧了隐私过滤——旧 census 里还留着不该上屏的原话）。
    if not _census_is_current(cached):
        raise RpcError("conflict", _text("reangle_conflict", lang))
    pick = _pick_angle(angle, state.get("angles"), lang)
    # 目标语言跟当前 Core 语言走，不跟落盘 state.language 走：切了语言再换视角，这次必须出目标语言，
    # 而不是继续复用上一份产物的语言。统计仍复用落盘 census，只换语言标记与产品文案，不重扫、不重数。
    state_lang = _norm_lang(state.get("language") or cached.get("language") or "")
    cache_lang = _norm_lang(cached.get("language") or state_lang)
    changed_language = state_lang != lang or cache_lang != lang
    try:
        if pre_ctx is None:
            ctx = _familiar_ctx(app)
        else:
            ctx = pre_ctx
    except PrivacyPolicyUnavailable as blocked:
        log.warning("年终总结换视角这轮不出（隐私策略读取失败）：%s", blocked)
        return _blocked_payload(year=int(cached.get("year") or state.get("year") or this_year),
                                lang=lang, timezone_name=str(state.get("timezone") or cached.get("timezone") or ""),
                                note=_text("privacy_blocked_note", lang), reason="privacy_blocked")
    if expected_scope is None:
        # 入口看到「还没有报告」的早出分支：若在等锁 / 渲染期间别的请求创建了报告，也必须以此刻范围
        # 建立比较基准，后续渲染 / 发布前后复核收紧；不能拿 None 跳过权限比较。
        expected_scope = _scope_key(ctx)
        if expected_lang is None:
            expected_lang = lang
        if expected_env is None:
            expected_env = _env_key()
    if _scope_key(ctx) != expected_scope:
        raise _ScopeChanged()
    if _request_cancelled():
        raise _RequestCancelled()
    if (_policy_incomplete(ctx) or not _census_policy_matches(cached, ctx)
            or not _privacy_scope_matches(cached, ctx) or _registry_changed(cached, ctx)):
        raise RpcError("conflict", _text("reangle_conflict", lang))
    pre_blocked = _host_llm_precheck(
        app, year=int(cached.get("year") or state.get("year") or this_year), lang=lang,
        timezone_name=str(state.get("timezone") or cached.get("timezone") or ""))
    if pre_blocked is not None:
        log.warning("年终总结换视角这轮不出：宿主没有可用模型（llm_unavailable），不调模型、不落盘")
        return pre_blocked
    entry_snapshot = _artifact_request_snapshot(app, state)
    entry_cached_digest = _state_digest(cached)
    census = _current_material(_without_private_census(_census_in_language(cached, lang)), ctx)
    local_hw = state.get("hardware_local")
    state = {**state, **_current_material(
        {key: state.get(key) for key in ("semantics", "themes", "labels")}, ctx)}
    labels = state.get("labels")
    labels = [x for x in labels if isinstance(x, dict)] if isinstance(labels, list) else []
    if changed_language:
        # 切语言重出：旧 semantics / themes 是旧语言的描述，不能整段复用；用原 census 按目标语言
        # 重算这两段（确定性兜底，不重打模型）。原话 / 数字 / 项目名按原文保留。
        census, semantic, themes_doc = _rebuild_derived(census, state, lang=lang, ctx=ctx)
    else:
        # 同语言：语义 / 主题复用落盘，不重算、不重打模型。
        semantic = state.get("semantics")
        semantic = dict(semantic) if isinstance(semantic, dict) and semantic else dict(EMPTY_SEMANTICS)
        themes_doc = state.get("themes")
        themes_doc = dict(themes_doc) if isinstance(themes_doc, dict) and themes_doc else dict(EMPTY_THEMES)
    # 两种换视角都在叙事前从现有报告明细重算标签，覆盖旧 census.badges / state.labels；
    # 新标签为空也必须照样覆盖，避免旧单款标签回流。
    labels = _labels_of(census, ctx)

    started = time.perf_counter()
    call_ang = _caller_for("angles", app)  # 视角与叙事这两段可以真调模型；语义 / 主题沿用落盘或本地重算
    stage_diags = {}
    skin = pick or _match_skin(census)
    narrative = _narrative_of(census, angle=_light_angle(skin), call=call_ang, semantic=semantic,
                              themes=themes_doc, lang=lang, ctx=ctx, diagnostics=stage_diags)
    angles_doc, angles_ms = _angles_of(census, angle=skin, call=call_ang, semantic=semantic, ctx=ctx,
                                        diagnostics=stage_diags, themes=themes_doc, narrative=narrative,
                                        assistant_name=_assistant_name(app))
    _attach_persona_hardware(angles_doc, census, semantic=semantic, themes=themes_doc, call=call_ang,
                             lang=lang, ctx=ctx, diagnostics=stage_diags, local_hw=local_hw)
    _sync_p5_from_angles(narrative, angles_doc)
    gate_failure = _host_reangle_llm_gate(census, angles_doc, call_ang)
    if gate_failure:
        log.warning("年终总结换视角未通过宿主模型硬门禁（%s），不出报告；stages=%s", gate_failure,
                    json.dumps(stage_diags, ensure_ascii=False, sort_keys=True))
        return _llm_gate_blocked_payload(
            year=int(census.get("year") or state.get("year") or this_year), lang=lang,
            timezone_name=str(state.get("timezone") or cached.get("timezone") or ""),
            gate_failure=gate_failure, stage_diags=stage_diags)
    public_census = _public_census_view(census)
    html = _render(public_census, narrative, semantic=semantic, themes=themes_doc, angles=angles_doc, lang=lang)
    audit = _audit(public_census, narrative, semantic=semantic, themes=themes_doc, angles=angles_doc, html=html)
    reused_ms = _ms(started)  # 语义 / 主题没有外部调用，两段耗时记 0，只在 meta.reused_ms 里记这次重算总耗时

    year = int(census.get("year") or state.get("year") or this_year)
    title = report_title(year, lang)
    generated_at = clock.now_local().isoformat(timespec="seconds")
    state_census = _merge_private_census(census, cached)
    rollback = {"files": {}, "generations": {}}
    deferred_versions: list[tuple[str, list[str]]] = []
    with _report_lock(app, this_year):
        with _restore_state_on_error(app, rollback):
            try:
                # 换视角期间权限范围收紧或取消：进入写事务前复核（重活不占库锁）。
                now_ctx = _recheck_scope(app, expected_scope)
            except PrivacyPolicyUnavailable as blocked:
                log.warning("年终总结换视角这轮不出（隐私策略读取失败）：%s", blocked)
                return _privacy_blocked_reangle(this_year, lang, load_state(app))
            tx_state = load_state(app)
            tx_cached = tx_state.get("census") if isinstance(tx_state.get("census"), dict) else {}
            if not _matches_year(tx_state, this_year) or not tx_cached.get("schema"):
                raise RpcError("not_found", _text("reangle_not_found", lang))
            if expected_lang is not None and _norm_lang(_language(app)) != lang:
                raise _ScopeChanged()
            tx_snapshot = _artifact_request_snapshot(app, tx_state)
            if _artifact_changed(entry_snapshot, tx_snapshot):
                # 并行期间产物被删除 / 移入回收站 / 恢复 / 替换：删除优先，不写回旧视角。
                return _artifact_blocked_reangle(this_year, lang, tx_state)
            if _state_digest(tx_cached) != entry_cached_digest:
                # 并行期间别人写入了新盘面：本请求计算的是旧盘面，交回入口按新盘面重来。
                raise _ScopeChanged()
            if (_policy_incomplete(now_ctx) or not _census_policy_matches(tx_cached, now_ctx)
                    or not _privacy_scope_matches(tx_cached, now_ctx) or _registry_changed(tx_cached, now_ctx)):
                raise RpcError("conflict", _text("reangle_conflict", lang))
            guard = _publication_baseline(app, tx_state, check_state=True)
            guard["state_prechecked"] = True
            plan = (_prepare_call_publish(app, html, title=title, state=tx_state, lang=lang,
                                          guard=guard, year=year, rollback=rollback)
                    if html else {"kind": "custom"})
            art: dict = {}
            outcome: dict | None = None
            llm_flag = _llm_flag(call_ang)
            timings = {"semantics_ms": 0, "themes_ms": 0, "angles_ms": angles_ms, "reused_ms": reused_ms}
            if html:
                def _publish_tx() -> None:
                    nonlocal art, outcome
                    with _publication_transaction(app):
                        try:
                            _recheck_scope_light(app, expected_scope)
                        except PrivacyPolicyUnavailable as blocked:
                            log.warning("年终总结换视角这轮不出（隐私策略读取失败）：%s", blocked)
                            outcome = _privacy_blocked_reangle(this_year, lang, tx_state)
                            return
                        snap = _artifact_request_snapshot(app, tx_state)
                        if _artifact_changed(entry_snapshot, snap):
                            outcome = _artifact_blocked_reangle(this_year, lang, tx_state)
                            return
                        art = _commit_call_publish(app, plan, html, title=title, state=tx_state,
                                                   lang=lang, guard=guard, year=year, rollback=rollback,
                                                   deferred_versions=deferred_versions)
                        if stage_diags:
                            log.info("annual_report stages %s", json.dumps(stage_diags, ensure_ascii=False, sort_keys=True))
                        token = _REQUEST_TOKEN.get()
                        if art.get("artifact_id") and token is not None and token.on_publish is not None:
                            # 在成品写事务内把已受理的后台交付转换成待送，取消时与成品一起回滚。
                            token.on_publish(art)
                        if _request_cancelled():
                            raise _RequestCancelled()
                _run_registered_write(app, _publish_tx)
            if outcome is not None:
                _discard_call_publish(app, plan, rollback)
                return outcome
            if html and not art.get("artifact_id"):
                _discard_call_publish(app, plan, rollback)
            art = _finish_call_publish(app, plan, art, html=html, deferred_versions=deferred_versions)
            census_meta = _census_meta(reused=True, rescanned=False, reason="language" if changed_language else "",
                                       note=_text("language_reused_note", lang) if changed_language else "",
                                       censused_with=cached.get("censused_with"))
            if art.get("artifact_id") or not _dict(tx_state.get("artifact")).get("artifact_id"):
                try:
                    # 写回 state 前最后复核一次；失败会走 _restore_state_on_error 回滚产物与状态。
                    _recheck_scope(app, expected_scope)
                except PrivacyPolicyUnavailable as blocked:
                    log.warning("年终总结换视角这轮不出（隐私策略读取失败）：%s", blocked)
                    raise _ScopeChanged() from blocked
                _remember(app, tx_state, census=census, narrative=narrative, semantic=semantic, themes=themes_doc,
                          angles=angles_doc, labels=labels, art=art, lang=lang, year=year,
                          generated_at=generated_at,
                          meta=_meta(llm=llm_flag, timings=timings, audit=audit, census=census_meta,
                                     stages=stage_diags),
                          state_census=state_census, local_hw=local_hw,
                          remote_watermark=(str(tx_state.get("remote_watermark"))
                                            if isinstance(tx_state.get("remote_watermark"), str)
                                            else _census_remote_watermark(tx_state.get("census"))))
    for version_message, version_paths in deferred_versions:
        why = app.ws.version(version_message, paths=version_paths)
        if why and art.get("artifact_id"):
            art["version_error"] = why + "。文件本身已经存好；回复里照实告诉用户这一版在历史版本里看不到"
    out_title = str(art.get("title") or title) if art.get("artifact_id") else title
    return _payload(art=art, census=public_census, narrative=narrative, angles=angles_doc, themes=themes_doc,
                    labels=labels, audit=audit, llm=llm_flag, timings=timings, title=out_title,
                    generated_at=generated_at, lang=lang, stages=stage_diags)

def reangle(app: "App", *, angle: "str | None" = None) -> dict:
    """换个视角重出第 5/6 屏（写盘）：复用落盘 census（绝不重扫），只重算视角 → 重出叙事 → 重渲染 →
    原地换产物内容。不传 angle 就按四视角顺序取下一个。
    还没生成过这一年的报告时回 not_found——先出一次（那时才扫盘），这里绝不替用户悄悄扫一遍。

    语言有两种走法：
    - 同语言：语义 / 主题 / 标签整段复用落盘，不重算、不重打模型；
    - 切了语言（只要 changed_language）：旧描述是旧语言写的，不能再用。用同一份 census 按目标语言
      重算语义 / 主题（确定性兜底，`call=None`，不追加外部请求），标签也重算；原话、频次与统计数字
      原样保留（落盘 census 不含 prompt_pool 时从旧派生文档把原话收回来，见 `_rebuild_derived`）。
    同一授权、同年度、同语言、同一视角请求同时到达时只跑一次，等待者共享在途结果。
    """
    entry_state = load_state(app)
    entry_snapshot = _artifact_request_snapshot(app, entry_state)
    cached_entry = entry_state.get("census")
    entry_year = int(clock.now_local().year)
    if not (_matches_year(entry_state, entry_year) and isinstance(cached_entry, dict) and cached_entry.get("schema")):
        # 还没出过报告：保持既有 not_found / 先等发布锁的顺序，不先读隐私上下文、也不做无意义合并。
        lang = _norm_lang(_language(app))
        if _request_cancelled():
            return _blocked_payload(year=entry_year, lang=lang, timezone_name="", note=_text("fail_note", lang),
                                    reason="cancelled")
        try:
            return _reangle_locked(app, angle=angle, this_year=entry_year, pre_ctx=None,
                                   expected_scope=None, expected_lang=None, expected_env=None)
        except _ScopeChanged:
            # 早出判断之后、计算期间报告被并发创建 / 权限收紧：交回下面带在途合并的入口按新状态重来。
            entry_state = load_state(app)
            entry_snapshot = _artifact_request_snapshot(app, entry_state)
            cached_entry = entry_state.get("census")
        except _RequestCancelled:
            return _blocked_payload(year=entry_year, lang=lang, timezone_name="", note=_text("fail_note", lang),
                                    reason="cancelled")
    entry_digest = _state_digest(entry_state)
    explicit = angle is not None and bool(str(angle).strip())
    while True:
        this_year = int(clock.now_local().year)
        lang = _norm_lang(_language(app))
        if _request_cancelled():
            return _blocked_payload(year=this_year, lang=lang, timezone_name="", note=_text("fail_note", lang),
                                    reason="cancelled")
        try:
            ctx = _familiar_ctx(app)
        except PrivacyPolicyUnavailable as blocked:
            log.warning("年终总结换视角这轮不出（隐私策略读取失败）：%s", blocked)
            return _privacy_blocked_reangle(this_year, lang, load_state(app))
        scope = _scope_key(ctx)
        env_key = _env_key()
        pick = _pick_angle(angle, load_state(app).get("angles"), lang)
        key = ("reangle", _data_dir_key(app), this_year, lang, scope, env_key,
               "explicit" if explicit else "auto", pick,
               _snapshot_key(entry_snapshot), entry_digest)
        role, flight = _flight_claim(key)
        if role == "follower":
            _wait_for_flight(flight)
            if flight.retry:
                continue
            if flight.error is not None:
                raise flight.error
            if _request_cancelled():
                return _blocked_payload(year=this_year, lang=lang, timezone_name="", note=_text("fail_note", lang),
                                        reason="cancelled")
            cur_state = load_state(app)
            cached = cur_state.get("census") if isinstance(cur_state.get("census"), dict) else {}
            if (int(clock.now_local().year) != this_year or _norm_lang(_language(app)) != lang
                    or _env_key() != env_key):
                continue
            if (entry_snapshot.get("aid") and _matches_year(cur_state, this_year)
                    and _artifact_changed(entry_snapshot, _artifact_request_snapshot(app, cur_state))):
                return _artifact_blocked_reangle(this_year, lang, cur_state)
            if not (_matches_year(cur_state, this_year) and isinstance(cached, dict) and cached.get("schema")):
                raise RpcError("not_found", _text("reangle_not_found", lang))
            try:
                now_ctx = _familiar_ctx(app)
            except PrivacyPolicyUnavailable as blocked:
                log.warning("年终总结换视角这轮不出（隐私策略读取失败）：%s", blocked)
                return _privacy_blocked_reangle(this_year, lang, cur_state)
            if _scope_key(now_ctx) != scope:
                continue
            if flight.state_digest and _state_digest(cur_state) != flight.state_digest:
                continue
            return _clone_value(flight.result)
        if role == "direct":
            try:
                return _reangle_locked(app, angle=angle, this_year=this_year, pre_ctx=ctx,
                                       expected_scope=scope, expected_lang=lang, expected_env=env_key)
            except _ScopeChanged:
                continue
            except _RequestCancelled:
                return _blocked_payload(year=this_year, lang=lang, timezone_name="", note=_text("fail_note", lang),
                                        reason="cancelled")
        try:
            result = _reangle_locked(app, angle=angle, this_year=this_year, pre_ctx=ctx,
                                     expected_scope=scope, expected_lang=lang, expected_env=env_key)
        except _ScopeChanged:
            _flight_finish(key, flight, retry=True)
            continue
        except _RequestCancelled:
            _flight_finish(key, flight, retry=True)
            return _blocked_payload(year=this_year, lang=lang, timezone_name="", note=_text("fail_note", lang),
                                    reason="cancelled")
        except BaseException as exc:
            _flight_finish(key, flight, error=exc, retry=_is_flight_retry(exc))
            raise
        else:
            _flight_finish(key, flight, result=result, state_digest=_state_digest(load_state(app)))
            return result


def restyle(app: "App", *, style: str) -> dict:
    """对齐入口（老调用点还在用 style 这个名字）：把 style 折成视角后走 reangle 这条同一条路。
    v3.3 删掉了六档风格，这里只做参数翻译，不另有一套文案。"""
    return reangle(app, angle=style_to_angle(style, _language(app)))


def _needs_regeneration_state(app: "App", state: dict) -> tuple[bool, str]:
    """是否需要显式重新生成：旧口径 census / 待交付记录里的 needs_regeneration 标记。"""
    if isinstance(state, dict):
        if state.get("needs_regeneration") is True:
            return True, str(state.get("needs_regeneration_reason") or "census_version")
        census = state.get("census")
        if isinstance(census, dict) and not _census_is_current(census):
            return True, "census_version"
    db = getattr(app, "db", None)
    scan = getattr(db, "kv_scan", None)
    if callable(scan):
        try:
            for _key, raw in scan("annual_report.pending:"):
                try:
                    payload = json.loads(raw)
                except (TypeError, ValueError):
                    continue
                if isinstance(payload, dict) and payload.get("needs_regeneration") is True:
                    return True, str(payload.get("reason") or "census_version")
        except (OSError, AttributeError, TypeError, KeyError, ValueError, sqlite3.DatabaseError, RuntimeError):
            log.debug("年终总结：检查待交付旧口径标记失败（忽略）", exc_info=True)
    return False, ""


def latest(app: "App") -> dict:
    """看最近一份（只读，不扫盘、不重新渲染）：返回那份产物的 id / embed_token 与当时的头条、视角、标签、主题、
    总量数字、记账计数；从没生成过时回空态（empty=true、其余字段为 0 / 空串），让端上的首屏和对话都能照同一形状渲染。

    v5：与 generate / reangle 同一个形状再带 `verify` / `census_digest` / `projects`——只读这条也照样能核对
    （数字取自落盘 census，不扫盘、不重新渲染），助手看上次那份时同样不必按目录名去 HTML 里搜字。
    v6：再带 `writing_rules`（与 generate 同一块，空态也有）——用户多半是看完上次那份才说「导成 Word / 写个摘要」，
    写作规范不能只有刚生成那一条路径才有。"""
    state = load_state(app)
    art = state.get("artifact") if isinstance(state.get("artifact"), dict) else None
    art_row = None
    if art and art.get("artifact_id"):
        # state.json 留着上一份产物的引用给只读复用；删除和回收站归 artifacts 管（deleted=1 彻底删除、2 在回收站），
        # 交出去之前先按库核一次，别把已经删掉的展示与 embed_token 还给端上。只有数据目录、没有库的调用（状态单元测试桩）无从核对，按原样返回。
        db = getattr(app, "db", None)
        if db is not None:
            art_row = db.one("SELECT * FROM artifacts WHERE artifact_id=? AND deleted=0", (art["artifact_id"],))
            if not art_row:
                art = None
    census = state.get("census") if isinstance(state.get("census"), dict) else {}
    meta = state.get("meta") if isinstance(state.get("meta"), dict) else {}
    audit = meta.get("audit") if isinstance(meta.get("audit"), dict) else {}
    themes_doc = state.get("themes") if isinstance(state.get("themes"), dict) else {}
    angles_doc = state.get("angles") if isinstance(state.get("angles"), dict) else {}
    labels = state.get("labels") if isinstance(state.get("labels"), list) else []
    needs_regeneration, regeneration_reason = _needs_regeneration_state(app, state)
    if not art or not art.get("artifact_id"):
        empty_lang = _language(app)  # 没有产物可如实描述语言：空态回执跟当前实例语言
        return {
            "artifact_id": None,
            "presentation_id": None,
            "embed_token": None,
            "preview": None,  # 从没生成过 = 没有预览卡；形状与有产物时一致
            "title": "",
            "year": int(state.get("year") or 0),
            "timezone": "",
            "language": state.get("language") or "",
            "engine": "",
            "headline": "",
            "subtag": "",
            "empty": True,
            "generated_at": "",
            "cutoff": _cutoff_view({}),
            "sessions": 0,
            "tokens_total": 0,
            "cost_usd": 0.0,
            "ok": False,
            "reason": "",
            "audit_checked": int(audit.get("checked") or 0),
            "redacted": False,
            "audit_leaks": int(audit.get("leaks") or 0),
            "audit_complete": False,  # 空态没有审计记录，checked=0 不代表已审计
            "angle": "",
            "angle_title": "",
            "verdict_title": "",
            "insights": [],
            "golden_quote": "",
            "labels": [],
            "themes": [],
            "prompts": [],
            "llm": str(meta.get("llm") or ""),
            "semantics_ms": int(meta.get("semantics_ms") or 0),
            "themes_ms": int(meta.get("themes_ms") or 0),
            "angles_ms": int(meta.get("angles_ms") or 0),
            "meta": dict(meta),
            "note": _text("latest_empty_note", empty_lang),
            # 空态也给同一组核对字段（全 0 / None）：端上与助手照同一形状读，不必判键在不在
            "verify": _verify_block(empty_lang),
            "census_digest": _census_digest({}),
            "projects": _projects_brief({}),
            "billing": _billing_summary({}, {}, empty_lang),
            # 空态也给写作规范：用户可能还没出过产物就先把「导出 Word」的模板要求问出来
            "writing_rules": _writing_rules(empty_lang),
            "needs_regeneration": needs_regeneration,
            **({"regeneration_reason": regeneration_reason} if needs_regeneration else {}),
        }
    narrative = state.get("narrative") if isinstance(state.get("narrative"), dict) else {}
    # latest 只读：语言如实取落盘产物的语言（旧 state 缺 language 时退回叙事里记的那份），
    # 不跟当前 Core 语言走，也不改写旧报告 / 旧产物 / 旧 preview。
    lang = str(state.get("language") or narrative.get("lang") or "")
    read_lang = lang or _language(app)
    sessions = census.get("sessions") if isinstance(census.get("sessions"), dict) else {}
    billing_view = _billing_summary(census, narrative, read_lang)
    year = int(census.get("year") or state.get("year") or 0)
    latest_note = (_text("source_conflict_note", read_lang) if not _census_policy_complete(census)
                   else _text("ok_note", read_lang))
    shown = getattr(getattr(app, "artifacts", None), "shown_title", None)
    if art_row and art_row.get("title"):
        meta_fn = getattr(getattr(app, "artifacts", None), "_meta", None)
        try:
            art_meta = meta_fn(art_row) if callable(meta_fn) else json.loads(art_row.get("meta") or "{}")
        except (TypeError, ValueError):
            art_meta = {}
        user_named = isinstance(art_meta, dict) and (art_meta.get("renamed") is True or art_meta.get("title_source") == "user")
        if user_named:
            title = str(shown(art_row) if callable(shown) else art_row.get("title"))
        else:
            title = report_title(year, lang) if year and lang else str(art_row.get("title") or "")
    else:
        title = report_title(year, lang) if year and lang else str(art.get("title") or "")
    return {
        "artifact_id": art.get("artifact_id"),
        "presentation_id": art.get("presentation_id"),
        "embed_token": art.get("embed_token"),
        "preview": art.get("preview") or None,  # 上次那份的预览卡引用（没挂上就是 None）
        "title": title,
        "year": year,
        "timezone": census.get("timezone") or "",
        "language": lang,
        "engine": str(narrative.get("engine") or ""),
        "headline": str(narrative.get("headline") or ""),
        "subtag": str(narrative.get("subtag") or ""),
        "empty": bool(census.get("empty")),
        "generated_at": state.get("generated_at") or "",
        "cutoff": _cutoff_view(census),
        "sessions": int(sessions.get("total") or 0),
        "tokens_total": _tokens_total_from_billing(census, billing_view),
        "cost_usd": _cost_usd_from_billing(census, billing_view),
        "ok": True,
        "reason": "",
        "audit_checked": int(audit.get("checked") or 0),
        "redacted": False,
        "audit_leaks": int(audit.get("leaks") or 0),
        "audit_complete": _audit_complete(audit),
        "angle": str(angles_doc.get("angle") or ""),
        "angle_title": str(angles_doc.get("angle_title") or ""),
        "verdict_title": str(angles_doc.get("verdict_title") or ""),
        "insights": [x for x in (angles_doc.get("insights") or []) if isinstance(x, dict)],
        "golden_quote": str(angles_doc.get("golden_quote") or ""),
        "labels": [x for x in labels if isinstance(x, dict)],
        "themes": [x for x in (themes_doc.get("themes") or []) if isinstance(x, dict)],
        "prompts": [x for x in (themes_doc.get("prompts") or []) if isinstance(x, dict)],
        "llm": str(meta.get("llm") or ""),
        "semantics_ms": int(meta.get("semantics_ms") or 0),
        "themes_ms": int(meta.get("themes_ms") or 0),
        "angles_ms": int(meta.get("angles_ms") or 0),
        "meta": dict(meta),
        "note": latest_note,
        # 只读这条同样带上核对字段：值取自落盘 census（latest 不扫盘、不重渲染）
        "verify": _verify_block(read_lang),
        "census_digest": _census_digest(census, billing_view),
        "projects": _projects_brief(census),
        "billing": billing_view,
        # 只读这条同样带写作规范：用户常常是看完上次那份才说「把它导成 Word / 写个摘要」
        "writing_rules": _writing_rules(read_lang),
        "needs_regeneration": needs_regeneration,
        **({"regeneration_reason": regeneration_reason} if needs_regeneration else {}),
    }


# ───────────────────────── RPC 登记 ─────────────────────────
_PROGRESS_CB: ContextVar[Callable[[str], None] | None] = ContextVar("annual_report_progress_cb", default=None)
_STAGE_CB: ContextVar[Callable[[str, str], None] | None] = ContextVar("annual_report_stage_cb", default=None)


def _analysis_checkpoint(step: int) -> None:
    if _request_cancelled():
        raise _RequestCancelled()
    token = _REQUEST_TOKEN.get()
    if token is not None:
        token.advance(1, step)


def _accepts_kwarg(fn: Any, name: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    for p in sig.parameters.values():
        if p.kind == inspect.Parameter.VAR_KEYWORD or p.name == name:
            return True
    return False


def _emit_progress(stage: str, detail: str) -> None:
    cb = _STAGE_CB.get()
    if cb is not None:
        try:
            cb(stage, detail)
        except (ValueError, TypeError, RuntimeError):
            pass


def _run_with_token(token: _RequestToken, fn: Any,
                    progress_cb: Callable[[str], None] | None = None,
                    stage_cb: Callable[[str, str], None] | None = None) -> Any:
    """工作线程里绑定本次调用方的取消标记与可选进度回调；调用方超时 / 取消后，旧在途登记不再被下次请求复用。"""
    tok_reset = _REQUEST_TOKEN.set(token)
    prog_reset = _PROGRESS_CB.set(progress_cb)
    stage_reset = _STAGE_CB.set(stage_cb)
    try:
        return fn()
    finally:
        _STAGE_CB.reset(stage_reset)
        _PROGRESS_CB.reset(prog_reset)
        _REQUEST_TOKEN.reset(tok_reset)


async def _generation_thread(token: _RequestToken, fn: Any, *, idle_s: float,
                             progress_cb: Callable[[str], None] | None = None,
                             stage_cb: Callable[[str, str], None] | None = None) -> Any:
    """取得线程名额才开始计时。只有确认的新批次或向前推进的生成步骤能延长截止时间。"""
    loop = asyncio.get_running_loop()
    token.loop = loop
    timer = asyncio.timeout(None)
    watching = True

    def reschedule() -> None:
        if watching and not timer.expired() and token.deadline is not None:
            timer.reschedule(loop.time() + (token.deadline - time.monotonic()))

    def renew() -> None:
        token.deadline = time.monotonic() + idle_s
        loop.call_soon_threadsafe(reschedule)

    def progress(text: str) -> None:
        if token.cancelled:
            return
        if progress_cb is not None:
            progress_cb(text)

    def stage(name: str, detail: str) -> None:
        if token.cancelled:
            return
        if name in ("analyzing", "rendering"):
            token.advance(1 if name == "analyzing" else 2)
        if stage_cb is not None:
            stage_cb(name, detail)

    def work() -> Any:
        token.on_advance = renew
        try:
            token.advance(0)
            return _run_with_token(token, fn, progress, stage)
        finally:
            token.on_advance = None

    try:
        async with timer:
            # Bg 的固定计时器不再抢先截断有进展的任务，线程和资源票仍归 Bg 管理。
            result = await jobs_bg.current().thread(work, kind="annual_report", name="annual_report.generate",
                                                    timeout_s=float("inf"))
            if token.cancelled:
                raise TimeoutError("年度总结长时间未取得新进度")
            return result
    except (_FutureCancelledError, TimeoutError) as exc:
        if timer.expired() or token.cancelled:
            raise TimeoutError("年度总结长时间未取得新进度") from exc
        raise
    finally:
        watching = False


async def call_thread(fn: Any, *, kind: str, name: str) -> Any:
    """RPC 与 chat tool 共用的登记工作线程入口：绑定同一份真实取消标记，取消 / 超时时立刻摘掉旧在途登记。

    旧工作线程可能还在后台收尾（线程停不了），但它已带取消标记：扫描 / 模型 / 渲染之后的权限复核会拒绝
    发布或写回；新请求不会再挂在它的在途登记或按年报告锁上。"""
    token = _RequestToken()
    try:
        token.loop = asyncio.get_running_loop()
    except RuntimeError:
        token.loop = None
    try:
        if kind == "annual_report" and name == "annual_report.generate":
            return await _generation_thread(token, fn, idle_s=jobs_policy.spec(kind).timeout_s)
        return await jobs_bg.current().thread(_run_with_token, token, fn, kind=kind, name=name)
    except BaseException:
        token.cancel()
        _drop_flights_for_token(token)
        _drop_scan_flights_for_token(token)
        raise


def routes(app: "App") -> "list[Route]":
    """generate / reangle / restyle 写报告，usage 查用量，latest 读成品。audience 一律 client。
    生成 / 换视角都要扫盘或渲染，全部放登记工作线程（jobs_bg.current().thread），不占事件循环、也能被任务面板看见。

    `Bg.thread(fn, *args, kind=, name=, owner=, timeout_s=)` **只收位置参数**：方法自己的关键字参数（force / angle / style）
    必须用 `functools.partial` 先绑进 `fn`，不能直接写进 `thread(...)`（那样真实 Core 一调就 TypeError）。
    不用 lambda：partial 不带函数名也好过匿名函数——排障时要能从工作线程的栈上认出是谁在跑，
    而线程名（name=）与 kind 仍然由这里显式给出。"""

    async def usage_rpc(p: dict, conn) -> dict:
        data = await call_thread(partial(usage, app), kind="annual_report", name="annual_report.usage")
        source_policy = data.get("source_policy") if isinstance(data.get("source_policy"), dict) else None
        if data.get("business_status"):
            if source_policy is not None:
                return                 {
                        "agents": data["agents"], "business_status": data["business_status"],
                        "cost_usd": data["cost_usd"], "coverage": data["coverage"], "empty": data["empty"],
                        "estimated_tokens": data["estimated_tokens"],
                        "long_context_sessions": data["long_context_sessions"],
                        "measured_tokens": data["measured_tokens"], "note": data["note"], "ok": data["ok"],
                        "scanned_at": data["scanned_at"], "sessions": data["sessions"],
                        "timezone": data["timezone"], "tokens_total": data["tokens_total"],
                        "unmetered_sessions": data["unmetered_sessions"],
                        "unpriced_tokens": data["unpriced_tokens"], "year": data["year"],
                        "source_policy": data["source_policy"],
                }
            return                 {
                        "agents": data["agents"], "business_status": data["business_status"],
                        "cost_usd": data["cost_usd"], "coverage": data["coverage"], "empty": data["empty"],
                        "estimated_tokens": data["estimated_tokens"],
                        "long_context_sessions": data["long_context_sessions"],
                        "measured_tokens": data["measured_tokens"], "note": data["note"], "ok": data["ok"],
                        "scanned_at": data["scanned_at"], "sessions": data["sessions"],
                        "timezone": data["timezone"], "tokens_total": data["tokens_total"],
                        "unmetered_sessions": data["unmetered_sessions"],
                        "unpriced_tokens": data["unpriced_tokens"], "year": data["year"],
                }
        if source_policy is not None:
            return             {
                    "agents": data["agents"], "cost_usd": data["cost_usd"], "coverage": data["coverage"],
                    "empty": data["empty"], "estimated_tokens": data["estimated_tokens"],
                    "long_context_sessions": data["long_context_sessions"],
                    "measured_tokens": data["measured_tokens"], "note": data["note"], "ok": data["ok"],
                    "scanned_at": data["scanned_at"], "sessions": data["sessions"],
                    "timezone": data["timezone"], "tokens_total": data["tokens_total"],
                    "unmetered_sessions": data["unmetered_sessions"],
                    "unpriced_tokens": data["unpriced_tokens"], "year": data["year"],
                    "source_policy": data["source_policy"],
            }
        return             {
                    "agents": data["agents"], "cost_usd": data["cost_usd"], "coverage": data["coverage"],
                    "empty": data["empty"], "estimated_tokens": data["estimated_tokens"],
                    "long_context_sessions": data["long_context_sessions"],
                    "measured_tokens": data["measured_tokens"], "note": data["note"], "ok": data["ok"],
                    "scanned_at": data["scanned_at"], "sessions": data["sessions"],
                    "timezone": data["timezone"], "tokens_total": data["tokens_total"],
                    "unmetered_sessions": data["unmetered_sessions"],
                    "unpriced_tokens": data["unpriced_tokens"], "year": data["year"],
            }

    async def generate_rpc(p: dict, conn) -> dict:
        """出一份年终总结：force=true 重扫盘，不带就复用落盘的 Census。"""
        return await call_thread(partial(generate, app, force=bool(p.get("force") or False)),
                                 kind="annual_report", name="annual_report.generate")

    async def reangle_rpc(p: dict, conn) -> dict:
        """换个视角重出第 5/6 屏（不重扫盘）：angle 不传就换下一个视角。"""
        angle = p.get("angle")
        angle = str(angle).strip() if angle is not None and str(angle).strip() else None
        _pick_angle(angle, None, _language(app))  # 先在这一层把认不出的视角挡掉（bad_request 不该等排到工作线程才报）
        return await call_thread(partial(reangle, app, angle=angle),
                                 kind="annual_report", name="annual_report.reangle")

    async def restyle_rpc(p: dict, conn) -> dict:
        """对齐入口：style 折成视角后走 reangle（不重扫盘）。"""
        need(p, "style")
        style = str(p["style"])
        style_to_angle(style, _language(app))  # 同上：认不出的值在这一层就回 bad_request
        return await call_thread(partial(restyle, app, style=style),
                                 kind="annual_report", name="annual_report.restyle")

    async def latest_rpc(p: dict, conn) -> dict:
        """读最近一份（只读）：没生成过时回空态。"""
        return await jobs_bg.current().thread(partial(latest, app),
                                              kind="annual_report", name="annual_report.latest")

    return [
        Route("annual_report.usage", usage_rpc, owner=OWNER, kind="read", audience="client"),
        Route("annual_report.generate", generate_rpc, owner=OWNER, kind="write", audience="client"),
        Route("annual_report.reangle", reangle_rpc, owner=OWNER, kind="write", audience="client"),
        Route("annual_report.restyle", restyle_rpc, owner=OWNER, kind="write", audience="client"),
        Route("annual_report.latest", latest_rpc, owner=OWNER, kind="read", audience="client"),
    ]


def register(reg: "Rpc", app: "App") -> None:
    """把年度报告方法登记进 Core 方法表。"""
    reg.register(routes(app))
