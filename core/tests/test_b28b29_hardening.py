"""B28/B29 接手批次：遗忘 SQL、导入上限、技能写守卫大小写。"""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from pam.ingest import imports
from pam.ingest.parsers import ai_export
from pam.mem import forget, forget_run

DATA = Path(__file__).parent / "data" / "ingest"


def test_sql_sets_expression_whitelist():
    sql, args = forget_run.sql_sets({"url": "='forgotten:'||item_id", "text": "", "n": 0})
    assert sql == '"url"=\'forgotten:\'||item_id, "text"=?, "n"=?' and args == ["", 0]
    for bad in ("=(SELECT 1)", "=1; DROP TABLE x", "=a--", "='x'||(select 1)", '="a"'):
        with pytest.raises(ValueError):
            forget_run.sql_sets({"c": bad})
    with pytest.raises(ValueError):
        forget_run.sql_sets({'c"; DROP': "x"})


def test_terms_where_nul_not_embedded():
    assert forget.terms_where(["a\x00b"]) == ""
    assert "'x''y'" in forget.terms_where(["x'y"])


def test_zip_unzipped_total_limit(app, tmp_path, monkeypatch):
    z = tmp_path / "big.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("conversations.json", json.dumps([{"a": "x" * 500}]))
    monkeypatch.setattr(ai_export, "MAX_UNZIPPED", 100)
    with pytest.raises(ai_export.BadExport):
        imports.import_file(app, z)


def test_move_outside_workspace_refused(app, tmp_path):
    p = tmp_path / "chatgpt_conversations.json"
    p.write_bytes((DATA / "chatgpt_conversations.json").read_bytes())
    with pytest.raises(ValueError):
        imports.import_file(app, p, move=True)
    assert p.is_file()


def test_skill_guard_case_insensitive(app):
    from pam.base.seeding import SEEDS_MANIFEST

    n = "fixture_builtin"
    root = app.skills.root  # app 的工作区由 tmp_path 创建
    (root / n).mkdir(parents=True)
    (root / n / "SKILL.md").write_text("fixture skill", encoding="utf-8")
    (root / SEEDS_MANIFEST).write_text(json.dumps({n: {}}), encoding="utf-8")
    assert app.skills.builtin_names() == {n}
    for rel in (f"skills/{n}/SKILL.md", f"Skills/{n}/SKILL.md", f"skills/{n.upper()}/SKILL.md", f"skills/./{n}/SKILL.md"):
        with pytest.raises(PermissionError):
            app.skills.guard_write(rel)
    app.skills.guard_write("skills/my_own_new_skill/SKILL.md")


def test_widget_csp_blocks_form_and_base():
    # C11-16：卡片 HTML 的 CSP 禁表单外提交、禁改 base
    from pam.tools.widget import HTML_CSP

    assert "form-action 'none'" in HTML_CSP and "base-uri 'none'" in HTML_CSP and "connect-src 'none'" in HTML_CSP
