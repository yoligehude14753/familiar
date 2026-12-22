# 云端浏览器文件选择框（cloud-desktop-gap §2.3）：原生对话框一律拦下；用户接管时卡片带 file_chooser，
# browser_task.set_files 把用户上传的附件填进网页；agent 控制时、交还后选择框作废。真实 headless Chromium。
import asyncio

import pytest

from pam.browser import get_manager
from pam.browser.lease import LeaseError
from pam.browser.runtime import BrowserRuntime
from pam.store.db import now
from browser_env import skip_unless_live_display

PAGE = """<!doctype html><html><body>
<input id="one" type="file" accept=".txt,image/*">
<input id="many" type="file" multiple>
</body></html>"""


@pytest.fixture
async def mgr(app):
    m = get_manager(app)
    m.runtime_factory = BrowserRuntime.start
    yield m
    for tid in list(m.entries):
        await m.end_and_release(tid)
    await m.shutdown()


def upload(app, fid: str, name: str, body: bytes) -> str:
    rel = f"uploads/2026-11-06/{fid}-{name}"
    p = app.ws.path(rel)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(body)
    with app.db.write() as c:
        c.execute("INSERT INTO uploads(file_id,session_id,name,mime,size,path,created_at) VALUES(?,?,?,?,?,?,?)",
                  (fid, None, name, "text/plain", len(body), rel, now()))
    return fid


async def wait_chooser(e, want=True):
    for _ in range(100):
        if bool(e.file_chooser) == want:
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"file_chooser 没变成 {want}")


async def open_page(mgr):
    skip_unless_live_display()  # lease_new 要真起浏览器：虚拟显示栈不全的机器（Linux 缺 x11vnc）在这里按环境跳过
    rec = await mgr.lease_new()
    tid = rec["browser_task_id"]
    e = mgr.entries[tid]
    await e.runtime.page(None).set_content(PAGE)
    return tid, e


async def test_takeover_upload_fills_page(app, mgr):
    tid, e = await open_page(mgr)
    snap = await mgr.takeover(tid)
    p = e.runtime.page(None)
    await p.click("#one")
    await wait_chooser(e)
    rec = mgr.record(e)
    assert rec["file_chooser"] == {"multiple": False, "accept": ".txt,image/*"}
    assert any(t["file_chooser"] for t in mgr.context()["tasks"])

    a, b = upload(app, "upl_aaaaaaaaaaaa", "a.txt", b"hello"), upload(app, "upl_bbbbbbbbbbbb", "b.txt", b"x")
    with pytest.raises(LeaseError) as ei:
        await mgr.set_files(tid, [a, b])
    assert ei.value.code == "single_file"
    with pytest.raises(LeaseError) as ei:
        await mgr.set_files(tid, ["upl_nope00000000"])
    assert ei.value.code == "not_found"

    out = await mgr.set_files(tid, [a])
    assert out["outcome"] == "uploaded" and out["count"] == 1 and out["task"]["file_chooser"] is None
    got = await p.evaluate("async () => { const f = document.getElementById('one').files[0]; return [f.name, await f.text()] }")
    assert got == ["a.txt", "hello"]  # 网页收到原文件名，不带 file_id 前缀

    await p.click("#many")  # 多选框：两个都收
    await wait_chooser(e)
    assert mgr.record(e)["file_chooser"]["multiple"] is True
    assert (await mgr.set_files(tid, [a, b]))["count"] == 2
    assert await p.evaluate("document.getElementById('many').files.length") == 2

    await p.click("#one")  # 取消：清掉等待，网页不变
    await wait_chooser(e)
    assert (await mgr.set_files(tid, []))["outcome"] == "cancelled"
    with pytest.raises(LeaseError) as ei:
        await mgr.set_files(tid, [a])
    assert ei.value.code == "no_file_chooser"

    await p.click("#one")  # 交还 agent：等待的选择框作废
    await wait_chooser(e)
    await mgr.release(tid, snap["lease"]["takeover_id"])
    assert e.file_chooser is None and e.runtime.file_chooser is None and mgr.record(e)["file_chooser"] is None
    with pytest.raises(LeaseError) as ei:
        await mgr.set_files(tid, [a])
    assert ei.value.code == "invalid_state"


async def test_agent_control_chooser_dropped(app, mgr):
    """agent 控制时弹出的选择框不通知客户端、直接丢弃；agent 传文件仍走 files(upload)。"""
    tid, e = await open_page(mgr)
    p = e.runtime.page(None)
    await p.click("#one")
    await asyncio.sleep(0.3)
    assert e.file_chooser is None and e.runtime.file_chooser is None and mgr.record(e)["file_chooser"] is None
    with pytest.raises(LeaseError) as ei:
        await mgr.set_files(tid, [])
    assert ei.value.code == "invalid_state"


async def test_set_files_rpc(app, mgr):
    from types import SimpleNamespace

    from pam.browser.rpc import routes as browser_routes
    from rpc_util import fns
    from pam.base.rpc_base import RpcError

    call = fns(browser_routes(app))["browser_task.set_files"]
    tid, e = await open_page(mgr)
    with pytest.raises(RpcError) as ei:
        await call({"browser_task_id": tid, "file_ids": "upl_x"}, None)
    assert ei.value.code == "bad_request"
    with pytest.raises(RpcError) as ei:
        await call({"browser_task_id": tid, "file_ids": []}, None)
    assert ei.value.code == "invalid_state"
