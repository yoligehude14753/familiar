"""`reviews.start` 的真异步任务流（A 方案）：同步段只做校验，跑模型不再占 RPC 的调用栈。

缺陷原样：``reviews.start`` 从前是「单次 WS RPC 内同步跑模型、最长 600 秒」，端上只能靠一条 630 秒的
超时补丁兜着；PSOT 一超时端就断开重连，一次检视把整条连接挂在那里。

新时序（`proto/CONTRACT.md` 的 reviews.start 一节）：
    同步段（权限 / 迭代 / 检视档 / 模型解析 / 云端硬门禁）→ enqueue → mark_running → 派发后台任务
    → RPC 立刻回 ``{review_id, state:"running", project_id, iteration}``
    → 后台任务跑证据打包 / 规则轴 / 模型轴 / 落盘 → 终态事件 ``review.updated``

本文件钉住五件事：
  ① 前置校验失败（403 云端门禁 / 404 迭代不存在 / 400 坏版序 / 400 没有这个检视档）**不建任务流**，
     ``jobs.jsonl`` 一行都不许出现（不许留一条卡在 queued 的空壳）；
  ② ``reviews.start`` 立刻返回：慢模型桩 sleep 5 秒，RPC 在 1 秒内回 state="running"，结论还没落盘；
  ③ 终态事件 ``review.updated`` 在 ``jobs.jsonl`` 与 ``review.json`` **都落盘之后**才发（观察者里当场读盘）——
     done 与 failed 两条路都验；
  ④ 取消与终态竞态：先 cancel 之后不得出现 done（queued → cancelled 的竞态 + running 中途取消两种）；
  ⑤ 全局 ``reviews.settings.set`` 发 ``project.updated{project_id:"*", change:"review_settings"}``
    （改全局设置时，继承全局的项目也要收到失效通知）。

跑：cd core && uv run python -m pytest tests/group/test_review_async_flow.py -q -n 0 -p no:cacheprovider
"""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import pytest
from conftest import bg_tasks

from pam.conf.config import Provider
from pam.entry.rpc import Rpc
from pam.iteration import ledger
from pam.model.providers import ProviderSpec
from pam.model import registry as provider_registry
from pam.project import service as project_service
from pam.project.rpc import project_row
from pam.review import job_store
from pam.review import rpc as review_rpc
from pam.team import store as team_store

MODEL = "m_stub"
PROVIDER = "local-stub"


# ---------------------------------------------------------------- 夹具


def _rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


def _on(app, *mids: str) -> None:
    for mid in mids:
        app.modules.set(mid, True)
    team_store.ensure_schema(app.db)


def _project(app, where: Path) -> tuple[Path, str]:
    """一个有一版（it_0001）的项目：交付物在磁盘上，账本里有一行 add。"""
    where.mkdir(parents=True, exist_ok=True)
    (where / "交付物").mkdir(exist_ok=True)
    (where / "交付物" / "回复.md").write_text("单价 1.28 万元/吨\n", encoding="utf-8")
    pid = project_service.create_project(app.db, where, name="异步检视", kind="finance",
                                        owner_member="mem_owner", team_id="tm_local")
    ledger.append_events_sync(project_service.ledger_path(str(where)), [
        {"op": "add", "it_id": "it_0001", "project_id": pid, "version": "v1", "parent": None,
         "at": "2026-12-11T10:00:00+08:00", "by": "mem_owner", "session_id": "sess_a",
         "checkpoint": {}, "changes": [{"path": "交付物/回复.md", "op": "add", "bytes": 18}],
         "summary": "第一版", "flags": [], "visibility": "team"}])
    return where, pid


def _config_provider(app, *, models=(MODEL,), base_url="http://127.0.0.1:18999/v1") -> None:
    """往 cfg 里加一条普通 ``[[providers]]``（与用户在 config.toml 里写的那条同形：没有 runner）。"""
    app.cfg.providers.append(Provider(name=PROVIDER, base_url=base_url, models=list(models)))
    if hasattr(app, "review_providers"):
        delattr(app, "review_providers")


