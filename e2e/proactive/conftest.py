# 主动消息链路端到端：每条用例一台新的临时 Core（core_proc.TempCore），模型是本进程里的假模型（fake_model.FakeModel）。
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
import pytest_asyncio

sys.path.insert(0, str(Path(__file__).resolve().parent))
from core_proc import TempCore  # noqa: E402
from fake_model import FakeModel  # noqa: E402


@pytest_asyncio.fixture
async def fake():
    m = FakeModel()
    await m.start()
    try:
        yield m
    finally:
        await m.stop()


@pytest_asyncio.fixture
async def core(fake, request):
    c = TempCore(fake.base_url, os.environ.get("PE_PYTHON"))
    try:
        c.init()
        await c.start()
        yield c
    finally:
        failed = getattr(getattr(request.node, "rep_call", None), "failed", False)
        if failed:
            print(f"\n---- 库（{request.node.name}）----\n{c.diag()}")
        await c.stop()
        if failed:
            print(f"\n---- serve.log（{request.node.name}）末尾 ----\n{c.tail(80)}")
        c.cleanup()


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    out = yield
    rep = out.get_result()
    setattr(item, "rep_" + rep.when, rep)
