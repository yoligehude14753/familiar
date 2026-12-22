# 访客只读端点的**回包形状**（规格 §5.5「30 秒看懂」五步的事实来源）与归档读入的两种写法兼容。
#
# 为什么单独一份：这五条断言红过一轮，红的都不是数据（账本/检查点/会话都在库里读得出来），
# 而是读取层少给字段或只认一种形状。这里把「端上会读的键」冻在用例里，免得下次又悄悄少一个：
#   /v1/shared/<tok>/            project.members 是数组（不是计数）、project.deliverables 是清单
#   /v1/shared/<tok>/timeline    每条带 by（记录人）/ session_id / external_actions（计次聚合的原料）
#   /v1/shared/<tok>/i/<it>      iteration 带 session_id，同级带 checkpoint（prompt / inputs / external_actions）
#   /v1/shared/<tok>/s/<sid>     顶层带 messages（折叠后的正文，工具调用带参数）
# 数据只从账本与归档真取：用例自己写账本行、自己写归档文件，不做任何 mock 结论。
# 跑：cd core && .venv/bin/python -m pytest tests/group/test_shared_visitor_shape.py -q
from __future__ import annotations

import json
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from pam.entry import files_http
from pam.iteration import archiver, ledger
from pam.project import service as project_service
from pam.share_sync import links
from pam.team import store as team_store

GROUP_MODULES = ("team", "project", "iteration", "review", "share_sync")

CHECKPOINT = {
    "id": "ck_0001",
    "prompt": "模仿北交所同类公司第五章的逻辑，回答证监会关于毛利率差异的问题",
    "inputs": [{"path": "底稿/A公司财务数据.csv", "bytes": 112, "present": True},
               {"path": "参考/北交所同类公司第五章.md", "bytes": 984, "present": True}],
    "model": {"id": "m_default", "profile": "default"},
    "tools_allowed": ["file.read", "file.write"],
    "external_actions": [{"kind": "web_search", "count": 1, "queries": ["行业均价"], "authorized": False},
                         {"kind": "web_search", "count": 1, "queries": ["毛利率变动率"], "authorized": False}],
}

MEMBERS = [
    {"member_id": "mem_zs", "role": "write"},
    {"member_id": "mem_ls", "role": "write", "display_name": "李四"},
    {"member_id": "mem_ww", "role": "read"},
]


def _modules_on(app) -> None:
    for mid in GROUP_MODULES:
        app.modules.set(mid, True)
    team_store.ensure_schema(app.db)
    links.ensure_schema(app.db)


def _ledger_row(pid: str) -> dict:
    return {"op": "add", "it_id": "it_0001", "project_id": pid, "version": "v0.1", "parent": None,
            "at": "2026-12-11T19:41:55+08:00", "by": "mem_zs", "session_id": "sess_a",
            "checkpoint": CHECKPOINT,
            "changes": [{"path": "交付物/证监会反馈回复_v1.md", "op": "add", "bytes": 1382,
                         "summary": "新增行业对比表"}],
            "summary": "补齐毛利率差异说明与行业对比段落",
            "flags": ["external_unverified", "context_gap"], "visibility": "team"}


