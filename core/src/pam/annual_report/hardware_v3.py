# 年度硬件 v3：双态硬件卡（Plan A 本地实测 / Plan B 理想推荐）。
#
# 口径（V3_CONTRACT.md 2.2 + 给开发者.txt）：
#   - mode="local" 只有在拿到经核实的本地设备型号 + 本地 AI 任务记录（区间或统计）时才出现；
#     有 tasks 区间时按区间合并去重（重叠 / 首尾相接只算一次），绝不用云端 Token 反推本地 GPU 时长；
#   - 其余一律 mode="ideal"（Plan B 默认）：基于真实 Token 规模、Agent 并发 / subagent 占比、
#     常用模型与任务形态（多路并行开发 / 视觉与界面精修 / 本地推理折腾 / 轻量日常助手）确定性给出
#     工作站定位与 3 项配置（统一内存 / 独立显存 / 固态存储）；
#   - facts 永远是确定性结果；LLM 只允许在通过长度（lead≤22 / body≤62 全角）、隐私清洗与数字溯源
#     校验后润色 lead/body，不通过回退确定性文案。
from __future__ import annotations

import json
import math
import re
from collections import Counter
from datetime import datetime, timezone
from typing import Any, Callable

from . import persona_v3, privacy

IDEAL_TITLE = "你的理想硬件"
LOCAL_TITLE = "你的本地工作站"
IDEAL_TITLE_EN = "Your Ideal Hardware"
LOCAL_TITLE_EN = "Your Local Workstation"
HARDWARE_LEAD_MAX_WIDTH = 22
HARDWARE_BODY_MAX_WIDTH = 62

_DEFAULT_LEAD = "给认真干活的你，一台稳定顺手的小主机。"

# 视觉 / 界面精修的迹象词：只在主题、项目名、原话与信号里找，不靠猜。
_VISUAL_RE = re.compile(
    r"界面|视觉|前端|页面|设计|截图|按钮|图标|排版|样式|布局|像素|边距|对齐|字号|字体|"
    r"figma|css|html|web|ui\b|ux\b|screenshot|layout|icon|font|button|image|图片|绘图|封面|海报",
    re.I,
)


def _as_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return max(0, int(value)) if math.isfinite(float(value)) else default
    if isinstance(value, str):
        try:
            number = float(value.strip())
        except ValueError:
            return default
        return max(0, int(number)) if math.isfinite(number) else default
    return default


_as_float = persona_v3._as_float


def _opt_dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _opt_list(value: Any) -> list:
    return value if isinstance(value, list) else []


# ---------------------------------------------------------------- 本地态（区间合并去重）


