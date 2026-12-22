# 截图前的「首帧就绪」结构步骤（BrowserRuntime._first_frame）：确定性用例，不起真浏览器。
# 真浏览器的回归是 tests/test_browser.py / test_browser_runtime.py 里原先登记为不稳定的那几条（同时起一批 Chromium 时 navigate 后立刻截图）。
# 用法：pytest tests/test_browser_first_frame.py
import asyncio

import pytest

from pam.browser.runtime import ActionRefused, BrowserRuntime


class FakePage:
    def __init__(self, frame=None, evaluate_error=None):
        self.calls: list[str] = []
        self.frame, self.evaluate_error = frame, evaluate_error

    def is_closed(self):
        return False

    async def evaluate(self, js):
        self.calls.append("evaluate")
        assert "requestAnimationFrame" in js and "visibilityState" in js
        if self.evaluate_error:
            raise self.evaluate_error
        if self.frame:
            await self.frame()
        return "frame"

    async def screenshot(self, **kw):
        self.calls.append("screenshot")
        if kw.get("path"):
            open(kw["path"], "wb").write(b"jpg")
        return b"jpg"


def _rt(tmp_path, page):
    rt = BrowserRuntime.__new__(BrowserRuntime)
    rt.root, rt._n, rt.viewport = tmp_path, 0, {"width": 1280, "height": 800}
    rt.tabs, rt.active = {"t1": page}, "t1"
    (tmp_path / "screens").mkdir()
    return rt


async def test_screenshot_waits_for_first_frame_before_capturing(tmp_path):
    page = FakePage()
    out = await _rt(tmp_path, page).screenshot()
    assert page.calls == ["evaluate", "screenshot"] and out["action_id"] == "act_0001"


async def test_live_jpeg_waits_for_first_frame_too(tmp_path):
    page = FakePage()
    assert await _rt(tmp_path, page).live_jpeg() == b"jpg"
    assert page.calls == ["evaluate", "screenshot"]


async def test_a_page_that_never_paints_still_gets_its_real_screenshot_error(tmp_path, monkeypatch):
    async def never():
        await asyncio.sleep(3600)

    monkeypatch.setattr(BrowserRuntime, "FIRST_FRAME_WAIT_S", 0.05)
    page = FakePage(frame=never)
    await _rt(tmp_path, page).screenshot()
    assert page.calls == ["evaluate", "screenshot"]  # 等不到不是这一步的错，截图照常交给 Chromium 判断


async def test_navigation_in_flight_does_not_fail_the_wait(tmp_path):
    page = FakePage(evaluate_error=RuntimeError("Execution context was destroyed"))
    await _rt(tmp_path, page).screenshot()
    assert page.calls == ["evaluate", "screenshot"]


async def test_disk_low_still_refuses_before_any_page_work(tmp_path, monkeypatch):
    from pam.browser import runtime

    monkeypatch.setattr(runtime, "_disk_low", lambda root: "磁盘不足")
    page = FakePage()
    with pytest.raises(ActionRefused):
        await _rt(tmp_path, page).screenshot()
    assert page.calls == []
