# L4 验收 P1 回归（beta.29-6）：项目包发布时被**自己的索引**命中脱敏规则。
#
# 现象：`sync.publish` 的 redact 档回执永远是 `redacted:3 / by_rule:{home_dir_path:3}` —— 项目里没有
# 用户家目录文本，命中来自记录里的**本机绝对路径**：`.familiar/index.json` 的 `path -> project_id`
# 映射键、账本 `changes[].path`、检查点 `inputs[].path`（真实模型写文件时给的就是绝对路径）。
# 后果是回执失去信息量：真正的**外部**路径泄露被自己的记录淹没。
#
# 这一份用例钉住四件事：
#   ① 新建项目跑一轮「模型给绝对路径」的迭代 → 发布的 redact 回执 `redacted == 0`、包内 0 命中本机绝对路径；
#   ② 项目里真有一段**外部**家目录文本（`/Users/alice/…`）→ 照旧被脱敏（by_rule 有 home_dir_path）；
#   ③ 历史数据里的绝对路径能被读出来（老索引、老账本、老检查点都不崩、不丢清单），写入统一成相对；
#   ④ `sync.publish`/打包不改源文件（改前改后 sha 相同）。
#
# 跑：cd core && .venv/bin/python -m pytest tests/group/test_publish_own_paths.py -q
from __future__ import annotations

import asyncio
import hashlib
import json
import time
from pathlib import Path

import pytest

from pam.iteration import checkpoint as ckpt_mod
from pam.iteration import fork as fork_mod
from pam.iteration import pipeline as pl
from pam.iteration.project_paths import rel_to_root, relativize_text, relativize_value
from pam.project import deliverables, service
from pam.share_sync import SensitiveGate
from pam.share_sync.bundle import build_bundle
from pam.share_sync.export_gate import ExportRedactionGate
from pam.share_sync.export_gate import SURROGATE, USER_MASK
from pam.store.db import DB
from pam.team import store as team_store

NOW = time.time()
HOME_PREFIXES = (b"/Users/", b"/home/")
"""本机绝对家目录的两种写法（macOS / Linux）：包内一个都不许留。"""

EXTERNAL_HOME_TEXT = "/Users/alice/客户底稿/预算.xlsx"
"""**外部**家目录路径（另一个人的机器）：这是真的会泄漏本机结构的文本，必须继续被脱敏。"""


# ---------------------------------------------------------------------------
# 夹具
# ---------------------------------------------------------------------------


@pytest.fixture()
def db(tmp_path: Path) -> DB:
    d = DB(tmp_path / "pam.db")
    team_store.ensure_schema(d, at=NOW)
    yield d
    d.close()


def make_project(db: DB, root: Path, name: str = "证监会二轮反馈") -> str:
    root.mkdir(parents=True, exist_ok=True)
    return service.create_project(db, root, name=name, kind="finance", owner_member="mem_zhangsan")


def put_files(root: Path) -> None:
    """项目自身的三个文件：交付物、底稿、使用说明（都会被放进包里）。"""
    (root / "交付物").mkdir(parents=True, exist_ok=True)
    (root / "底稿").mkdir(parents=True, exist_ok=True)
    (root / "交付物" / "结论.md").write_text("# 结论\n\n三页纸，两处修正。\n", encoding="utf-8")
    (root / "底稿" / "明细.csv").write_text("科目,金额\n收入,100\n", encoding="utf-8")
    (root / "AGENTS.md").write_text("# 说明\n\n不改别人的格式。\n", encoding="utf-8")


def add_session(db: DB, session_id: str, project: tuple[str, Path] | None = None) -> str:
    pid, root = project if project is not None else ("", Path("."))
    ctx = {"project_id": pid, "project_root": str(root)} if pid else {}
    with db.write() as cx:
        cx.execute(
            "INSERT INTO sessions(session_id,kind,title,context,summary,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
            (session_id, "main", "会话", json.dumps(ctx, ensure_ascii=False), "", NOW, NOW),
        )
    return session_id


def add_message(db: DB, session_id: str, role: str, content: str = "", tool_calls: list[dict] | None = None) -> None:
    with db.write() as cx:
        cx.execute(
            "INSERT INTO messages(message_id,session_id,role,content,tool_calls,created_at,updated_at)"
            " VALUES(?,?,?,?,?,?,?)",
            (f"{session_id}_{time.time_ns()}", session_id, role, content,
             json.dumps(tool_calls, ensure_ascii=False) if tool_calls is not None else None, NOW, NOW),
        )


