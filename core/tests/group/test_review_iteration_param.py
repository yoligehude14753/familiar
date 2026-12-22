"""`iteration` 入参的同语义矩阵（D-ORCH-02）。

缺陷原样（另一条链路的实测）：
  * ``reviews.start{iteration: 1}`` → `project_not_found「这个项目里没有迭代 1」`；
  * ``reviews.get{iteration: 1}``   → **200 + {review: null, state: "not_reviewed"}**（不报错，静默空）；
  * ``reviews.start{iteration: 0}`` → 反而成功（``0`` 被 ``p.get("iteration") or 最新一版`` 悄悄吃成「最近一版」）；
  * 只有传 ``it_id`` 时两边都对。

口径（`pam/review/rpc.py:iteration_of`，写进 proto/CONTRACT.md）：
  * `it_id` 原样用；版序（整数 ``1`` 或纯数字串 ``"1"``）按项目内顺序换成 it_id，**从 1 起**；
  * 空串 / ``0`` / 负数 / ``true,false`` / 浮点 / 对象 → ``bad_request``；
  * 版序超过版本总数 → ``project_not_found``；
  * 完全不传：`reviews.start` 检视最新一版；`reviews.cancel` 走 `review_id`。

本文件用一条矩阵把「同一个入参 → ``reviews.start`` / ``reviews.get`` / ``reviews.cancel`` 三者一致」钉住：
要么三处都换算出同一个 it_id，要么三处报同一个错误码。

跑：cd core && PYTHONPATH=src .venv/bin/python -m pytest tests/group/test_review_iteration_param.py -q
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Callable, Awaitable

import pytest
from conftest import bg_tasks

from pam.entry.rpc import Rpc
from pam.iteration import ledger
from pam.project import service as project_service
from pam.team import store as team_store

GOOD = [("it_0001", "it_0001"), ("it_0002", "it_0002"), (1, "it_0001"), ("1", "it_0001"),
        (2, "it_0002"), ("2", "it_0002"), ("  it_0001  ", "it_0001")]
"""换算成功的那一组：(传进去的值, 应该换出来的 it_id)。"""

BAD_REQUEST = ["", "   ", 0, -1, "-1", True, False, 1.5, {"it_id": "it_0001"}]
"""三个方法都必须回 bad_request 的那一组（0 与 true 最要紧：以前 0 会被当成「最新一版」）。"""

OUT_OF_RANGE = [3, "3", 99]
"""三个方法都必须回 project_not_found 的那一组（这个项目只有 2 版）。"""


# ---------------------------------------------------------------- 夹具


def _rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


def _on(app, *mids: str) -> None:
    for mid in mids:
        app.modules.set(mid, True)
    team_store.ensure_schema(app.db)


def _project(app, where: Path) -> tuple[Path, str]:
    """一个有两版的项目（it_0001 / it_0002）：版序 1 / 2 才区分得出来。"""
    where.mkdir(parents=True, exist_ok=True)
    (where / "交付物").mkdir(exist_ok=True)
    (where / "交付物" / "回复.md").write_text("第一版\n", encoding="utf-8")
    pid = project_service.create_project(app.db, where, name="版序矩阵", kind="finance",
                                        owner_member="mem_owner", team_id="tm_local")
    ledger.append_events_sync(project_service.ledger_path(str(where)), [
        {"op": "add", "it_id": "it_0001", "project_id": pid, "version": "v1", "parent": None,
         "at": "2026-12-11T10:00:00+08:00", "by": "mem_owner", "session_id": "sess_a",
         "checkpoint": {}, "changes": [{"path": "交付物/回复.md", "op": "add", "bytes": 10}],
         "summary": "第一版", "flags": [], "visibility": "team"},
        {"op": "add", "it_id": "it_0002", "project_id": pid, "version": "v2", "parent": "it_0001",
         "at": "2026-12-11T11:00:00+08:00", "by": "mem_owner", "session_id": "sess_a",
         "checkpoint": {}, "changes": [{"path": "交付物/回复.md", "op": "add", "bytes": 12}],
         "summary": "第二版", "flags": [], "visibility": "team"}])
    return where, pid


async def _code(call: Callable[[], Awaitable[Any]]) -> str | None:
    """这一调用成功返回 None，失败返回错误码（GroupError 在 RPC 层翻成 RpcError，码逐字保留）。"""
    try:
        await call()
    except Exception as err:  # noqa: BLE001 —— 这里要的正是「它报了什么码」
        return str(getattr(err, "code", None) or type(err).__name__)
    return None


async def _start_and_wait(app, **params) -> dict:
    """发起检视并等后台任务跑完（reviews.start 只把任务交出去，不在调用栈上等结论）。"""
    out = await _rpc(app).call("reviews.start", params)
    await asyncio.gather(*bg_tasks(f"review.job:{out['review_id']}:"), return_exceptions=True)
    return out


async def _resolved_by_start(app, pid: str, value: Any) -> str:
    out = await _start_and_wait(app, project_id=pid, iteration=value)
    return str(out["iteration"])


async def _resolved_by_get(app, pid: str, value: Any) -> str:
    out = await _rpc(app).call("reviews.get", {"project_id": pid, "iteration": value})
    return str(out["iteration"])


async def _resolved_by_cancel(app, pid: str, value: Any) -> str:
    """取消按版本：这一版有检视就回它的 review_id；没有就 reason=not_found（不静默成功）。"""
    out = await _rpc(app).call("reviews.cancel", {"project_id": pid, "iteration": value})
    if out["review_id"]:
        return out["review_id"]
    assert out["cancelled"] is False and out["reason"] == "not_found", out
    return ""


# ---------------------------------------------------------------- 矩阵 1：换算一致


@pytest.mark.parametrize(("value", "want"), GOOD)
async def test_every_method_resolves_the_same_iteration(app, tmp_path: Path, value, want) -> None:
    """it_id / 版序 / 数字串 → 三个方法换算出**同一个** it_id。"""
    _on(app, "review", "project", "iteration", "team")
    _root, pid = _project(app, tmp_path / "换算")

    assert await _resolved_by_start(app, pid, value) == want, f"reviews.start{value!r} 没换成 {want}"
    assert await _resolved_by_get(app, pid, value) == want, f"reviews.get{value!r} 没换成 {want}"
    # 取消：这一版刚检视过 → 命中那一条（review_id 非空且状态是终态），换了别的版本就会落空
    review_id = await _resolved_by_cancel(app, pid, value)
    assert review_id.startswith("rv_it_0001_") or review_id.startswith("rv_it_0002_"), review_id
    assert review_id.startswith(f"rv_{want}_"), f"reviews.cancel{value!r} 取消的不是 {want}：{review_id}"


# ---------------------------------------------------------------- 矩阵 2：坏值一致


@pytest.mark.parametrize("value", BAD_REQUEST)
async def test_bad_iteration_is_rejected_by_every_method(app, tmp_path: Path, value) -> None:
    """空串 / 0 / 负数 / true / 浮点 / 对象 → 三个方法都回 bad_request（不许 200 静默空）。"""
    _on(app, "review", "project", "iteration", "team")
    _root, pid = _project(app, tmp_path / "坏值")

    for name, call in (("reviews.start", lambda: _rpc(app).call("reviews.start", {"project_id": pid, "iteration": value})),
                       ("reviews.get", lambda: _rpc(app).call("reviews.get", {"project_id": pid, "iteration": value})),
                       ("reviews.cancel", lambda: _rpc(app).call("reviews.cancel", {"project_id": pid, "iteration": value}))):
        assert await _code(call) == "bad_request", f"{name}{{iteration: {value!r}}} 没回 bad_request"


# ---------------------------------------------------------------- 矩阵 3：越界一致


@pytest.mark.parametrize("value", OUT_OF_RANGE)
async def test_iteration_out_of_range_is_not_found_everywhere(app, tmp_path: Path, value) -> None:
    """版序超过版本总数 → 三个方法都回 project_not_found（原因里写明有几版）。"""
    _on(app, "review", "project", "iteration", "team")
    _root, pid = _project(app, tmp_path / "越界")

    for name, call in (("reviews.start", lambda: _rpc(app).call("reviews.start", {"project_id": pid, "iteration": value})),
                       ("reviews.get", lambda: _rpc(app).call("reviews.get", {"project_id": pid, "iteration": value})),
                       ("reviews.cancel", lambda: _rpc(app).call("reviews.cancel", {"project_id": pid, "iteration": value}))):
        assert await _code(call) == "project_not_found", f"{name}{{iteration: {value!r}}} 没回 project_not_found"


# ---------------------------------------------------------------- 复现单里的三条原样


async def test_ordinal_one_is_no_longer_a_silent_empty_review(app, tmp_path: Path) -> None:
    """``iteration: 1`` 不许再出「200 + review:null」：要么真读到那一版的结论，要么给错误。"""
    _on(app, "review", "project", "iteration", "team")
    _root, pid = _project(app, tmp_path / "序号一")
    started = await _start_and_wait(app, project_id=pid, iteration=1)
    assert started["iteration"] == "it_0001"

    got = await _rpc(app).call("reviews.get", {"project_id": pid, "iteration": 1})
    assert got["iteration"] == "it_0001"
    assert got["state"] == "done" and got["review"] is not None, "同一版刚检视过，读回来不许是空的"
    assert got["review"]["review_id"] == started["review_id"]


async def test_zero_is_not_latest_any_more(app, tmp_path: Path) -> None:
    """``iteration: 0`` 以前被吃成「最新一版」（静默成功），现在三个方法一律 bad_request。"""
    _on(app, "review", "project", "iteration", "team")
    _root, pid = _project(app, tmp_path / "零")
    assert await _code(lambda: _rpc(app).call("reviews.start", {"project_id": pid, "iteration": 0})) == "bad_request"
    assert await _code(lambda: _rpc(app).call("reviews.get", {"project_id": pid, "iteration": 0})) == "bad_request"
    # 完全不传 iteration 时 start 仍然检视最新一版（这条不能一起改死）
    latest = await _start_and_wait(app, project_id=pid)
    assert latest["iteration"] == "it_0002"


async def test_cancel_takes_exactly_one_of_review_id_and_iteration(app, tmp_path: Path) -> None:
    """``review_id`` 与 ``iteration`` 只认一个：都给 → bad_request；都不给 → bad_request。"""
    _on(app, "review", "project", "iteration", "team")
    _root, pid = _project(app, tmp_path / "取消二选一")
    started = await _start_and_wait(app, project_id=pid, iteration="it_0001")

    both = await _code(lambda: _rpc(app).call("reviews.cancel", {"project_id": pid, "review_id": started["review_id"],
                                                               "iteration": "it_0001"}))
    assert both == "bad_request"
    neither = await _code(lambda: _rpc(app).call("reviews.cancel", {"project_id": pid}))
    assert neither == "bad_request"
    # 只给 review_id：照旧（已出结论 → already_finished + 真实状态词）
    done = await _rpc(app).call("reviews.cancel", {"project_id": pid, "review_id": started["review_id"]})
    assert done["cancelled"] is False and done["state"] == "done"


__all__: list[str] = []
