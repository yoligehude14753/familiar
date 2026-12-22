# T-162 工作区自动提交：版本库在工作区旁边（模型在工作区里跑 git 碰不到）、只提交本会话写的文件、命令只提交它跑的这段时间改过的、
# 提交在后台线程里做、没记上就告诉模型；超过 20 MB 和 tmp/ 不进版本库，建库不拦启动、空间不够就跳过，闲时每周 gc。
# 用法：cd core && uv run pytest tests/test_workspace_git.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import os
import shutil
import asyncio
import subprocess
import threading
import time

import pytest

from pam.store import workspace as wsmod
from pam.base.tool_api import ToolContext
from pam.store.workspace import BULK_BYTES, Workspace, _env
from pam.mem import memory_commit as mc

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="没有 git")


async def _tool(app, name, **a):
    return await app.tools.get(name, a).handler(app, ToolContext("main", audience="chat", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), a)


def _last_files(ws):
    return ws._git("-c", "core.quotePath=false", "show", "--name-only", "--format=", "HEAD").stdout.split()


def test_repo_lives_beside_workspace_and_git_inside_sees_nothing(app):
    assert app.ws.has_git() and app.ws.git_dir == app.ws.root.with_name(app.ws.root.name + ".git")
    assert not (app.ws.root / ".git").exists()
    r = subprocess.run(["git", "status"], cwd=app.ws.root, capture_output=True, text=True, env=_env())
    assert r.returncode != 0  # 模型在工作区里跑 git：不是仓库，Core 的版本记录动不了
    assert app.ws.log(5)


async def test_write_commits_only_that_file(app):
    app.ws.path("别的会话.md").write_text("还没写完")
    r = await _tool(app, "file.write", path="notes/a.md", content="本会话写的")
    assert "version_note" not in r
    app.ws.flush()
    assert _last_files(app.ws) == ["notes/a.md"]
    assert "别的会话.md" in app.ws._git("-c", "core.quotePath=false", "status", "--porcelain").stdout  # 别人的改动不被这次带走


def test_since_commits_only_files_changed_during_command(app):
    old = app.ws.path("早就改了.txt")
    old.write_text("x")
    t0 = time.time()
    os.utime(old, (t0 - 600, t0 - 600))
    app.ws.path("命令写的.txt").write_text("y")
    assert app.ws.commit("exec: t", since=t0).result() is None
    assert _last_files(app.ws) == ["命令写的.txt"]


async def test_commit_failure_is_told_to_model(app):
    (app.ws.git_dir / "index.lock").write_text("")
    r = await _tool(app, "file.write", path="b.md", content="写好了")
    assert app.ws.read("b.md").startswith("写好了")
    assert "没记进版本历史" in r["version_note"] and app.ws.last_error


def test_git_runs_off_the_calling_thread(app, monkeypatch):
    seen = []
    orig = app.ws._git
    monkeypatch.setattr(app.ws, "_git", lambda *a, **k: (seen.append(threading.current_thread().name), orig(*a, **k))[1])
    app.ws.path("c.md").write_text("c")
    app.ws.commit("t", paths=["c.md"]).result()
    assert seen and all(n.startswith("ws-git") for n in seen)


def test_old_repo_inside_workspace_is_moved_with_history(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    (root / "USER.md").write_text("旧")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True, env=_env())
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", "commit", "-q", "--allow-empty", "-m", "旧的一版"],
                   cwd=root, check=True, env=_env())
    ws = Workspace(root)
    ws.init()
    ws.flush()
    assert not (root / ".git").exists() and ws.has_git()
    assert any("旧的一版" in x for x in ws.log(10))


def _tracked(ws):
    return ws._git("-c", "core.quotePath=false", "ls-files").stdout.split()


def _big(p, n=BULK_BYTES + 1):
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "wb") as f:
        f.truncate(n)