def tool_call(name: str, args: dict) -> list[dict]:
    return [{"id": "c1", "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}]


async def record_iteration(db: DB, root: Path, *, absolute: bool = True) -> dict:
    """跑一轮真实形态的采集：模型给的是**本机绝对路径**（L4 真机就是这么记下绝对路径的）。"""
    sid = add_session(db, "sess_l4", ("prj_placeholder", root))
    target = root / "交付物" / "结论.md"
    given = str(target) if absolute else "交付物/结论.md"
    add_message(db, sid, "user", "把结论改一下")
    add_message(db, sid, "assistant", "", tool_call("Write", {"path": given}))
    given_input = str(root / "底稿" / "明细.csv") if absolute else "底稿/明细.csv"
    pipe = pl.IngestionPipeline(db=db, gate=SensitiveGate(), use_shared_gate=False)
    out = await pipe.collect(sid, project_root=root, inputs=[given_input], summary="改结论")
    assert out.get("recorded") is True, out
    return out


def record_one_iteration(db: DB, root: Path, *, absolute: bool = True) -> dict:
    """同步用例的入口（异步用例直接 `await record_iteration`）。"""
    return asyncio.run(record_iteration(db, root, absolute=absolute))


def publish(root: Path, project_id: str, *, mode: str = "redact") -> dict:
    """与 `sync.publish` 同一条代码路径（rpc → bundle.build_bundle）+ 默认导出闸。"""
    return build_bundle(
        root, project_id=project_id, team_id="tm_local", gate=SensitiveGate(),
        out_dir=root / ".familiar" / "bundles",
        export_gate=ExportRedactionGate(mode=mode),
    )


def bundle_bytes(root: Path, manifest: dict) -> dict[str, bytes]:
    """包里真正落盘的字节（按清单里的对象路径取 CAS 里的那份；CAS = `<out_dir>/objects/<sha>`）。"""
    from pam.share_sync.bundle import read_object

    out_dir = root / ".familiar" / "bundles"
    return {str(o["path"]): read_object(out_dir, o) for o in manifest["objects"]}


def sha_map(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if path.is_file() and ".familiar/bundles" not in path.as_posix():
            out[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out


# ---------------------------------------------------------------------------
# ① 自己的记录不再命中自己的脱敏规则
# ---------------------------------------------------------------------------


def test_publish_of_own_project_redacts_nothing(tmp_path: Path, db: DB) -> None:
    """模型给绝对路径记账 → 发布 redact 回执必须 `redacted == 0`，包内 0 条本机绝对路径。

    这一条就是 L4 §beta.29-6 的正面：修之前同一个场景是 `redacted:3 / by_rule:{home_dir_path:3}`
    （索引 2 处 + 账本/检查点 1 处）。"""
    root = tmp_path / "项目A"
    pid = make_project(db, root)
    put_files(root)
    record_one_iteration(db, root, absolute=True)

    manifest = publish(root, pid)
    summary = manifest["export_summary"]
    assert summary["redacted"] == 0, summary
    assert summary["verdict"] == "clean", summary
    assert summary["by_rule"] == {}, summary
    assert not manifest.get("export_redactions"), manifest.get("export_redactions")

    objects = bundle_bytes(root, manifest)
    for rel, data in objects.items():
        assert str(root).encode() not in data, f"{rel} 里还留着项目根的绝对路径"
        for prefix in HOME_PREFIXES:
            assert prefix not in data, f"{rel} 里还有本机家目录绝对路径 {prefix!r}"

    # 本机索引根本不进包（键是这台机器上的绝对目录，对接收方毫无用处）
    why = {row["path"]: row["why"] for row in manifest["excluded"]}
    assert why.get(".familiar/index.json") == "local_index", manifest["excluded"]
    assert ".familiar/index.json" not in objects
    # 会话索引（`.familiar/sessions/index.json`）照旧进包：那是项目内容，不是本机路径表
    assert ".familiar/sessions/index.json" in objects

    # 本机索引不进包不影响接收方：落地后 project.json 在，本地索引按接收方的路径重建
    from pam.share_sync import apply_bundle

    target = tmp_path / "接收方"
    apply_bundle(target, root / ".familiar" / "bundles", manifest)
    assert (target / ".familiar" / "project.json").is_file()
    assert service.resolve_project_id(target) == pid
    assert service.index_map(target) == {str(target.resolve()): pid}  # 接收方自己的绝对路径


def test_ledger_and_checkpoint_store_project_relative_paths(tmp_path: Path, db: DB) -> None:
    """写入侧只有一处口径：账本 `changes[].path` 与检查点 `inputs[].path` 都是相对项目根。"""
    root = tmp_path / "项目A"
    make_project(db, root)
    put_files(root)
    record_one_iteration(db, root, absolute=True)

    rows = [json.loads(line) for line in (root / ".familiar" / "iterations.jsonl").read_text("utf-8").splitlines()
            if line.strip()]
    row = rows[-1]
    assert [c["path"] for c in row["changes"]] == ["交付物/结论.md"], row["changes"]
    assert [i["path"] for i in row["checkpoint"]["inputs"]] == ["底稿/明细.csv"], row["checkpoint"]["inputs"]
    assert row["checkpoint"]["inputs"][0]["present"] is True
    ck = ckpt_mod.load_checkpoint(root, row["it_id"]) or {}
    assert [i["path"] for i in ck["inputs"]] == ["底稿/明细.csv"]
    assert ck["inputs"][0]["sha"] == hashlib.sha256((root / "底稿" / "明细.csv").read_bytes()).hexdigest()


def test_archived_session_keeps_relative_paths(tmp_path: Path, db: DB) -> None:
    """会话归档也不照抄本机绝对路径：模型写 `/…/交付物/结论.md`，归档里落 `交付物/结论.md`。"""
    root = tmp_path / "项目A"
    make_project(db, root)
    put_files(root)
    record_one_iteration(db, root, absolute=True)

    archive = (root / ".familiar" / "sessions" / "sess_l4.jsonl").read_text("utf-8")
    assert str(root) not in archive
    rows = [json.loads(line) for line in archive.splitlines() if line.strip()]
    args = [row["args"] for row in rows if row.get("kind") == "tool" and row.get("args")]
    assert {"path": "交付物/结论.md"} in args, args


# ---------------------------------------------------------------------------
# ② 真的外部家目录文本照样被脱敏
# ---------------------------------------------------------------------------


def test_external_home_path_in_content_is_still_redacted(tmp_path: Path, db: DB) -> None:
    """项目里写了一段**别人机器**的家目录路径 → 还是被脱敏，回执按规则计数，包内只剩 `<user>`。"""
    root = tmp_path / "项目A"
    pid = make_project(db, root)
    put_files(root)
    (root / "交付物" / "交接说明.md").write_text(
        f"# 交接\n\n原始底稿在 {EXTERNAL_HOME_TEXT}，改完回填。\n", encoding="utf-8")
    record_one_iteration(db, root, absolute=True)

    manifest = publish(root, pid)
    summary = manifest["export_summary"]
    assert summary["by_rule"].get("home_dir_path") == 1, summary
    assert summary["redacted"] == 1, summary
    assert summary["verdict"] == "redact"

    data = bundle_bytes(root, manifest)["交付物/交接说明.md"]
    assert EXTERNAL_HOME_TEXT.encode() not in data
    assert b"/Users/" in data and USER_MASK.encode() in data  # 前缀保留，用户名换替身
    assert SURROGATE.encode() not in data  # 命中的是家目录规则，不是密钥规则


def test_block_mode_still_blocks_external_home_path(tmp_path: Path, db: DB) -> None:
    """企业 `block` 档：外部家目录路径照样整包拒发（不再被自己的记录永远挡住，也不会放过真的泄漏）。"""
    from pam.group_core.errors import GroupError

    root = tmp_path / "项目A"
    pid = make_project(db, root)
    put_files(root)
    (root / "交付物" / "交接说明.md").write_text(f"原始底稿在 {EXTERNAL_HOME_TEXT}\n", encoding="utf-8")
    record_one_iteration(db, root, absolute=True)

    with pytest.raises(GroupError) as exc:
        publish(root, pid, mode="block")
    assert exc.value.code == "export_blocked_sensitive"
    assert "home_dir_path" in str(exc.value.detail)


def test_block_mode_on_clean_project_is_clean(tmp_path: Path, db: DB) -> None:
    """同一份项目没有外部路径时，`block` 档第一次就能 clean（以前永远过不去）。"""
    root = tmp_path / "项目A"
    pid = make_project(db, root)
    put_files(root)
    record_one_iteration(db, root, absolute=True)

    manifest = publish(root, pid, mode="block")
    assert manifest["export_summary"]["verdict"] == "clean"
    assert manifest["export_summary"]["redacted"] == 0


# ---------------------------------------------------------------------------
# ③ 历史绝对路径：读得出来，写入统一成相对（不写迁移脚本回写旧库）
# ---------------------------------------------------------------------------


def test_legacy_absolute_index_and_ledger_are_still_readable(tmp_path: Path, db: DB) -> None:
    """老索引 / 老账本里存的绝对路径必须还能读：清单不丢、交付物不空、派生清单折得出来。"""
    root = tmp_path / "项目A"
    pid = make_project(db, root)
    put_files(root)
    record_one_iteration(db, root, absolute=False)

    absolute_doc = str(root / "交付物" / "结论.md")
    absolute_csv = str(root / "底稿" / "明细.csv")
    # ① 老索引：path -> project_id 的键与 projects[].path 都是绝对路径
    (root / ".familiar" / "index.json").write_text(json.dumps({
        "schema": 1, "paths": {str(root.resolve()): pid},
        "projects": {pid: {"name": "证监会二轮反馈", "path": str(root.resolve()), "visibility": "team",
                           "status": "active", "updated_at": "2026-12-01T00:00:00+08:00"}},
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    # ② 老账本：changes[].path 与 checkpoint.inputs[].path 都是绝对路径
    legacy = {"op": "add", "it_id": "it_0002", "project_id": pid, "version": "v0.2", "parent": "it_0001",
              "at": "2026-12-01T00:00:00+08:00", "by": "mem_zhangsan", "session_id": "sess_l4",
              "checkpoint": {"id": "ck_legacy", "prompt": "老版本记的",
                             "inputs": [{"path": absolute_csv, "sha": "x", "present": True}]},
              "changes": [{"path": absolute_doc, "op": "modify", "bytes": 21}],
              "summary": "老版本记的", "flags": [], "visibility": "team"}
    with open(root / ".familiar" / "iterations.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps(legacy, ensure_ascii=False) + "\n")

    # 老索引照样认得出这个项目（映射的键是这台机器的绝对路径）
    assert service.index_map(root) == {str(root.resolve()): pid}
    assert service.resolve_project_id(root) == pid

    # 老账本里的绝对路径按项目根归一后，交付物清单照旧列得出来（以前这里整片是空的）
    recs = deliverables.records_newest_first(root)
    items = deliverables.items(root, recs)
    assert [i["path"] for i in items] == ["交付物/结论.md"], items

    # 派生用的清单也折得出来（以前绝对路径被当越界路径滤掉 → not_implemented）
    assert fork_mod._manifest_at([legacy], "it_0002", root) == ["交付物/结论.md"]

    # 老检查点的绝对输入路径仍然能在当前项目里定位（项目搬过家也认）
    assert fork_mod._input_path(root, absolute_csv) == "底稿/明细.csv"

    # 写入侧统一成相对：新记的一版不再写绝对路径（不迁移旧库，只保证新写入干净）
    row = json.loads((root / ".familiar" / "iterations.jsonl").read_text("utf-8").splitlines()[-2])
    assert row["changes"][0]["path"] == "交付物/结论.md"


def test_rel_to_root_is_idempotent_and_keeps_external_paths(tmp_path: Path) -> None:
    """归一函数本身：项目内绝对 → 相对（幂等）、项目内相对原样、项目外绝对原样、搬家后的旧前缀按尾巴还原。"""
    root = tmp_path / "项目A"
    (root / "底稿").mkdir(parents=True)
    (root / "底稿" / "明细.csv").write_text("a,b\n", encoding="utf-8")

    inside = str(root / "底稿" / "明细.csv")
    assert rel_to_root(inside, root) == "底稿/明细.csv"
    assert rel_to_root("底稿/明细.csv", root) == "底稿/明细.csv"
    assert rel_to_root("./底稿/明细.csv", root) == "底稿/明细.csv"
    assert rel_to_root("/data/别人的底稿.xlsx", root) == "/data/别人的底稿.xlsx"
    # 项目搬过家：旧前缀在新机器上不存在，按能对上盘的最长尾巴还原
    assert rel_to_root("/home/ai/beta28/l4/项目A/底稿/明细.csv", root) == "底稿/明细.csv"
    # 文本里的项目根前缀换掉，别的路径不动
    assert relativize_text(f"把 {inside} 和第 /data/x.csv 行对齐", root) == "把 底稿/明细.csv 和第 /data/x.csv 行对齐"
    assert relativize_text(str(root), root) == "."
    assert relativize_text(f"见 {root}。", root) == "见 .。"
    # 隔壁目录名以项目根开头的（`项目A-旧版`）不是本项目，不能跟着改
    assert relativize_text(f"{root}-旧版/x.md", root) == f"{root}-旧版/x.md"
    # 结构化值递归归一，键与类型不变
    assert relativize_value({"path": inside, "n": 3, "list": [inside, "/data/x.csv"]}, root) == {
        "path": "底稿/明细.csv", "n": 3, "list": ["底稿/明细.csv", "/data/x.csv"]}


# ---------------------------------------------------------------------------
# ④ 打包不改源文件
# ---------------------------------------------------------------------------


def test_publish_does_not_touch_source_files(tmp_path: Path, db: DB) -> None:
    """发布只读项目：改前改后每个文件 sha 相同（脱敏只落在包的副本里）。"""
    root = tmp_path / "项目A"
    pid = make_project(db, root)
    put_files(root)
    (root / "交付物" / "交接说明.md").write_text(f"原始底稿在 {EXTERNAL_HOME_TEXT}\n", encoding="utf-8")
    record_one_iteration(db, root, absolute=True)

    before = sha_map(root)
    manifest = publish(root, pid)
    assert manifest["export_summary"]["redacted"] == 1  # 真的走了脱敏（副本里换了替身）
    assert sha_map(root) == before, "打包不该改源文件"

    # 副本里确实是替身版：源文件还是原文，包里的那份已经不是
    assert EXTERNAL_HOME_TEXT.encode() in (root / "交付物" / "交接说明.md").read_bytes()
    assert EXTERNAL_HOME_TEXT.encode() not in bundle_bytes(root, manifest)["交付物/交接说明.md"]


# ---------------------------------------------------------------------------
# ⑤ 端到端：真的走 sync.publish 这条 RPC（回执 = manifest["export_summary"]）
# ---------------------------------------------------------------------------


async def test_sync_publish_rpc_receipt_is_clean_and_source_files_untouched(tmp_path: Path, app) -> None:
    """`sync.publish`（redact 档）端到端：回执 `redacted == 0`，源文件 sha 一个都没变。"""
    from pam.entry.rpc import Rpc
    from pam.share_sync import links
    from pam.team import store as team_store

    for mid in ("team", "project", "iteration", "share_sync"):
        app.modules.set(mid, True)
    team_store.ensure_schema(app.db, at=NOW)
    links.ensure_schema(app.db)
    root = tmp_path / "项目A"
    pid = make_project(app.db, root)
    put_files(root)
    await record_iteration(app.db, root, absolute=True)

    before = sha_map(root)
    r = Rpc(app, background=lambda c: None)
    out = await r.call("sync.publish", {"project_id": pid})
    receipt = out["receipt"]
    assert out["bundle"]["objects"] >= 5, out["bundle"]  # 真的打了包（不是空清单走了个过场）
    assert receipt["mode"] == "redact"
    assert receipt["redacted"] == 0, receipt
    assert receipt["verdict"] == "clean", receipt
    assert receipt["by_rule"] == {}, receipt
    assert sha_map(root) == before, "sync.publish 不该改源文件"


async def test_sync_publish_build_bundle_uses_data_controls_thread(tmp_path: Path, app, monkeypatch) -> None:
    """打包整目录 / 哈希落盘跑在 data_controls 登记线程，不占 db_write，控制面写入照常完成。"""
    import threading

    from pam.entry.rpc import Rpc
    from pam.share_sync import bundle as bundle_mod
    from pam.share_sync import links
    from pam.store.db import write_off_loop
    from pam.team import store as team_store

    for mid in ("team", "project", "iteration", "share_sync"):
        app.modules.set(mid, True)
    team_store.ensure_schema(app.db, at=NOW)
    links.ensure_schema(app.db)
    root = tmp_path / "项目A"
    pid = make_project(app.db, root)
    put_files(root)
    entered, release = threading.Event(), threading.Event()
    real = bundle_mod.build_bundle

    def blocking(*args, **kwargs):
        entered.set()
        assert release.wait(10)
        return real(*args, **kwargs)

    monkeypatch.setattr(bundle_mod, "build_bundle", blocking)
    task = asyncio.create_task(Rpc(app, background=lambda c: None).call("sync.publish", {"project_id": pid}))
    try:
        for _ in range(300):
            if entered.is_set():
                break
            await asyncio.sleep(0.01)
        assert entered.is_set(), "build_bundle 没进入"
        threads = app.job_manager.bg.status()["threads"]
        assert [(r["thread_kind"], r["name"]) for r in threads if r["name"] == "share.build_bundle"] == [("data_controls", "share.build_bundle")]
        assert app.job_manager.resources.usage("data_controls").occupied == 1
        assert app.job_manager.resources.usage("db_write").occupied == 0
        await asyncio.wait_for(write_off_loop(app.db.kv_set, "control.probe", "ok"), 1.0)
    finally:
        release.set()
    out = await asyncio.wait_for(task, 15)
    assert out["bundle"]["objects"] >= 5, out["bundle"]
    assert app.job_manager.resources.usage("data_controls").occupied == 0
