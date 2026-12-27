"""X01 守护：工具的基础类型在 tool_api、来源判定在 input_source，没有任何文件再从 tools / user_input 转手。"""
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import ast
import sys
from pathlib import Path

PAM = Path(__file__).resolve().parents[1] / "src" / "pam"
TESTS = Path(__file__).resolve().parent
STDLIB = set(sys.stdlib_module_names)

MOVED_FROM_TOOLS = {"ToolContext", "Tool", "Action", "Refused", "action_tool", "bind", "infer_action", "unwrap_action_key", "wire_name",
                    "group_of", "canonical", "user_driven", "Handler", "Placement", "AUDIENCES", "ALL"}
MOVED_FROM_USER_INPUT = {"is_user", "USER"}


def _module_of(path: Path) -> tuple[str, bool]:
    parts = list(path.relative_to(PAM.parent).with_suffix("").parts)
    init = parts[-1] == "__init__"
    if init:
        parts.pop()
    return ".".join(parts), init


def _target(node: ast.ImportFrom, path: Path) -> str:
    if node.level == 0:
        return node.module or ""
    if PAM not in path.parents:
        return ""
    name, init = _module_of(path)
    pkg = name.split(".") if init else name.split(".")[:-1]
    base = pkg[: len(pkg) - (node.level - 1)]
    return ".".join([*base, *([node.module] if node.module else [])])


def _py_files():
    return [p for root in (PAM, TESTS) for p in sorted(root.rglob("*.py"))]


def _offenders(source_module: str, moved: set[str]) -> list[str]:
    own = PAM / (source_module.split(".")[1] + ".py")
    bad: list[str] = []
    for p in _py_files():
        if p == own or p == Path(__file__):
            continue
        tree = ast.parse(p.read_text(encoding="utf-8"))
        aliases: set[str] = set()
        for n in ast.walk(tree):
            if isinstance(n, ast.ImportFrom):
                mod = _target(n, p)
                if mod == source_module:
                    bad += [f"{p.name}:{n.lineno} {a.name}" for a in n.names if a.name in moved]
                for a in n.names:  # from pam import tools [as t] / from . import user_input
                    if f"{mod}.{a.name}".lstrip(".") == source_module:
                        aliases.add(a.asname or a.name)
        for n in ast.walk(tree):
            if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id in aliases and n.attr in moved:
                bad.append(f"{p.name}:{n.lineno} {n.value.id}.{n.attr}")
    return bad


def test_nobody_takes_moved_names_from_tools():
    assert _offenders("pam.tools", MOVED_FROM_TOOLS) == []


def test_nobody_takes_is_user_or_user_from_user_input():
    assert _offenders("pam.user_input", MOVED_FROM_USER_INPUT) == []
    import pam.chat.user_input as ui

    assert "is_user" not in ui.__all__ and "USER" not in ui.__all__ and not hasattr(ui, "is_user")


def test_proactive_settings_does_not_forward_user_driven():
    assert _offenders("pam.proactive_settings", {"user_driven"}) == []


def _imports(path: Path) -> set[str]:
    out: set[str] = set()
    for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(n, ast.Import):
            out |= {a.name for a in n.names}
        elif isinstance(n, ast.ImportFrom):
            out.add(_target(n, path) if n.level == 0 else _target(n, path) or "pam")
            if n.level and not n.module:
                out |= {f"pam.{a.name}" for a in n.names}
    return out


def test_tool_api_and_input_source_only_import_stdlib_and_each_other():
    allowed = {"pam.base.input_source", "pam.base.tool_api", "pam.app"}  # pam.app 只在 TYPE_CHECKING 下做类型标注
    for name in ("tool_api", "input_source"):
        for mod in _imports(PAM / f"base/{name}.py"):
            top = mod.split(".")[0]
            assert top in STDLIB or top == "__future__" or mod in allowed or mod == "pam", f"{name}.py imports {mod}"
    # pam.app 只许出现在 TYPE_CHECKING 里
    tree = ast.parse((PAM / "base/tool_api.py").read_text(encoding="utf-8"))
    top_level_pam = [n for n in tree.body if isinstance(n, ast.ImportFrom) and n.level]
    assert all(n.module == "input_source" or n.module is None for n in top_level_pam)