async def _set_model(app, pid: str, model: str = MODEL) -> None:
    await _rpc(app).call("reviews.settings.set", {"project_id": pid, "review_model_id": model})


async def _wait_review(root: Path, review_id: str) -> dict:
    """等这条检视的后台任务落终态（RPC 现在只把任务交出去，不等结论），再读回任务流那一行。"""
    await asyncio.gather(*bg_tasks(review_rpc.task_name(review_id)), return_exceptions=True)
    job = job_store.get_job(str(root), review_id)
    assert job is not None and job["status"] in review_rpc.TERMINAL_STATES, job
    return job


def _statuses(root: Path) -> list[str]:
    return [str(row.get("status")) for row in job_store.read_jobs(str(root))[0]]


def _spy(app, name: str) -> list[dict]:
    """记下某个事件的每条 payload（观察者在 emit 写库之后同步调用）。"""
    seen: list[dict] = []

    def spy(ev: dict) -> None:
        if ev.get("event") == name:
            seen.append(ev["payload"])

    app.bus.observe(spy)
    return seen


async def _start(app, pid: str, **extra) -> dict:
    return await _rpc(app).call("reviews.start", {"project_id": pid, **extra})


# ---------------------------------------------------------------- ① 前置校验失败不建任务流


@pytest.mark.parametrize(("params", "code"), [
    ({"iteration": "it_9999"}, "project_not_found"),  # 这一版不存在（404）
    ({"iteration": 0}, "bad_request"),                # 0 / 空串不许悄悄当成「最新一版」（400）
    ({"profile": "没有这个档"}, "bad_request"),        # 检视档不存在（400）
])
async def test_rejected_start_leaves_no_job_behind(app, tmp_path: Path, params, code) -> None:
    """校验不过：错误码照旧，任务流一个字节都不建（端上看不到「一条卡在 queued 的检视」）。"""
    _on(app, "review", "iteration", "project")
    root, pid = _project(app, tmp_path / "校验失败")

    with pytest.raises(Exception) as err:  # 这里要的正是「它报了什么码」
        await _start(app, pid, **params)
    assert str(getattr(err.value, "code", "")) == code, err.value
    assert _statuses(root) == [], "校验没过就建了任务流：jobs.jsonl 里不许有这一行"
    assert not (root / ".familiar" / "reviews" / "jobs.jsonl").is_file()


async def test_cloud_gate_blocks_before_the_job_stream(app, tmp_path: Path) -> None:
    """云端模型没开 allowCloudReview：403 cloud_review_disabled，**任务流不建、Provider 一次都没被调用**。"""
    _on(app, "review", "iteration", "project")
    root, pid = _project(app, tmp_path / "云端门禁")
    calls: list[dict] = []

    async def fake_cloud(payload: dict) -> dict:
        calls.append(payload)
        return {"findings": [], "tokens": 0}

    registry = provider_registry.ProviderRegistry("test:async")
    registry.register(ProviderSpec(id="mock_cloud", label="Mock 云端", is_cloud=True,
                                   models=("mock-cloud-v1",), runner=fake_cloud))
    app.review_providers = registry
    app.db.kv_set(review_rpc.PROJECT_SETTINGS_KV + pid, json.dumps({"review_model_id": "mock-cloud-v1"}))

    with pytest.raises(Exception) as err:
        await _start(app, pid)
    assert str(getattr(err.value, "code", "")) == "cloud_review_disabled", err.value
    assert _statuses(root) == [], "401 之前就建了任务流"
    assert calls == [], "门禁没过时云端 Provider 被调用了"


# ---------------------------------------------------------------- ② 立刻返回 running


