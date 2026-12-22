# FIX-10 从某一版重跑（Fork）：派生隔离的一条线 + 原项目冻结 + 重跑预填的 sha 漂移检测。
# 跑：cd core && .venv/bin/python -m pytest tests/group/test_fork.py -q
#
# 这里**不 mock 版本库**：fork 的全部意义就是「按 sha 把当时那份文件树原样搬过去」，
# 用假 VersionedRoot 测只会测出「调用顺序没写错」。所以夹具真的建项目、真的提交两版、真的从 git 读回旧版比对。
#
# 输入物化的两个模式（f321b219 起）：`pinned` = 沿用检查点记的「当时那份」，`latest` = 用磁盘上现在这份。
# 两模式都只动**检查点列明的输入**，其余文件永远是目标提交逐字节那份；文件内容 / 检查点里的 sha / 派生基线
# 提交的版本树三者必须指同一份内容（后续 compare 按提交读派生线，账本说 A 而提交是 B 就是坏数据）。
from __future__ import annotations

import base64
import json
import re
import shutil
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from pam.base.rpc_base import RpcError
from pam.identity.principal import Principal
from pam.entry.rpc import Rpc
from pam.iteration import checkpoint as checkpoint_mod
from pam.iteration import ledger
from pam.project import service as project_service
from pam.project.policy import ProjectPolicyEngine
from pam.store.versioned_root import VersionedRoot
from pam.team import store as team_store

needs_git = pytest.mark.skipif(not shutil.which("git"), reason="没有 git")


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


def on(app, *mids: str) -> None:
    """打开模块并建好域模块要用的表（与 test_rpc_wiring 同一套起手）。"""
    for mid in mids:
        app.modules.set(mid, True)
    team_store.ensure_schema(app.db)


def make_project(app, where: Path, name: str = "底稿项目") -> tuple[Path, str]:
    where.mkdir(parents=True, exist_ok=True)
    pid = project_service.create_project(app.db, where, name=name, kind="finance",
                                        owner_member="mem_owner", team_id="tm_local")
    return where, pid


def put_files(root: Path, files: dict[str, str | bytes]) -> list[str]:
    """把文件写到工作树里（新建目录），返回相对路径清单。"""
    written: list[str] = []
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            target.write_bytes(content)
        else:
            target.write_text(content, encoding="utf-8")
        written.append(rel)
    return written


def checkpoint_fixture(root: Path, inputs: list[str], *, it_id: str = "checkpoint") -> dict:
    """一份最小的 §3.2 检查点（首轮指令 + 底稿输入 + 模型指纹）；事实字段以当时的磁盘为准。"""
    return {"id": "ck_" + it_id, "prompt": "把底稿整理成交付物",
            "inputs": [checkpoint_mod.input_entry(rel, root) for rel in inputs],
            "model": {"id": "m_default", "profile": "default_reviewer"},
            "tools_allowed": ["file.read"], "external_actions": []}


def record_iteration(root: Path, pid: str, *, it_id: str, version: str, parent: str | None,
                     files: dict[str, str | bytes], summary: str, at: str,
                     checkpoint_inputs: list[str] | None = None, by: str = "mem_owner") -> str:
    """一次真实迭代：写文件 → 检查点按**写完之后**的磁盘算 → 版本库记一版（提交信息带 it_id）→ 账本追加合法 add 行。

    返回这一版对应的提交 sha（测试拿它自己去读旧版文件，不借 fork 的实现）。
    """
    vr = VersionedRoot(root)
    vr.init()
    vr.flush()
    paths = put_files(root, files)
    try:
        assert vr.commit_files(paths, "记录这一版", it_id=it_id).result() is None
        vr.flush()
        assert vr.last_error is None
        sha = vr.versions(".", n=1)[0]["commit"]
    finally:
        vr.close()
    checkpoint = checkpoint_fixture(root, checkpoint_inputs, it_id=it_id) if checkpoint_inputs else {}
    if checkpoint:
        checkpoint_mod.save_checkpoint(root, it_id, checkpoint)
    row = {"op": "add", "it_id": it_id, "project_id": pid, "version": version, "parent": parent,
           "at": at, "by": by, "session_id": "sess_a", "checkpoint": checkpoint,
           "changes": [{"path": rel, "op": "add", "bytes": None, "summary": ""} for rel in paths],
           "summary": summary, "flags": [], "visibility": "team"}
    ledger.append_events_sync(project_service.ledger_path(str(root)), [row])
    return sha


