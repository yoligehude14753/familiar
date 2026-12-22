# T-027：命令要等的时间超过工具时限时转后台，不被整体超时杀掉。落到 Mac 的命令转后台、进度、真停、断线补交见 test_mac_exec_bg.py（T-135）。
# 假 Mac 节点，不连真机。跑：uv run pytest tests/test_exec_background.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import asyncio

from pam.runtime import procs
from pam.tools import exec as exec_tools
from pam.base.tool_api import ToolContext

MAC = "mac-bg"


class SlowMac:
    """system.run 等 release 被 set 才回结果。"""

    def __init__(self, app):
        self.app, self.frames, self.release = app, [], asyncio.Event()
        app.nodes.register(MAC, "MacBook", "macos", [{"name": "system.run", "timeout_ms": 120_000}])
        app.nodes.attach(MAC, self.send)

    async def send(self, frame):
        self.frames.append(frame)
        if frame.get("type") != "invoke":
            return

        async def later():
            await self.release.wait()
            self.app.nodes.resolve(frame["id"], True, {"exit_code": 0, "stdout": "built ok\n", "stderr": ""})

        asyncio.ensure_future(later())


def test_foreground_wait_stops_before_tool_timeout(app):
    app.cfg.tool_timeout_s = 180
    assert app.procs.fg_wait(300_000) == 180 - procs.FG_MARGIN_S  # 要等 300s：到工具时限前转后台
    assert app.procs.fg_wait(5_000) == 5
    app.cfg.tool_timeout_s = 3
    assert app.procs.fg_wait(None) == 1.0  # 时限很短也至少等 1s


async def test_local_exec_longer_than_tool_timeout_goes_background(app):
    app.cfg.tool_timeout_s = procs.FG_MARGIN_S + 1  # 前台最多等 1s
    out = await app.procs.run("main", "sleep 2; echo done", ".", yield_ms=300_000)
    assert out["status"] == "running_in_background"
    await asyncio.wait_for(app.procs.items[out["proc_id"]]["task"], 10)
    assert app.procs.items[out["proc_id"]]["result"]["exit_code"] == 0


async def test_mac_command_in_background_rejects_stdin(app):
    mac = SlowMac(app)
    app.agent.recovery.handoff_ready = lambda sid: None
    out = await exec_tools.exec_run_any(app, ToolContext(session_id="main", depth=0, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"command": "make all", "device_id": MAC, "yield_ms": 0}, "shell")
    assert out["status"] == "running_in_background" and out["device_id"] == MAC
    assert "Mac" in (await app.procs.write_stdin("main", out["proc_id"], "y"))["error"]
    mac.release.set()
    await asyncio.wait_for(app.procs.items[out["proc_id"]]["task"], 5)


# ---------- 输出直接写文件（M10）：进程内存里不留缓冲，poll / log / 结果读文件尾，结果带 output_path ----------
import json  # noqa: E402
import os  # noqa: E402
import sys  # noqa: E402

import pytest  # noqa: E402

from pam.base import oscompat  # noqa: E402
from pam.store.db import now  # noqa: E402

POSIX = pytest.mark.skipif(sys.platform == "win32", reason="用 sh / head / tr")


@pytest.fixture
def plain_exec(monkeypatch):
    monkeypatch.setenv("PAM_EXEC_BWRAP", "0")
    monkeypatch.setenv("PAM_RESOURCE_LIMITS", "0")


@POSIX
async def test_big_background_output_lives_in_a_file_not_in_memory(app, plain_exec):
    app.cfg.tool_timeout_s = procs.FG_MARGIN_S + 1  # 前台最多等 1s
    size = 10 * 1024 * 1024
    out = await app.procs.run("main", f"head -c {size} /dev/zero | tr '\\0' 'a'; echo; echo THE-END; sleep 2", ".", yield_ms=300_000)
    assert out["status"] == "running_in_background" and out["output_path"].endswith(f"work/out/{out['proc_id']}.log")
    item = app.procs.items[out["proc_id"]]
    assert "buf" not in item and not any(isinstance(v, (bytearray, bytes)) and len(v) > 1000 for v in item.values())  # 进程内存里没有输出缓冲
    await asyncio.wait_for(item["task"], 20)
    path = out["output_path"]
    assert os.path.getsize(path) == size + 1 + len("THE-END\n")  # 10 MB 完整在文件里（没超 16 MB）
    r = item["result"]
    assert r["exit_code"] == 0 and r["output_path"] == path and r["truncated"] is True
    assert len(r["output"]) <= procs.OUT_TAIL and r["output"].endswith("THE-END\n")  # 结果里只有最后 12,000 字
    polled = app.procs.poll("main", out["proc_id"])
    assert polled["output_path"] == path and len(polled["output"]) <= procs.POLL_MAX and polled["output"].endswith("THE-END\n") and polled["dropped"] is True
    logged = app.procs.log("main", out["proc_id"], 3)
    assert logged["output"].endswith("THE-END") and logged["output_path"] == path
    assert "output_path" in json.loads(json.dumps(r)) and path in app.procs.handoff_text(item)  # 交回给模型的文字里带路径