def _legacy_archive(root: Path, session_id: str) -> Path:
    """老写法的归档：行用 `t`（不是 `kind`），工具行一行写全（args + result_digest）。

    夹具 `eval/team/cases/*/expected/.familiar/sessions/*.jsonl` 就是这个形状：读它的人必须照旧读得出来。
    """
    sess_dir = archiver.sessions_dir(str(root))
    sess_dir.mkdir(parents=True, exist_ok=True)
    path = sess_dir / f"{archiver.file_stem(session_id)}.jsonl"
    rows = [
        {"t": "meta", "session_id": session_id, "title": "毛利率差异与行业对比", "visibility": "team"},
        {"t": "msg", "seq": 1, "role": "user", "at": "2026-12-11T19:02:10+08:00",
         "text": "模仿北交所同类公司第五章的逻辑，回答证监会关于毛利率差异的问题"},
        {"t": "tool", "seq": 2, "name": "file.read", "args": {"path": "底稿/A公司财务数据.csv"},
         "result_digest": "sha256:9f2c1a4b7e08d3f5", "ok": True, "at": "2026-12-11T19:05:31+08:00"},
        {"t": "end", "session_id": session_id},
    ]
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    # 索引也按夹具的数组写法落盘：read_index 归一成 {会话号: 条目}
    (sess_dir / "index.json").write_text(json.dumps(
        {"schema": 1, "project_id": "prj_x",
         "sessions": [{"id": session_id, "it_id": "it_0001", "visibility": "team",
                       "summary": "毛利率差异与行业对比", "bytes": path.stat().st_size}]},
        ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


@pytest.fixture()
async def visitor(app, tmp_path):
    """一个可访客访问的项目：3 位成员、1 条账本行、1 份交付物、1 段老写法归档、一条只读链接。"""
    _modules_on(app)
    root = tmp_path / "项目"
    root.mkdir(parents=True, exist_ok=True)
    (root / "交付物").mkdir(exist_ok=True)
    (root / "交付物" / "证监会反馈回复_v1.md").write_text("# 回复\n", encoding="utf-8")
    pid = project_service.create_project(app.db, root, name="证监会二轮反馈", kind="finance",
                                        owner_member="mem_zs", members=MEMBERS, team_id="tm_local")
    # project.json 里写了显示名就照原样给端上（建项目那条路目前只落 member_id + role，名字由后续维护写入）
    meta = project_service.load_project(root)
    assert meta is not None
    meta["members"][1]["display_name"] = "李四"
    project_service._write_json(project_service.project_json_path(root), meta)
    project_service._db_upsert_project(app.db, meta, root)
    ledger.append_events_sync(project_service.ledger_path(str(root)), [_ledger_row(pid)])
    _legacy_archive(root, "sess_a")
    tok = links.create_link(app.db, pid, scope="project", created_by="mem_zs")["tok"]

    web_app = web.Application()
    files_http.add_routes(web_app.router, app)
    client = TestClient(TestServer(web_app))
    await client.start_server()
    yield root, pid, tok, client
    await client.close()


# ---------------------------------------------------------------- 项目头（第 1 步）


async def test_head_gives_members_array_not_count(visitor):
    _root, pid, tok, client = visitor
    head = await (await client.get(f"/v1/shared/{tok}/")).json()
    assert head["project"]["project_id"] == pid
    members = head["project"]["members"]
    assert isinstance(members, list), "members 必须是数组：端上要一个个画成员，拿计数画不出来"
    assert [m["member_id"] for m in members] == ["mem_zs", "mem_ls", "mem_ww"]
    assert members[0]["role"] == "write" and members[1]["display_name"] == "李四"


async def test_head_lists_deliverables_with_their_iteration(visitor):
    _root, _pid, tok, client = visitor
    head = await (await client.get(f"/v1/shared/{tok}/")).json()
    items = head["project"]["deliverables"]
    assert [d["path"] for d in items] == ["交付物/证监会反馈回复_v1.md"]
    assert items[0]["it_id"] == "it_0001" and items[0]["version"] == "v0.1"
    assert items[0]["bytes"] == 1382


async def test_head_skips_deliverable_whose_file_is_gone(visitor):
    """账本里写了、文件已经不在的路径不列：访客点下载只会 404，不如如实不列。"""
    root, _pid, tok, client = visitor
    ledger.append_events_sync(project_service.ledger_path(str(root)), [
        {**_ledger_row(_pid), "it_id": "it_0002", "version": "v0.2", "parent": "it_0001",
         "at": "2026-12-11T20:15:00+08:00",
         "changes": [{"path": "交付物/证据清单.md", "op": "add", "bytes": 20}], "checkpoint": {}}])
    head = await (await client.get(f"/v1/shared/{tok}/")).json()
    assert [d["path"] for d in head["project"]["deliverables"]] == ["交付物/证监会反馈回复_v1.md"]


# ---------------------------------------------------------------- 时间线（第 2、3 步）


async def test_timeline_carries_by_session_and_external_actions(visitor):
    _root, _pid, tok, client = visitor
    tl = await (await client.get(f"/v1/shared/{tok}/timeline?limit=20")).json()
    item = tl["iterations"][0]
    assert item["by"] == "mem_zs", "时间线要有记录人：没有 by 就少一列「谁记的」"
    assert item["session_id"] == "sess_a"
    actions = item["external_actions"]
    assert len(actions) == 2 and all(a["authorized"] is False for a in actions)
    assert sum(int(a["count"] or 0) for a in actions) == 2, "两次检索要能聚合成「2 次」"
    assert item["flags"] == ["external_unverified", "context_gap"]


# ---------------------------------------------------------------- 单条迭代（第 4 步）


async def test_iteration_detail_carries_checkpoint_and_session(visitor):
    _root, _pid, tok, client = visitor
    one = await (await client.get(f"/v1/shared/{tok}/i/it_0001")).json()
    assert one["iteration"]["session_id"] == "sess_a", "详情要带会话号，端上才渲染得出「查看原会话」"
    cp = one["checkpoint"]
    assert cp["prompt"].startswith("模仿北交所同类公司第五章的逻辑")
    assert [i["path"] for i in cp["inputs"]] == ["底稿/A公司财务数据.csv", "参考/北交所同类公司第五章.md"]
    assert len(cp["external_actions"]) == 2
    assert one["lines"], "与 ITERATION.md 同源的渲染块照旧给"


# ---------------------------------------------------------------- 原会话（第 5 步）


async def test_session_returns_folded_messages_from_legacy_archive(visitor):
    _root, _pid, tok, client = visitor
    got = await (await client.get(f"/v1/shared/{tok}/s/sess_a")).json()
    assert got["session"]["session_id"] == "sess_a"
    # 原文照旧给（records），端上要的是折叠后的正文
    assert got["session"]["records"][0].get("t") == "meta"
    msgs = got["messages"]
    assert [m["role"] for m in msgs] == ["user", "tool"]
    assert msgs[0]["text"].startswith("模仿北交所同类公司第五章的逻辑")
    assert msgs[1]["tool"]["name"] == "file.read"
    assert msgs[1]["tool"]["args"] == {"path": "底稿/A公司财务数据.csv"}


async def test_session_index_array_shape_is_readable(visitor):
    """索引写成数组（夹具写法）也要能定位会话：read_index 归一是唯一入口。"""
    root, _pid, tok, client = visitor
    index = json.loads((archiver.sessions_dir(str(root)) / "index.json").read_text(encoding="utf-8"))
    assert isinstance(index["sessions"], list), "用例要覆盖的就是数组写法"
    assert (await client.get(f"/v1/shared/{tok}/s/sess_a")).status == 200
    assert "sess_a" in archiver.read_index(str(root))["sessions"]


# ---------------------------------------------------------------- 归档读入的两种写法


def test_read_index_accepts_dict_and_array(tmp_path: Path) -> None:
    root = tmp_path / "p"
    sess = root / ".familiar" / "sessions"
    sess.mkdir(parents=True)
    path = sess / "index.json"
    path.write_text(json.dumps({"sessions": [{"id": "sess_x", "bytes": 10},
                                             {"session_id": "sess_y", "bytes": 20}]}), encoding="utf-8")
    idx = archiver.read_index(str(root))
    assert idx["sessions"]["sess_x"]["bytes"] == 10 and idx["sessions"]["sess_y"]["bytes"] == 20
    path.write_text(json.dumps({"sessions": {"sess_x": {"bytes": 30}, "sess_y": "private"}}), encoding="utf-8")
    idx = archiver.read_index(str(root))
    assert idx["sessions"]["sess_x"]["bytes"] == 30
    assert idx["sessions"]["sess_y"]["visibility"] == "private", "值只写了可见性时也不能把可见性读丢"


def test_fold_messages_accepts_kind_and_t() -> None:
    msgs = archiver.fold_messages([
        {"kind": "msg", "role": "user", "text": "甲"},
        {"t": "msg", "role": "assistant", "text": "乙"},
        {"kind": "tool", "target": "call", "name": "file.read", "args": {"path": "a.csv"}},
        {"kind": "tool", "target": "result", "name": "file.read", "text": "ok"},
        {"t": "tool", "name": "web_search", "args": {"q": "x"}, "result_digest": "sha256:1"},
        {"kind": "meta"},
        {"t": "end"},
    ])
    assert [m["role"] for m in msgs] == ["user", "assistant", "tool", "tool", "tool"]
    assert msgs[1]["text"] == "乙"
    assert msgs[2]["tool"] == {"name": "file.read", "state": "call", "args": {"path": "a.csv"}}
    assert msgs[3]["tool"]["state"] == "done" and msgs[3]["tool"]["result"] == "ok"
    assert msgs[4]["tool"]["name"] == "web_search" and msgs[4]["tool"]["args"] == {"q": "x"}