@needs_git
async def test_fork_creates_isolated_line_and_freezes_origin(app, tmp_path):
    """v0.1 / v0.2 两次迭代 → fork(it_0001)：新目录与 v0.1 逐字节一致、新账本首行指向源迭代、原项目随即只读。"""
    on(app, "iteration", "project", "team")
    root, pid = make_project(app, tmp_path / "底稿项目")
    v01 = {"交付物/报告.md": "第一版\n", "底稿/明细.csv": "a,b\n1,2\n"}
    old_sha = record_iteration(root, pid, it_id="it_0001", version="v0.1", parent=None, files=v01,
                               summary="第一版：把底稿整理成交付物", at="2026-12-11T09:00:00+08:00",
                               checkpoint_inputs=["底稿/明细.csv"])
    record_iteration(root, pid, it_id="it_0002", version="v0.2", parent="it_0001",
                     files={"交付物/报告.md": "第二版\n", "交付物/附录.md": "附录\n"},
                     summary="第二版：补附录并改写结论", at="2026-12-11T10:00:00+08:00")

    # 对照：v0.1 那一版的文件树（测试自己从 git 读，证明 fork 搬的是「当时那份」而不是当前工作树）
    vr = VersionedRoot(root)
    old_files = {rel: vr.show(old_sha, rel) for rel in vr.tree(old_sha, ".")
                 if not rel.startswith(".familiar/") and rel != "ITERATION.md"}  # 元数据与派生视图不带过去
    vr.close()
    assert set(old_files) == set(v01), "夹具本身要把 v0.1 的两个文件都提交进去"

    out = await rpc(app).call("iterations.fork", {"project_id": pid, "target_it_id": "it_0001"})
    new_root = Path(out["root"])
    new_pid = out["project_id"]

    # 1) 目录名、落点、首行
    assert new_root.name == "底稿项目#fork-v0.1-1" and new_root.parent == root.parent
    assert out["parent"] == "it_0001" and out["version"] == "v0.1-r1" and out["it_id"] == "it_0001"
    assert out["target_commit"] == old_sha and out["files"] == len(old_files) and out["snapshot"] == "commit"
    assert new_pid != pid and new_pid.startswith("prj_")

    # 2) 文件树与 v0.1 逐字节一致（v0.2 改过的正文不会被带过来，v0.2 才加的附录也不会）
    for rel, data in old_files.items():
        assert (new_root / rel).read_bytes() == data, f"{rel} 不是 v0.1 那份"
    assert not (new_root / "交付物/附录.md").exists(), "v0.2 才有的文件不该出现在派生线里"
    assert json.loads((new_root / ".familiar/project.json").read_text(encoding="utf-8"))["forked_from"]["it_id"] == "it_0001"

    # 3) 新账本只有一条派生基线行：parent 指向源迭代、version = <ver>-r1、检查点原样带过来
    events, bad = ledger.read_events(project_service.ledger_path(str(new_root)))
    rows = ledger.fold(events)
    assert bad == [] and len(rows) == 1
    assert rows[0]["parent"] == "it_0001" and rows[0]["version"] == "v0.1-r1"
    assert rows[0]["project_id"] == new_pid and "fork" in rows[0]["flags"]
    assert rows[0]["checkpoint"]["prompt"] == "把底稿整理成交付物"

    # 4) 原项目冻结：project.json 三件套 + 对外码 project_frozen
    meta = json.loads((root / ".familiar/project.json").read_text(encoding="utf-8"))
    assert meta["frozen"] is True and meta["frozen_reason"] == "forked" and meta["forked_to"] == new_pid
    with pytest.raises(RpcError) as blocked:
        await rpc(app).call("iterations.record_manual", {"project_id": pid, "summary": "还想再补一条"})
    assert blocked.value.code == "project_frozen"
    # 读与导出照常：冻结不是删除
    page = await rpc(app).call("iterations.list", {"project_id": pid})
    assert page["iterations"]["total"] == 2

    # 冻结位同时落进 projects 投影：换一个引擎重新装载一遍（等价于重启进程）也认得出来，不靠那张内存表
    fresh_engine = ProjectPolicyEngine().load_from_db(app.db)
    assert fresh_engine.is_frozen(pid) and fresh_engine.frozen_record(pid)["forked_to"] == new_pid
    denied = fresh_engine.authorize(Principal.local_owner(), "project.write", project_id=pid)
    assert denied.allowed is False and denied.code == "project_frozen"
    # 冻结不挡 fork 自己的出口（第二次派生要能过）
    assert fresh_engine.authorize(Principal.local_owner(), "project.write", project_id=pid, allow_frozen=True).allowed


@needs_git
async def test_fork_prefill_detects_input_sha_drift(app, tmp_path):
    """改过底稿后再 fork：预填标 sha_status=changed；「沿用当时版本」与「使用最新版」各记各的 sha 与模型指纹。"""
    on(app, "iteration", "project", "team")
    root, pid = make_project(app, tmp_path / "底稿项目")
    v01_sha = record_iteration(root, pid, it_id="it_0001", version="v0.1", parent=None,
                               files={"底稿/明细.csv": "a,b\n1,2\n", "交付物/报告.md": "第一版\n"},
                               summary="第一版：把底稿整理成交付物", at="2026-12-11T09:00:00+08:00",
                               checkpoint_inputs=["底稿/明细.csv"])
    ck = checkpoint_mod.load_checkpoint(root, "it_0001")
    at_time_sha = ck["inputs"][0]["sha"]
    assert at_time_sha, "夹具要在文件写完之后再算检查点（否则当时就没有 sha 可比）"

    # 底稿被就地改过（还没入账）：磁盘上的 sha 与当时那份不同了
    (root / "底稿/明细.csv").write_text("a,b\n3,4\n9,9\n", encoding="utf-8")
    latest_sha = checkpoint_mod.input_entry("底稿/明细.csv", root)["sha"]
    assert latest_sha and latest_sha != at_time_sha

    pinned = await rpc(app).call("iterations.fork", {"project_id": pid, "target_it_id": "it_0001"})
    item = pinned["prefill"]["inputs"][0]
    assert item["path"] == "底稿/明细.csv"
    assert item["sha"] == at_time_sha and item["current_sha"] == latest_sha
    assert item["sha_status"] == "changed"
    assert pinned["prefill"]["drift"] == {"match": 0, "changed": 1, "missing": 0}
    assert pinned["prefill"]["prompt"] == "把底稿整理成交付物"
    assert pinned["prefill"]["model"] == {"id": "m_default", "profile": "default_reviewer"}

    # 沿用当时版本：新线检查点记的是「当时 sha」+ 原模型指纹（默认 input_mode=pinned）
    ck_pinned = checkpoint_mod.load_checkpoint(pinned["root"], "it_0001")
    assert ck_pinned is not None
    assert ck_pinned["inputs"][0]["sha"] == at_time_sha
    assert ck_pinned["inputs"][0]["sha_status"] == "changed"  # 漂移这件事本身也记下来
    assert ck_pinned["inputs"][0]["bytes"] == 8, "记的是当时那份的字节数（'a,b\\n1,2\\n' = 8），不是现在这份的 12"
    assert ck_pinned["model"] == {"id": "m_default", "profile": "default_reviewer"}
    assert ck_pinned["fork"] == {"from_project_id": pid, "from_it_id": "it_0001",
                                 "from_version": "v0.1", "input_mode": "pinned"}
    # pinned 的快照面：派生目录里的底稿仍是 v0.1 提交里逐字节那份。
    # 为什么是这个值：物化只按「所选版本」补齐检查点列明的输入，pinned 选的版本就是当时那份，
    # 而目标提交里这份内容的 sha 正好等于 at_time_sha → 已经是「当时那份」→ 不重写。
    # 磁盘上未入账的改动只能出现在 prefill 的 current_sha / sha_status 里，不许顺着物化漏进派生线。
    assert (Path(pinned["root"]) / "底稿/明细.csv").read_text(encoding="utf-8") == "a,b\n1,2\n"
    # 原项目自己的工作区不许被 fork 回写：派生是「拷出去」，脏文件留在原地等下一次入账
    assert (root / "底稿/明细.csv").read_text(encoding="utf-8") == "a,b\n3,4\n9,9\n"

    # 使用最新版：再 fork 一次（原项目已冻结，fork 是它的正当出口），检查点里的 sha 换成了磁盘上现在这份
    latest = await rpc(app).call("iterations.fork",
                                 {"project_id": pid, "target_it_id": "it_0001", "input_mode": "latest"})
    latest_root = Path(latest["root"])
    assert latest_root.name == "底稿项目#fork-v0.1-2"
    # 物化输入不换快照：latest 仍是「按 v0.1 那个提交检出」，只是把列明的输入换成现在这份
    assert latest["target_commit"] == v01_sha and latest["snapshot"] == "commit"
    ck_latest = checkpoint_mod.load_checkpoint(latest["root"], "it_0001")
    assert ck_latest["inputs"][0]["sha"] == latest_sha
    assert ck_latest["inputs"][0]["bytes"] == 12, "记为当前那份的字节数（'a,b\\n3,4\\n9,9\\n' = 12）"
    assert ck_latest["inputs"][0]["present"] is True
    assert ck_latest["model"] == {"id": "m_default", "profile": "default_reviewer"}
    assert ck_latest["fork"]["input_mode"] == "latest"
    # latest 的物化面（f321b219 起）：派生目录里这份底稿换成**磁盘上现在那份**，包括还没入账的改动。
    # 为什么是这个值：latest 选的版本是 current_sha，物化要把「文件内容 / 检查点 sha / 派生基线版本树」
    # 对齐到同一份内容，所以派生线一打开看到的就是用户选的那份底稿，而不是 v0.1 的旧内容。
    assert (latest_root / "底稿/明细.csv").read_text(encoding="utf-8") == "a,b\n3,4\n9,9\n"
    # 但只换检查点列明的那几份：同一版里的交付物仍是 v0.1 那份。
    # latest 不是「整棵树按当前工作区重取」，否则未入账的改动会从旁边漏进交付物。
    assert (latest_root / "交付物/报告.md").read_text(encoding="utf-8") == "第一版\n"
    assert latest["files"] == 2
    # 派生基线行与它自己的版本树也跟着是新内容：compare 按提交读派生线，账本说 12 字节、提交里却留着旧内容就是坏数据
    fork_events, fork_bad = ledger.read_events(project_service.ledger_path(str(latest_root)))
    fork_rows = ledger.fold(fork_events)
    assert fork_bad == [] and len(fork_rows) == 1 and fork_rows[0]["version"] == "v0.1-r1"
    assert {c["path"]: c["bytes"] for c in fork_rows[0]["changes"]}["底稿/明细.csv"] == 12
    fork_vr = VersionedRoot(latest_root)
    try:
        assert fork_vr.show(fork_vr.versions(".", n=1)[0]["commit"], "底稿/明细.csv") == b"a,b\n3,4\n9,9\n"
    finally:
        fork_vr.close()
    # 再 fork 一次不许解开原项目的冻结，也不许把 latest 挑中的内容回写到原项目
    meta_after = json.loads((root / ".familiar/project.json").read_text(encoding="utf-8"))
    assert meta_after["frozen"] is True and meta_after["forked_to"] == latest["project_id"]
    assert meta_after["forked_to_all"] == [pinned["project_id"], latest["project_id"]]
    assert (root / "底稿/明细.csv").read_text(encoding="utf-8") == "a,b\n3,4\n9,9\n"