async def test_big_file_stays_out_of_history(app):
    _big(app.ws.path("outputs/big.wav"))
    app.ws.path("outputs/small.txt").write_text("小")
    assert app.ws.commit("t", paths=["outputs/big.wav", "outputs/small.txt"]).result() is None
    assert "outputs/small.txt" in _tracked(app.ws) and "outputs/big.wav" not in _tracked(app.ws)
    assert "/outputs/big.wav" in (app.ws.git_dir / "info/exclude").read_text().splitlines() and app.ws.bulk("outputs/big.wav")
    _big(app.ws.path("outputs/later.bin"))  # 整个工作区提交（后台整理）同样不带
    assert app.ws.commit("all").result() is None and "outputs/later.bin" not in _tracked(app.ws)
    grow = app.ws.path("outputs/grow.bin")  # 记过的文件长到超过上限：从此不跟，旧版留在历史里
    grow.write_bytes(b"v1")
    app.ws.commit("v1", paths=["outputs/grow.bin"]).result()
    _big(grow)
    assert app.ws.commit("v2", paths=["outputs/grow.bin"]).result() is None
    assert "outputs/grow.bin" not in _tracked(app.ws)
    assert app.ws.show("HEAD~1", "outputs/grow.bin") == b"v1"


async def test_tmp_stays_out_of_history(app):
    r = await _tool(app, "file.write", path="tmp/scratch.txt", content="草稿")
    assert "version_note" not in r  # 被忽略的路径不算没记上
    app.ws.path("tmp/frames").mkdir(parents=True, exist_ok=True)
    app.ws.path("tmp/frames/1.png").write_bytes(b"png")
    assert app.ws.commit("all").result() is None
    assert not [x for x in _tracked(app.ws) if x.startswith("tmp/")]


def test_old_tracked_tmp_is_untracked_on_start(tmp_path):
    root = tmp_path / "ws"
    (root / "tmp").mkdir(parents=True)
    (root / "tmp" / "x.png").write_bytes(b"x")
    (root / "keep.md").write_text("k")
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", "init", "-q"], cwd=root, check=True, env=_env())
    subprocess.run([*git, "add", "-A"], cwd=root, check=True, env=_env())
    subprocess.run([*git, "commit", "-q", "-m", "旧版连 tmp 一起记"], cwd=root, check=True, env=_env())
    ws = Workspace(root)
    ws.init()
    ws.flush()
    assert "keep.md" in _tracked(ws) and "tmp/x.png" not in _tracked(ws)
    assert (root / "tmp" / "x.png").exists() and ws.show("HEAD~1", "tmp/x.png") == b"x"


def test_init_does_not_wait_for_repo(tmp_path, monkeypatch):
    root = tmp_path / "ws"
    gate = threading.Event()
    ws = Workspace(root)
    orig = ws._setup
    monkeypatch.setattr(ws, "_setup", lambda: (gate.wait(5), orig())[1])  # 第一次启动搬库 / 建库 / 首次提交很慢
    t0 = time.monotonic()
    ws.init()
    ws.write("IDENTITY.md", "名字：小缪", commit_msg="改名")  # 启动路径上带提交的写也不等
    assert time.monotonic() - t0 < 2 and (root / "USER.md").exists() and not ws.has_git()
    gate.set()
    ws.flush()
    assert ws.has_git() and "小缪" in ws.show("HEAD", "IDENTITY.md").decode()  # 建库时那一版已经带上


def test_low_disk_skips_first_commit_and_retries_later(tmp_path, monkeypatch):
    def full(path, need, reserve=None):
        raise wsmod.DiskLow(2 << 30, 1 << 27, path)

    root = tmp_path / "ws"
    monkeypatch.setattr(wsmod, "disk_ensure", full)
    ws = Workspace(root)
    ws.init()
    ws.flush()
    assert (root / "USER.md").exists() and not ws.has_git() and "空间不够" in ws.last_error
    assert ws.commit("t").result() is None  # 没有库时提交什么都不做，不报错
    monkeypatch.undo()
    ws.init()  # 下次启动空间够了再建
    ws.flush()
    assert ws.has_git() and ws.log(5)


def test_gc_weekly_in_idle_window_and_skips_when_disk_low(app, monkeypatch):
    from datetime import datetime

    from pam.store import db_maint

    seen = []
    orig = app.ws._git
    monkeypatch.setattr(app.ws, "_git", lambda *a, **k: (seen.append(a[0]), orig(*a, **k))[1])
    assert not db_maint.ws_gc(app, at=datetime(2026, 11, 12, 14, 0))
    app.ws.flush()
    assert "gc" not in seen
    assert db_maint.ws_gc(app, at=datetime(2026, 11, 12, 4, 0))
    app.ws.flush()
    assert seen.count("gc") == 1 and (app.ws.git_dir / "pam-gc-at").exists()
    assert app.ws.gc().result() is None and seen.count("gc") == 1  # 一周内不再做
    (app.ws.git_dir / "pam-gc-at").unlink()
    monkeypatch.setattr(wsmod, "disk_ensure", lambda path, need, reserve=None: (_ for _ in ()).throw(wsmod.DiskLow(need + (1 << 30), 1 << 27, path)))
    assert "空间不够" in app.ws.gc().result() and seen.count("gc") == 1


