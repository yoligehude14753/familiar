# Review §4.2 / AR-07（优雅停机 P1）：关停要把「回合收尾的采集入账」等完，不能让它随事件循环一起被砍掉。
#
# 被守的行为（core/src/pam/iteration/ingestion.py + core/src/pam/app.py:App.shutdown）：
#   ① submit：`turn/agent.py:_ingest_turn` 排的入账登记在 IngestingPipeline 自己手里（不再靠 agent 自留引用）；
#   ② drain：等全部落盘，返回排空了几笔；到点没完抛 IngestDrainTimeout，消息里带「等了几秒 / 还剩几个 / 任务名」；
#   ③ app.shutdown()：先 drain 再走常规关停（close），在途入账落盘之后才返回；
#   ④ 采集管线没装配（app.ingestion is None）时关停照走，不炸。
#
# 四条用例都用真的东西：真的 App（tests/conftest.py 的 app 夹具）、真的账本写入（pam.iteration.ledger，flock + fsync），
# 只把 IngestionPipeline 换成「睡一会儿再写账本」的替身 —— 那正是要关停时在途的那一笔。
from __future__ import annotations

import asyncio
import re
import time

import pytest

from pam.iteration import ledger
from pam.iteration.ingestion import IngestDrainTimeout, IngestingPipeline

DELAY_S = 0.3  # 在途入账的耗时：足够让人看见 shutdown 是在等它，而不是先返回再补写


def ledger_row(sid: str) -> dict:
    """一条合法的 add 行（过 group_core 的账本校验器），代表「这一轮结束了」要记的那个版本。"""
    return {"op": "add", "it_id": "it_shutdown", "project_id": "prj_shutdown", "version": "v1", "parent": None,
            "at": "2026-12-11T11:00:00+08:00", "by": "mem_owner", "session_id": sid,
            "checkpoint": {}, "changes": [], "summary": "关停时在途的那一轮", "flags": [], "visibility": "team"}


class SlowLedger:
    """IngestionPipeline 的替身：先睡 delay，再往 iterations.jsonl 追加一行（走属主的 append_events：
    fcntl.flock + 单次 write + fsync），最后才置位。关停没等它，文件里就没有这一行。"""

    def __init__(self, path, delay: float = DELAY_S) -> None:
        self.path, self.delay, self.written = path, delay, 0

    async def on_turn_completed(self, session_id, project_root=None):
        await asyncio.sleep(self.delay)
        await ledger.append_events(self.path, [ledger_row(session_id)])
        self.written += 1
        return {"recorded": True, "reason": "", "it_id": "it_shutdown", "session_id": session_id}


class StuckPipeline:
    """永远不完成的入账：用来验「超时如实报错」。"""

    def __init__(self) -> None:
        self.started = asyncio.Event()

    async def on_turn_completed(self, session_id, project_root=None):
        self.started.set()
        await asyncio.Event().wait()  # 永远不返回
        return {"recorded": False, "reason": "never", "it_id": None}  # pragma: no cover


async def cancel_tasks(pipe: IngestingPipeline) -> None:
    """收尾：把还在跑的任务取消掉，别留一个 pending task 到事件循环关闭（会变成 Task was destroyed 警告）。"""
    live = list(pipe.tasks)
    for t in live:
        t.cancel()
    if live:
        await asyncio.gather(*live, return_exceptions=True)


# ---------------------------------------------------------------- 1. 关停等在途入账落盘