# ---------------------------------------------------------------- 输入物化（f321b219）：两个模式各管哪一面


def append_checkpoint_input(root: Path, it_id: str, rel: str) -> None:
    """往落盘检查点的输入清单里补一条：模拟「这一版还挂着一份没进版本库的只读输入」。

    落盘后不再原地改（checkpoint 的硬规则），所以先删再存。
    """
    ck = checkpoint_mod.load_checkpoint(root, it_id)
    ck["inputs"].append(checkpoint_mod.input_entry(rel, root))
    checkpoint_mod.checkpoint_path(root, it_id).unlink()
    checkpoint_mod.save_checkpoint(root, it_id, ck)


@needs_git
async def test_fork_latest_materializes_checked_inputs_only(app, tmp_path):
    """latest 只搬**检查点列明的输入**的当前内容：未入账的杂文件不跟过去，非输入的交付物仍是目标提交那份。"""
    on(app, "iteration", "project", "team")
    root, pid = make_project(app, tmp_path / "底稿项目")
    v01_sha = record_iteration(root, pid, it_id="it_0001", version="v0.1", parent=None,
                               files={"交付物/报告.md": "第一版\n", "底稿/明细.csv": "a,b\n1,2\n"},
                               summary="第一版：把底稿整理成交付物", at="2026-12-11T09:00:00+08:00",
                               checkpoint_inputs=["底稿/明细.csv"])
    record_iteration(root, pid, it_id="it_0002", version="v0.2", parent="it_0001",
                     files={"交付物/报告.md": "第二版\n", "交付物/附录.md": "附录\n"},
                     summary="第二版：补附录并改写结论", at="2026-12-11T10:00:00+08:00")
    # 现场：底稿被就地改过（未入账），另外还多了一个谁都没记过的草稿文件
    put_files(root, {"底稿/明细.csv": "a,b\n3,4\n9,9\n", "交付物/草稿.md": "草稿：还没入账\n"})
    now_sha = checkpoint_mod.input_entry("底稿/明细.csv", root)["sha"]

    out = await rpc(app).call("iterations.fork",
                              {"project_id": pid, "target_it_id": "it_0001", "input_mode": "latest"})
    new_root = Path(out["root"])

    # 1) 检查点列明的输入：换成磁盘上现在这份（这是 latest 的全部意义）
    assert (new_root / "底稿/明细.csv").read_text(encoding="utf-8") == "a,b\n3,4\n9,9\n"
    # 2) 非输入的交付物：仍是 v0.1 提交里逐字节那份（第二版改的正文不许借 latest 漏进来）
    assert (new_root / "交付物/报告.md").read_text(encoding="utf-8") == "第一版\n"
    assert not (new_root / "交付物/附录.md").exists(), "v0.2 才有的文件不该出现在派生线里"
    # 3) 未入账、也没进检查点的文件不许被当成「最新输入」搬过去：
    #    物化只认检查点列明的输入，不是 rsync 整棵工作区 —— 否则派生线会带上别人没审过的半成品
    assert not (new_root / "交付物/草稿.md").exists()
    assert out["files"] == 2, "只有 v0.1 那两个文件（其中一个换了内容），草稿不算"
    assert out["snapshot"] == "commit" and out["target_commit"] == v01_sha

    # 4) 三处一致：文件内容 / 检查点 sha / 派生基线版本树
    ck = checkpoint_mod.load_checkpoint(new_root, "it_0001")
    item = ck["inputs"][0]
    assert item["path"] == "底稿/明细.csv"
    assert item["sha"] == now_sha, "latest 记的是当前那份的 sha，不是 v0.1 那份"
    assert item["bytes"] == 12 and item["present"] is True
    assert item["sha_status"] == "changed", "漂移事实照实记：当时那份与现在这份不是同一份"
    assert ck["fork"] == {"from_project_id": pid, "from_it_id": "it_0001",
                          "from_version": "v0.1", "input_mode": "latest"}
    meta = json.loads((new_root / ".familiar/project.json").read_text(encoding="utf-8"))
    assert meta["forked_from"]["input_mode"] == "latest"
    assert meta["forked_from"]["snapshot"] == "commit" and meta["forked_from"]["commit"] == v01_sha
    fork_vr = VersionedRoot(new_root)
    try:
        baseline = fork_vr.versions(".", n=1)[0]["commit"]
        assert fork_vr.show(baseline, "底稿/明细.csv") == b"a,b\n3,4\n9,9\n"
        # 派生基线树 = v0.1 那棵树换掉列明的输入（元数据 / 派生视图本来就由派生线自己生成，不算「搬过来的文件」）
        business = [rel for rel in fork_vr.tree(baseline, ".")
                    if not rel.startswith(".familiar/") and rel != "ITERATION.md"]
        assert sorted(business) == ["交付物/报告.md", "底稿/明细.csv"], "未入账的草稿不许混进派生基线"
    finally:
        fork_vr.close()

    # 5) 原项目：冻结位照旧，工作区原样（fork 只读不写）
    origin_meta = json.loads((root / ".familiar/project.json").read_text(encoding="utf-8"))
    assert origin_meta["frozen"] is True and origin_meta["forked_to"] == out["project_id"]
    assert (root / "底稿/明细.csv").read_text(encoding="utf-8") == "a,b\n3,4\n9,9\n"
    assert (root / "交付物/草稿.md").read_text(encoding="utf-8") == "草稿：还没入账\n"