async def test_settle_inside_the_event_loop_returns_without_waiting_and_logs_failure(app, caplog):
    from concurrent.futures import Future

    fut: Future = Future()  # 还没做完的一版
    assert app.ws.settle(fut) is None  # 在事件循环线程里：不等，立刻回来
    fut.set_exception(RuntimeError("盘满了"))
    await asyncio.sleep(0)
    assert any("工作区记版本时出错" in r.getMessage() for r in caplog.records)


async def test_commit_wait_inside_the_event_loop_does_not_block_and_still_commits(app):
    app.ws.path("等一版.md").write_text("内容")
    assert app.ws.commit_wait("t: wait", paths=["等一版.md"]) is None  # 循环里不阻塞，记不记上由后台线程按序做
    app.ws.flush()
    assert _last_files(app.ws) == ["等一版.md"]


async def test_each_queued_write_is_recorded_with_its_own_content(app):
    gate = threading.Event()
    app.ws._submit(gate.wait, 5)  # 提交线程被占着：几次写都排在后面，轮到时盘上已是最后一次的内容
    app.ws.write("排队.md", "第一版\n", commit_msg="t: 第一版")
    app.ws.write("排队.md", "第二版\n", commit_msg="t: 第二版")
    app.ws.write("排队.md", "第三版\n", commit_msg="t: 第三版")
    gate.set()
    app.ws.flush()
    assert app.ws.log(3) and [line.split(" ", 2)[2] for line in app.ws.log(3)] == ["t: 第三版", "t: 第二版", "t: 第一版"]
    assert [app.ws.show(rev, "排队.md").decode() for rev in ("HEAD~2", "HEAD~1", "HEAD")] == ["第一版\n", "第二版\n", "第三版\n"]
    assert "排队.md" not in app.ws._git("-c", "core.quotePath=false", "status", "--porcelain").stdout


async def test_two_rewrites_of_one_memory_file_each_get_their_own_version(app):
    """同一个文件的两次改写各自一版、内容各是当时的（b7：整理记忆那一次的版本被前一版吞掉）。

    版本线程被占着时，两次改写都写完才轮到记版本：段外读盘记的那一版会把后一笔的内容记走、后一笔成了「没有改动」
    被丢（历史里只剩一版，说明和内容还错位）。修好后这一版在段内就按落下的字节交出去，与盘上后来变成什么样无关。"""
    rel = f"memory/{app.memory.today()}.md"
    gate = threading.Event()
    app.ws.flush()
    app.ws._submit(gate.wait, 5)  # 版本线程占住：两笔的版本都排在后面，轮到时盘上已是第二次改完的内容
    app.memory.append_diary(["- 第一笔"], "第一段")
    app.memory.append_diary(["- 第二笔"], "第二段")
    gate.set()
    app.ws.flush()
    revs = [h["commit"] for h in app.ws.history(rel)]
    assert len(revs) == 2, [h["message"] for h in app.ws.history(rel)]
    first, second = (app.ws.show(rev, rel).decode() for rev in (revs[1], revs[0]))  # 新的一版在前
    assert "第一笔" in first and "第二笔" not in first
    assert "第一笔" in second and "第二笔" in second
    assert [h["message"] for h in app.ws.history(rel)] == ["memory: diary 第二段", "memory: diary 第一段"]


async def test_queued_write_does_not_sweep_in_other_staged_changes(app):
    app.ws.path("别人暂存的.md").write_text("别人的")
    app.ws._git("add", "--", "别人暂存的.md")
    app.ws.write("我写的.md", "我的\n", commit_msg="t: 我写的")
    app.ws.flush()
    assert _last_files(app.ws) == ["我写的.md"]
    assert "A  别人暂存的.md" in app.ws._git("-c", "core.quotePath=false", "status", "--porcelain").stdout


def _plain_ws(tmp_path):
    ws = Workspace(tmp_path / "ws")
    ws.init()
    ws.flush()
    return ws


