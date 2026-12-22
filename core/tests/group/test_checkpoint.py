"""T-123：不可变检查点（指令 / 输入文件清单 / 模型指纹 / 工具白名单 / 外部动作授权位）。

验收口径对齐 §4.2 T-123：`inputs[]` 每项 `path/sha256/bytes/present`（文件不在时 `present:false` 且不抛）、
`external_actions[]` 带 `authorized`、空输入记 `inputs: []`（Case 3）、**已生成的检查点不许原地改**、
检查点指纹与磁盘上的 sha256 一致。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from pam.group_core.schemas import validate_iteration
from pam.iteration.checkpoint import (
    CHECKPOINT_FIELDS,
    build_checkpoint,
    build_external_actions,
    build_inputs,
    build_model,
    build_tools,
    canonical,
    checkpoint_path,
    checkpoint_sha,
    ensure_checkpoint,
    first_prompt,
    input_entry,
    load_checkpoint,
    save_checkpoint,
)


def ledger_row(checkpoint: dict) -> dict:
    """把检查点塞进一条 §3.2 必填字段齐全的账本行，用官方校验器验形状。"""
    return validate_iteration({
        "op": "add", "it_id": "it_0001", "project_id": "prj_7f3c1a", "version": "v0.1", "parent": None,
        "at": "2026-12-11T19:00:00+08:00", "by": "mem_zhangsan", "session_id": "sess_01",
        "checkpoint": checkpoint, "changes": [], "summary": "第一版", "flags": [], "visibility": "team",
    })


# ---------------------------------------------------------------- 1. 字段形状


def test_six_contract_fields_present(tmp_path: Path) -> None:
    ck = build_checkpoint({"session_id": "sess_01", "prompt": "补全毛利率"}, root=tmp_path)
    for field in CHECKPOINT_FIELDS:
        assert field in ck, field
    assert ck["prompt"] == "补全毛利率"
    assert ck["inputs"] == []
    assert ck["model"] is None
    assert ck["tools_allowed"] == []
    assert ck["external_actions"] == []
    assert str(ck["id"]).startswith("ck_")


def test_checkpoint_is_accepted_by_iteration_schema(tmp_path: Path) -> None:
    (tmp_path / "底稿").mkdir()
    (tmp_path / "底稿" / "明细.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    ck = build_checkpoint(
        {"session_id": "sess_01", "prompt": "补全毛利率"},
        inputs=["底稿/明细.csv"], model={"id": "m_default", "profile": "default"},
        tools_allowed=["file.read"], external_actions=[{"kind": "web_search", "count": 2, "queries": ["毛利率"]}],
        root=tmp_path,
    )
    row = ledger_row(ck)
    assert row["checkpoint"]["inputs"][0]["sha"] == hashlib.sha256(b"a,b\n1,2\n").hexdigest()
    assert row["checkpoint"]["external_actions"][0]["authorized"] is False


# ---------------------------------------------------------------- 2. inputs


def test_input_sha_bytes_present(tmp_path: Path) -> None:
    data = b"row1,row2\n" * 10
    (tmp_path / "a.csv").write_bytes(data)
    entry = input_entry("a.csv", tmp_path)
    assert entry["present"] is True
    assert entry["bytes"] == len(data)
    assert entry["sha256"] == hashlib.sha256(data).hexdigest()
    assert entry["sha"] == entry["sha256"], "§3.2 的 sha 与任务书的 sha256 是同一个值"


def test_missing_input_is_present_false_and_does_not_raise(tmp_path: Path) -> None:
    entry = input_entry("不存在的底稿.xlsx", tmp_path)
    assert entry["present"] is False
    assert entry["bytes"] is None
    assert entry["sha"] == ""
    ck = build_checkpoint({"session_id": "s"}, inputs=["不存在的底稿.xlsx"], root=tmp_path)
    assert ck["inputs"][0]["present"] is False
    ledger_row(ck)  # 校验器也不该拒收


def test_empty_inputs_stays_empty(tmp_path: Path) -> None:
    ck = build_checkpoint({"session_id": "sess_03"}, inputs=[], root=tmp_path)
    assert ck["inputs"] == [], "Case 3：首轮没有任何底稿就是空清单，补假条目就是造假"


def test_inputs_accept_dict_and_dedupe(tmp_path: Path) -> None:
    (tmp_path / "a.md").write_text("x", encoding="utf-8")
    entries = build_inputs(["a.md", {"path": "a.md"}, {"path": "b.md"}], tmp_path)
    assert [e["path"] for e in entries] == ["a.md", "b.md"]
    assert entries[1]["present"] is False


def test_inputs_without_path_raise(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        build_inputs([{"bytes": 1}], tmp_path)


# ---------------------------------------------------------------- 3. model / tools / external_actions


def test_model_forms() -> None:
    assert build_model(None) is None
    assert build_model("m_default") == {"id": "m_default", "profile": ""}
    assert build_model({"id": "m_x", "profile": "reviewer_deep"}) == {"id": "m_x", "profile": "reviewer_deep"}


def test_tools_allowed_dedupe_keeps_order() -> None:
    assert build_tools(["file.read", "exec.run", "file.read", ""]) == ["file.read", "exec.run"]


def test_external_actions_default_unauthorized() -> None:
    actions = build_external_actions([{"kind": "web_search", "count": 2, "queries": ["毛利率", ""]},
                                      {"kind": "web_fetch", "count": "3", "authorized": True}])
    assert actions[0] == {"kind": "web_search", "count": 2, "queries": ["毛利率"], "authorized": False}
    assert actions[1]["count"] == 3
    assert actions[1]["authorized"] is True


def test_external_actions_require_kind() -> None:
    with pytest.raises(ValueError):
        build_external_actions([{"count": 1}])


# ---------------------------------------------------------------- 4. 首轮指令


def test_first_prompt_prefers_first_user_message() -> None:
    session = {"session_id": "s", "title": "标题", "messages": [
        {"role": "assistant", "content": "开场白"},
        {"role": "user", "content": "把毛利率补上"},
    ]}
    assert first_prompt(session) == "把毛利率补上"
    assert first_prompt({"prompt": "显式指令", "messages": [{"role": "user", "content": "别的"}]}) == "显式指令"
    assert first_prompt({}) == ""


# ---------------------------------------------------------------- 5. 落盘与不可变


def test_save_is_idempotent_and_never_overwrites(tmp_path: Path) -> None:
    ck = build_checkpoint({"session_id": "sess_01", "prompt": "原始指令"}, root=tmp_path)
    path = save_checkpoint(tmp_path, "it_0001", ck)
    assert path == checkpoint_path(tmp_path, "it_0001")
    assert path.parent == tmp_path / ".familiar" / "checkpoints"
    before = path.read_bytes()

    changed = build_checkpoint({"session_id": "sess_01", "prompt": "改过的指令"}, root=tmp_path)
    save_checkpoint(tmp_path, "it_0001", changed)
    assert path.read_bytes() == before, "已生成的检查点是历史证据，禁止原地改"
    assert load_checkpoint(tmp_path, "it_0001")["prompt"] == "原始指令"


def test_ensure_checkpoint_reports_created_flag(tmp_path: Path) -> None:
    calls: list[int] = []

    def build() -> dict:
        calls.append(1)
        return build_checkpoint({"session_id": "sess_01", "prompt": "第一次"}, root=tmp_path)

    ck, path, created = ensure_checkpoint(tmp_path, "it_0002", build)
    assert created is True and len(calls) == 1
    ck2, path2, created2 = ensure_checkpoint(tmp_path, "it_0002", build)
    assert created2 is False and len(calls) == 1, "第二次不该再算一遍"
    assert ck2["prompt"] == ck["prompt"] == "第一次"
    assert path == path2


def test_checkpoint_sha_matches_file_content(tmp_path: Path) -> None:
    ck = build_checkpoint({"session_id": "sess_01", "prompt": "x"}, root=tmp_path)
    path = save_checkpoint(tmp_path, "it_0003", ck)
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert checkpoint_sha(ck) == checkpoint_sha(on_disk), "sha 要能跟读回来的内容对上（重跑预填靠它比）"
    assert checkpoint_sha(ck) == hashlib.sha256(canonical(ck).encode("utf-8")).hexdigest()
    assert checkpoint_sha({**ck, "prompt": "y"}) != checkpoint_sha(ck)


def test_checkpoint_id_is_deterministic_per_turn(tmp_path: Path) -> None:
    a = build_checkpoint({"session_id": "sess_01", "prompt": "同一句"}, inputs=["a.md"], root=tmp_path)
    b = build_checkpoint({"session_id": "sess_01", "prompt": "同一句"}, inputs=["a.md"], root=tmp_path)
    c = build_checkpoint({"session_id": "sess_01", "prompt": "另一句"}, inputs=["a.md"], root=tmp_path)
    assert a["id"] == b["id"]
    assert c["id"] != a["id"]


def test_long_prompt_is_clipped_and_marked(tmp_path: Path) -> None:
    ck = build_checkpoint({"session_id": "s", "prompt": "长" * 5000}, root=tmp_path)
    assert len(ck["prompt"]) == 4000
    assert ck["prompt_clipped"] is True
    ledger_row(ck)