@needs_git
async def test_fork_pinned_restores_input_from_version_store(app, tmp_path):
    """pinned：底稿在磁盘上被删了（未入账）也能 fork，并按当时 sha 从版本库取回那份内容。"""
    on(app, "iteration", "project", "team")
    root, pid = make_project(app, tmp_path / "底稿项目")
    record_iteration(root, pid, it_id="it_0001", version="v0.1", parent=None,
                     files={"交付物/报告.md": "第一版\n", "底稿/明细.csv": "a,b\n1,2\n"},
                     summary="第一版：把底稿整理成交付物", at="2026-12-11T09:00:00+08:00",
                     checkpoint_inputs=["底稿/明细.csv"])
    at_time_sha = checkpoint_mod.load_checkpoint(root, "it_0001")["inputs"][0]["sha"]
    (root / "底稿/明细.csv").unlink()  # 现场：删了，还没入账

    out = await rpc(app).call("iterations.fork", {"project_id": pid, "target_it_id": "it_0001"})
    new_root = Path(out["root"])

    # 1) 预填如实说「现在取不到这份」：没有可比的「同一份」→ missing（不是 changed）
    item = out["prefill"]["inputs"][0]
    assert item["current_sha"] == "" and item["current_present"] is False
    assert item["sha_status"] == "missing"
    assert out["prefill"]["drift"] == {"match": 0, "changed": 0, "missing": 1}

    # 2) 派生目录里仍有这份底稿，内容是当时那份。
    #    为什么能取回：pinned 要的是 at_time_sha，当前工作区没有 → 按 sha 在版本历史里逐版比，
    #    v0.1 提交里的 blob 摘要正好等于它 → 逐字节写回。这是「沿用当时版本」能兑现的前提。
    assert (new_root / "底稿/明细.csv").read_text(encoding="utf-8") == "a,b\n1,2\n"
    assert out["files"] == 2 and out["snapshot"] == "commit"
    ck = checkpoint_mod.load_checkpoint(new_root, "it_0001")
    assert ck["inputs"][0]["sha"] == at_time_sha and ck["inputs"][0]["bytes"] == 8
    assert ck["inputs"][0]["present"] is True, "新线里的确摆了这份文件，present 要按新线的事实记"
    assert ck["inputs"][0]["sha_status"] == "missing", "漂移状态照原样带过去（当时之后这份取不到了）"

    # 3) 原项目没被「顺手修好」：它自己的磁盘上就是没有这份文件，fork 不替原项目补文件
    assert not (root / "底稿/明细.csv").exists()


@needs_git
async def test_fork_latest_refuses_missing_input_and_leaves_nothing_behind(app, tmp_path):
    """latest：要的那份输入现在不存在 → not_found（不拿版本库里的旧内容冒充「最新」），且派生目录整体回滚。"""
    on(app, "iteration", "project", "team")
    root, pid = make_project(app, tmp_path / "底稿项目")
    record_iteration(root, pid, it_id="it_0001", version="v0.1", parent=None,
                     files={"交付物/报告.md": "第一版\n", "底稿/明细.csv": "a,b\n1,2\n"},
                     summary="第一版：把底稿整理成交付物", at="2026-12-11T09:00:00+08:00",
                     checkpoint_inputs=["底稿/明细.csv"])
    (root / "底稿/明细.csv").unlink()

    with pytest.raises(RpcError) as refused:
        await rpc(app).call("iterations.fork",
                            {"project_id": pid, "target_it_id": "it_0001", "input_mode": "latest"})
    # 为什么是 not_found：latest 选的就是「磁盘上现在这份」，现在没有 → 没有可确认的内容；
    # 这时绝不能悄悄改用版本库里的旧内容（用户明确没选「沿用当时版本」）。
    assert refused.value.code == "not_found"
    assert "底稿/明细.csv" in str(refused.value), "错误里要指明是哪一份输入，端上才好让用户去恢复"

    # 半成品不许留在原地：目录建了又删，projects 列表里不出现半个项目
    assert list(tmp_path.glob("底稿项目#fork-*")) == []
    meta = json.loads((root / ".familiar/project.json").read_text(encoding="utf-8"))
    assert not meta.get("frozen") and "forked_to" not in meta, "失败的那次不许把原项目冻住"

    # 拒绝没有把项目弄坏：同一版换 pinned 仍然能 fork，底稿按版本库取回
    ok = await rpc(app).call("iterations.fork", {"project_id": pid, "target_it_id": "it_0001"})
    assert Path(ok["root"]).name == "底稿项目#fork-v0.1-1", "回滚干净了，编号从 -1 重新开始"
    assert (Path(ok["root"]) / "底稿/明细.csv").read_text(encoding="utf-8") == "a,b\n1,2\n"


