# Agent Computer 子任务协议（core/src/pam/entry/agent_workers.py）的定向测试：
#   owner Core 原子 enqueue / 认证 node principal 领取与回调 / CAS 防重复 / 单调 attempt+fence+lease /
#   过期租约重排与 unknown 策略 / 取消与迟到 attempt 不得写回 / 指定节点离线只排队 / 输出限长与持久化。
# 全部用现有 app / rpc 夹具和合成节点（SimpleNamespace 连接），不访问真实数据、凭据或网络。
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

from pam.entry.agent_workers import (
    AgentWorkers,
    DEFAULT_LEASE_S,
    MAX_ERROR_BYTES,
    MAX_OUTPUT_BYTES,
    MAX_PAYLOAD_BYTES,
    ensure_schema,
    routes,
)
from pam.base.rpc_base import RpcError
from pam.entry.rpc import Rpc


class Clock:
    def __init__(self, t: float = 1_000_000.0) -> None:
        self.t = float(t)

    def __call__(self) -> float:
        return self.t


def node_conn(node_id: str, platform: str = "macos", *, internal: bool = False, node_ids=None):
    who = {"node_id": node_id, "platform": platform}
    if internal:
        who["internal"] = True
    return SimpleNamespace(who=who, platform=platform, node_ids=set(node_ids if node_ids is not None else {node_id}),
                           via="lan", public=False, origin=None)


def task_params(task_id: str, **over) -> dict:
    params = {
        "task_id": task_id,
        "parent_session_id": "main",
        "task_type": "agent.computer.subtask",
        "payload": {"instruction": "整理合成日志", "files": ["logs/a.txt"]},
        "required_capability": "agent.computer.dsh",
    }
    params.update(over)
    return params


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def workers(app, clock) -> AgentWorkers:
    ensure_schema(app.db)
    w = AgentWorkers(app, lease_s=10.0, clock=clock)
    app.agent_workers = w
    return w


@pytest.fixture
def rpc(app, workers) -> Rpc:
    r = Rpc(app, background=lambda c: None)
    missing = [route for route in routes(app) if not r.has(route.name)]
    if missing:
        r.register(missing)
    return r


