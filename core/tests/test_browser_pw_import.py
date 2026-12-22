# 第一次 import playwright 很慢：必须在工作线程里做，不能占事件循环（11-15 sunny：Windows 本机核事件循环最长卡 3 秒，栈停在 chromium_path 的 import）。
# 跑：uv run pytest tests/test_browser_pw_import.py
from __future__ import annotations

import asyncio
import threading
import time
import types

import pytest

from pam.browser import pw


async def test_load_api_imports_off_the_event_loop(monkeypatch):
    loop_thread = threading.get_ident()
    seen: list[tuple[str, int]] = []
    fake = types.ModuleType("fake_pw_api")

    def slow_import(name: str):
        seen.append((name, threading.get_ident()))
        time.sleep(0.4)  # 真 playwright 第一次 import 的样子：同步、占着调用线程
        return fake

    monkeypatch.setattr(pw.importlib, "import_module", slow_import)
    gaps: list[float] = []

    async def heartbeat():
        last = time.perf_counter()
        while True:
            await asyncio.sleep(0.02)
            now = time.perf_counter()
            gaps.append(now - last)
            last = now

    hb = asyncio.create_task(heartbeat())
    try:
        got = await pw.load_api()
    finally:
        hb.cancel()
    assert got is fake and [n for n, _ in seen] == ["playwright.async_api"]
    assert seen[0][1] != loop_thread, "import 跑在事件循环线程里了"
    assert max(gaps) < 0.25, f"import 期间事件循环被占住了 {max(gaps):.2f}s"


async def test_missing_playwright_is_reported_without_starting_a_browser(monkeypatch, tmp_path):
    from pam.works import builders, office_preview
    from pam.browser import runtime, selfcheck

    real_import = pw.importlib.import_module
    calls = []

    def missing(name, *args, **kwargs):
        if name == "playwright.async_api":
            calls.append(name)
            raise ModuleNotFoundError("playwright.async_api")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(pw.importlib, "import_module", missing)
    monkeypatch.setattr(runtime, "resolve_mode", lambda: "cast")
    result = await selfcheck.selfcheck(tmp_path)
    assert result["status"] == "failed" and "playwright" in result["reason"]
    for operation in (
        lambda: runtime.BrowserRuntime.start("missing-sdk", tmp_path / "browser"),
        lambda: builders.print_pdf(None, "<p>test</p>", tmp_path / "out.pdf"),
        lambda: office_preview.render_png("<p>test</p>", tmp_path / "out.png", 640, 480),
    ):
        before = len(calls)
        with pytest.raises(ImportError):
            await operation()
        assert len(calls) == before + 1
    assert not list(tmp_path.iterdir())



async def test_chromium_path_starts_the_driver_off_the_main_loop(monkeypatch):
    """Playwright 驱动在「当前循环」里 spawn node，Windows 上 CreateProcess 同步占线程（11-17 sunny 卡主循环 1.3 秒）：chromium_path 在工作线程自己的循环里起它。"""
    from pam.browser import selfcheck

    main_loop, main_thread = asyncio.get_running_loop(), threading.get_ident()
    seen: dict = {}

    class FakePW:
        chromium = types.SimpleNamespace(executable_path="/fake/chrome")

        async def __aenter__(self):
            seen["thread"], seen["loop"] = threading.get_ident(), asyncio.get_running_loop()
            time.sleep(0.4)  # 驱动 spawn 同步占线程的样子
            return self

        async def __aexit__(self, *a):
            return False

    async def fake_load():
        return types.SimpleNamespace(async_playwright=lambda: FakePW())

    monkeypatch.setattr(pw, "load_api", fake_load)
    gaps: list[float] = []

    async def heartbeat():
        last = time.perf_counter()
        while True:
            await asyncio.sleep(0.02)
            now = time.perf_counter()
            gaps.append(now - last)
            last = now

    hb = asyncio.create_task(heartbeat())
    try:
        assert await selfcheck.chromium_path() == "/fake/chrome"
    finally:
        hb.cancel()
    assert seen["thread"] != main_thread and seen["loop"] is not main_loop
    assert max(gaps) < 0.25, f"起驱动期间主事件循环被占住了 {max(gaps):.2f}s"