@needs_git
async def test_fork_latest_without_inputs_degrades_to_pinned(app, tmp_path):
    """那一版没记输入文件（首版纯写入，`inputs: []`）→ latest **等同 pinned** 照常派生，不拦人（beta.29-2）。

    为什么改成「退化」而不是「报错」：没有输入就没有「最新版」可挑，两个模式在这条路径上本来都只做
    「什么都不物化」；而首版迭代几乎总是纯写入，拒绝它等于让第一次 fork 的用户必然撞一次错、再回头改模式。
    模式照实记（检查点 `fork.input_mode` 与 project.json `forked_from.input_mode` 都是 latest），
    不假装用户选了 pinned。
    """
    on(app, "iteration", "project", "team")
    root, pid = make_project(app, tmp_path / "底稿项目")
    record_iteration(root, pid, it_id="it_0001", version="v0.1", parent=None,
                     files={"交付物/报告.md": "第一版\n"}, summary="第一版：出报告",
                     at="2026-12-11T09:00:00+08:00")  # 不给 checkpoint_inputs：这一版没有输入

    out = await rpc(app).call("iterations.fork",
                              {"project_id": pid, "target_it_id": "it_0001", "input_mode": "latest"})
    assert out["prefill"]["inputs"] == [] and out["prefill"]["input_mode"] == "latest"
    assert out["files"] == 1 and out["snapshot"] == "commit"
    new_root = Path(out["root"])
    assert new_root.name == "底稿项目#fork-v0.1-1", "第一次 fork 就成功，派生目录从 -1 起"
    assert (new_root / "交付物/报告.md").read_text(encoding="utf-8") == "第一版\n"

    # 模式如实记账：检查点里 inputs 是空数组（不补假条目）、fork 段写 latest
    ck_latest = checkpoint_mod.load_checkpoint(new_root, "it_0001")
    assert ck_latest["inputs"] == []
    assert ck_latest["fork"] == {"from_project_id": pid, "from_it_id": "it_0001",
                                 "from_version": "v0.1", "input_mode": "latest"}
    meta = json.loads((new_root / ".familiar/project.json").read_text(encoding="utf-8"))
    assert meta["forked_from"]["input_mode"] == "latest"

    # 同一版 pinned 不需要「挑一份输入」：行为一样，但模式不同 → 检查点 id 仍不同（mode 进种子）
    ok = await rpc(app).call("iterations.fork", {"project_id": pid, "target_it_id": "it_0001"})
    assert ok["prefill"]["inputs"] == [] and ok["files"] == 1
    assert (Path(ok["root"]) / "交付物/报告.md").read_text(encoding="utf-8") == "第一版\n"
    ck_pinned = checkpoint_mod.load_checkpoint(ok["root"], "it_0001")
    assert ck_pinned["inputs"] == [] and ck_pinned["fork"]["input_mode"] == "pinned"
    assert ck_pinned["id"] != ck_latest["id"], "没有输入也不是「两模式内容相同」：fork.input_mode 本身就是内容"


@needs_git
async def test_fork_checkpoint_id_separates_pinned_and_latest(app, tmp_path):
    """同源的 pinned / latest 两条新线必须拿到**不同**的检查点 id（缺陷 beta.29-1）。

    现场：同一条原线分别按 pinned / latest 派生，两条内容不同的新线都叫 `ck_115e3b783e2f`
    （`inputs[].sha` 一份是当时那份 66B、一份是现在这份 124B）。旧种子的成分只有
    `origin.project_id / origin.it_id / it_id`，与「选了哪一侧输入」无关，所以两模式同源必撞。
    """
    on(app, "iteration", "project", "team")
    root, pid = make_project(app, tmp_path / "底稿项目")
    record_iteration(root, pid, it_id="it_0001", version="v0.1", parent=None,
                     files={"交付物/报告.md": "第一版\n", "底稿/明细.csv": "a,b\n1,2\n"},
                     summary="第一版：把底稿整理成交付物", at="2026-12-11T09:00:00+08:00",
                     checkpoint_inputs=["底稿/明细.csv"])
    at_time_sha = checkpoint_mod.load_checkpoint(root, "it_0001")["inputs"][0]["sha"]
    # v0.1 之后底稿又被改过（还没入账）：pinned 取当时那份、latest 取磁盘上现在这份，两条线的输入本就不同
    put_files(root, {"底稿/明细.csv": "a,b\n3,4\n9,9\n"})
    now_sha = checkpoint_mod.input_entry("底稿/明细.csv", root)["sha"]
    assert at_time_sha and now_sha != at_time_sha

    pinned = await rpc(app).call("iterations.fork", {"project_id": pid, "target_it_id": "it_0001"})
    latest = await rpc(app).call("iterations.fork",
                                 {"project_id": pid, "target_it_id": "it_0001", "input_mode": "latest"})
    ck_pinned = checkpoint_mod.load_checkpoint(pinned["root"], "it_0001")
    ck_latest = checkpoint_mod.load_checkpoint(latest["root"], "it_0001")

    # 先证明两份内容确实不同（id 撞车之所以是 P0：这两份证据曾被叫同一个名字）
    assert ck_pinned["inputs"][0]["sha"] == at_time_sha and ck_pinned["inputs"][0]["bytes"] == 8
    assert ck_latest["inputs"][0]["sha"] == now_sha and ck_latest["inputs"][0]["bytes"] == 12
    # 正题：两个模式 → 两个 id；形状不变（ck_ + 12 位 hex），端上与审计按字符串比的都还认
    assert ck_pinned["id"] != ck_latest["id"]
    for ck in (ck_pinned, ck_latest):
        assert re.fullmatch(r"ck_[0-9a-f]{12}", str(ck["id"])), ck["id"]

    # 可复现：同一份起点、同一模式再派生一次（另一个目标项目）→ 同一个 id。
    # 这是既有的设计（id 是「起点内容」的指纹，不是派生实例的编号）：两条线起点完全相同时，
    # 对账能一眼认出它们是同一份起点；而要串线必须内容不同，这时 id 必然不同。
    again = await rpc(app).call("iterations.fork", {"project_id": pid, "target_it_id": "it_0001"})
    ck_again = checkpoint_mod.load_checkpoint(again["root"], "it_0001")
    assert again["project_id"] != pinned["project_id"], "那确实是另一个新项目"
    assert ck_again["id"] == ck_pinned["id"]
    assert ck_again["inputs"] == ck_pinned["inputs"]