def test_commit_by_content_records_the_given_bytes_even_when_not_utf8(tmp_path):
    ws = _plain_ws(tmp_path)
    ws.path("原样.bin").write_bytes(b"later")  # 盘上已是后来的内容：记下的必须是交来的那份，不能转成文本再转回来
    assert ws.commit("t: bytes", paths=["原样.bin"], contents={"原样.bin": b"\xff\xfe\x00raw"}).result() is None
    assert ws.show("HEAD", "原样.bin") == b"\xff\xfe\x00raw"
    ws.close()


def test_write_into_a_folder_that_replaced_a_recorded_file_is_still_recorded(tmp_path):
    ws = _plain_ws(tmp_path)
    ws.write("笔记", "原来是文件\n", commit_msg="t: 文件")
    ws.path("笔记").unlink()  # 删了没记版本，版本库里「笔记」还是文件
    ws.write("笔记/一.md", "现在是目录\n", commit_msg="t: 目录")
    assert ws.last_error is None and ws.show("HEAD", "笔记/一.md") == "现在是目录\n".encode()
    assert ws._git("-c", "core.quotePath=false", "status", "--porcelain").stdout == ""
    ws.close()


def _dead_pid() -> int:
    finished = subprocess.Popen(["git", "--version"], stdout=subprocess.DEVNULL)
    finished.wait()
    return finished.pid


def _leftover(ws, name: str, age_s: float = 0.0):
    leftover = ws.git_dir / name
    leftover.write_text("")
    if age_s:
        stamp = time.time() - age_s
        os.utime(leftover, (stamp, stamp))
    return leftover


def test_leftover_scratch_index_of_a_dead_process_is_swept_on_start_and_does_not_block(tmp_path):
    ws = _plain_ws(tmp_path)
    ws.close()
    killed = _leftover(ws, f"pam-index-{_dead_pid()}-1-dead.lock")  # git 被强杀 / 断电后留下的锁
    restarted = Workspace(ws.root)
    restarted.init()
    restarted.flush()
    assert not killed.exists()
    restarted.write("照常.md", "内容\n", commit_msg="t: 照常")
    assert restarted.last_error is None and restarted.log(1)[0].endswith("t: 照常")
    restarted.close()


def test_sweep_only_removes_scratch_files_whose_owner_is_gone_or_that_are_stale(tmp_path):
    ws = _plain_ws(tmp_path)
    live_other_process = os.getppid()
    dead_owner = _leftover(ws, f"pam-index-{_dead_pid()}-1-a1b2c3d4")
    live_owner_in_use = _leftover(ws, f"pam-index-{live_other_process}-7-a1b2c3d4.lock")
    live_owner_but_stale = _leftover(ws, f"pam-index-{live_other_process}-7-deadbeef", age_s=wsmod.SCRATCH_STALE_S + 60)
    old_style_fresh = _leftover(ws, "pam-index-123456789.lock")  # 旧命名（只有线程号）：分不出属主，只按放了多久判
    old_style_stale = _leftover(ws, "pam-index-987654321", age_s=wsmod.SCRATCH_STALE_S + 60)
    removed = ws._sweep_scratch_files()
    assert sorted(removed) == sorted([dead_owner.name, live_owner_but_stale.name, old_style_stale.name])
    assert live_owner_in_use.exists() and old_style_fresh.exists()
    ws.close()


def test_two_processes_with_the_same_thread_id_do_not_remove_each_others_scratch_index(tmp_path, monkeypatch):
    first = _plain_ws(tmp_path)
    second = Workspace(first.root)
    second.init()
    second.flush()
    monkeypatch.setattr(wsmod, "_scratch_owner_tag", lambda: "4242-7")  # 两个进程撞上同一个进程号 + 线程号
    seen_scratch_after_other_commit: list[list[str]] = []
    original_git = first._git
    interleaved = threading.Event()

    def first_git_pausing_before_write_tree(*args, **kwargs):
        if args[0] == "write-tree" and not interleaved.is_set():
            interleaved.set()  # 第一个已经拼好临时索引、还没写树：第二个这时完整地记一版
            second.write("second.md", "第二个进程\n", commit_msg="t: second")
            second.flush()
            seen_scratch_after_other_commit.append(sorted(p.name for p in first.git_dir.glob("pam-index-*")))
        return original_git(*args, **kwargs)

    monkeypatch.setattr(first, "_git", first_git_pausing_before_write_tree)
    first.write("first.md", "第一个进程\n", commit_msg="t: first")
    first.flush()
    assert interleaved.is_set() and len(seen_scratch_after_other_commit[0]) == 1  # 第二个只删了它自己那一份
    assert first.last_error is None and second.last_error is None
    assert first.show("HEAD", "first.md") == "第一个进程\n".encode() and first.show("HEAD", "second.md") == "第二个进程\n".encode()
    assert _last_files(first) == ["first.md"]  # 在第二个的提交上重拼：这一版只带自己的文件，不混进对方的条目
    assert first._git("-c", "core.quotePath=false", "show", "--name-only", "--format=", "HEAD~1").stdout.split() == ["second.md"]
    assert not list(first.git_dir.glob("pam-index-*"))
    first.close()
    second.close()