def test_ensure_schema_is_idempotent_and_routes_declare_node_surface(app):
    ensure_schema(app.db)
    ensure_schema(app.db)
    tables = {r["name"] for r in app.db.all("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"agent_worker_tasks", "agent_worker_nodes"} <= tables

    registered = routes(app)
    names = [r.name for r in registered]
    assert len(names) == len(set(names))
    assert set(names) == {
        "agent_worker.enqueue", "agent_worker.register", "agent_worker.claim", "agent_worker.heartbeat", "agent_worker.progress",
        "agent_worker.complete", "agent_worker.fail", "agent_worker.unknown", "agent_worker.cancel",
        "agent_worker.unregister",
    }
    for route in registered:
        assert route.owner and route.kind in ("read", "write", "stream")
        assert route.params_schema is not None
    assert {r.audience for r in registered if r.name != "agent_worker.enqueue"} == {"node"}


async def test_authenticated_heartbeat_renews_and_returns_persisted_progress(app, workers, rpc, clock):
    clock.t = 2_000.0
    workers.register_node("node-a", ["agent.computer.dsh"])
    workers.enqueue("task-heartbeat", "main", "subtask", {"instruction": "合成任务"}, "agent.computer.dsh", target_node_id=None)
    claim = (await rpc.call("agent_worker.claim", {}, node_conn("node-a")))["task"]
    assert claim["attempt"] == 1 and claim["fence"] == 1

    await rpc.call("agent_worker.progress", {
        "task_id": "task-heartbeat", "attempt": 1, "fence": claim["fence"], "progress": {"phase": "running"},
    }, node_conn("node-a"))
    clock.t = 2_003.0
    reply = await rpc.call("agent_worker.heartbeat", {
        "task_id": "task-heartbeat", "attempt": 1, "fence": claim["fence"],
    }, node_conn("node-a"))
    assert reply == {
        "cancel_requested": False,
        "stale": False,
        "status": "running",
        "lease_seconds": 10.0,
        "progress": {"phase": "running"},
    }
    assert workers.get("task-heartbeat")["lease_expires_at"] == 2_013.0

    with pytest.raises(RpcError) as denied:
        await rpc.call("agent_worker.heartbeat", {
            "task_id": "task-heartbeat", "attempt": 1, "fence": claim["fence"],
        }, None)
    assert denied.value.code == "forbidden"


async def test_owner_enqueue_is_atomic_idempotent_and_validates(app, workers, rpc, clock):
    clock.t = 1_000.0
    p = task_params("task-enqueue", ttl_s=120.0, resume_policy="retry_safe")
    first = await rpc.call("agent_worker.enqueue", p, None)
    task = first["task"]
    assert task["task_id"] == "task-enqueue" and task["status"] == "queued"
    assert task["attempt"] == 0 and task["fence"] == 0 and task["lease_expires_at"] is None
    assert task["expires_at"] == 1_120.0 and task["payload"] == p["payload"]

    dup = await rpc.call("agent_worker.enqueue", {**p, "payload": {"files": ["logs/a.txt"], "instruction": "整理合成日志"}}, None)
    assert dup["task"]["task_id"] == "task-enqueue"
    assert dup["task"]["created_at"] == task["created_at"]
    assert app.db.one("SELECT COUNT(*) AS n FROM agent_worker_tasks WHERE task_id='task-enqueue'")["n"] == 1

    # 节点/非 owner Core 不能 enqueue
    with pytest.raises(RpcError) as e:
        await rpc.call("agent_worker.enqueue", task_params("task-node-enqueue"), node_conn("mac1"))
    assert e.value.code == "forbidden"

    # 重复 task_id 内容不同：冲突，不覆盖原任务
    with pytest.raises(RpcError) as e:
        workers.enqueue("task-enqueue", "main", "agent.computer.subtask", {"instruction": "改过了"},
                        "agent.computer.dsh", ttl_s=120.0, target_node_id=None)
    assert e.value.code == "conflict"
    assert workers.get("task-enqueue")["payload"]["instruction"] == "整理合成日志"

    # 参数校验：payload 必须是小 JSON 对象且不超过上限；策略/过期时间非法都拒
    for bad_payload in ([1, 2], "not-an-object", None):
        with pytest.raises(RpcError) as e:
            workers.enqueue("bad-payload", "main", "subtask", bad_payload, "cap", target_node_id=None)
        assert e.value.code == "bad_request"
    with pytest.raises(RpcError) as e:
        workers.enqueue("bad-payload-size", "main", "subtask", {"blob": "x" * (MAX_PAYLOAD_BYTES + 16)}, "cap", target_node_id=None)
    assert e.value.code == "bad_request"
    with pytest.raises(RpcError) as e:
        workers.enqueue("bad-nan", "main", "subtask", {"x": float("nan")}, "cap", target_node_id=None)
    assert e.value.code == "bad_request"
    with pytest.raises(RpcError) as e:
        workers.enqueue("bad-policy", "main", "subtask", {}, "cap", resume_policy="no-such-policy", target_node_id=None)
    assert e.value.code == "bad_request"
    with pytest.raises(RpcError) as e:
        workers.enqueue("bad-expiry", "main", "subtask", {}, "cap", expires_at=clock.t + 5, ttl_s=5, target_node_id=None)
    assert e.value.code == "bad_request"
    with pytest.raises(RpcError) as e:
        workers.enqueue("bad-ttl", "main", "subtask", {}, "cap", ttl_s=0, target_node_id=None)
    assert e.value.code == "bad_request"


async def test_node_principal_comes_only_from_authenticated_subject(app, workers, rpc, clock):
    clock.t = 2_000.0
    with pytest.raises(RpcError) as e:
        await rpc.call("agent_worker.claim", {}, None)
    assert e.value.code == "forbidden"
    # 空 who + node_ids 回退不能当认证主体；内部登录 / core peer / 内部节点名单都拒
    bad_conns = [
        SimpleNamespace(who={}, node_ids={"mac1"}, via="lan", public=False, origin=None),
        SimpleNamespace(who={"node_id": ""}, node_ids={"mac1"}, via="lan", public=False, origin=None),
        node_conn("mac1", "macos", internal=True),
        node_conn("core-1", "core"),
        node_conn("drv-chat", "web"),
        node_conn("mac-x", "not-a-platform"),
        node_conn("mac-x", ""),
    ]
    for conn in bad_conns:
        expected = "denied" if conn.who.get("platform") == "core" else "forbidden"
        with pytest.raises(RpcError) as e:
            await rpc.call("agent_worker.claim", {}, conn)
        assert e.value.code == expected
        with pytest.raises(RpcError) as e:
            await rpc.call("agent_worker.register", {"capabilities": ["agent.computer.dsh"]}, conn)
        assert e.value.code == expected

    # 报文里自称的 node_id 不是主体：严格 schema 拒未知键；注册只能写自己的节点
    with pytest.raises(RpcError) as e:
        await rpc.call("agent_worker.claim", {"node_id": "mac1"}, node_conn("mac2"))
    assert e.value.code == "bad_request"
    with pytest.raises(RpcError) as e:
        await rpc.call("agent_worker.register", {"capabilities": ["x"], "node_id": "mac1"}, node_conn("mac2"))
    assert e.value.code == "bad_request"
    res = await rpc.call("agent_worker.register", {"capabilities": ["agent.computer.dsh"], "max_concurrency": 2},
                         node_conn("mac1"))
    assert res["node"]["node_id"] == "mac1" and res["node"]["capabilities"] == ["agent.computer.dsh"]
    assert res["node"]["max_concurrency"] == 2


async def test_cli_register_renew_select_and_claim_without_a_default_limit(workers, rpc, clock):
    caps = ["agent.computer.dsh", "agent.computer.codex"]
    conn = node_conn("mac")
    workers.register_node("mac", caps, 5)
    for params in ({"capabilities": caps}, {"capabilities": caps, "max_concurrency": None}):
        registered = await rpc.call("agent_worker.register", params, conn)
        assert registered["node"]["max_concurrency"] is None
    assert workers.renew_node("mac")["max_concurrency"] is None
    for i in range(65):
        tid = f"cli-{i}"
        workers.enqueue(**task_params(tid, required_capability=caps[i % 2]))
        assert workers.claim("mac")["task_id"] == tid
    snapshot = workers.worker_snapshot()[0]
    assert (snapshot["max_concurrency"], snapshot["active"], snapshot["available"]) == (None, 65, None)
    assert workers.select_candidate_for_executors(None, None, {"mac"}) == ("mac", caps[0])
    workers.enqueue(**task_params("next"))
    assert workers.register_node("mac", caps, 65)["max_concurrency"] == 65
    assert workers.select_candidate_for_executors(None, None, {"mac"}) is None
    assert workers.claim("mac") is None
    workers.register_node("mac", caps)
    clock.t += workers.node_lease_s + 1
    assert workers.claim("mac") is None
    assert workers.worker_snapshot()[0]["available"] == 0


async def test_claim_matches_capability_and_offline_target_stays_queued(app, workers, rpc, clock):
    clock.t = 3_000.0
    workers.register_node("node-a", ["agent.computer.dsh"], max_concurrency=2)
    await rpc.call("agent_worker.register", {"capabilities": ["cap.other"], "max_concurrency": 2}, node_conn("node-b"))
    workers.enqueue("task-cap", "main", "agent.computer.subtask", {"instruction": "做 A"}, "agent.computer.dsh", target_node_id=None)
    workers.enqueue("task-target", "main", "agent.computer.subtask", {"instruction": "做 B"}, "cap.other",
                    target_node_id="node-offline")

    # node-b 能力不匹配 cap 任务，也不能拿指定给离线 node-offline 的任务
    res = await rpc.call("agent_worker.claim", {}, node_conn("node-b"))
    assert res["task"] is None
    assert workers.get("task-cap")["status"] == "queued"
    target = workers.get("task-target")
    assert target["status"] == "queued" and target["attempt"] == 0 and target["target_node_id"] == "node-offline"

    # node-a 拿到自己的匹配任务，拿不到指定给别的设备的
    claimed = (await rpc.call("agent_worker.claim", {}, node_conn("node-a")))["task"]
    assert claimed["task_id"] == "task-cap" and claimed["attempt"] == 1 and claimed["fence"] == 1
    assert claimed["worker_node_id"] == "node-a"
    assert claimed["lease_expires_at"] == 3_000.0 + 10.0
    assert (await rpc.call("agent_worker.claim", {}, node_conn("node-a")))["task"] is None
    still = workers.get("task-target")
    assert still["status"] == "queued" and still["attempt"] == 0 and still["worker_node_id"] is None

    # 指定节点自己连上来后仍能领取，且只有它拿到
    await rpc.call("agent_worker.register", {"capabilities": ["cap.other"], "max_concurrency": 1}, node_conn("node-offline"))
    got = (await rpc.call("agent_worker.claim", {}, node_conn("node-offline")))["task"]
    assert got["task_id"] == "task-target" and got["worker_node_id"] == "node-offline"

    # 能力也可复用既有 nodes 命令表的登记（不另建一套身份/能力声明）
    app.nodes.register("node-cmd", "合成命令节点", "macos", [{"name": "agent.computer.dsh"}], None)
    workers.enqueue("task-cmd", "main", "agent.computer.subtask", {"instruction": "做 C"}, "agent.computer.dsh", target_node_id=None)
    res = await rpc.call("agent_worker.claim", {}, node_conn("node-cmd"))
    assert res["task"]["task_id"] == "task-cmd" and res["task"]["attempt"] == 1
    workers.enqueue(**task_params("task-cmd-2", target_node_id="node-cmd"))
    assert workers.claim("node-cmd")["task_id"] == "task-cmd-2"


async def test_claim_cas_prevents_double_claim_and_preserves_attempt(app, workers, rpc, clock):
    clock.t = 4_000.0
    workers.register_node("node-a", ["agent.computer.dsh"], max_concurrency=4)
    workers.register_node("node-b", ["agent.computer.dsh"], max_concurrency=4)
    workers.enqueue("task-one", "main", "subtask", {"instruction": "一"}, "agent.computer.dsh", target_node_id=None)
    a, b = await asyncio.gather(
        rpc.call("agent_worker.claim", {}, node_conn("node-a")),
        rpc.call("agent_worker.claim", {}, node_conn("node-a")),
    )
    got = [x["task"] for x in (a, b) if x["task"] is not None]
    assert len(got) == 1 and got[0]["task_id"] == "task-one"
    assert got[0]["attempt"] == 1 and got[0]["fence"] == 1
    row = workers.get("task-one")
    assert row["status"] == "running" and row["attempt"] == 1 and row["fence"] == 1
    assert (await rpc.call("agent_worker.claim", {}, node_conn("node-b")))["task"] is None
    assert workers.get("task-one")["attempt"] == 1

    workers.enqueue("task-two", "main", "subtask", {"instruction": "二"}, "agent.computer.dsh", target_node_id=None)
    a, b = await asyncio.gather(
        rpc.call("agent_worker.claim", {}, node_conn("node-a")),
        rpc.call("agent_worker.claim", {}, node_conn("node-b")),
    )
    got = [x["task"] for x in (a, b) if x["task"] is not None]
    assert len(got) == 1 and got[0]["task_id"] == "task-two"
    assert workers.get("task-two")["attempt"] == 1 and workers.get("task-two")["fence"] == 1
    assert (await rpc.call("agent_worker.claim", {}, node_conn("node-a")))["task"] is None


async def test_lease_expiry_retry_safe_is_monotonic_and_rejects_late_attempt(app, workers, rpc, clock):
    clock.t = 5_000.0
    workers.register_node("node-a", ["agent.computer.dsh"], max_concurrency=4)
    workers.enqueue("task-retry", "main", "subtask", {"instruction": "重试"}, "agent.computer.dsh",
                    resume_policy="retry_safe", max_attempts=3, target_node_id=None)
    first = (await rpc.call("agent_worker.claim", {}, node_conn("node-a")))["task"]
    assert first["attempt"] == 1 and first["fence"] == 1 and first["lease_expires_at"] == 5_010.0

    # progress 持久化并续租
    clock.t = 5_001.0
    progressed = await rpc.call("agent_worker.progress", {
        "task_id": "task-retry", "attempt": 1, "fence": 1, "progress": {"step": 1},
    }, node_conn("node-a"))
    assert progressed["task"]["progress"] == {"step": 1}
    assert progressed["task"]["lease_expires_at"] == 5_011.0

    # 租约过期后、重排前：迟到 attempt 不能写回，状态不变
    clock.t = 5_012.0
    with pytest.raises(RpcError) as e:
        await rpc.call("agent_worker.complete", {
            "task_id": "task-retry", "attempt": 1, "fence": 1, "result": {"ok": True},
        }, node_conn("node-a"))
    assert e.value.code == "conflict" and e.value.extra.get("reason") == "lease_expired"
    # get() 会主动清算到期租约。直接查库，单独验证被拒的回包没有改动旧代任务。
    row = app.db.one("SELECT status, attempt, fence, result_json FROM agent_worker_tasks WHERE task_id=?", ("task-retry",))
    assert row == {"status": "running", "attempt": 1, "fence": 1, "result_json": None}

    # claim 在同一个 CAS 事务里重排 + 再领取；attempt / fence 单调递增
    second = (await rpc.call("agent_worker.claim", {}, node_conn("node-a")))["task"]
    assert second["task_id"] == "task-retry"
    assert second["attempt"] == 2 and second["fence"] > first["fence"]
    assert second["lease_expires_at"] == 5_022.0
    assert second["progress"] is None
    old_heartbeat = await rpc.call("agent_worker.heartbeat", {
        "task_id": "task-retry", "attempt": first["attempt"], "fence": first["fence"],
    }, node_conn("node-a"))
    assert old_heartbeat["stale"] is True and old_heartbeat["status"] == "running"

    # 已取消/迟到 attempt 的所有写回路径都拒；状态保持在 attempt 2 running
    for method, extra in (
        ("progress", {"progress": {"step": 99}}),
        ("complete", {"result": {"late": True}}),
        ("fail", {"error": "late"}),
        ("unknown", {"error": "late"}),
        ("cancel", {"reason": "late"}),
    ):
        with pytest.raises(RpcError) as e:
            await rpc.call(f"agent_worker.{method}", {
                "task_id": "task-retry", "attempt": 1, "fence": 1, **extra,
            }, node_conn("node-a"))
        assert e.value.code == "conflict", method
        current = workers.get("task-retry")
        assert current["status"] == "running" and current["attempt"] == 2 and current["worker_node_id"] == "node-a"
        assert current["result"] is None and current["progress"] is None

    done = await rpc.call("agent_worker.complete", {
        "task_id": "task-retry", "attempt": 2, "fence": second["fence"], "result": {"ok": True},
    }, node_conn("node-a"))
    assert done["task"]["status"] == "completed" and done["task"]["result"] == {"ok": True}


async def test_lease_expiry_unknown_policy_attempt_cap_and_task_expiry(app, workers, rpc, clock):
    clock.t = 6_000.0
    workers.register_node("node-a", ["agent.computer.dsh"], max_concurrency=4)
    workers.register_node("node-b", ["agent.computer.dsh"], max_concurrency=4)

    # 结果未知的外部动作：租约过期只回 unknown，不自动重排
    workers.enqueue("task-unknown-exp", "main", "subtask", {"instruction": "外部动作"}, "agent.computer.dsh",
                    resume_policy="unknown", target_node_id=None)
    first = (await rpc.call("agent_worker.claim", {}, node_conn("node-a")))["task"]
    assert first["attempt"] == 1 and first["fence"] == 1
    clock.t = 6_011.0
    res = await rpc.call("agent_worker.claim", {}, node_conn("node-b"))
    assert res["task"] is None
    row = workers.get("task-unknown-exp")
    assert row["status"] == "unknown" and row["attempt"] == 1 and row["fence"] == 2
    assert "lease_expired" in row["error"]
    with pytest.raises(RpcError) as e:
        await rpc.call("agent_worker.complete", {
            "task_id": "task-unknown-exp", "attempt": 1, "fence": 1, "result": {},
        }, node_conn("node-a"))
    assert e.value.code == "conflict"
    assert workers.get("task-unknown-exp")["status"] == "unknown"

    # retry_safe 但有 attempt 上限：达到上限后过期租约标记 failed，不再发新 attempt
    workers.enqueue("task-max-attempt", "main", "subtask", {"instruction": "最多一次"}, "agent.computer.dsh",
                    resume_policy="retry_safe", max_attempts=1, lease_s=5.0, target_node_id=None)
    c1 = (await rpc.call("agent_worker.claim", {}, node_conn("node-a")))["task"]
    assert c1["task_id"] == "task-max-attempt" and c1["attempt"] == 1
    clock.t += 6.0
    res = await rpc.call("agent_worker.claim", {}, node_conn("node-b"))
    assert res["task"] is None
    row = workers.get("task-max-attempt")
    assert row["status"] == "failed" and row["error"] == "lease_expired" and row["attempt"] == 1 and row["fence"] == 2

    # 任务自身 expires 过期：queued 变成 expired，不再被领取
    workers.enqueue("task-expire", "main", "subtask", {"instruction": "过期"}, "agent.computer.dsh", ttl_s=5.0, target_node_id=None)
    clock.t += 6.0
    res = await rpc.call("agent_worker.claim", {}, node_conn("node-a"))
    assert res["task"] is None
    row = workers.get("task-expire")
    assert row["status"] == "expired" and row["error"] == "expired" and row["attempt"] == 0


async def test_terminal_transitions_duplicate_receipts_and_wrong_node(app, workers, rpc, clock):
    clock.t = 7_000.0
    workers.register_node("node-a", ["agent.computer.dsh"], max_concurrency=4)
    workers.register_node("node-b", ["agent.computer.dsh"], max_concurrency=4)

    # complete + 重复回执去重（按 task_id / attempt / fence，不改写原结果）
    workers.enqueue("task-done", "main", "subtask", {"instruction": "完成"}, "agent.computer.dsh", target_node_id=None)
    claim = (await rpc.call("agent_worker.claim", {}, node_conn("node-a")))["task"]
    done = await rpc.call("agent_worker.complete", {
        "task_id": "task-done", "attempt": 1, "fence": claim["fence"], "result": {"summary": "完成"},
    }, node_conn("node-a"))
    assert done["task"]["status"] == "completed" and done["task"]["result"] == {"summary": "完成"}
    assert done["task"]["lease_expires_at"] is None and done["task"]["finished_at"] == 7_000.0
    stamp = done["task"]["updated_at"]
    clock.t += 1.0
    dup = await rpc.call("agent_worker.complete", {
        "task_id": "task-done", "attempt": 1, "fence": claim["fence"], "result": {"summary": "另一份"},
    }, node_conn("node-a"))
    assert dup["task"]["result"] == {"summary": "完成"} and dup["task"]["updated_at"] == stamp
    with pytest.raises(RpcError) as e:
        await rpc.call("agent_worker.progress", {
            "task_id": "task-done", "attempt": 1, "fence": claim["fence"], "progress": {"step": 2},
        }, node_conn("node-a"))
    assert e.value.code == "conflict"

    # fail
    workers.enqueue("task-fail", "main", "subtask", {"instruction": "失败"}, "agent.computer.dsh", target_node_id=None)
    claim = (await rpc.call("agent_worker.claim", {}, node_conn("node-a")))["task"]
    failed = await rpc.call("agent_worker.fail", {
        "task_id": "task-fail", "attempt": 1, "fence": claim["fence"], "error": "合成错误",
    }, node_conn("node-a"))
    assert failed["task"]["status"] == "failed" and failed["task"]["error"] == "合成错误"
    dup_fail = await rpc.call("agent_worker.fail", {
        "task_id": "task-fail", "attempt": 1, "fence": claim["fence"], "error": "另一个错误",
    }, node_conn("node-a"))
    assert dup_fail["task"]["error"] == "合成错误"
    with pytest.raises(RpcError) as e:
        await rpc.call("agent_worker.complete", {
            "task_id": "task-fail", "attempt": 1, "fence": claim["fence"], "result": {},
        }, node_conn("node-a"))
    assert e.value.code == "conflict"

    # unknown
    workers.enqueue("task-unknown", "main", "subtask", {"instruction": "未知"}, "agent.computer.dsh", target_node_id=None)
    claim = (await rpc.call("agent_worker.claim", {}, node_conn("node-a")))["task"]
    unknown = await rpc.call("agent_worker.unknown", {
        "task_id": "task-unknown", "attempt": 1, "fence": claim["fence"], "error": "外部结果未知",
    }, node_conn("node-a"))
    assert unknown["task"]["status"] == "unknown" and unknown["task"]["error"] == "外部结果未知"
    dup_unknown = await rpc.call("agent_worker.unknown", {
        "task_id": "task-unknown", "attempt": 1, "fence": claim["fence"], "error": "改一下",
    }, node_conn("node-a"))
    assert dup_unknown["task"]["error"] == "外部结果未知"
    assert (await rpc.call("agent_worker.claim", {}, node_conn("node-b")))["task"] is None

    # 别的节点不能冒领回执
    workers.enqueue("task-ownership", "main", "subtask", {"instruction": "归属"}, "agent.computer.dsh", target_node_id=None)
    claim = (await rpc.call("agent_worker.claim", {}, node_conn("node-a")))["task"]
    with pytest.raises(RpcError) as e:
        await rpc.call("agent_worker.complete", {
            "task_id": "task-ownership", "attempt": 1, "fence": claim["fence"], "result": {},
        }, node_conn("node-b"))
    assert e.value.code == "forbidden"
    assert workers.get("task-ownership")["status"] == "running"


async def test_cancel_revokes_lease_and_blocks_writeback(app, workers, rpc, clock):
    clock.t = 8_000.0
    workers.register_node("node-a", ["agent.computer.dsh"], max_concurrency=4)
    workers.register_node("node-b", ["agent.computer.dsh"], max_concurrency=4)

    # owner Core 取消 queued：直接 cancelled，不发出去
    workers.enqueue("task-queued-cancel", "main", "subtask", {"instruction": "排队取消"}, "agent.computer.dsh", target_node_id=None)
    cancelled = await rpc.call("agent_worker.cancel", {"task_id": "task-queued-cancel", "reason": "用户停止"}, None)
    assert cancelled["task"]["status"] == "cancelled" and cancelled["task"]["cancel_reason"] == "用户停止"
    assert cancelled["task"]["fence"] == 1 and cancelled["task"]["finished_at"] == 8_000.0
    assert (await rpc.call("agent_worker.claim", {}, node_conn("node-a")))["task"] is None
    repeat = await rpc.call("agent_worker.cancel", {"task_id": "task-queued-cancel", "reason": "再来一次"}, None)
    assert repeat["task"]["status"] == "cancelled" and repeat["task"]["cancel_reason"] == "用户停止"
    assert repeat["task"]["fence"] == 1

    # owner Core 取消 running：撤销租约并推进 fence，迟到 attempt 不能写回
    workers.enqueue("task-running-cancel", "main", "subtask", {"instruction": "运行取消"}, "agent.computer.dsh", target_node_id=None)
    claim = (await rpc.call("agent_worker.claim", {}, node_conn("node-a")))["task"]
    assert claim["attempt"] == 1 and claim["fence"] == 1
    cancelled = await rpc.call("agent_worker.cancel", {"task_id": "task-running-cancel", "reason": "用户停止"}, None)
    assert cancelled["task"]["status"] == "cancelled" and cancelled["task"]["fence"] == 2
    assert cancelled["task"]["lease_expires_at"] is None and cancelled["task"]["finished_at"] == 8_000.0
    heartbeat = await rpc.call("agent_worker.heartbeat", {
        "task_id": "task-running-cancel", "attempt": claim["attempt"], "fence": claim["fence"],
    }, node_conn("node-a"))
    assert heartbeat["cancel_requested"] is True and heartbeat["stale"] is False
    assert heartbeat["status"] == "cancelled" and heartbeat["lease_seconds"] is None
    wrong_worker = await rpc.call("agent_worker.heartbeat", {
        "task_id": "task-running-cancel", "attempt": claim["attempt"], "fence": claim["fence"],
    }, node_conn("node-b"))
    assert wrong_worker["cancel_requested"] is False and wrong_worker["stale"] is True
    for method, extra in (
        ("progress", {"progress": {"step": 1}}),
        ("complete", {"result": {}}),
        ("fail", {"error": "late"}),
        ("unknown", {"error": "late"}),
    ):
        with pytest.raises(RpcError) as e:
            await rpc.call(f"agent_worker.{method}", {
                "task_id": "task-running-cancel", "attempt": 1, "fence": 1, **extra,
            }, node_conn("node-a"))
        assert e.value.code in ("conflict", "forbidden"), method
        assert workers.get("task-running-cancel")["status"] == "cancelled"
    assert (await rpc.call("agent_worker.claim", {}, node_conn("node-a")))["task"] is None

    # 节点取消自己的当前 attempt；别的节点不能取消
    workers.enqueue("task-node-cancel", "main", "subtask", {"instruction": "节点取消"}, "agent.computer.dsh", target_node_id=None)
    claim = (await rpc.call("agent_worker.claim", {}, node_conn("node-a")))["task"]
    with pytest.raises(RpcError) as e:
        await rpc.call("agent_worker.cancel", {
            "task_id": "task-node-cancel", "attempt": 1, "fence": claim["fence"], "reason": "别的节点",
        }, node_conn("node-b"))
    assert e.value.code == "forbidden"
    by_node = await rpc.call("agent_worker.cancel", {
        "task_id": "task-node-cancel", "attempt": 1, "fence": claim["fence"], "reason": "节点停止",
    }, node_conn("node-a"))
    assert by_node["task"]["status"] == "cancelled" and by_node["task"]["fence"] == 2
    with pytest.raises(RpcError) as e:
        await rpc.call("agent_worker.cancel", {"task_id": "task-node-cancel", "reason": "缺 attempt/fence"},
                       node_conn("node-a"))
    assert e.value.code == "bad_request"

    # 终态不被 cancel 覆盖
    workers.enqueue("task-completed-cancel", "main", "subtask", {"instruction": "已完成"}, "agent.computer.dsh", target_node_id=None)
    claim = (await rpc.call("agent_worker.claim", {}, node_conn("node-a")))["task"]
    done = await rpc.call("agent_worker.complete", {
        "task_id": "task-completed-cancel", "attempt": 1, "fence": claim["fence"], "result": {"ok": True},
    }, node_conn("node-a"))
    after = await rpc.call("agent_worker.cancel", {"task_id": "task-completed-cancel", "reason": "晚到取消"}, None)
    assert after["task"]["status"] == "completed" and after["task"]["result"] == {"ok": True}
    assert after["task"]["fence"] == done["task"]["fence"]


async def test_heartbeat_restart_cancel_race_keeps_original_worker_fenced(app, workers, rpc, clock):
    clock.t = 9_000.0
    workers.register_node("node-a", ["agent.computer.dsh"])
    workers.register_node("node-b", ["agent.computer.dsh"])
    workers.enqueue("task-heartbeat-race", "main", "subtask", {"instruction": "竞态"}, "agent.computer.dsh", target_node_id=None)
    claim = (await rpc.call("agent_worker.claim", {}, node_conn("node-a")))["task"]

    # A new service object represents Core restart; task and fencing state are read from the same durable DB.
    restarted = AgentWorkers(app, lease_s=10.0, clock=clock)
    app.agent_workers = restarted
    heartbeat_params = {"task_id": "task-heartbeat-race", "attempt": claim["attempt"], "fence": claim["fence"]}
    beat, cancelled = await asyncio.gather(
        rpc.call("agent_worker.heartbeat", heartbeat_params, node_conn("node-a")),
        rpc.call("agent_worker.cancel", {"task_id": "task-heartbeat-race", "reason": "owner-stop"}, None),
    )
    assert cancelled["task"]["status"] == "cancelled"
    assert (beat["cancel_requested"] is True) or (beat["stale"] is False and beat["status"] == "running")

    # Any heartbeat after the owner cancellation observes cancellation and cannot extend the lease.
    after_cancel = await rpc.call("agent_worker.heartbeat", heartbeat_params, node_conn("node-a"))
    assert after_cancel["cancel_requested"] is True
    assert after_cancel["lease_seconds"] is None
    assert restarted.get("task-heartbeat-race")["lease_expires_at"] is None
    assert (await rpc.call("agent_worker.claim", {}, node_conn("node-b")))["task"] is None


async def test_output_is_bounded_and_state_persists_across_service_instances(app, workers, rpc, clock):
    clock.t = 9_000.0
    workers.register_node("node-a", ["agent.computer.dsh"], max_concurrency=4)
    workers.enqueue("task-big", "main", "subtask", {"instruction": "大输出"}, "agent.computer.dsh", target_node_id=None)
    claim = (await rpc.call("agent_worker.claim", {}, node_conn("node-a")))["task"]

    huge_text = "字" * (MAX_OUTPUT_BYTES * 2)
    prog = await rpc.call("agent_worker.progress", {
        "task_id": "task-big", "attempt": 1, "fence": claim["fence"], "progress": {"blob": huge_text},
    }, node_conn("node-a"))
    assert prog["task"]["progress"]["truncated"] is True
    raw_progress = app.db.one("SELECT progress_json FROM agent_worker_tasks WHERE task_id='task-big'")["progress_json"]
    assert len(raw_progress.encode("utf-8")) <= MAX_OUTPUT_BYTES

    done = await rpc.call("agent_worker.complete", {
        "task_id": "task-big", "attempt": 1, "fence": claim["fence"], "result": {"blob": huge_text},
    }, node_conn("node-a"))
    assert done["task"]["result"]["truncated"] is True
    raw_result = app.db.one("SELECT result_json FROM agent_worker_tasks WHERE task_id='task-big'")["result_json"]
    assert len(raw_result.encode("utf-8")) <= MAX_OUTPUT_BYTES

    workers.enqueue("task-big-error", "main", "subtask", {"instruction": "大错误"}, "agent.computer.dsh", target_node_id=None)
    claim2 = (await rpc.call("agent_worker.claim", {}, node_conn("node-a")))["task"]
    failed = await rpc.call("agent_worker.fail", {
        "task_id": "task-big-error", "attempt": 1, "fence": claim2["fence"], "error": huge_text,
    }, node_conn("node-a"))
    assert len(failed["task"]["error"].encode("utf-8")) <= MAX_ERROR_BYTES
    assert failed["task"]["error"].endswith("…")

    # 新实例 + 再 ensure_schema 仍读到同一份持久状态（模块不在内存保存任务）
    ensure_schema(app.db)
    fresh = AgentWorkers(app)
    assert fresh.lease_s == DEFAULT_LEASE_S
    assert fresh.get("task-big")["status"] == "completed"
    assert fresh.get("task-big")["result"]["truncated"] is True
    assert fresh.get("task-big-error")["status"] == "failed"
    assert fresh.get("task-big-error")["error"].endswith("…")
    # 输出超限已被截断，重复 ensure_schema 不引入新表/丢列
    raw = json.loads(raw_result)
    assert raw["truncated"] is True and isinstance(raw["preview"], str)