@needs_git
async def test_fork_latest_takes_input_filled_after_the_time(app, tmp_path):
    """当时没挂上的输入（present=false）后来补了文件：pinned 仍按「当时没有」不带，latest 带上现在这份。"""
    on(app, "iteration", "project", "team")
    root, pid = make_project(app, tmp_path / "底稿项目")
    record_iteration(root, pid, it_id="it_0001", version="v0.1", parent=None,
                     files={"交付物/报告.md": "第一版\n", "底稿/明细.csv": "a,b\n1,2\n"},
                     summary="第一版：把底稿整理成交付物", at="2026-12-11T09:00:00+08:00",
                     checkpoint_inputs=["底稿/明细.csv"])
    # 检查点里补一条当时并不存在的输入（当时 present=false、sha 为空），之后才把文件补上
    append_checkpoint_input(root, "it_0001", "底稿/备注.md")
    at_time = checkpoint_mod.load_checkpoint(root, "it_0001")["inputs"][1]
    assert at_time["present"] is False and at_time["sha"] == ""
    put_files(root, {"底稿/备注.md": "后来补的说明\n"})
    filled_sha = checkpoint_mod.input_entry("底稿/备注.md", root)["sha"]

    pinned = await rpc(app).call("iterations.fork", {"project_id": pid, "target_it_id": "it_0001"})
    pinned_root = Path(pinned["root"])
    # pinned 忠实还原「当时那份现场」：当时没有这份文件，派生线里也不该凭空出现
    assert not (pinned_root / "底稿/备注.md").exists()
    assert pinned["files"] == 2
    ck_pinned = checkpoint_mod.load_checkpoint(pinned_root, "it_0001")
    assert ck_pinned["inputs"][1]["present"] is False and ck_pinned["inputs"][1]["sha"] == ""
    assert ck_pinned["inputs"][1]["sha_status"] == "missing", "当时没有 sha，没有可比的「同一份」"

    latest = await rpc(app).call("iterations.fork",
                                 {"project_id": pid, "target_it_id": "it_0001", "input_mode": "latest"})
    latest_root = Path(latest["root"])
    # latest 取现在这份：文件被补上了，就该跟着过去（files 从 2 变成 3）
    assert (latest_root / "底稿/备注.md").read_text(encoding="utf-8") == "后来补的说明\n"
    assert latest["files"] == 3
    ck_latest = checkpoint_mod.load_checkpoint(latest_root, "it_0001")
    assert ck_latest["inputs"][1]["present"] is True and ck_latest["inputs"][1]["sha"] == filled_sha
    assert ck_latest["inputs"][1]["sha_status"] == "missing", "当时那份不存在是历史事实，换了输入也不改写它"

@needs_git
async def test_fork_is_idempotent_in_naming(app, tmp_path):
    """对同一目标迭代 fork 两次：目录名 -1 / -2，互不覆盖，原项目的 forked_to 记最新、全部记在 forked_to_all。"""
    on(app, "iteration", "project", "team")
    root, pid = make_project(app, tmp_path / "底稿项目")
    record_iteration(root, pid, it_id="it_0001", version="v0.1", parent=None,
                     files={"交付物/报告.md": "第一版\n"}, summary="第一版：出报告",
                     at="2026-12-11T09:00:00+08:00")
    first = await rpc(app).call("iterations.fork", {"project_id": pid, "target_it_id": "it_0001"})
    second = await rpc(app).call("iterations.fork", {"project_id": pid, "target_it_id": "it_0001"})

    assert Path(first["root"]).name == "底稿项目#fork-v0.1-1"
    assert Path(second["root"]).name == "底稿项目#fork-v0.1-2"
    assert first["project_id"] != second["project_id"]
    assert Path(first["root"]).is_dir() and Path(second["root"]).is_dir()
    for out in (first, second):  # 两条派生线各自一份完整文件树，谁也没被谁覆盖
        assert (Path(out["root"]) / "交付物/报告.md").read_text(encoding="utf-8") == "第一版\n"

    meta = json.loads((root / ".familiar/project.json").read_text(encoding="utf-8"))
    assert meta["forked_to"] == second["project_id"]
    assert meta["forked_to_all"] == [first["project_id"], second["project_id"]]




# ---------------------------------------------------------------- 没有版本库的项目也能 Fork（WP-07）


def later_than(iso_at: str, minutes: int = 5) -> str:
    """账本时间往后挪几分钟（`fold` 按 `at` 升序：派生基线行之后那一版必须更晚）。"""
    return (datetime.fromisoformat(str(iso_at)) + timedelta(minutes=minutes)).isoformat(timespec="seconds")


def make_fixture_project(app, where: Path, name: str = "夹具项目") -> tuple[Path, str]:
    """复现「夹具导入」的现场：目录 + project.json + 账本（changes[] 照磁盘记），**一版提交都没有**。

    为什么必须把版本库拿掉：`projects.create` 现在会幂等补建版本库（WP-07 的另一半），
    而这里要测的是上一版代码建出来的 / `fixture_entry.run_fixture` 那种项目 —— 它们从来没有 `<root>.git`。
    `run_fixture` 里 `build_changes(None, …)` 只按磁盘现状记 changes[]，所以删掉库目录就是那个现场的样子。
    """
    where.mkdir(parents=True, exist_ok=True)
    pid = project_service.create_project(app.db, where, name=name, kind="finance",
                                         owner_member="mem_owner", team_id="tm_local")
    store = where.with_name(where.name + ".git")
    if store.exists():
        shutil.rmtree(store)
    return where, pid


def ledger_only_iteration(root: Path, pid: str, *, it_id: str, version: str, parent: str | None,
                          files: dict[str, str], summary: str, at: str,
                          deleted: list[str] | None = None) -> None:
    """只记账本、不碰版本库：写文件 → 账本追加一条 add 行（changes[] 就是这一版动过的路径）。

    `deleted`：这一版删掉的路径 —— 磁盘上真删（账本里记 delete），用来构造「清单里有、工作区里已经没了」。
    """
    put_files(root, files)
    for rel in deleted or ():
        target = root / rel
        if target.exists():
            target.unlink()
    changes = [{"path": rel, "op": "add", "bytes": None, "summary": ""} for rel in files]
    changes += [{"path": rel, "op": "delete", "bytes": None, "summary": ""} for rel in deleted or ()]
    row = {"op": "add", "it_id": it_id, "project_id": pid, "version": version, "parent": parent,
           "at": at, "by": "mem_owner", "session_id": "sess_a", "checkpoint": {},
           "changes": changes, "summary": summary, "flags": [], "visibility": "team"}
    ledger.append_events_sync(project_service.ledger_path(str(root)), [row])