def _tree_mode(ws, rel: str) -> str:
    return ws._git("-c", "core.quotePath=false", "ls-tree", "HEAD", "--", rel).stdout.split(" ", 1)[0]


@pytest.mark.skipif(os.name == "nt", reason="Windows 上没有可执行位")
def test_executable_script_keeps_its_mode_through_content_commit(tmp_path):
    ws = _plain_ws(tmp_path)
    script = ws.path("run.sh")
    script.write_text("echo 1\n")
    script.chmod(0o755)
    assert ws.commit("t: 加脚本", paths=["run.sh"]).result() is None and _tree_mode(ws, "run.sh") == "100755"
    ws.write("run.sh", "echo 2\n", commit_msg="t: 改脚本")
    assert ws.last_error is None and _tree_mode(ws, "run.sh") == "100755" and os.access(script, os.X_OK)
    assert ws.show("HEAD", "run.sh") == b"echo 2\n"
    assert ws._git("status", "--porcelain").stdout == ""
    fresh = ws.path("new.sh")  # 版本库里还没有、盘上已可执行：按盘上的记
    fresh.write_text("echo 0\n")
    fresh.chmod(0o755)
    ws.write("new.sh", "echo 3\n", commit_msg="t: 新脚本")
    assert _tree_mode(ws, "new.sh") == "100755"
    script.chmod(0o644)  # 去掉可执行位再写：同 git add，跟着盘上变
    ws.write("run.sh", "echo 4\n", commit_msg="t: 不再可执行")
    assert _tree_mode(ws, "run.sh") == "100644"
    ws.close()


@pytest.mark.skipif(os.name == "nt", reason="Windows 上建符号链接要权限")
def test_symlink_stays_a_symlink_when_writing_through_it(tmp_path):
    ws = _plain_ws(tmp_path)
    os.symlink("USER.md", ws.root / "link.md")
    assert ws.commit("t: 链接", paths=["link.md"]).result() is None and _tree_mode(ws, "link.md") == "120000"
    ws.write("link.md", "经链接写\n", commit_msg="t: 经链接写")
    assert ws.last_error is None and (ws.root / "link.md").is_symlink()
    assert _tree_mode(ws, "link.md") == "120000" and ws.show("HEAD", "link.md") == b"USER.md"
    assert ws.show("HEAD", "USER.md") == "经链接写\n".encode()
    ws.close()


def _builder(ws, ignore_case=False, trust_file_mode=True):
    return wsmod.ContentCommit(ws.git_dir, ws._git, ignore_case=ignore_case, trust_file_mode=trust_file_mode)


def test_content_commit_inherits_recorded_mode_when_disk_mode_is_not_trusted(tmp_path):
    ws = _plain_ws(tmp_path)
    blob = ws._git("hash-object", "-w", "--stdin", input=b"#!/bin/sh\n").stdout.strip()
    ws._git("update-index", "--add", "--cacheinfo", f"100755,{blob},tools/run.sh")
    ws._git("commit", "-q", "-m", "t: 可执行")
    builder = _builder(ws, trust_file_mode=False)
    _canonical, existing = builder.existing(builder.head(), "tools/run.sh")
    assert builder.choose_mode(existing, executable_on_disk=False) == "100755"  # core.fileMode=false：盘上的权限位不可信，沿用原来的
    assert builder.choose_mode(None, executable_on_disk=True) == "100644"
    assert _builder(ws).choose_mode(existing, executable_on_disk=False) == "100644"
    ws.close()