async def test_start_returns_running_without_waiting_for_the_model(app, fake_llm, tmp_path: Path) -> None:
    """慢模型（sleep 5 秒）：RPC 在 1 秒内回 state="running"，结论此刻还没落盘。"""
    _on(app, "review", "iteration", "project")
    root, pid = _project(app, tmp_path / "不阻塞")
    _config_provider(app)
    await _set_model(app, pid)

    async def slow(_messages) -> None:
        await asyncio.sleep(5)

    fake_llm.hook = slow
    began = time.perf_counter()
    out = await _start(app, pid, iteration="it_0001")
    elapsed = time.perf_counter() - began

    assert elapsed < 1.0, f"reviews.start 被模型轴挡住了：{elapsed:.2f}s"
    assert out["state"] == "running" and out["iteration"] == "it_0001" and out["project_id"] == pid
    assert job_store.state_for_it(str(root), "it_0001")[0] == "running", "任务流里得先记下 running"
    assert job_store.read_review(str(root), out["review_id"]) is None, "RPC 返回时结论还不该落盘"
    # 在跑的时候 reviews.get 如实回 running + review:null（端上的轮询路径就是这个）
    mid = await _rpc(app).call("reviews.get", {"project_id": pid, "iteration": "it_0001"})
    assert mid["state"] == "running" and mid["review"] is None and mid["report_md"] == "", mid

    await _wait_review(root, out["review_id"])
    assert job_store.state_for_it(str(root), "it_0001")[0] == "done", "后台任务要把这次检视跑到底"
    # 终态之后同一条读取路径给出结论与报告正文
    after = await _rpc(app).call("reviews.get", {"project_id": pid, "iteration": "it_0001"})
    assert after["state"] == "done" and after["review"]["review_id"] == out["review_id"] and after["report_md"]


# ---------------------------------------------------------------- ③ 终态事件的先后次序


async def test_terminal_event_comes_after_job_and_review_are_on_disk(app, tmp_path: Path) -> None:
    """review.updated(done) 发出时，jobs.jsonl 已经是 done、review.json 与 report.md 都已在盘上。"""
    _on(app, "review", "iteration", "project")
    root, pid = _project(app, tmp_path / "事件次序")
    observed: list[dict] = []

    def spy(ev: dict) -> None:
        if ev.get("event") != "review.updated":
            return
        payload = ev["payload"]
        rid = str(payload["review_id"])
        observed.append({
            "payload": json.loads(json.dumps(payload, default=str)),
            "job": (job_store.get_job(str(root), rid) or {}).get("status"),
            "review_on_disk": job_store.read_review(str(root), rid) is not None,
            "report_on_disk": (job_store.job_dir(str(root), rid) / "report.md").is_file(),
        })

    app.bus.observe(spy)
    out = await _start(app, pid, iteration="it_0001")
    await _wait_review(root, out["review_id"])

    assert len(observed) == 1, observed
    hit = observed[0]
    assert hit["payload"]["project_id"] == pid and hit["payload"]["iteration"] == "it_0001"
    assert hit["payload"]["review_id"] == out["review_id"] and hit["payload"]["state"] == "done"
    assert hit["payload"]["verdict"] in ("pass", "suspect", "fail")
    assert hit["job"] == "done", "事件发得太早：任务流还不是 done"
    assert hit["review_on_disk"] and hit["report_on_disk"], "事件发得太早：结论还没落盘"