def test_behaviour_unchanged_smoke():
    from pam.base.tool_api import Action, ToolContext, action_tool, canonical, group_of, user_driven, wire_name
    from pam.tools import ToolRegistry

    async def h(app, ctx, a):
        return {}

    reg = ToolRegistry()
    reg.register(action_tool("file", "读写文件", {"read": Action(h, {"path": {"type": "string"}}, ["path"], "读文件")}, resident=True, approval="never"))
    assert reg.get("file.read").name == "file.read" and reg.get("file", {"action": "read"}).action == "read"
    assert canonical("Pam__Read") == "pam.read" and wire_name("file.read") == "file__read" and group_of("mcp.github.search") == "mcp.github"
    assert user_driven(ToolContext(session_id="s", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)) is True
    assert user_driven(ToolContext(session_id="s", turn={"input_source": {"origin": "user", "tainted": True}}, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)) is False


def test_tool_context_wire_roundtrip_is_portable_and_allow_mandatory():
    import pytest

    from pam.base.tool_api import ALLOW_ALL, PORTABLE_FIELDS, ToolContext

    assert PORTABLE_FIELDS == ("session_id", "owner_epoch", "origin", "audience", "depth", "turn_id", "allow",
                               "unattended", "job_id", "goal_id", "idea_id")
    ctx = ToolContext(
        session_id="main", origin="schedule", audience="chat", depth=1, turn_id="turn_1", allow=ALLOW_ALL,
        unattended=True, owner_epoch=7, job_id="job_1", goal_id="goal_1", idea_id="idea_1",
        turn={"message_id": "msg_a", "input_id": "u1", "steered_ids": ["u2", "u3"],
              "source_session": "parent", "user_text": "不要上线的用户正文", "secret": "x"},
        sandbox=object(),
    )
    wire = ctx.to_wire()
    assert set(wire) == {"session_id", "owner_epoch", "origin", "audience", "depth", "turn_id", "job_id", "goal_id",
                         "idea_id", "allow", "unattended", "provenance"}
    assert wire["allow"] == "all" and wire["unattended"] is True and wire["owner_epoch"] == 7
    assert wire["provenance"] == {"message_id": "msg_a", "input_id": "u1", "steered_ids": ["u2", "u3"],
                                   "source_session": "parent"}
    assert "不要上线的用户正文" not in str(wire) and "sandbox" not in wire

    back = ToolContext.from_wire(wire, session_id="rc:mac:1")
    assert back.session_id == "rc:mac:1" and back.origin == "schedule" and back.audience == "chat" and back.depth == 1
    assert back.allow is ALLOW_ALL and back.unattended is True and back.owner_epoch == 7
    assert back.job_id == "job_1" and back.goal_id == "goal_1" and back.idea_id == "idea_1"
    # turn 只重建 provenance 三键，不吞整份 turn / 用户正文
    assert set(back.turn) == {"input_id", "steered_ids", "source_session"}
    assert back.turn["input_id"] == "u1" and back.turn["steered_ids"] == ["u2", "u3"]
    assert "user_text" not in back.turn and "secret" not in back.turn

    scoped = ToolContext(session_id="s", origin="chat", turn_id=NO_TURN, allow=frozenset({"file.read", "web_search"}))
    wire2 = scoped.to_wire()
    assert wire2["allow"] == ["file.read", "web_search"]
    back2 = ToolContext.from_wire(wire2)
    assert back2.allow == frozenset({"file.read", "web_search"})

    for bad in ({}, {"allow": None}, {"allow": []}, {"allow": ["", "file.read"]}, {"allow": 7}):
        with pytest.raises(ValueError):
            ToolContext.from_wire(bad)
    assert ToolContext.from_wire({"allow": "all", "origin": "Bad; DROP", "audience": "nope", "depth": 9}, session_id="s").origin == "chat"
