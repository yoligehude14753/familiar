# 用例收尾时还在起子进程的重活（记一笔后台重建检索索引）：不能让事件循环收不了尾。
# 来历：xdist 并发下 test_proactive_event_chain 的「回复不要」那几条挂死——用例断言一过就结束，后台那笔记忆的重建才刚在起子进程；
# pytest-asyncio 关循环时一次性取消全部任务，连 asyncio 起子进程内部的 _connect_pipes 也取消了，子进程传输等不到管道收尾，
# 重活的驱动任务永远卡在 transp._wait()，run_until_complete(gather(...)) 不返回。串行跑时起得快，碰不上。
# 修法：app 夹具收尾先走和 gateway 关停同一条路（jm.stop_heavy）把重活单个取消收完；记忆的后台记一笔登记进 jobs.bg。
from __future__ import annotations

import asyncio

from conftest import drain_heavy


def _spin(loop, n: int = 3) -> None:
    for _ in range(n):  # 让重活走到「起子进程」这一步，又还没起完
        loop.run_until_complete(asyncio.sleep(0))


def test_drain_heavy_then_mass_cancel_does_not_hang(app):
    loop = asyncio.new_event_loop()
    try:
        asyncio.set_event_loop(loop)
        note = loop.create_task(app.memory._reindex_heavy())
        _spin(loop)
        assert app.job_manager.heavy_runner.running(), "重活应该已经登记在跑"
        drain_heavy(app)
        assert app.job_manager.heavy_runner.running() == []
        assert note.cancelled() or note.done()
        # 收尾：像 pytest-asyncio 关循环那样一次性取消剩下的任务，必须能返回
        rest = [t for t in asyncio.all_tasks(loop) if not t.done()]
        for t in rest:
            t.cancel()
        loop.run_until_complete(asyncio.wait_for(asyncio.gather(*rest, return_exceptions=True), 10))
    finally:
        asyncio.set_event_loop(None)
        loop.close()


async def test_stop_heavy_while_worker_is_spawning(app):
    jm = app.job_manager
    task = asyncio.ensure_future(app.memory._reindex_heavy())
    for _ in range(3):
        await asyncio.sleep(0)
    assert jm.heavy_runner.running()
    res = await asyncio.wait_for(jm.stop_heavy(5.0), 15)
    assert res["left"] == [] and jm.heavy_runner.running() == []
    await asyncio.wait({task}, timeout=5)
    assert task.done()