def test_content_commit_keeps_recorded_case_on_case_insensitive_repo(tmp_path):
    ws = _plain_ws(tmp_path)
    blob = ws._git("hash-object", "-w", "--stdin", input=b"x").stdout.strip()
    ws._git("update-index", "--add", "--cacheinfo", f"100644,{blob},Notes/Plan.md")
    ws._git("commit", "-q", "-m", "t: 大小写")
    head = _builder(ws).head()
    assert _builder(ws, ignore_case=True).existing(head, "notes/plan.md")[0] == "Notes/Plan.md"
    assert _builder(ws, ignore_case=False).existing(head, "notes/plan.md") == ("notes/plan.md", None)
    ws.close()


def test_content_commit_hands_paths_inside_a_submodule_back_to_the_disk_path(tmp_path):
    ws = _plain_ws(tmp_path)
    head = _builder(ws).head()
    ws._git("update-index", "--add", "--cacheinfo", f"160000,{head},vendor/lib")
    ws._git("commit", "-q", "-m", "t: 子模块")
    builder = _builder(ws)
    with pytest.raises(wsmod.UseDiskPath):
        builder.existing(builder.head(), "vendor/lib/README.md")
    ws.close()


def test_main_index_alignment_failure_is_reported_and_healed_before_next_commit(tmp_path, monkeypatch, caplog):
    ws = _plain_ws(tmp_path)
    ws.write("对齐.md", "第一版\n", commit_msg="t: 第一版")
    original_git = ws._git
    failures_left = [1]

    def git_with_busy_main_index(*args, **kwargs):
        if "--index-info" in args and kwargs.get("env") is None and failures_left[0]:
            failures_left[0] -= 1  # 只让主索引那一步失败一次（临时索引带 env）
            return subprocess.CompletedProcess(args, 128, "", "fatal: Unable to create 'index.lock': File exists.")
        return original_git(*args, **kwargs)

    monkeypatch.setattr(ws, "_git", git_with_busy_main_index)
    ws.write("对齐.md", "第二版\n", commit_msg="t: 第二版")
    assert ws.show("HEAD", "对齐.md") == "第二版\n".encode()  # 这一版照样记上
    assert ws.last_error and ws.last_error.startswith(wsmod.INDEX_DRIFT_PREFIX) and "index.lock" in ws.last_error
    assert any("主索引没跟上" in record.getMessage() for record in caplog.records)
    assert "对齐.md" in ws._git("-c", "core.quotePath=false", "status", "--porcelain").stdout
    ws.write("别的.md", "x\n", commit_msg="t: 下一版")
    assert ws.last_error is None and ws._git("-c", "core.quotePath=false", "status", "--porcelain").stdout == ""
    ws.close()


def test_settle_outside_the_loop_waits_for_the_result(app):
    app.ws.path("线程里.md").write_text("内容")
    assert app.ws.commit_wait("t: sync", paths=["线程里.md"]) is None
    assert _last_files(app.ws) == ["线程里.md"]


def test_slow_git_times_out_instead_of_hanging(tmp_path, monkeypatch):
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "git").write_text("#!/bin/sh\nsleep 30\n")
    (fake / "git").chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setattr(wsmod, "GIT_TIMEOUT_S", 0.5)
    ws = Workspace(tmp_path / "ws")
    ws.root.mkdir()
    ws.git_dir.mkdir()
    t0 = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        ws._git("status", check=False)
    assert time.monotonic() - t0 < 10
    assert ws._commit("slow", None, None)  # 提交路径把超时当错误交回，不是挂住

def _hold_version_thread(app):
    """把版本线程占住：下几笔的版本都排在后面，轮到时盘上早已是最后的样子（读盘记的版本就会记错内容）。"""
    gate = threading.Event()
    app.ws.flush()
    app.ws._submit(gate.wait, 5)
    return gate


