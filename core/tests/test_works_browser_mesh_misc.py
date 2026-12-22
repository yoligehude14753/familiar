# 缺口补扫 G4（works / browser / mesh）：隧道排除名单按本机网关眼里的路径判、开标签页只认 http(s)、
# 沙箱工作目录必须是自己的、浏览器回收循环一个窗口出错不停、工作流出卡失败不留 queued 孤儿。
# 跑：PYTHONPATH=src:../diary/src uv run pytest tests/test_works_browser_mesh_misc.py
from __future__ import annotations

import asyncio
import json
import os
import struct
from pathlib import Path
from types import SimpleNamespace

import pytest

from pam.browser import runtime as rtm
from pam.browser.runtime import ActionRefused, BrowserRuntime, web_url
from pam.mesh import tunnel
from test_browser_own_fields import _entry, mgr  # noqa: F401  mgr 是 fixture
from test_workflows import ON, SCRIPT, ctx


# ---------- 隧道：排除名单按路径规整后判 ----------
class _Ch:
    def __init__(self):
        self.frames: list[tuple[int, int, bytes]] = []

    async def send_stream(self, frame: bytes) -> None:
        sid, kind = struct.unpack(">IB", frame[:5])
        self.frames.append((sid, kind, frame[5:]))


def _tunnel():
    cfg = SimpleNamespace(internet_port=1, internet_url="", gw_port=1)  # 端口 1 没人听：真发出去只会连接失败（internal_error）
    return tunnel.Tunnel(SimpleNamespace(app=SimpleNamespace(cfg=cfg)), _Ch(), False)


async def _code(path: str) -> str:
    t = _tunnel()
    await t.feed(struct.pack(">IB", 1, tunnel.REQ) + json.dumps({"method": "GET", "path": path, "headers": []}).encode())
    task = t.streams[1].task if 1 in t.streams else None
    if task is not None:
        await asyncio.wait({task}, timeout=5)
    res = [json.loads(p) for sid, k, p in t.ch.frames if k == tunnel.RESET]
    return res[0]["code"] if res else ""


@pytest.mark.parametrize("path", ["/v1/x/../auth/login", "/v1/./auth/login", "/v1/%61uth/login", "/v1/files/../ws", "/v1/%68ealth", "/v1/browser/%77ebsockify"])
async def test_tunnel_denies_paths_that_normalise_into_the_deny_list(path):
    assert await _code(path) == "refused_stream"


@pytest.mark.parametrize("path", ["/v1/files/%E4%B8%AD%E6%96%87.txt", "/v1/files/a/../b?x=1", "/v1/artifacts/abc/file"])
async def test_tunnel_still_forwards_ordinary_and_encoded_paths(path):
    assert await _code(path) == "internal_error"  # 没被排除名单拦下，走到了转发（本机端口 1 连不上）


def test_route_of_is_what_the_gateway_sees():
    assert tunnel.route_of("/v1/a/../auth/x?q=1") == "/v1/auth/x"
    assert tunnel.route_of("/v1/%E4%B8%AD") == "/v1/中"


# ---------- 开标签页只认 http(s) ----------
@pytest.mark.parametrize("url", ["file:///etc/passwd", "chrome://settings", "javascript:alert(1)", "data:text/html,x", ""])
def test_web_url_refuses_non_http(url):
    with pytest.raises(ActionRefused) as e:
        web_url(url)
    assert e.value.reason == "bad_url"


def test_web_url_resolves_relative_links_and_keeps_http():
    assert web_url("/list?p=2", "https://shop.example/a/b") == "https://shop.example/list?p=2"
    assert web_url("https://a.example/x") == "https://a.example/x"
    with pytest.raises(ActionRefused):
        web_url("file:///etc/passwd", "https://shop.example/")  # 有 base 也不能借相对规整躲过去


class _Page:
    url = "https://shop.example/a/b"

    def is_closed(self):
        return False


async def _rt(tmp_path):
    rt = BrowserRuntime("t", tmp_path)
    rt.tabs, rt.active = {"t1": _Page()}, "t1"
    opened: list[str | None] = []

    async def new_tab(url=None):
        opened.append(url)
        return "t2"

    async def tab_list():
        return []

    async def view(tab=None, **kw):
        return {}

    rt._new_tab, rt.tab_list, rt.view = new_tab, tab_list, view
    return rt, opened


