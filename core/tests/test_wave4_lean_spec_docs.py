"""Wave 4 / W4-T4：精简双文档与治理门禁对齐。

只校验文档契约与门禁接线，不改运行时：
- 唯一现行入口：ARCHITECTURE_FEATURE_LEDGER.md（现状）+ docs/design/DECISIONS_AND_BOUNDARIES.md（决策与边界）；
- memory.md 保留注册路径但只做短当前契约，旧背景归档 docs/design/archive/memory-legacy.md；
- recall-fix.md 保留原始数字并标 10L 历史横幅；陈旧 docs/design 文档标历史/替代来源；
- prompts REGISTRY 的 design.index / design.decisions / memory.design 指向存在文件；
- check_annual_docs.py --quiet 必须通过（图标 45/30、注入 12 + 3、双文档 fail-closed 存在）。
"""
from __future__ import annotations

import re
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LEDGER = ROOT / "ARCHITECTURE_FEATURE_LEDGER.md"
DECISIONS = ROOT / "docs/design/DECISIONS_AND_BOUNDARIES.md"
MEMORY = ROOT / "docs/design/memory.md"
MEMORY_LEGACY = ROOT / "docs/design/archive/memory-legacy.md"
RECALL_FIX = ROOT / "docs/design/recall-fix.md"
DESIGN_README = ROOT / "docs/design/README.md"
REGISTRY = ROOT / "core/src/pam/prompts/REGISTRY.toml"


def _read(path: Path) -> str:
    assert path.is_file(), f"缺少文档：{path.relative_to(ROOT)}"
    return path.read_text(encoding="utf-8")


def test_single_canonical_spec_entrypoints_no_duplicates():
    skip = {".git", "node_modules", "third_party", ".kiro", "ops"}
    def find(name: str) -> list[Path]:
        return sorted(p for p in ROOT.rglob(name) if p.is_file() and not (set(p.parts) & skip))
    assert find("ARCHITECTURE_FEATURE_LEDGER.md") == [LEDGER]
    assert find("DECISIONS_AND_BOUNDARIES.md") == [DECISIONS]


def test_ledger_is_crisp_current_state_with_four_sections_and_required_phrases():
    text = _read(LEDGER)
    for heading in ("## 目标与现状", "## 能力与结构", "## 当前阻塞与下一步", "## 仍然有效的决定"):
        assert heading in text, heading
    assert "| 能力 | 当前状态与主要缺口 | 详情 |" in text
    assert len(text.splitlines()) <= 80
    assert 600 <= len(re.findall(r"[\u4e00-\u9fff]", text)) <= 1600
    for sha in ("30e9a7d8e", "85f621e34", "2a956601b"):
        assert sha in text, sha
    for phrase in (
        "Wave 1", "Wave 2", "Wave 3", "Wave 4", "Wave 5", "daheng-cf", "Soak",
        "12 + 3", "自包含", "可选加速", "no_options", "选项",
        "45 枚", "41 枚官方矢量", "4 枚自绘", "source", "license", "竖版", "横版",
        "第二条公网入口", "TLS", "owner", "状态",
        "task_steer", "orchestration.unlimited", "paid_fallback", "reply", "tools",
        "desk_hybrid", "MEMORY.md", "USER.md", "PrivacyScope", "Forget",
        "DSH", "ZCode", "Cockpit",
    ):
        assert phrase in text, phrase
    assert "PENDING SIGN-OFF" in text
    assert "临时本地产物" in text


def test_decisions_records_format_boundaries_anti_patterns_and_pending_signoff():
    text = _read(DECISIONS)
    for field in ("日期", "矛盾", "决定", "理由", "代码落点", "后果", "替代的旧决定"):
        assert field in text, field
    for q in ("Q1", "Q2", "Q3", "Q4", "Q5", "Q6", "Q7", "Q8"):
        assert q in text, q
    for phrase in (
        "模块所有权与跨 Track 契约", "拒绝的反模式", "硬件与生产安全红线",
        "PENDING SIGN-OFF", "单核心", "Plan 1B", "CENSUS_VERSION", "19", "20",
        "include_full_letter", "PrivacyScope", "Forget", "reply", "tools",
        "ZCode", "DSH", "Cockpit", "automation.migration.v1",
    ):
        assert phrase in text, phrase
    assert text.count("PENDING SIGN-OFF") >= 6
    for pending_kw in ("记忆文件", "forget_block", "agent_sessions", "回滚", "settled_turn_seq", "orchestration.unlimited"):
        assert pending_kw in text, pending_kw
    # 未签字的六项必须以 PENDING SIGN-OFF 形式保留，且不宣称已实现为只读/已签字
    assert "不按只读投影运行" in text
    assert "不得据此继续扩大" in text
    assert "见 §4" not in text and "见 §5" in text
    assert "HEAD 基线 19；Wave 4 升级至 20" in text
    assert "T4 文档与门禁 2026-12-27 落地" not in text
    assert "初稿完成，待合并验收" in text
    for legacy in ("单用户 owner", "不做 iOS", "不接飞书/微信", "对外发送", "付款", "systemd", "不用 docker", "official_endpoints", "3985"):
        assert legacy in text, legacy