def _parse_ts(value: Any) -> float | None:
    """把时间戳（epoch 秒 / 毫秒或 ISO 字符串）转成 epoch 秒；认不出返回 None，绝不猜。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        if not math.isfinite(number):
            return None
        if abs(number) > 1e11:  # 毫秒时间戳
            number /= 1000.0
        return number
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            number = float(text)
        except ValueError:
            number = None
        if number is not None and math.isfinite(number):
            if abs(number) > 1e11:
                number /= 1000.0
            return number
        iso = text.replace("Z", "+00:00")
        try:
            moment = datetime.fromisoformat(iso)
        except ValueError:
            return None
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment.timestamp()
    return None


_START_KEYS = ("start", "started_at", "start_ts", "start_time", "begin", "from", "start_at")
_END_KEYS = ("end", "ended_at", "end_ts", "end_time", "stop", "to", "end_at")


def _first_value(task: dict, keys: tuple[str, ...]) -> Any:
    for key in keys:
        if key in task and task.get(key) is not None:
            return task.get(key)
    return None


def _task_interval(task: Any) -> tuple[float, float] | None:
    """一条本地任务 → (start, end) 区间。支持 dict / 二元组 / [start, duration]。"""
    if isinstance(task, dict):
        start = _parse_ts(_first_value(task, _START_KEYS))
        end = _parse_ts(_first_value(task, _END_KEYS))
        if start is not None and end is None:
            for key in ("duration_ms", "dur_ms", "gpu_ms", "elapsed_ms"):
                raw = task.get(key)
                if raw is not None:
                    ms = _as_float(raw)
                    if ms > 0:
                        end = start + ms / 1000.0
                        break
            if end is None:
                for key in ("duration_s", "duration_sec", "duration", "gpu_s", "seconds"):
                    raw = task.get(key)
                    if raw is not None:
                        sec = _as_float(raw)
                        if sec > 0:
                            end = start + sec
                            break
        if start is not None and end is not None and end > start:
            return start, end
        return None
    if isinstance(task, (list, tuple)) and len(task) >= 2:
        start = _parse_ts(task[0])
        end = _parse_ts(task[1])
        if start is not None and end is not None and end > start:
            return start, end
    return None


def _merge_intervals(intervals: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """重叠 / 首尾相接的区间合并成一条，返回去重后的区间列表。"""
    if not intervals:
        return []
    ordered = sorted((float(s), float(e)) for s, e in intervals if e > s)
    merged: list[list[float]] = []
    for start, end in ordered:
        if merged and start <= merged[-1][1]:
            if end > merged[-1][1]:
                merged[-1][1] = end
        else:
            merged.append([start, end])
    return [(start, end) for start, end in merged]


def dedup_hours(tasks: Any) -> tuple[float, list[tuple[float, float]]]:
    """从任务区间计算合并去重后的实际占用小时数（绝不重复计时）。"""
    intervals: list[tuple[float, float]] = []
    for task in _opt_list(tasks):
        interval = _task_interval(task)
        if interval is not None:
            intervals.append(interval)
    merged = _merge_intervals(intervals)
    seconds = sum(end - start for start, end in merged)
    return round(seconds / 3600.0, 2), merged


def _range_text(raw: Any, intervals: list[tuple[float, float]]) -> str:
    if isinstance(raw, str) and raw.strip():
        return privacy.scrub_text(raw.strip())
    if isinstance(raw, dict):
        start = raw.get("start") or raw.get("from") or raw.get("begin")
        end = raw.get("end") or raw.get("to") or raw.get("stop")
        if start and end:
            return privacy.scrub_text(f"{start} ~ {end}")
    if isinstance(raw, (list, tuple)) and len(raw) >= 2 and raw[0] and raw[1]:
        return privacy.scrub_text(f"{raw[0]} ~ {raw[1]}")
    if intervals:
        start = datetime.fromtimestamp(min(s for s, _ in intervals), tz=timezone.utc).strftime("%Y-%m-%d")
        end = datetime.fromtimestamp(max(e for _, e in intervals), tz=timezone.utc).strftime("%Y-%m-%d")
        return f"{start} ~ {end}"
    return ""


def _verified_local(local: Any) -> dict | None:
    """核实 local_hardware：设备型号 + 任务区间 / 统计记录齐备才算 Plan A，否则返回 None 走 Plan B。"""
    if not isinstance(local, dict):
        return None
    if local.get("verified") is False or local.get("is_verified") is False:
        return None
    if local.get("authorized") is False:
        return None
    model = str(local.get("device_model") or local.get("model") or local.get("device") or "").strip()
    if not model:
        return None

    tasks = local.get("tasks")
    task_rows = _opt_list(tasks)
    hours, merged = dedup_hours(task_rows)
    if not merged:
        # 没有可用区间时必须带明确统计值；有 tasks 却全解析不出来且没有统计值 → 不冒充本地实测。
        raw_hours = local.get("dedup_gpu_hours")
        if raw_hours is None:
            raw_hours = local.get("gpu_hours")
        if raw_hours is None or isinstance(raw_hours, bool):
            return None
        hours = round(_as_float(raw_hours, -1.0), 2)
        if hours < 0:
            return None

    task_count = _as_int(local.get("task_count") or local.get("total_tasks"))
    if task_count <= 0 and task_rows:
        task_count = len(task_rows)
    if task_count <= 0:
        return None

    active_days = _as_int(local.get("active_days"))
    if active_days <= 0 and merged:
        active_days = len({
            datetime.fromtimestamp(start, tz=timezone.utc).date() for start, _ in merged
        })
    if active_days <= 0:
        return None

    stats_range = _range_text(local.get("stats_range"), merged)
    if not stats_range:
        return None

    top_label = str(local.get("top_task_label") or "").strip()
    top_count = _as_int(local.get("top_task_count"))
    if not top_label or top_count <= 0:
        labels: Counter[str] = Counter()
        for task in task_rows:
            if not isinstance(task, dict):
                continue
            label = str(task.get("type") or task.get("label") or task.get("task_type")
                        or task.get("kind") or task.get("name") or "").strip()
            if label:
                labels[label] += 1
        if labels:
            label, count = labels.most_common(1)[0]
            top_label = top_label or label
            top_count = top_count or count
    if not top_label:
        top_label = "本地 AI 任务"
    if top_count <= 0:
        top_count = task_count

    return {
        "device_model": privacy.scrub_text(model),
        "stats_range": stats_range,
        "active_days": int(active_days),
        "dedup_gpu_hours": float(hours),
        "task_count": int(task_count),
        "top_task_label": privacy.scrub_text(top_label),
        "top_task_count": int(top_count),
        "merged_intervals": len(merged),
        "interval_merged_hours": float(hours),
    }


def _local_payload(info: dict, *, detected_machine: Any, lang: str) -> dict:
    """本地实测态：facts 只摆核实过的设备 / 统计周期 / 去重后的实际使用。"""
    model = info["device_model"]
    hours = info["dedup_gpu_hours"]
    task_count = info["task_count"]
    stats_range = info["stats_range"]
    top_label = info["top_task_label"]
    top_count = info["top_task_count"]
    active_days = info["active_days"]
    en = str(lang or "zh").lower() == "en"

    if en:
        en_top = "Local AI" if top_label == "本地 AI 任务" else top_label
        title = LOCAL_TITLE_EN
        lead = _trim_width(privacy.scrub_text(f"{task_count} local AI tasks on {model}."), HARDWARE_LEAD_MAX_WIDTH)
        panel_title = privacy.scrub_text(f"Local · {model}")[:32]
        facts = [
            ["Active days", f"{active_days} d"],
            ["GPU time", f"{hours:g} h"],
            [en_top[:12], f"{top_count}"],
        ]
        body = privacy.scrub_text(
            f"Overlap-merged intervals total {hours:g} h across {active_days} active day(s); "
            f"top workload: {en_top} ({top_count})."
        )
        footer_note = privacy.scrub_text(stats_range)
    else:
        title = LOCAL_TITLE
        lead = f"这段时间，它陪你跑了 {task_count} 次本地任务。"
        panel_title = privacy.scrub_text(f"本地工作站 · {model}")[:36]
        facts = [
            ["AI 活跃天数", f"{active_days} 天"],
            ["GPU 任务时长", f"{hours:g} 小时"],
            [top_label[:8], f"{top_count} 次"],
        ]
        body = privacy.scrub_text(
            f"按任务区间合并去重后实际占用 {hours:g} 小时；最多的是{top_label}（{top_count} 次）。"
        )
        footer_note = privacy.scrub_text(stats_range)
    if persona_v3.fullwidth_len(body) > 65:
        body = body[:int(65)]
    return {
        "mode": "local",
        "title": title,
        "lead": lead,
        "panel_title": panel_title,
        "facts": facts,
        "body": body,
        "footer_note": footer_note,
        "evidence": {
            "has_local_history": True,
            "detected_machine": detected_machine,
            "workload_tags": ["local_inference"],
            "device_model": model,
            "stats_range": stats_range,
            "active_days": active_days,
            "task_count": task_count,
            "dedup_gpu_hours": hours,
            "top_task_label": top_label,
            "top_task_count": top_count,
            "merged_intervals": info.get("merged_intervals", 0),
            "cloud_tokens_used": False,
        },
        "engine": "deterministic",
    }


# ---------------------------------------------------------------- 理想态（Plan B）


def _text_corpus(census: dict, semantics: dict | None, themes: dict | None, signals: dict) -> str:
    parts: list[str] = []
    parts.extend(str(x) for x in _opt_list(signals.get("top_projects")))
    for key in ("top_agents", "top_models", "themes"):
        parts.extend(str(x) for x in _opt_list(signals.get(key)))
    for row in _opt_list(_opt_dict(themes).get("themes")):
        if isinstance(row, dict) and row.get("title"):
            parts.append(str(row.get("title")))
    for entry in _opt_list(census.get("prompt_pool")):
        raw = entry.get("text") if isinstance(entry, dict) else entry
        if isinstance(raw, str):
            parts.append(raw)
    for row in _opt_list(_opt_dict(semantics).get("projects")):
        if isinstance(row, dict) and row.get("name"):
            parts.append(str(row.get("name")))
    keywords = _opt_dict(census.get("keywords"))
    for row in _opt_list(keywords.get("top")):
        if isinstance(row, dict) and row.get("word"):
            parts.append(str(row.get("word")))
    return " ".join(parts)[:20000]


def _workload_tags(signals: dict, census: dict, corpus: str = "") -> list[str]:
    """从真实统计推导任务形态标签，顺序固定，至少给一个兜底标签。"""
    tags: list[str] = []
    tokens_total = _as_int(_opt_dict(census.get("tokens")).get("total"))
    days = _as_int(signals.get("days_active"))
    sessions = _as_int(signals.get("sessions_total"))
    agents_count = _as_int(signals.get("agents_count"))
    models_count = _as_int(signals.get("models_count"))
    projects_count = _as_int(signals.get("projects_count"))
    peak = _as_int(signals.get("peak_parallel_agents"))
    multi_days = _as_int(signals.get("multi_agent_project_days"))
    subagent_ratio = _as_float(signals.get("subagent_ratio"))

    multi_agent = peak >= 2 or multi_days >= 2 or agents_count >= 3 or subagent_ratio >= 0.2
    heavy_coding = (tokens_total >= 1_000_000_000 or sessions >= 500
                    or projects_count >= 10 or days >= 150)
    light = (tokens_total < 10_000_000 and sessions < 20 and agents_count <= 2
             and not multi_agent)
    visual = (int(signals.get("detail_review_hits", 0)) >= 2
              or bool(_VISUAL_RE.search(corpus)))
    local_inference = (
        bool(signals.get("local_channel"))
        or int(signals.get("local_model_prompt_hits", 0)) > 0
        or int(signals.get("local_model_sessions", 0)) > 0
        or int(signals.get("local_model_nights", 0)) > 0
    )
    strong_local_gpu = (
        int(signals.get("local_model_nights", 0)) >= 2
        or bool(signals.get("latest_night_local_hit"))
    )
    if strong_local_gpu:
        tags.append("local_inference_primary")
    if multi_agent:
        tags.append("multi_agent")
    if heavy_coding:
        tags.append("heavy_coding")
    if visual:
        tags.append("visual_ui")
    if local_inference:
        tags.append("local_inference")
    if light:
        tags.append("light_assistant")
    if not tags:
        tags.append("general_ai" if models_count else "light_assistant")
    return tags


def _tier(tags: list[str]) -> dict[str, Any]:
    """按任务形态选工作站定位与 3 项合理配置（统一内存 / 独立显存 / 固态存储）。"""
    tag_set = set(tags)
    if "local_inference_primary" in tag_set:
        return {
            "key": "local_infer",
            "panel_title": "本地推理工作站 · 建议配置",
            "lead": "给深夜调显存的你，一台大显存本地工作站。",
            "facts": [["统一内存", "96 GB"], ["独立显存", "24 GB"], ["固态存储", "2 TB"]],
        }
    if "multi_agent" in tag_set:
        return {
            "key": "multi",
            "panel_title": "多路并行工作站 · 建议配置",
            "lead": "给多线并行的你，一台撑得住并发的小主机。",
            "facts": [["统一内存", "64 GB"], ["独立显存", "24 GB"], ["固态存储", "2 TB"]],
        }
    if "local_inference" in tag_set:
        return {
            "key": "local_infer",
            "panel_title": "本地推理工作站 · 建议配置",
            "lead": "给爱折腾本地模型的你，一台显存够用的机器。",
            "facts": [["统一内存", "96 GB"], ["独立显存", "24 GB"], ["固态存储", "2 TB"]],
        }
    if "visual_ui" in tag_set:
        return {
            "key": "visual",
            "panel_title": "视觉与界面精修 · 建议配置",
            "lead": "给爱抠细节的你，一块看得清像素的屏。",
            "facts": [["统一内存", "48 GB"], ["独立显存", "24 GB"], ["固态存储", "2 TB"]],
        }
    if "heavy_coding" in tag_set:
        return {
            "key": "coding",
            "panel_title": "主力编码工作站 · 建议配置",
            "lead": "给深度写代码的你，一台安静稳跑的工作站。",
            "facts": [["统一内存", "64 GB"], ["独立显存", "16 GB"], ["固态存储", "2 TB"]],
        }
    if "light_assistant" in tag_set:
        return {
            "key": "light",
            "panel_title": "轻量日常助手 · 建议配置",
            "lead": "给轻装日常的你，一台安静省心的小主机。",
            "facts": [["统一内存", "32 GB"], ["独立显存", "12 GB"], ["固态存储", "1 TB"]],
        }
    return {
        "key": "general",
        "panel_title": "日常开发主机 · 建议配置",
        "lead": _DEFAULT_LEAD,
        "facts": [["统一内存", "32 GB"], ["独立显存", "16 GB"], ["固态存储", "1 TB"]],
    }



_TIER_EN: dict[str, dict[str, str]] = {
    "local_infer": {
        "panel_title": "Local Inference Rig · Suggested Spec",
        "lead": "Built for local models, with serious VRAM headroom.",
    },
    "multi": {
        "panel_title": "Parallel Workstation · Suggested Spec",
        "lead": "Built to keep multiple agents running smoothly in parallel.",
    },
    "visual": {
        "panel_title": "Visual & UI Studio · Suggested Spec",
        "lead": "Crisp display headroom and GPU memory for rapid UI polish.",
    },
    "coding": {
        "panel_title": "Primary Dev Rig · Suggested Spec",
        "lead": "Quiet, steady workstation tuned for long coding contexts.",
    },
    "light": {
        "panel_title": "Everyday Assistant · Suggested Spec",
        "lead": "A quiet, effortless mini workstation for daily workflows.",
    },
    "general": {
        "panel_title": "Everyday Dev Rig · Suggested Spec",
        "lead": "A calm, reliable workstation with honest headroom.",
    },
}
_SPEC_LABEL_EN: dict[str, str] = {
    "统一内存": "Unified Memory",
    "独立显存": "Discrete VRAM",
    "固态存储": "SSD Storage",
}


def _tier_for_lang(tags: list[str], lang: str = "zh") -> dict[str, Any]:
    tier = _tier(tags)
    if str(lang or "zh").strip().lower() != "en":
        return tier
    en_meta = _TIER_EN.get(str(tier.get("key") or "general"), _TIER_EN["general"])
    return {
        **tier,
        "panel_title": en_meta["panel_title"],
        "lead": en_meta["lead"],
        "facts": [[_SPEC_LABEL_EN.get(a, a), b] for a, b in tier.get("facts") or []],
    }


def _body_for_tier(key: str, signals: dict, lang: str) -> str:
    days = _as_int(signals.get("days_active"))
    sessions = _as_int(signals.get("sessions_total"))
    agents_count = _as_int(signals.get("agents_count"))
    projects = _as_int(signals.get("projects_count"))
    detail_hits = _as_int(signals.get("detail_review_hits"))
    local_nights = _as_int(signals.get("local_model_nights"))
    local_prompt_hits = _as_int(signals.get("local_model_prompt_hits"))
    en = str(lang or "zh").lower() == "en"
    if en:
        if key == "multi":
            text = (f"{days} active day(s), {sessions} session(s) across {agents_count} agent(s): "
                    f"give parallel work enough memory and VRAM headroom.")
        elif key == "local_infer":
            extra = local_nights or local_prompt_hits
            text = (f"Local model work shows up in your year ({extra} signal(s)): "
                    f"VRAM and large unified memory are worth getting right first.")
        elif key == "visual":
            text = (f"You flagged {detail_hits} small visual detail(s): "
                    f"a steady display and enough VRAM keep the iteration loop smooth.")
        elif key == "coding":
            text = (f"{days} active day(s) and {sessions} heavy coding session(s): "
                    f"large memory and fast SSD keep long contexts smooth.")
        elif key == "light":
            text = (f"{days} active day(s) and {sessions} session(s): a light daily assistant "
                    f"needs headroom, not a giant GPU.")
        else:
            text = f"Based on {days} active day(s) and {sessions} session(s), leave honest headroom."
        return privacy.scrub_text(text)

    if key == "multi":
        if projects > 0:
            text = (f"这一年 {days} 天里跑过 {agents_count} 款 Agent、{sessions} 场对话，"
                    f"推进过 {projects} 个项目；多线并行要留足内存和显存。")
        else:
            text = (f"这一年 {days} 天里跑过 {agents_count} 款 Agent、{sessions} 场对话；"
                    f"多线并行要留足内存和显存。")
    elif key == "local_infer":
        extra = local_nights or local_prompt_hits
        if local_nights > 0:
            text = f"这一年有 {local_nights} 个深夜在折腾本地模型，显存和大内存都值得一步到位。"
        elif extra > 0:
            text = f"原话里反复出现本地部署与显存调试（{extra} 次），显存和大内存值得一步到位。"
        else:
            text = "原话里出现本地部署迹象，显存和大内存值得一步到位。"
    elif key == "visual":
        if detail_hits > 0:
            text = (f"这一年指出 {detail_hits} 次细节偏差，读屏、切图、对版都需要一块稳的屏"
                    f"和够用的显存。")
        else:
            text = "这一年常做视觉与界面精修，读屏、切图、对版都需要一块稳的屏和够用的显存。"
    elif key == "coding":
        text = (f"这一年 {days} 天、{sessions} 场高频编码对话，长上下文与频繁构建"
                f"需要够大的内存和快盘撑住。")
    elif key == "light":
        text = (f"这一年 {days} 天、{sessions} 场对话，日常助手用不着堆显存，"
                f"顺手省心、留点余量更重要。")
    else:
        text = (f"这一年留下 {days} 天、{sessions} 场对话，按真实用量留出余量，"
                f"够用稳定比堆料重要。")
    text = privacy.scrub_text(text)
    if persona_v3.fullwidth_len(text) > HARDWARE_BODY_MAX_WIDTH:
        # 按全角宽度裁剪（不硬切半个 ASCII 字符）
        out = ""
        for ch in text:
            if persona_v3.fullwidth_len(out + ch + "。") > HARDWARE_BODY_MAX_WIDTH:
                break
            out += ch
        text = out.rstrip("，。；、 ") + "。"
    return text


def _trim_width(text: str, max_width: float) -> str:
    out = ""
    for ch in text:
        if persona_v3.fullwidth_len(out + ch) > max_width:
            break
        out += ch
    return out.rstrip("，。；、 ") or text


def _hardware_prompt(tier: dict, tags: list[str], signals: dict, facts: list[list[str]],
                     census: dict, semantics: dict | None, themes: dict | None, lang: str) -> str:
    projects = signals.get("top_projects") or []
    themes_list = signals.get("themes") or []
    agents = signals.get("top_agents") or []
    numbers = (
        f"活跃 {signals.get('days_active', 0)} 天，{signals.get('sessions_total', 0)} 场对话，"
        f"{signals.get('agents_count', 0)} 款 Agent，{signals.get('projects_count', 0)} 个项目，"
        f"Token 总量 {signals.get('tokens_total', 0)}"
    )
    facts_text = "；".join(f"{a}={b}" for a, b in facts)
    language_line = "用自然英文写。" if str(lang).lower() == "en" else "用自然中文写。"
    return (
        "你在为 Familiar 2026 年度报告第 05 页写「理想硬件」卡的导语与推荐理由。\n"
        f"工作站定位：{tier['panel_title']}\n"
        f"任务形态标签：{', '.join(tags)}\n"
        f"真实用量：{numbers}\n"
        f"常用 Agent：{'、'.join(str(x) for x in agents[:4]) or '无'}\n"
        f"真实项目：{'、'.join(str(x) for x in projects[:4]) or '无'}\n"
        f"真实主题：{'、'.join(str(x) for x in themes_list[:4]) or '无'}\n"
        f"建议配置：{facts_text}\n"
        f"参考文案：lead={tier['lead']}；body={_body_for_tier(tier['key'], signals, lang)}\n"
        "要求：\n"
        f"1. {language_line}只输出一个 JSON 对象：{{\"lead\": \"...\", \"body\": \"...\"}}\n"
        f"2. lead 不超过 {HARDWARE_LEAD_MAX_WIDTH} 个全角字符（中文 1 字=1，英文半角=0.5），一句话；"
        f"body 不超过 {HARDWARE_BODY_MAX_WIDTH} 个全角字符，1-2 句话。\n"
        "3. 贴合上面真实用量与使用习惯，只能使用出现过的数字，严禁编造设备参数、项目名或预览样例数字。\n"
        "4. 不要 Markdown、不要解释、不要换行。\n"
    )


def _parse_llm_json(raw: Any) -> tuple[str, str]:
    """尽力从 LLM 回复里取 lead/body；解析不出返回空串（随后回退确定性文案）。"""
    if isinstance(raw, dict):
        return str(raw.get("lead") or "").strip(), str(raw.get("body") or "").strip()
    text = str(raw or "").strip()
    if not text:
        return "", ""
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.S).strip()
    try:
        obj = json.loads(cleaned)
    except (ValueError, TypeError):
        obj = None
    if isinstance(obj, dict):
        return str(obj.get("lead") or "").strip(), str(obj.get("body") or "").strip()
    # 支持 lead: ... / body: ... 两行写法
    lead_match = re.search(r"lead\s*[:：]\s*(.+)", text, re.I)
    body_match = re.search(r"body\s*[:：]\s*(.+)", text, re.I)
    lead = lead_match.group(1).strip().strip("\"'“”") if lead_match else ""
    body = body_match.group(1).strip().strip("\"'“”") if body_match else ""
    return lead, body


def _ideal_payload(census: dict, semantics: dict | None, themes: dict | None, *,
                   detected_machine: Any, call: Callable[[str], str] | None, lang: str) -> dict:
    signals = persona_v3.extract_signals(census, semantics, themes)
    corpus = _text_corpus(census, semantics, themes, signals)
    tags = _workload_tags(signals, census, corpus)
    tier = _tier_for_lang(tags, lang)
    key = tier["key"]
    facts = [list(row) for row in tier["facts"]]
    lead = _trim_width(tier["lead"], HARDWARE_LEAD_MAX_WIDTH)
    body = _body_for_tier(key, signals, lang)
    engine = "deterministic"

    if callable(call):
        prompt = _hardware_prompt(tier, tags, signals, facts, census, semantics, themes, lang)
        try:
            raw = call(prompt)
        except (AttributeError, TypeError, ValueError, KeyError, IndexError, OSError, RuntimeError,
                UnicodeError, LookupError, ArithmeticError, ImportError):  # LLM 失败一律回退确定性文案
            raw = ""
        cand_lead, cand_body = _parse_llm_json(raw)
        cand_lead = persona_v3._clean_copy(cand_lead) if cand_lead else ""
        cand_body = persona_v3._clean_copy(cand_body) if cand_body else ""
        extra_numbers = [f"{a} {b}" for a, b in facts] + [lead, body] + [
            f"{k}={v}" for k, v in signals.items()
            if isinstance(v, (int, float)) and not isinstance(v, bool)
        ]
        lead_ok = bool(cand_lead) and persona_v3.llm_text_ok(
            cand_lead, census=census, max_width=HARDWARE_LEAD_MAX_WIDTH,
            lang=lang, extra_numbers=extra_numbers)
        body_ok = bool(cand_body) and persona_v3.llm_text_ok(
            cand_body, census=census, max_width=HARDWARE_BODY_MAX_WIDTH,
            lang=lang, extra_numbers=extra_numbers)
        if lead_ok and body_ok:
            lead, body = cand_lead, cand_body
            engine = "llm"

    return {
        "mode": "ideal",
        "title": IDEAL_TITLE_EN if str(lang or "zh").strip().lower() == "en" else IDEAL_TITLE,
        "lead": privacy.scrub_text(lead),
        "panel_title": str(tier["panel_title"]),
        "facts": facts,
        "body": privacy.scrub_text(body),
        "footer_note": "",
        "evidence": {
            "has_local_history": False,
            "detected_machine": detected_machine,
            "workload_tags": tags,
            "workstation_tier": tier["key"],
        },
        "engine": engine,
    }


# ---------------------------------------------------------------- 对外入口


def build_hardware(census: dict, semantics: dict | None = None, themes: dict | None = None, *,
                   local_hardware: Any = None, detected_machine: Any = None,
                   call: Callable[[str], str] | None = None, lang: str = "zh") -> dict:
    """生成 V3_CONTRACT.md 2.2 的 hardware_v3 dict（local 实测态优先，否则 ideal 推荐态）。"""
    census = census if isinstance(census, dict) else {}
    language = "en" if str(lang or "").strip().lower() == "en" else "zh"
    local = local_hardware if local_hardware is not None else census.get("hardware_local")
    machine = detected_machine
    if machine is None:
        if isinstance(local, dict):
            machine = local.get("detected_machine") or local.get("machine")
        if machine is None:
            machine = census.get("detected_machine")

    info = _verified_local(local)
    if info is not None:
        return _local_payload(info, detected_machine=machine, lang=language)
    return _ideal_payload(census, semantics, themes,
                          detected_machine=machine, call=call, lang=language)