async def test_app_shutdown_drains_inflight_ingestion_tasks(app, tmp_path):
    """触发 `_ingest_turn(sid)`（内部注入 300 ms 延迟）→ 立刻 `await app.shutdown()`：
    shutdown 必须等这一笔落盘再返回，`iterations.jsonl` 记录完整（0 截断 0 丢失）。"""
    app.modules.set("iteration", True)  # 采集管线只在这个模块开着时才跑（_ingest_turn 的闸）
    path = tmp_path / "proj" / ".familiar" / "iterations.jsonl"
    path.parent.mkdir(parents=True)
    inner = SlowLedger(path, delay=DELAY_S)
    app.ingestion = IngestingPipeline(inner)  # 装成装配处那样：外面一层 IngestingPipeline

    app.agent._ingest_turn("sess_shutdown")  # 真实入口：同步返回（fire-and-forget），这一笔进在途表
    assert inner.written == 0
    assert app.ingestion.pending == 1

    t0 = time.monotonic()
    drained = await app.shutdown()  # 默认 timeout_s=10：这里必须等到那一笔落盘
    elapsed = time.monotonic() - t0

    assert drained == 1  # 排空了 1 笔
    assert inner.written == 1
    assert elapsed >= DELAY_S * 0.8, f"shutdown 没等入账就返回了（{elapsed:.3f}s）"
    assert app.ingestion.pending == 0

    events, bad = ledger.read_events(path)
    assert bad == [], bad  # 0 坏行 = 没有截断的半行
    assert len(events) == 1  # 0 丢失
    assert events[0]["session_id"] == "sess_shutdown" and events[0]["it_id"] == "it_shutdown"
    assert path.read_text(encoding="utf-8").endswith("\n")  # 最后一行是完整的（带换行）


# ---------------------------------------------------------------- 2. 超时如实报错

async def test_drain_timeout_reports_honestly():
    """注入一个永远不完成的任务 → drain(timeout_s=0.2) 抛 IngestDrainTimeout，
    异常信息里含等了几秒 / 剩几个（还有任务名，能直接看出是哪一轮）。"""
    pipe = IngestingPipeline(StuckPipeline())
    task = pipe.submit("sess_stuck")
    assert task is not None and pipe.pending == 1
    await asyncio.sleep(0)  # 让任务真的跑起来（进到「永远等」那一句）

    t0 = time.monotonic()
    with pytest.raises(IngestDrainTimeout) as caught:
        await pipe.drain(timeout_s=0.2)
    elapsed = time.monotonic() - t0

    err, msg = caught.value, str(caught.value)
    assert re.search(r"等了 0\.\d+s", msg), msg  # 等了几秒
    assert "还剩 1 个任务" in msg, msg  # 还剩几个
    assert "ingest:sess_stuck" in msg, msg  # 是哪一轮（任务名带 sid）
    assert err.timeout_s == 0.2 and err.pending == 1 and err.names == ("ingest:sess_stuck",)
    assert 0.19 <= err.elapsed_s <= elapsed + 0.05  # 报的秒数是真等过的，不是 0
    assert pipe.pending == 1  # 超时了也不假装排空：任务还在表里

    await cancel_tasks(pipe)


async def test_shutdown_reports_drain_timeout(app, caplog):
    """App.shutdown 这一层也不许把超时吞掉：日志记「等了 / 还剩几个」，异常照抛（关停本身照常做完）。"""
    app.ingestion = IngestingPipeline(StuckPipeline())
    app.ingestion.submit("sess_never")
    await asyncio.sleep(0)

    with caplog.at_level("ERROR", logger="pam.app"):
        with pytest.raises(IngestDrainTimeout) as caught:
            await app.shutdown(timeout_s=0.2)

    assert "还剩 1 个任务" in str(caught.value)
    logged = [r.getMessage() for r in caplog.records if r.name == "pam.app"]
    assert any("采集入账没排空" in line and "sess_never" in line for line in logged), logged

    await cancel_tasks(app.ingestion)


# ---------------------------------------------------------------- 3. 没装配管线时的关停

async def test_shutdown_without_pipeline_is_safe(app):
    """app.ingestion is None（_ingestion_pipeline 装配失败那条路）：shutdown 不炸，照常把关停走完。"""
    app.ingestion = None
    t0 = time.monotonic()
    assert await app.shutdown(timeout_s=0.2) == 0  # 没有东西排空
    assert time.monotonic() - t0 < 30  # 关停本身照走（各服务按登记表倒着停）
    assert app.ingestion is None


# ---------------------------------------------------------------- 4. 默认值口径

def test_drain_default_timeout_matches_app_default():
    """两处默认值同一个数：改一处忘了另一处，关停预算就对不上（gateway 的 11 s 预算里要留得出这 10 s）。"""
    from pam.app import INGEST_DRAIN_TIMEOUT_S

    import inspect

    default = inspect.signature(IngestingPipeline.drain).parameters["timeout_s"].default
    assert default == INGEST_DRAIN_TIMEOUT_S == 10.0