@needs_git
async def test_fork_without_version_store_uses_ledger_manifest(app, tmp_path):
    """只有账本、没有版本库 → fork 成功：按「账本里这一版的文件清单 + 当前工作区」构造派生项目。

    断言四件事：派生项目有文件（v0.2 才加的不带过去）、清单里有但现在没有的进 `missing[]`（不报错）、
    回包标 snapshot=ledger、原项目照常冻结。
    """
    on(app, "iteration", "project", "team")
    root, pid = make_fixture_project(app, tmp_path / "夹具项目")
    ledger_only_iteration(root, pid, it_id="it_0001", version="v0.1", parent=None,
                          files={"交付物/报告.md": "第一版\n", "底稿/明细.csv": "a,b\n1,2\n"},
                          summary="第一版：把底稿整理成交付物", at="2026-12-11T09:00:00+08:00")
    # 第二版：加了附录，并把底稿删掉（账本记 delete，磁盘上也没了）——fork 到 v0.1 时它就是 missing
    ledger_only_iteration(root, pid, it_id="it_0002", version="v0.2", parent="it_0001",
                          files={"交付物/附录.md": "附录\n"}, summary="第二版：补附录、底稿并入正文",
                          at="2026-12-11T10:00:00+08:00", deleted=["底稿/明细.csv"])
    assert not (root / "底稿/明细.csv").exists()

    out = await rpc(app).call("iterations.fork", {"project_id": pid, "target_it_id": "it_0001"})
    new_root = Path(out["root"])

    # 1) 回包：走的是账本清单那条路，缺失项如实交回（不报错、不假装搬全了）
    assert out["snapshot"] == "ledger" and out["target_commit"] == ""
    assert out["missing"] == ["底稿/明细.csv"]
    assert out["files"] == 1 and out["version"] == "v0.1-r1" and out["parent"] == "it_0001"
    assert out["project_id"] != pid and new_root.name == "夹具项目#fork-v0.1-1"

    # 2) 派生项目里真的有文件：清单里还在的搬过去了，v0.2 才加的附录不带过去
    assert (new_root / "交付物/报告.md").read_text(encoding="utf-8") == "第一版\n"
    assert not (new_root / "交付物/附录.md").exists()
    assert not (new_root / "底稿/明细.csv").exists()

    # 3) 派生线自己的账本 / 检查点 / 版本库都立起来了（后续 fork、compare 接得上）
    events, bad = ledger.read_events(project_service.ledger_path(str(new_root)))
    rows = ledger.fold(events)
    assert bad == [] and len(rows) == 1 and rows[0]["version"] == "v0.1-r1"
    assert rows[0]["parent"] == "it_0001" and "fork" in rows[0]["flags"]
    fork_vr = VersionedRoot(new_root)
    assert fork_vr.has_git() and fork_vr.versions(".", n=1), "派生线要有一版自己的基线提交"
    fork_vr.close()
    meta = json.loads((new_root / ".familiar/project.json").read_text(encoding="utf-8"))
    assert meta["forked_from"]["snapshot"] == "ledger" and meta["forked_from"]["missing"] == ["底稿/明细.csv"]

    # 4) 原项目照常冻结（冻结位落盘 + 投影），第二次 fork 仍是它的正当出口
    origin_meta = json.loads((root / ".familiar/project.json").read_text(encoding="utf-8"))
    assert origin_meta["frozen"] is True and origin_meta["forked_to"] == out["project_id"]
    again = await rpc(app).call("iterations.fork", {"project_id": pid, "target_it_id": "it_0001"})
    assert Path(again["root"]).name == "夹具项目#fork-v0.1-2"


@needs_git
async def test_fork_still_uses_version_store_when_present(app, tmp_path):
    """回归：版本库在、这一版有提交 → 仍按提交逐字节检出（snapshot=commit、missing 为空）。

    这是「保持现状」那一半：有库的项目不许被新路径带偏 —— 派生出来的是 v0.1 那份，不是当前工作区那份。
    """
    on(app, "iteration", "project", "team")
    root, pid = make_project(app, tmp_path / "底稿项目")
    v01_sha = record_iteration(root, pid, it_id="it_0001", version="v0.1", parent=None,
                               files={"交付物/报告.md": "第一版\n", "底稿/明细.csv": "a,b\n1,2\n"},
                               summary="第一版：把底稿整理成交付物", at="2026-12-11T09:00:00+08:00")
    record_iteration(root, pid, it_id="it_0002", version="v0.2", parent="it_0001",
                     files={"交付物/报告.md": "第二版\n"}, summary="第二版：改写结论",
                     at="2026-12-11T10:00:00+08:00")

    out = await rpc(app).call("iterations.fork", {"project_id": pid, "target_it_id": "it_0001"})
    new_root = Path(out["root"])
    assert out["snapshot"] == "commit" and out["target_commit"] == v01_sha
    assert out["missing"] == [] and out["files"] == 2
    assert (new_root / "交付物/报告.md").read_text(encoding="utf-8") == "第一版\n", "不许拿当前工作树冒充 v0.1"
    assert (new_root / "底稿/明细.csv").read_text(encoding="utf-8") == "a,b\n1,2\n"