async def test_each_batched_rewrite_gets_its_own_version_with_its_own_bytes(app):
    """一次操作改好几个文件凑成一版（遗忘 / 复盘 / 人物页一批都这么记），之后段外再改同一批文件是另一版：
    两版的说明和内容一一对应。修复前这一版是在段外让版本线程读盘记的，排队期间后一笔已落盘，前一版把后一笔的内容一起记走、
    后一笔成了「没有改动」被丢——历史里少一版，说明和内容还错位。"""
    one, two, gone = "memory/一.md", "memory/二.md", "memory/要走.md"
    mc.commit(app, mc.Change(why="seed", files=[mc.FileIntent(gone, after="这一页要被删\n")], msg="memory: 先有这一页"))
    gate = _hold_version_thread(app)
    with mc.batch(app) as ver:  # 多文件合并提交：两个文件一起改，另一个整页删掉
        mc.commit(app, mc.Change(why="first", files=[mc.FileIntent(one, after="一之一\n")]))
        mc.commit(app, mc.Change(why="first", files=[mc.FileIntent(two, after="二之一\n同时删掉那一页\n")]))
        mc.commit(app, mc.Change(why="first", files=[mc.FileIntent(gone, remove=True, expect_hash=mc.text_hash("这一页要被删\n"))]))
        ver.record("memory: 第一笔（两改一删）")
    second = mc.commit(app, mc.Change(why="second", files=[mc.FileIntent(one, after="一之二\n")], msg="memory: 第二笔"))
    assert second.ok and second.version is not None  # 段内就按字节交出去了，不是段外读盘
    gate.set()
    app.ws.flush()

    assert [h["message"] for h in app.ws.history(one)] == ["memory: 第二笔", "memory: 第一笔（两改一删）"]
    second_rev, first_rev = (h["commit"] for h in app.ws.history(one))  # 新的一版在前
    assert app.ws.show(first_rev, one).decode() == "一之一\n"  # 第二笔的内容不在第一版里
    assert app.ws.show(second_rev, one).decode() == "一之二\n"
    assert [h["message"] for h in app.ws.history(two)] == ["memory: 第一笔（两改一删）"]
    assert app.ws.show(app.ws.history(two)[0]["commit"], two).decode() == "二之一\n同时删掉那一页\n"
    # 同一笔里的删除和它就一起提交：这一版里那页不存在（不是空内容），前一版里还是原文
    assert [h["message"] for h in app.ws.history(gone)] == ["memory: 第一笔（两改一删）", "memory: 先有这一页"]
    assert app.ws.show(app.ws.history(gone)[0]["commit"], gone) is None
    assert app.ws.show(app.ws.history(gone)[1]["commit"], gone).decode() == "这一页要被删\n"


async def test_deleting_a_page_is_its_own_version_and_rollback_to_the_previous_version_has_it(app):
    """整页删掉是独立的一版（tree 里没有这一条），而且按交来的删除名单记、不回头读盘：
    版本线程被占住时有人又把同名文件写了回来，这一版仍然是「删掉」——回退到删除前那一版拿到的是删除前的原文。"""
    rel = "memory/people/某人.md"
    text = "## 近况\n\n- 一起吃了饭\n"
    before = mc.commit(app, mc.Change(why="write page", files=[mc.FileIntent(rel, after=text)], msg="relationships: 1 pages"))
    assert before.ok and before.version is not None
    gate = _hold_version_thread(app)
    drop = mc.commit(app, mc.Change(why="forget page 某人", files=[mc.FileIntent(rel, remove=True, expect_hash=mc.text_hash(text))],
                                    msg="relationships: forget"))
    assert drop.ok and drop.applied and drop.removed == (rel,)  # 段内记下了删的是这一页
    app.ws.path(rel).write_text("后来又有人写了同名的一页\n", encoding="utf-8")  # 盘上又有内容：这一版仍必须是「删掉」
    gate.set()
    app.ws.flush()

    msgs = [h["message"] for h in app.ws.history(rel)]
    assert msgs == ["relationships: forget", "relationships: 1 pages"]
    deleted, kept = (h["commit"] for h in app.ws.history(rel))
    assert app.ws.show(deleted, rel) is None  # 删除那一版：这页不存在
    assert app.ws.show(kept, rel).decode() == text  # 回退到这一版就是删除前的原文


async def test_portrait_clear_records_the_deletion_as_one_version(app):
    """真实路径：画像 clear 把正文和引用 sidecar 一起删，版本里这一笔就是「这两页没有了」（修复前拼不进按内容提交）。"""
    from pam.mem.memory_portrait import REL as PORTRAIT, REL_REFS as REFS

    app.ws.write(PORTRAIT, "## 我了解的你\n\n- 喜欢美式\n", commit_msg="memory: portrait")
    app.ws.write(REFS, '{"refs": []}\n', commit_msg="memory: portrait refs")
    app.ws.flush()
    app.portrait.clear()
    app.ws.flush()
    for rel in (PORTRAIT, REFS):
        assert [h["message"] for h in app.ws.history(rel)][0] == "memory: drop portrait", app.ws.history(rel)
        assert app.ws.show(app.ws.history(rel)[0]["commit"], rel) is None  # 这一版里删掉了
        assert not app.ws.path(rel).exists()  # 工作区里也真的删了（不写成空内容）