async def test_tabs_open_refuses_file_url_and_does_not_open(tmp_path):
    rt, opened = await _rt(tmp_path)
    with pytest.raises(ActionRefused):
        await rt.tabs_op({"kind": "open", "url": "file:///Users/x/.pam/keys/noise.key"})
    assert opened == []


async def test_tabs_open_http_and_relative_link_still_work(tmp_path):
    rt, opened = await _rt(tmp_path)
    await rt.tabs_op({"kind": "open", "url": "https://a.example/"})

    class Loc:
        async def get_attribute(self, name):
            return "/detail?id=3"

    rt._loc = lambda page, ref: Loc()
    await rt.tabs_op({"kind": "open", "ref": "e5"})
    assert opened == ["https://a.example/", "https://shop.example/detail?id=3"]


# ---------- bwrap 工作目录必须是自己的 ----------
@pytest.mark.skipif(not hasattr(os, "getuid"), reason="uid 只在 POSIX")
def test_bwrap_dir_rejects_symlink_and_foreign_owner(tmp_path, monkeypatch):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    monkeypatch.setenv("PAM_BWRAP_DIR", str(link))
    with pytest.raises(RuntimeError, match="不是当前用户自己的目录"):
        rtm._bwrap_dir()
    monkeypatch.setenv("PAM_BWRAP_DIR", str(real))
    monkeypatch.setattr(os, "getuid", lambda: os.lstat(real).st_uid + 1)
    with pytest.raises(RuntimeError, match="不是当前用户自己的目录"):
        rtm._bwrap_dir()


@pytest.mark.skipif(not hasattr(os, "getuid"), reason="uid 只在 POSIX")
def test_bwrap_dir_own_dir_is_accepted_and_tightened(tmp_path, monkeypatch):
    d = tmp_path / "mine"
    d.mkdir(mode=0o755)
    d.chmod(0o755)
    monkeypatch.setenv("PAM_BWRAP_DIR", str(d))
    assert rtm._bwrap_dir() == d
    assert (d.stat().st_mode & 0o777) == 0o700


# ---------- 回收循环：一个窗口出错不停 ----------
async def test_reap_continues_after_one_window_fails(mgr):  # noqa: F811
    a, b = _entry(mgr), _entry(mgr)
    closed: list[str] = []
    for e in (a, b):
        e.task.idle_expired = lambda: True
        e.task.close = lambda: None

    async def close_runtime(e):
        if e is a:
            raise RuntimeError("关不掉")
        closed.append(e.task.task_id)

    mgr.close_runtime = close_runtime
    await mgr.reap_once()  # 不抛
    assert closed == [b.task.task_id]


async def test_reap_still_closes_idle_windows_when_nothing_fails(mgr):  # noqa: F811
    a = _entry(mgr)
    a.task.idle_expired = lambda: True
    a.task.close = lambda: None
    closed: list[str] = []

    async def close_runtime(e):
        closed.append(e.task.task_id)

    mgr.close_runtime = close_runtime
    await mgr.reap_once()
    assert closed == [a.task.task_id]


# ---------- 工作流：出卡失败不留 queued 孤儿 ----------
@ON
async def test_workflow_start_failure_does_not_leave_queued_orphan(app, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("出卡失败")

    monkeypatch.setattr(app.sentinel, "prepare_request", boom)  # 出卡入口（一次批准只属于一个请求后改名）
    with pytest.raises(RuntimeError):
        await app.workflows.start("main", script=SCRIPT, ctx=ctx(app))
    rows = app.db.all("SELECT status, error FROM wf_runs")
    assert [r["status"] for r in rows] == ["failed"] and "出卡失败" in rows[0]["error"]
    assert not app.db.all("SELECT 1 FROM wf_runs WHERE status IN ('queued','running','paused')")


@ON
async def test_workflow_start_normal_still_queues_with_card(app):
    r = await app.workflows.start("main", script=SCRIPT, ctx=ctx(app))
    assert r["status"] == "queued" and r.get("approval_id")
    app.workflows.stop(r["run_id"])


# C10-14：本机命令行入口也不走隧道——不能只靠入口自己的来源判断
@pytest.mark.parametrize("path", ["/v1/local/cli", "/v1/%6cocal/cli"])
async def test_tunnel_denies_local_only_entries(path):
    assert await _code(path) == "refused_stream"
