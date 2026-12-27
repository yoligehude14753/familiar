"""W4-T3：品牌矢量图标库（Core brand_marks.py）→ Web UI 生成物一致性检查。"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from pam.annual_report import brand_marks

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "ops" / "ci" / "gen_brand_marks.py"
GENERATED = ROOT / "web" / "src" / "lib" / "brandMarks.generated.ts"


def test_gen_brand_marks_check_passes():
    r = subprocess.run([sys.executable, str(SCRIPT), "--check"], cwd=ROOT, capture_output=True, text=True)

    assert r.returncode == 0, f"gen_brand_marks --check 失败：\nSTDOUT:\n{r.stdout}\nSTDERR:\n{r.stderr}"
    assert "45 marks" in r.stdout and "agent 30 / model 15" in r.stdout


def test_brand_marks_source_counts_and_generated_file():
    assert len(brand_marks.BRAND_MARKS) == 45
    assert len(brand_marks.AGENT_MARK_IDS) == 30
    assert len(brand_marks.MODEL_MARK_IDS) == 15
    assert brand_marks.has_mark("agent", "unknown") and brand_marks.has_mark("model", "unknown")
    assert brand_marks.mark_for("agent", "no-such-brand") == brand_marks.mark_for("agent", "unknown")

    text = GENERATED.read_text(encoding="utf-8")
    for key in brand_marks.BRAND_MARKS:
        assert f'"{key}"' in text, f"生成物缺少 {key}"
    assert '"source"' not in text and '"license"' not in text  # 审计字段只留在 Python 侧
    assert "<script" not in text.lower() and "http" not in text.lower()
