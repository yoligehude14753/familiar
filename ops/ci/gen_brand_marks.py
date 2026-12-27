#!/usr/bin/env python3
"""从 Core 唯一的品牌图标源生成 Web UI 使用的矢量品牌图标表。

唯一真相源：`core/src/pam/annual_report/brand_marks.py`（45 枚：agent 30 / model 15，
41 枚官方矢量 + 4 枚自绘；出处与许可留在 Python 侧审计，不进 Web 包体）。
本脚本只做两件事：
  * `--write`：确定性写出 `web/src/lib/brandMarks.generated.ts`；
  * `--check`：校验源库闭集/体积/安全约束，并确认生成物与源库一致（漂移即非零退出）。

用法：
    python3 ops/ci/gen_brand_marks.py --write
    python3 ops/ci/gen_brand_marks.py --check
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
TARGET = ROOT / "web" / "src" / "lib" / "brandMarks.generated.ts"
PROVIDERS = ROOT / "core" / "src" / "pam" / "model" / "providers.json"

EXPECT_TOTAL = 45
EXPECT_AGENT = 30
EXPECT_MODEL = 15
EXPECT_OFFICIAL = 41
MAX_ART_BYTES = 4096
MAX_TOTAL_ART_BYTES = 48 * 1024

ALLOWED_TAGS = frozenset({"path", "circle", "rect", "g", "polygon", "ellipse"})
FORBIDDEN_ART = (
    "<defs", "id=", "url(", "<image", "<style", "currentcolor", "class=",
    "<script", "onload", "onclick", "onerror", "<a ", "<use", "href=", "xlink", "http",
)
_ATTR_RE = re.compile(r"([a-zA-Z-]+)\s*=")
_TAG_RE = re.compile(r"<\s*([a-zA-Z][\w-]*)")

# providers.json 的预设 id / 名称到模型家族 brand_id 的显式映射（不靠名字正则猜）。
_PRESET_IDS: dict[str, str] = {
    "openai": "openai",
    "anthropic": "anthropic",
    "bailian": "alibaba",
    "deepseek": "deepseek",
    "kimi": "moonshot",
    "openrouter": "unknown",
    "custom": "unknown",
}
_EXTRA_PRESET_ALIASES: dict[str, str] = {
    "qwen": "alibaba",
    "alibaba": "alibaba",
    "alibabacloud": "alibaba",
    "dashscope": "alibaba",
    "阿里云": "alibaba",
    "google": "google",
    "gemini": "google",
    "googledeepmind": "google",
    "xai": "xai",
    "x-ai": "xai",
    "grok": "xai",
    "meta": "meta",
    "meta-llama": "meta",
    "llama": "meta",
    "mistral": "mistral",
    "mistralai": "mistral",
    "zhipu": "zhipu",
    "zhipuai": "zhipu",
    "bigmodel": "zhipu",
    "智谱": "zhipu",
    "minimax": "minimax",
    "bytedance": "bytedance",
    "doubao": "bytedance",
    "volcengine": "bytedance",
    "cohere": "cohere",
    "amazon": "amazon",
    "aws": "amazon",
    "bedrock": "amazon",
    "moonshot": "moonshot",
    "moonshotai": "moonshot",
}


def _load_core():
    for path in (ROOT / "core" / "src", ROOT / "diary" / "src"):
        if str(path) not in sys.path:
            sys.path.insert(0, str(path))
    from pam.annual_report import brand_marks, pricing

    return brand_marks, pricing


def _validate(brand_marks: Any, pricing: Any) -> list[str]:
    problems: list[str] = []
    marks = brand_marks.BRAND_MARKS
    keys = sorted(marks)
    agent_keys = [k for k in keys if k.startswith("agent:")]
    model_keys = [k for k in keys if k.startswith("model:")]
    if len(keys) != EXPECT_TOTAL:
        problems.append(f"品牌标总数 {len(keys)} != {EXPECT_TOTAL}")
    if len(agent_keys) != EXPECT_AGENT:
        problems.append(f"agent 标数 {len(agent_keys)} != {EXPECT_AGENT}")
    if len(model_keys) != EXPECT_MODEL:
        problems.append(f"model 标数 {len(model_keys)} != {EXPECT_MODEL}")
    if "agent:unknown" not in marks or "model:unknown" not in marks:
        problems.append("缺少 agent:unknown 或 model:unknown 中性兜底标")
    if set(agent_keys) != {f"agent:{i}" for i in brand_marks.AGENT_MARK_IDS}:
        problems.append("agent 闭集与 BRAND_MARKS 不一致")
    if set(model_keys) != {f"model:{i}" for i in brand_marks.MODEL_MARK_IDS}:
        problems.append("model 闭集与 BRAND_MARKS 不一致")
    known_agents = set(pricing.AGENT_BRAND_IDS.values()) | set(pricing._AGENT_BRAND_ALIASES.values()) | {pricing.BRAND_UNKNOWN}
    known_models = {brand for _, brand in pricing.MODEL_BRAND_PREFIXES} | {pricing.BRAND_UNKNOWN}
    if set(brand_marks.AGENT_MARK_IDS) != known_agents:
        problems.append(f"agent 闭集与 pricing 不一致：{sorted(set(brand_marks.AGENT_MARK_IDS) ^ known_agents)}")
    if set(brand_marks.MODEL_MARK_IDS) != known_models:
        problems.append(f"model 闭集与 pricing 不一致：{sorted(set(brand_marks.MODEL_MARK_IDS) ^ known_models)}")

    official = self_drawn = total_art = 0
    for key in keys:
        mark = marks[key]
        for field in ("label", "color", "plate", "light", "art", "source", "license"):
            if field not in mark:
                problems.append(f"{key} 缺少字段 {field}")
        label = str(mark.get("label") or "").strip()
        if not label:
            problems.append(f"{key} label 为空")
        if not re.fullmatch(r"#[0-9A-Fa-f]{6}", str(mark.get("color") or "")):
            problems.append(f"{key} color 不是 #RRGGBB：{mark.get('color')!r}")
        plate = mark.get("plate")
        if plate not in ("light", "dark"):
            problems.append(f"{key} plate 非 light/dark：{plate!r}")
        if not isinstance(mark.get("light"), bool):
            problems.append(f"{key} light 不是布尔值")
        elif bool(mark["light"]) != (plate == "light"):
            problems.append(f"{key} light 与 plate 不一致")
        art = mark.get("art")
        if not isinstance(art, str) or not art.strip():
            problems.append(f"{key} art 为空")
            continue
        raw = art.encode("utf-8")
        total_art += len(raw)
        if len(raw) > MAX_ART_BYTES:
            problems.append(f"{key} art 体积 {len(raw)} B > {MAX_ART_BYTES} B")
        low = art.lower()
        for bad in FORBIDDEN_ART:
            if bad in low:
                problems.append(f"{key} art 含禁止片段 {bad!r}")
        for tag in _TAG_RE.findall(art):
            if tag.lower() not in ALLOWED_TAGS:
                problems.append(f"{key} art 含不允许的标签 <{tag}>")
        for attr in _ATTR_RE.findall(art):
            if attr.lower().startswith("on"):
                problems.append(f"{key} art 含事件属性 {attr}")
        if str(mark.get("source") or "") == "self-drawn":
            self_drawn += 1
        else:
            official += 1
        if not str(mark.get("source") or "").strip() or not str(mark.get("license") or "").strip():
            problems.append(f"{key} 缺 source/license 审计字段")
    if official != EXPECT_OFFICIAL or self_drawn != EXPECT_TOTAL - EXPECT_OFFICIAL:
        problems.append(f"官方矢量/自绘数量 {official}/{self_drawn} 与预期 {EXPECT_OFFICIAL}/{EXPECT_TOTAL - EXPECT_OFFICIAL} 不一致")
    if total_art > MAX_TOTAL_ART_BYTES:
        problems.append(f"全表 art 体积 {total_art} B > {MAX_TOTAL_ART_BYTES} B")
    return problems


def _preset_map(brand_marks: Any) -> dict[str, str]:
    out = dict(_PRESET_IDS)
    out.update(_EXTRA_PRESET_ALIASES)
    try:
        providers = json.loads(PROVIDERS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        providers = []
    for p in providers:
        pid = str(p.get("id") or "").strip().lower()
        if pid in _PRESET_IDS:
            brand = _PRESET_IDS[pid]
        else:
            brand = _EXTRA_PRESET_ALIASES.get(pid, "unknown")
        out[pid] = brand
        for name_key in ("name", "name_en"):
            name = str(p.get(name_key) or "").strip().lower()
            if name:
                out[name] = brand
    # 只保留闭集内的 brand_id；unknown 永远可用。
    valid = set(brand_marks.MODEL_MARK_IDS)
    out = {k: (v if v in valid else "unknown") for k, v in out.items()}
    return dict(sorted(out.items()))


def build(brand_marks: Any, pricing: Any) -> str:
    marks = {
        key: {
            "art": brand_marks.BRAND_MARKS[key]["art"],
            "color": brand_marks.BRAND_MARKS[key]["color"],
            "label": brand_marks.BRAND_MARKS[key]["label"],
            "light": bool(brand_marks.BRAND_MARKS[key]["light"]),
            "plate": brand_marks.BRAND_MARKS[key]["plate"],
        }
        for key in sorted(brand_marks.BRAND_MARKS)
    }
    agent_ids = dict(sorted(pricing.AGENT_BRAND_IDS.items()))
    agent_aliases = dict(sorted(pricing._AGENT_BRAND_ALIASES.items()))
    prefixes = [
        {"brand": brand, "prefixes": list(prefixes)}
        for prefixes, brand in pricing.MODEL_BRAND_PREFIXES
    ]
    route_prefixes = sorted(str(x) for x in getattr(pricing, "_ROUTE_PREFIXES", ()))
    vendor_prefixes = sorted(str(x) for x in getattr(pricing, "_VENDOR_PREFIXES", ()))
    family_hints = [str(x) for x in getattr(pricing, "_FAMILY_HINTS", ())]
    spelling = [[str(a), str(b)] for a, b in getattr(pricing, "_SPELLING_FIXES", ())]
    aliases = dict(sorted(getattr(pricing, "_ALIASES", {}).items()))
    presets = _preset_map(brand_marks)

    def obj(name: str, type_, value: Any) -> str:
        return f"export const {name}: {type_} = {json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2)}\n"

    parts = [
        "// AUTO-GENERATED by ops/ci/gen_brand_marks.py — do not edit by hand.\n",
        "// Source of truth: core/src/pam/annual_report/brand_marks.py (45 vector marks).\n",
        "// Run: python3 ops/ci/gen_brand_marks.py --write\n\n",
        "export type BrandKind = 'agent' | 'model'\n",
        "export type BrandPlate = 'light' | 'dark'\n",
        "export type GeneratedBrandMark = {\n  label: string\n  color: string\n  plate: BrandPlate\n  light: boolean\n  art: string\n}\n\n",
        obj("BRAND_MARKS", "Record<string, GeneratedBrandMark>", marks), "\n",
        obj("AGENT_BRAND_IDS", "Record<string, string>", agent_ids), "\n",
        obj("AGENT_BRAND_ALIASES", "Record<string, string>", agent_aliases), "\n",
        obj("MODEL_BRAND_PREFIXES", "{ prefixes: string[]; brand: string }[]", prefixes), "\n",
        obj("MODEL_ROUTE_PREFIXES", "string[]", route_prefixes), "\n",
        obj("MODEL_VENDOR_PREFIXES", "string[]", vendor_prefixes), "\n",
        obj("MODEL_FAMILY_HINTS", "string[]", family_hints), "\n",
        obj("MODEL_SPELLING_FIXES", "string[][]", spelling), "\n",
        obj("MODEL_ALIASES", "Record<string, string>", aliases), "\n",
        obj("PRESET_BRAND_IDS", "Record<string, string>", presets),
    ]
    return "".join(parts)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Generate/check Web brand marks from brand_marks.py")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--write", action="store_true", help="write web/src/lib/brandMarks.generated.ts")
    g.add_argument("--check", action="store_true", help="verify generated file is up to date")
    args = ap.parse_args(argv)

    brand_marks, pricing = _load_core()
    problems = _validate(brand_marks, pricing)
    if problems:
        print("品牌图标库校验失败：", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        return 1
    content = build(brand_marks, pricing)
    if args.write:
        TARGET.parent.mkdir(parents=True, exist_ok=True)
        TARGET.write_text(content, encoding="utf-8")
        print(f"brand marks written: {len(brand_marks.BRAND_MARKS)} marks "
              f"(agent {len(brand_marks.AGENT_MARK_IDS)} / model {len(brand_marks.MODEL_MARK_IDS)}) -> {TARGET.relative_to(ROOT)}")
        return 0
    if not TARGET.exists():
        print(f"缺少生成物 {TARGET.relative_to(ROOT)}；先运行 python3 ops/ci/gen_brand_marks.py --write", file=sys.stderr)
        return 1
    current = TARGET.read_text(encoding="utf-8")
    if current != content:
        print(f"生成物与源库不一致：{TARGET.relative_to(ROOT)}；运行 python3 ops/ci/gen_brand_marks.py --write", file=sys.stderr)
        return 1
    print(f"brand marks ok: {len(brand_marks.BRAND_MARKS)} marks "
          f"(agent {len(brand_marks.AGENT_MARK_IDS)} / model {len(brand_marks.MODEL_MARK_IDS)})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
