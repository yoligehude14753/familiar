# 工作区路径只有一种形式（04 根因 B，G04-F4）：不分大小写的卷上 memory.md 就是 MEMORY.md，Uploads/ 就是 uploads/；
# 写保护和外部内容标记都比 ws_rel / is_external_path 的结果。卷属性用 monkeypatch 固定，Linux CI 上也能跑。
# 运行：cd core && uv run pytest tests/test_ws_path_case.py -q
from __future__ import annotations

import pytest

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext
from pam.guard import safety
from pam.tools import _common
from pam.tools.file import local


def _ctx(audience: str) -> ToolContext:
    return ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL, audience=audience)


@pytest.fixture
def insensitive(monkeypatch):
    monkeypatch.setattr(_common, "case_insensitive", lambda root: True)


def test_guard_write_case_insensitive(app, insensitive):
    """子 agent 写 memory.md：文件已存在时按磁盘真名、不存在时按 PROTECTED 的标准写法，都挡住。"""
    app.ws.write("MEMORY.md", "# MEMORY\n")
    with pytest.raises(PermissionError):
        local._guard_write(app, _ctx("subagent"), "memory.md", "overwrite")
    with pytest.raises(PermissionError):
        local._guard_write(app, _ctx("worker"), "./soul.MD", "overwrite")  # 还不存在也折叠成 SOUL.md
    assert _common.ws_rel(app, "memory.md") == "MEMORY.md"
    app.ws.write("Notes/a.md", "x\n")
    assert _common.ws_rel(app, "notes/A.md") == "Notes/a.md"
    assert _common.ws_rel(app, "notes/new.md") == "Notes/new.md"


def test_case_sensitive_volume_keeps_path(app, monkeypatch):
    """区分大小写的卷（Linux 云端）：memory.md 和 MEMORY.md 是两个文件，原样返回，不折叠。"""
    monkeypatch.setattr(_common, "case_insensitive", lambda root: False)
    assert _common.ws_rel(app, "memory.md", fold=local.PROTECTED) == "memory.md"


def test_external_mark_case_insensitive():
    assert safety.is_external_path("Uploads/a.txt") and safety.is_external_path("./UPLOADS/x/y.pdf")
    assert safety.is_external_path("Outputs/Downloads/r.html")
    assert not safety.is_external_path("uploadsx/a.txt")
    assert safety.external_label("file.read", {"path": "Uploads/a.txt"})
