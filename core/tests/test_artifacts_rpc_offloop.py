# 验证历史版本的 Git 读取不占用事件循环，恢复后的通知仍在原循环执行。
# 在 core 下运行 .venv/bin/pytest -q tests/test_artifacts_rpc_offloop.py
# 使用 app 夹具的临时工作区和真实 Git 历史。
import asyncio
import threading

from pam.entry.rpc import Rpc
from pam.works import builders


async def test_artifacts_version_off_loop(app, monkeypatch):
    row = app.artifacts.create("清单", "牛奶\n")
    app.ws.write(row["path"], "鸡蛋\n", commit_msg="修改清单")
    rpc = Rpc(app, background=asyncio.create_task)
    loop = asyncio.get_running_loop()
    loop_thread = threading.get_ident()
    show = app.ws.show
    reads = []

    def checked_show(commit, path):
        assert threading.get_ident() != loop_thread
        # Git 读取尚未返回时，事件循环必须能处理另一个回调。
        tick = threading.Event()
        loop.call_soon_threadsafe(tick.set)
        assert tick.wait(5), "读取历史版本时事件循环无法响应"
        reads.append((commit, path))
        return show(commit, path)

    monkeypatch.setattr(app.ws, "show", checked_show)
    result = await rpc.call("artifacts.version", {"artifact_id": row["artifact_id"], "version": 2})
    assert result["content"] == "鸡蛋\n"
    assert result["change"]["files_total"] == 1
    assert len({commit for commit, path in reads if path == row["path"]}) == 2


async def test_artifacts_revert_threads(app, monkeypatch):
    row = app.artifacts.create("清单", "牛奶\n")
    app.ws.write(row["path"], "鸡蛋\n", commit_msg="修改清单")
    rpc = Rpc(app, background=asyncio.create_task)
    loop_thread = threading.get_ident()
    calls = []

    def watch(obj, name):
        original = getattr(obj, name)

        def checked(*args, **kwargs):
            calls.append((name, threading.get_ident() == loop_thread))
            return original(*args, **kwargs)

        monkeypatch.setattr(obj, name, checked)

    watch(builders, "versions")
    watch(builders, "revert_to")
    watch(app.bus, "emit")
    watch(builders, "refresh_cards")
    result = await rpc.call("artifacts.revert", {"artifact_id": row["artifact_id"], "version": 1})
    assert result["version"] == 3 and result["previous"] == 2
    assert calls == [("versions", False), ("revert_to", False), ("emit", True), ("refresh_cards", True), ("versions", False)]


async def test_concurrent_reverts_keep_undo_order(app):
    row = app.artifacts.create("清单", "牛奶\n")
    for text in ("鸡蛋\n", "面包\n"):
        app.ws.write(row["path"], text)
        assert await app.ws.aversion("修改清单", [row["path"]]) is None
    rpc = Rpc(app, background=asyncio.create_task)
    results = await asyncio.gather(*(
        rpc.call("artifacts.revert", {"artifact_id": row["artifact_id"], "version": n})
        for n in (1, 2)
    ))
    assert [(r["previous"], r["version"]) for r in results] == [(3, 4), (4, 5)]
    assert app.ws.path(row["path"]).read_text() == "鸡蛋\n"