def test_memory_short_contract_and_archived_legacy():
    memory = _read(MEMORY)
    assert "DECISIONS_AND_BOUNDARIES.md" in memory
    assert "archive/memory-legacy.md" in memory
    assert "ARCHITECTURE_FEATURE_LEDGER.md" in memory
    assert "PENDING SIGN-OFF" in memory
    assert len(memory.splitlines()) <= 80
    assert "## 参数（policies/memory.toml）" not in memory  # 旧大表已归档，不再在短契约里重复

    legacy = _read(MEMORY_LEGACY)
    top = "\n".join(legacy.splitlines()[:15])
    assert "已被取代" in top
    assert "DECISIONS_AND_BOUNDARIES.md" in top and "memory.md" in top
    assert "## 参数（policies/memory.toml）" in legacy
    assert "每小时整理" in legacy


def test_recall_fix_keeps_original_metrics_with_historical_banner():
    text = _read(RECALL_FIX)
    top = "\n".join(text.splitlines()[:12])
    assert "10L 历史评测（2026-12-13）；旧基线结论不代表现状" in top
    assert "DECISIONS_AND_BOUNDARIES.md" in top
    assert "ARCHITECTURE_FEATURE_LEDGER.md" in top
    for metric in ("0.45", "0.90", "56.8ms", "P@5", "MRR"):
        assert metric in text, metric


def test_stale_design_docs_marked_historical_and_linked():
    for name in ("decisions-log.md", "backlog.md", "units-layers.md", "request-lifecycle.md", "identity-conflicts.md"):
        text = _read(ROOT / "docs/design" / name)
        top = "\n".join(text.splitlines()[:12])
        assert "DECISIONS_AND_BOUNDARIES.md" in top, name
        assert "ARCHITECTURE_FEATURE_LEDGER.md" in top, name
        assert any(w in top for w in ("历史", "已归档语义")), name
    readme = _read(DESIGN_README)
    assert "docs/design/archive/" in readme
    assert "DECISIONS_AND_BOUNDARIES.md" in readme
    assert "ARCHITECTURE_FEATURE_LEDGER.md" in readme


def test_registry_doc_units_and_annual_docs_gate():
    data = tomllib.loads(_read(REGISTRY))
    units = {u["id"]: u for u in data["unit"]}
    for uid, rel in (
        ("design.index", "docs/design/README.md"),
        ("design.decisions", "docs/design/DECISIONS_AND_BOUNDARIES.md"),
        ("memory.design", "docs/design/memory.md"),
    ):
        assert units[uid]["kind"] == "doc"
        assert units[uid]["path"] == rel
        assert (ROOT / rel).is_file(), rel

    proc = subprocess.run(
        [sys.executable, str(ROOT / "ops/ci/check_annual_docs.py"), "--quiet"],
        cwd=str(ROOT), capture_output=True, text=True, timeout=120,
    )
    assert proc.returncode == 0, f"check_annual_docs 失败\n{proc.stdout}\n{proc.stderr}"

    script = _read(ROOT / "ops/ci/check_annual_docs.py")
    assert "EXPECT_TOTAL = 45" in script
    assert "EXPECT_AGENT = 30" in script
    assert "EXPECT_MODEL = 15" in script
    assert "DECISIONS_AND_BOUNDARIES.md" in script
    assert "archive/memory-legacy.md" in script
    ratchets = _read(ROOT / "ops/ci/check_ratchets.sh")
    active = [ln for ln in ratchets.splitlines() if ln.lstrip().startswith("run ")]
    assert any("check_annual_docs.py" in ln for ln in active)
    assert any("gen_brand_marks.py" in ln for ln in active)
    assert "if [ -f ../ops/ci/gen_brand_marks.py ]" not in ratchets
    assert '("六屏",)' in script


def test_annual_docs_gate_rejects_stale_five_screen_phrase():
    import importlib.util

    spec = importlib.util.spec_from_file_location("check_annual_docs", ROOT / "ops/ci/check_annual_docs.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    good = "竖版六屏 横版已删 自包含 可选加速 no_options 选项 41 枚官方矢量 4 枚自绘 source license"
    assert mod.check_decisions({"docs/design/annual-report.md": good}, []) > 0
    problems: list[str] = []
    mod.check_decisions({"docs/design/annual-report.md": good.replace("六屏", "五屏")}, problems)
    assert any("五屏" in p for p in problems)
