# 云浏览器接管时的剪贴板和文字输入：device_clipboard_supported 按运行时能力返回；paste / copy / input_text 只在用户控制中可用、
# 校验 takeover_id 和长度；RPC 方法表注册；有 Xvfb + tkinter 时实测 X 剪贴板读写中文和生僻字（没有就跳过）。
import asyncio
import os
import shutil
import sys

import pytest

from pam.browser import get_manager
from pam.browser.lease import LeaseError
from pam.browser.manager import CLIPBOARD_MAX_CHARS
from test_browser import FakeRuntime


class ClipRuntime(FakeRuntime):
    clipboard_capable = True

    def __init__(self, *a):
        super().__init__(*a)
        self.clip, self.inserted = "", []

    async def clipboard_write(self, text):
        self.clip = text

    async def clipboard_read(self):
        return self.clip

    async def insert_text(self, text):
        self.inserted.append(text)


@pytest.fixture
async def mgr(app):
    m = get_manager(app)
    m.runtime_factory = ClipRuntime.start
    yield m
    await m.shutdown()


async def test_supported_flag_follows_runtime(app, mgr):
    r = await mgr.lease_new()
    assert mgr.get(r["browser_task_id"])["device_clipboard_supported"] is True
    mgr.runtime_factory = FakeRuntime.start  # 没有剪贴板能力的运行时（headless / 手机）
    r2 = await mgr.lease_new()
    assert mgr.get(r2["browser_task_id"])["device_clipboard_supported"] is False
    e = mgr.entries[r["browser_task_id"]]
    await mgr.close_runtime(e)
    assert e.task.session_snapshot()["device_clipboard_supported"] is False


async def test_paste_copy_input_need_user_control(app, mgr):
    tid = (await mgr.lease_new())["browser_task_id"]
    for call in (lambda: mgr.clipboard_paste(tid, "x"), lambda: mgr.clipboard_copy(tid), lambda: mgr.input_text(tid, "中")):
        with pytest.raises(LeaseError) as ei:
            await call()
        assert ei.value.code == "invalid_state"
    s = await mgr.takeover(tid)
    to = s["lease"]["takeover_id"]
    with pytest.raises(LeaseError) as ei:
        await mgr.clipboard_paste(tid, "x", "to_wrong")
    assert ei.value.code == "browser_control_conflict"
    rt = mgr.entries[tid].runtime
    text = "验证码 482913 · 张三丰 · 𠮷野家 · Café"
    assert (await mgr.clipboard_paste(tid, text, to)) == {"ok": True, "chars": len(text), "inserted": True}
    assert rt.clip == text and rt.inserted == [text]
    await mgr.clipboard_paste(tid, "只写剪贴板", to, insert=False)
    assert rt.clip == "只写剪贴板" and rt.inserted == [text]
    assert (await mgr.clipboard_copy(tid, to))["text"] == "只写剪贴板"
    long = "我们在云电脑里登录账号时需要输入中文" * 6
    await mgr.input_text(tid, long, to)
    assert rt.inserted[-1] == long
    with pytest.raises(LeaseError) as ei:
        await mgr.input_text(tid, "字" * (CLIPBOARD_MAX_CHARS + 1), to)
    assert ei.value.code == "too_large"
    with pytest.raises(LeaseError) as ei:
        await mgr.clipboard_paste(tid, 123, to)
    assert ei.value.code == "bad_request"
    await mgr.release(tid, to)
    with pytest.raises(LeaseError):
        await mgr.clipboard_copy(tid)


async def test_unsupported_runtime_refuses(app, mgr):
    mgr.runtime_factory = FakeRuntime.start
    tid = (await mgr.lease_new())["browser_task_id"]
    await mgr.takeover(tid)
    with pytest.raises(LeaseError) as ei:
        await mgr.clipboard_paste(tid, "x")
    assert ei.value.code == "unsupported"


def test_rpc_methods_registered(app):
    from pam.browser.rpc import routes as browser_routes
    from rpc_util import fns

    class R:
        pass

    r = R()
    r.app = app
    t = fns(browser_routes(r.app))
    assert {"browser_task.clipboard.paste", "browser_task.clipboard.copy", "browser_task.input_text"} <= set(t)


@pytest.mark.skipif(not (sys.platform.startswith("linux") and shutil.which("Xvfb")), reason="要 Linux + Xvfb")
async def test_xclipboard_real_roundtrip():
    from pam.browser import xclip

    if not xclip.capable():
        pytest.skip("没有 tkinter")
    # 显示号让 Xvfb 自己挑（-displayfd）：pid 取模在并行 worker 间会撞号、或撞上别的用例正在用的显示；它写出号时已能接受连接
    rfd, wfd = os.pipe()
    x = await asyncio.create_subprocess_exec("Xvfb", "-displayfd", str(wfd), "-screen", "0", "320x240x24", "-nolisten", "tcp",
                                             stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL, pass_fds=(wfd,))
    os.close(wfd)
    try:
        num = await asyncio.wait_for(asyncio.to_thread(lambda: os.read(rfd, 32)), 10)
        assert num.strip(), "Xvfb 没给出显示号"
        c = xclip.XClipboard(f":{num.decode().strip()}")
        text = "张三丰 𠮷野家 Café 482913\n第二行"
        await c.write(text)
        assert await c.read() == text
        await c.close()
    finally:
        os.close(rfd)
        x.kill()
        await x.wait()