@needs_git
async def test_compare_after_fork_without_store(app, tmp_path):
    """没有版本库的项目 fork 出来之后改一份文件 → iterations.compare 给出非空 changes 与 diff。

    两边各走一条路：原线（没有库）按账本清单读当前工作区，派生线（fork 建的库）按提交快照读 ——
    回包里的 `snapshot` 字段把这件事标出来，端上不会把「清单按现在取到的那份」当成逐字节快照。
    """
    on(app, "iteration", "project", "team")
    root, pid = make_fixture_project(app, tmp_path / "夹具项目")
    ledger_only_iteration(root, pid, it_id="it_0001", version="v0.1", parent=None,
                          files={"交付物/报告.md": "第一版\n结论：先看现金流。\n"},
                          summary="第一版：出报告", at="2026-12-11T09:00:00+08:00")

    forked = await rpc(app).call("iterations.fork", {"project_id": pid, "target_it_id": "it_0001"})
    fork_root, fork_pid = Path(forked["root"]), forked["project_id"]
    assert forked["snapshot"] == "ledger"

    # 派生线改一个文件并记一版（派生线自己有版本库，走的是正常迭代路径）。
    # 时间必须排在派生基线行**之后**：账本按 `at` 升序折叠，不然「最新一版」会是那条基线
    baseline_at = ledger.fold(ledger.read_events(project_service.ledger_path(str(fork_root)))[0])[0]["at"]
    record_iteration(fork_root, fork_pid, it_id="it_0002", version="v0.1-r1", parent="it_0001",
                     files={"交付物/报告.md": "第二版\n结论：现金流要再核一遍。\n"},
                     summary="派生线：把结论改成待核", at=later_than(baseline_at))

    out = await rpc(app).call("iterations.compare", {"base_project_id": pid, "fork_project_id": fork_pid})
    assert out["changes"], "改过一个文件，变更清单不许是空的"
    by_path = {c["path"]: c for c in out["changes"]}
    item = by_path["交付物/报告.md"]
    assert item["change"] == "modified" and item["binary"] is False
    assert item["diff"] and "-结论：先看现金流。" in item["diff"] and "+结论：现金流要再核一遍。" in item["diff"]
    assert out["summary"]["modified"] == 1
    # 两条路各走各的：原线没有库（ledger）、派生线有库（commit）
    assert out["base"]["snapshot"] == "ledger" and out["base"]["commit"] is None
    assert out["fork"]["snapshot"] == "commit" and out["fork"]["commit"]



# ---------------------------------------------------------------- sha 口径归一（B4）


def rewrite_input_sha(root: Path, it_id: str, rewrite) -> str:
    """把落盘检查点里第一个输入的 sha 换成另一种写法（Golden 夹具 / 评审侧写的是带前缀的那种）。

    返回归一前的裸 hexdigest，测试拿它自己比对，不借 fork 的实现。
    """
    ck = checkpoint_mod.load_checkpoint(root, it_id)
    bare = str(ck["inputs"][0]["sha"])
    ck["inputs"][0]["sha"] = rewrite(bare)
    ck["inputs"][0]["sha256"] = ck["inputs"][0]["sha"]
    path = checkpoint_mod.checkpoint_path(root, it_id)
    path.unlink()
    checkpoint_mod.save_checkpoint(root, it_id, ck)
    return bare


@needs_git
async def test_fork_prefill_treats_prefixed_sha_as_match(app, tmp_path):
    """同一份内容、检查点里写 `sha256:<hex>`（夹具/归档的写法）→ sha_status 必须是 match，不是「后来改过」。"""
    on(app, "iteration", "project", "team")
    root, pid = make_project(app, tmp_path / "底稿项目")
    record_iteration(root, pid, it_id="it_0001", version="v0.1", parent=None,
                     files={"底稿/明细.csv": "a,b\n1,2\n", "交付物/报告.md": "第一版\n"},
                     summary="第一版：把底稿整理成交付物", at="2026-12-11T09:00:00+08:00",
                     checkpoint_inputs=["底稿/明细.csv"])
    bare = rewrite_input_sha(root, "it_0001", lambda sha: "sha256:" + sha)

    out = await rpc(app).call("iterations.fork", {"project_id": pid, "target_it_id": "it_0001"})
    item = out["prefill"]["inputs"][0]
    assert item["sha_status"] == "match", "同一份内容不许因为写法不同被判成后来改过"
    assert out["prefill"]["drift"] == {"match": 1, "changed": 0, "missing": 0}
    # 回给前端的形状不变（RerunDialog 取前 8 位显示）：裸 hex，不带 `sha256:` 前缀
    assert item["sha"] == bare and item["current_sha"] == bare
    assert ":" not in item["sha"] and item["sha"] == item["sha"].lower()
    # 新线自己的检查点也记裸 hex（与 checkpoint.input_entry 同一种写法）
    ck_new = checkpoint_mod.load_checkpoint(Path(out["root"]), "it_0001")
    assert ck_new["inputs"][0]["sha"] == bare


@needs_git
async def test_fork_prefill_treats_sri_sha_as_match(app, tmp_path):
    """SRI 写法 `sha256-<base64>` 也要认：同一份内容 → match。"""
    on(app, "iteration", "project", "team")
    root, pid = make_project(app, tmp_path / "底稿项目")
    record_iteration(root, pid, it_id="it_0001", version="v0.1", parent=None,
                     files={"底稿/明细.csv": "a,b\n1,2\n"}, summary="第一版：整理底稿",
                     at="2026-12-11T09:00:00+08:00", checkpoint_inputs=["底稿/明细.csv"])
    bare = rewrite_input_sha(
        root, "it_0001",
        lambda sha: "sha256-" + base64.b64encode(bytes.fromhex(sha)).decode("ascii"))

    out = await rpc(app).call("iterations.fork", {"project_id": pid, "target_it_id": "it_0001"})
    item = out["prefill"]["inputs"][0]
    assert item["sha_status"] == "match"
    assert item["sha"] == bare and item["current_sha"] == bare


@needs_git
async def test_fork_prefill_unknown_sha_encoding_is_not_a_match(app, tmp_path):
    """认不出来的写法不许静默当成 match：没有可比的「同一份」→ missing（并照实记 present）。"""
    on(app, "iteration", "project", "team")
    root, pid = make_project(app, tmp_path / "底稿项目")
    record_iteration(root, pid, it_id="it_0001", version="v0.1", parent=None,
                     files={"底稿/明细.csv": "a,b\n1,2\n"}, summary="第一版：整理底稿",
                     at="2026-12-11T09:00:00+08:00", checkpoint_inputs=["底稿/明细.csv"])
    rewrite_input_sha(root, "it_0001", lambda sha: "md5:0123456789abcdef")

    out = await rpc(app).call("iterations.fork", {"project_id": pid, "target_it_id": "it_0001"})
    item = out["prefill"]["inputs"][0]
    assert item["sha_status"] == "missing", "认不出的写法不能当成「还是当时那份」"
    assert out["prefill"]["drift"] == {"match": 0, "changed": 0, "missing": 1}
    assert item["sha"] == "", "认不出的写法不回显成 raw 字符串"
    assert item["current_sha"], "文件现在还在：当前 sha 照实给"
    assert item["present"] is True, "写法认不出不影响「当时这份在不在」这个事实"