async def test_failed_terminal_event_also_comes_after_the_job_row(app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """打包炸了：review.updated(state="failed") 同样在任务流落 failed 之后才发。"""
    _on(app, "review", "iteration", "project")
    root, pid = _project(app, tmp_path / "失败事件")

    def boom(*_a, **_k):
        raise OSError("底稿读不了：磁盘抽风")

    monkeypatch.setattr(review_rpc, "pack_evidence", boom)
    observed: list[dict] = []

    def spy(ev: dict) -> None:
        if ev.get("event") == "review.updated":
            rid = str(ev["payload"]["review_id"])
            observed.append({"payload": ev["payload"],
                             "job": (job_store.get_job(str(root), rid) or {}).get("status")})

    app.bus.observe(spy)
    out = await _start(app, pid, iteration="it_0001")
    job = await _wait_review(root, out["review_id"])

    assert job["status"] == "failed", job
    assert job["error"]["code"] == "evidence_pack_failed"
    assert [o["payload"]["state"] for o in observed] == ["failed"], observed
    assert observed[0]["job"] == "failed", "失败事件发在落盘之前"


# ---------------------------------------------------------------- ④ 取消与终态竞态


async def test_cancel_wins_over_a_running_job_and_leaves_no_done(app, fake_llm, tmp_path: Path) -> None:
    """running 中途取消：任务流收在 cancelled，绝不出现 done；只发一条 review.updated(cancelled)。"""
    _on(app, "review", "iteration", "project")
    root, pid = _project(app, tmp_path / "中途取消")
    _config_provider(app)
    await _set_model(app, pid)
    release = asyncio.Event()

    async def stuck(_messages) -> None:
        await release.wait()  # 模型轴卡在这里，保证取消落在「正在跑」

    fake_llm.hook = stuck
    seen = _spy(app, "review.updated")
    out = await _start(app, pid, iteration="it_0001")
    assert job_store.state_for_it(str(root), "it_0001")[0] == "running"

    cancelled = await _rpc(app).call("reviews.cancel", {"project_id": pid, "review_id": out["review_id"]})
    assert cancelled["cancelled"] is True and cancelled["state"] == "cancelled"
    release.set()
    job = await _wait_review(root, out["review_id"])

    assert job["status"] == "cancelled", f"取消之后还写了终态：{job['status']}"
    assert "done" not in _statuses(root), _statuses(root)
    assert job_store.read_review(str(root), out["review_id"]) is None, "取消之后不许再生成 review.json"
    assert [p["state"] for p in seen] == ["cancelled"], seen


async def test_task_that_lost_the_queued_cancel_race_does_nothing(app, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """queued → cancelled 竞态：任务醒来时已经不在 running，一眼收工（不跑轴、不补写终态、不补发事件）。"""
    _on(app, "review", "iteration", "project")
    root, pid = _project(app, tmp_path / "排队取消")
    rows = review_rpc.adds_of(str(root))[0]
    rec = next(r for r in rows if r["it_id"] == "it_0001")
    review_id = job_store.enqueue(str(root), project_id=pid, it_id="it_0001")["review_id"]
    assert job_store.cancel_if_pending(str(root), review_id)["cancelled"] is True  # 取消先赢（还在 queued）

    ran: list[int] = []
    monkeypatch.setattr(review_rpc, "run_rules", lambda ctx: ran.append(1) or [])
    seen = _spy(app, "review.updated")
    job = review_rpc.ReviewJob(project=project_row(app, pid), it_id="it_0001", review_id=review_id,
                               profile="default_reviewer", rec=rec, history=(), spec={}, resolved=None,
                               provider=None, provider_id="", is_cloud=False)
    await review_rpc._run_review(app, job)  # 派起来了，但任务流说它已经取消

    assert ran == [], "取消之后规则轴还在跑"
    assert _statuses(root) == ["queued", "cancelled"], _statuses(root)
    assert job_store.read_review(str(root), review_id) is None
    assert seen == [], "被取消抢先的那一路不该补发事件"


# ---------------------------------------------------------------- ⑤ 全局设置的失效广播


async def test_global_review_settings_broadcast_reaches_inheriting_projects(app, tmp_path: Path) -> None:
    """改全局设置：project.updated 的 project_id 是 "*"（继承全局的项目才知道要重拉）；项目级仍是项目号。"""
    _on(app, "review", "iteration", "project")
    _root, pid = _project(app, tmp_path / "全局设置")
    seen = _spy(app, "project.updated")

    await _rpc(app).call("reviews.settings.set", {"review_model_id": "m_global"})
    assert seen[-1] == {"project_id": "*", "change": "review_settings"}, seen

    await _rpc(app).call("reviews.settings.set", {"project_id": pid, "review_model_id": ""})
    assert seen[-1] == {"project_id": pid, "change": "review_settings"}, seen


__all__: list[str] = []