@POSIX
async def test_foreground_output_leaves_no_file_unless_it_was_cut(app, plain_exec):
    out = await app.procs.run("main", "echo small", ".", yield_ms=30_000)
    assert out["exit_code"] == 0 and out["output"] == "small\n" and "output_path" not in out
    assert not list((app.cfg.data_dir / "work" / "out").glob("*.log"))  # 短输出全在结果里，文件不留
    big = await app.procs.run("main", "head -c 200000 /dev/zero | tr '\\0' 'b'", ".", yield_ms=30_000)
    assert big["truncated"] is True and len(big["output"]) == procs.OUT_TAIL and os.path.getsize(big["output_path"]) == 200000


def test_output_file_cuts_the_head_beyond_16_mb(tmp_path):
    assert procs.OUT_FILE_MAX == 16 * 1024 * 1024
    f = procs.OutFile(tmp_path / "p.log")
    chunk = b"0123456789abcdef" * 65536  # 1 MB
    for i in range(20):
        f.write(chunk)
        assert f.path.stat().st_size <= procs.OUT_FILE_MAX  # 任何时候不超过上限
    f.write("末尾标记\n".encode())
    assert f.total == 20 * len(chunk) + len("末尾标记\n".encode()) and f.head > 0
    assert f.path.stat().st_size == f.total - f.head
    assert f.read_tail(len("末尾标记\n".encode())).decode() == "末尾标记\n"
    text, lost = f.read_since(0)  # 从头读：头被截掉了，读到的是尾巴，并报「有没看到的」
    assert lost is True and text.endswith("末尾标记\n")
    text, lost = f.read_since(f.total - len("标记\n".encode()))  # 只差最后几字节：没丢
    assert lost is False and text == "标记\n"


def test_output_file_survives_a_reopen_and_tail_text_never_splits_a_char(tmp_path):
    f = procs.OutFile(tmp_path / "x" / "p.log").touch()
    f.write(("字" * 100).encode())
    f.close()
    g = procs.OutFile(tmp_path / "x" / "p.log")  # 重启后接着读
    assert g.total == 300 and g.tail_text(100) == "字" * 33 and g.tail_text(1000) == "字" * 100


@POSIX
async def test_restart_reads_the_old_background_output(app, plain_exec):
    proc_id = "proc_old1"
    old = procs.OutFile(app.procs.out_path(proc_id)).touch()
    old.write("上个进程留下的输出\n第二行\n".encode())
    old.close()
    with app.db.write() as c:
        c.execute("INSERT INTO bg_procs(proc_id,session_id,command,cwd,pid,status,started_at) VALUES(?,?,?,?,?,?,?)",
                  (proc_id, "main", "make all", ".", None, "running", now() - 60))
    app.procs.items.clear()
    assert app.procs.recover() == ["main"]
    item = app.procs.items[proc_id]
    assert (item["status"], item.get("reason_code")) == ("failed", "interrupted") and "buf" not in item and "上个进程留下的输出" in item["result"]["output"]
    polled = app.procs.poll("main", proc_id)
    assert "第二行" in polled["output"] and polled["output_path"] == str(app.procs.out_path(proc_id))
    assert app.procs.log("main", proc_id, 1)["output"] == "第二行"


async def test_mac_command_output_is_appended_to_the_same_file(app):
    mac = SlowMac(app)
    app.agent.recovery.handoff_ready = lambda sid: None
    out = await exec_tools.exec_run_any(app, ToolContext(session_id="main", depth=0, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"command": "make all", "device_id": MAC, "yield_ms": 0}, "shell")
    assert out["status"] == "running_in_background" and out["output_path"].endswith(f"{out['proc_id']}.log")
    inv = app.nodes._inv[next(f["id"] for f in mac.frames if f.get("type") == "invoke")]
    inv.add_output("step 1\n")
    inv.add_output("step 2\n")
    polled = app.procs.poll("main", out["proc_id"])
    assert polled["output"] == "step 1\nstep 2\n" and open(out["output_path"], encoding="utf-8").read() == "step 1\nstep 2\n"
    assert app.procs.running()[0]["last_line"] == "step 2"
    mac.release.set()
    await asyncio.wait_for(app.procs.items[out["proc_id"]]["task"], 5)
    assert oscompat.WINDOWS or "buf" not in app.procs.items[out["proc_id"]]


@POSIX
async def test_kill_stops_the_whole_group_politely(app, plain_exec):
    out = await app.procs.run("main", "trap 'echo got-term; exit 0' TERM; sleep 60 & wait", ".", yield_ms=300)
    assert out["status"] == "running_in_background"
    r = app.procs.kill("main", out["proc_id"])
    assert r["status"] == "stopping" and r["output_path"].endswith(".log")
    assert app.procs.items[out["proc_id"]]["status"] == "running"
    for _ in range(100):
        if not oscompat.running([out["pid"]]):
            break
        await asyncio.sleep(0.05)
    assert not oscompat.running([out["pid"], *oscompat.descendants([out["pid"]])])
