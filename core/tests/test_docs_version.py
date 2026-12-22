# 手册（docs/USER_MANUAL.md）里写死的版本号必须和 VERSION 一致：以前没人读它，手册落后两个小版本还在给用户看。
# 闸在 ops/ci/check_docs_version.py（beta_build 门禁、verify_build、daheng 全量 pytest 都会跑），这里钉住它的判定本身。
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
# 手册版本闸（ops/ci/check_docs_version.py）不进开源仓；本文件钉的就是它的判定，缺席即整模块跳过。
if not (ROOT / "ops" / "ci" / "check_docs_version.py").is_file():
    pytest.skip("ops/ci 手册版本闸不在开源仓（私有覆盖层注入）", allow_module_level=True)

sys.path.insert(0, str(ROOT / "ops" / "ci"))

import check_docs_version as cdv  # noqa: E402

GOOD = """# Familiar 使用手册（0.6.1）

> 适用版本：Familiar 0.6.1（2026-12-07 发布）。各端界面略有差异。

19. [0.6.1 更新了什么](#19-061-更新了什么)

## 19. 0.6.1 更新了什么
"""


def test_repo_manual_matches_version():
    assert cdv.check(cdv.MANUAL.read_text(encoding="utf-8"), cdv.version()) == []


def test_behind_version_is_reported():
    stale = GOOD.replace("0.6.1", "0.5.1")
    bad = cdv.check(stale, "0.6.1")
    assert len(bad) == 4 and all("0.5.1" in b for b in bad)  # 标题 / 适用版本 / 目录 / 更新那一节都指出来


def test_missing_lines_are_reported():
    bad = cdv.check("# 使用手册\n\n没有版本号\n", "0.6.1")
    assert len(bad) == 4 and all("找不到" in b for b in bad)


def test_write_rewrites_only_the_version():
    fixed = cdv.write(GOOD.replace("0.6.1", "0.5.1"), "0.6.1")
    assert cdv.check(fixed, "0.6.1") == [] and "（2026-12-07 发布）" in fixed
