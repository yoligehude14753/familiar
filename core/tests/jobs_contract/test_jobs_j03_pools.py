# LLM 任务管理器 · 步 3 契约：池的账（docs/design/task-system.md）。
# J3 池的「已用」＝登记表之和并和 owner 的数对得上；J6 总数闸；J7 活跃并发；J8 交办只计数；J9 池互相独立；J20 单一登记表（静态：全仓限额读取点都在池表里）。
# J6–J8 的场景在「全关 / 观察 / 影子 / 以登记表为准 / 闸门并入 / 并入 + 以登记表为准 / 全开」各种开法下各跑一遍，结果必须一字不差（步 3、4 不改任何准入行为）。
from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest
from jobs_contract_helpers import Clock, set_flags

from pam.model import concurrency, model_gate
from pam.base import design
from pam.jobs import run_center
from pam.jobs import admission, native
from pam.jobs import pools

SRC = Path(pools.__file__).resolve().parents[1]
MODES = {"off": {}, "observe": {"observe": True}, "shadow": {"pools__shadow": True}, "authoritative": {"pools__authoritative": True},
         "gate": {"gate_on_registry": True}, "gate+authoritative": {"gate_on_registry": True, "pools__authoritative": True},
         "all": {"observe": True, "pools__shadow": True, "pools__authoritative": True, "gate_on_registry": True}}


@pytest.fixture(params=sorted(MODES))
def gate(app, monkeypatch, request):
    set_flags(monkeypatch, **MODES[request.param])
    monkeypatch.setattr(concurrency, "n_of", lambda a: 4)
    app.compute_share.shared_cap = 2  # 最佳 4、朋友 2 → best_own 2 → 最大并发 4 → 总数上限 8
    clock = Clock()
    g = app.job_manager.gate
    g.clock, g._boot = clock, clock()
    g.tickets.clear()
    g.test_clock = clock
    g._swept = float("inf")
    g.mode = request.param
    return g


def fill(g, n, kind="loop", rank="routine", prefix="t"):
    keys = [f"{prefix}{i}" for i in range(n)]
    for k in keys:
        assert g.request(kind, k, k, rank=rank) is True, k
    return keys


# ---------- J6 总数闸（四种开法一个结果） ----------
def test_j6_total_cap_and_the_order_things_leave_the_queue(gate):
    g = gate
    ks = fill(g, 8)
    trace = [g.in_flight()]
    trace += [g.request("proactive_work", "w1", "w1", rank="proactive"), g.request("loop", "r1", "r1", rank="routine"), g.request("ingest", "i1", "i1", rank="idle")]
    trace += [g.request("scheduled", "d1", "d1", rank="delegated"), g.in_flight(), [t.key for t in g.waiting()]]  # 交办的不排队：超出上限也计数
    g.release(ks[0])
    trace.append(g.request("proactive_work", "w1", "w1", rank="proactive"))   # 只空出一个但还没到：in_flight 8 = 上限
    g.release(ks[1])
    trace.append(g.request("proactive_work", "w1", "w1", rank="proactive"))   # 主动排在最前，先补上
    trace.append(g.request("loop", "r1", "r1", rank="routine"))               # 上限又满了
    g.release(ks[2])
    g.release(ks[3])
    trace.append(g.request("ingest", "i1", "i1", rank="idle"))                # 前面还有 r1：free 2 > ahead 1，闲时也能上
    trace.append(g.request("loop", "r1", "r1", rank="routine"))
    trace += [g.in_flight(), [t.key for t in g.waiting()]]
    assert trace == [8, False, False, False, True, 9, ["w1", "r1", "i1"], False, True, False, True, True, 8, []]


def test_j6_shrinking_capacity_never_touches_what_is_running(gate, monkeypatch):
    g = gate
    fill(g, 8)
    monkeypatch.setattr(concurrency, "n_of", lambda a: 3)
    assert g.capacity().total_cap == 4 and g.in_flight() == 8
    assert g.request("loop", "late", "late", rank="routine") is False
    assert len([t for t in g.tickets.values() if t.state == admission.HELD]) == 8


# ---------- J7 活跃并发 ----------
def test_j7_parked_do_not_count_as_active_and_busy_blocks_new_compute_work(gate, monkeypatch):
    g = gate
    eng = {"mine": 0, "friends": 0, "waiting": 0, "waiting_friends": 0, "owners": set(), "prefill": 0, "streaming": 0}
    monkeypatch.setattr(g, "engine", lambda: eng)
    fill(g, 5)
    assert g.split(eng) == {"computing": 0, "starting": 5, "parked": 0}       # 刚放行 30 秒内先按各占 1 个
    g.test_clock.t += 31
    assert g.split(eng) == {"computing": 0, "starting": 0, "parked": 5}       # 没调过模型又过了宽限：在等工具 / 审批，不计活跃
    eng["mine"] = 8                                                           # 推理端真在算 8 个：到了活跃上限（借满：8）
    assert g.request("loop", "x", "x", rank="routine") is False and g.tickets["x"].reason == "busy"
    eng["mine"] = 3
    assert g.request("loop", "x", "x", rank="routine") is True
    assert g.in_flight() == 6
    trace = (g.active_cap(g.capacity(), eng), g.load(eng))
    assert trace == (8, 4)  # 3 个在算 + 刚放行的 x 先按 1 个占着


# ---------- J8 交办只计数、不排队 ----------
def test_j8_delegated_work_is_counted_never_queued(gate, monkeypatch):
    g = gate
    for k, st in (("phone", "running"), ("browser", "running"), ("subagent", "running"), ("workflow", "queued"), ("command", "running")):
        native.put_delegated(g.app, k, f"{k}1", title=k, state=st, session_id="s1", started_at=1_000.0)
    fill(g, 4)
    assert g.in_flight() == 8                                                  # 4 + 在做的 4；排着没开始的不算
    assert g.request("loop", "r1", "r1", rank="routine") is False              # 总数满了：后台的排队
    assert g.request("scheduled", "rem", "提醒", rank="delegated") is True     # 交办（提醒）：超出也放行，只计数
    assert g.in_flight() == 9 and [t.key for t in g.waiting()] == ["r1"]
    assert g.tickets["rem"].state == admission.HELD


# ---------- J3 池的账 ----------
async def test_j9_a_full_pool_only_blocks_that_pool(app, monkeypatch):
    set_flags(monkeypatch, pools__shadow=True)
    monkeypatch.setattr(concurrency, "n_of", lambda a: 4)
    app.compute_share.shared_cap = 2
    jm = app.job_manager
    for i in range(2):  # 用户的定时运行把执行资源 scheduled 占满
        await run_center.Slot(app, "scheduled", f"run-{i}").acquire()
    reg = jm.registry
    assert pools.POOLS["scheduled"].owner_used(app) == 2 and reg.used("bg_agent") == 0 and reg.used("subagent") == 0
    assert pools.POOLS["scheduled"].limit(app) == 2 and not jm.resources.has_room("scheduled")
    assert app.background.free() == app.background.capacity()                    # 后台位不受影响
    assert app.job_manager.gate.request("loop", "g1", "目标", rank="routine") is True    # 在办总数（闸门）也不受 scheduled 池的数影响


# ---------- J20 单一登记表（静态） ----------
def _src_files():
    return [p for p in SRC.rglob("*.py") if "/jobs/" not in p.as_posix().replace(str(SRC), "")]


KEY_RE = re.compile(r"""(?:run_center\.limit|\bruns|limit)\(\s*"((?:runs|phone)\.[A-Za-z0-9_]+)"|policy\("runs"\)\.get\(\s*"((?:runs|phone)\.[A-Za-z0-9_]+)\"""")


def test_j20_every_limit_read_point_in_the_repo_has_a_pool_or_a_stated_reason():
    seen: dict[str, list[str]] = {}
    for p in _src_files():
        for m in KEY_RE.finditer(p.read_text()):
            seen.setdefault(m.group(1) or m.group(2), []).append(p.name)
    assert seen, "扫描没找到任何读取点：正则坏了"
    missing = {k: v for k, v in seen.items() if k not in pools.KEY_MAP}
    assert not missing, f"这些并发 / 名额上限的读取点没登记进 pam.jobs.pools.KEY_MAP（对到池，或写明 env: / n/a: 的原因）：{missing}"


def test_j20_every_key_in_the_runs_and_phone_sections_is_in_the_pool_map():
    raw = tomllib.loads((SRC / "prompts" / "policies" / "runs.toml").read_text())
    keys = [f"runs.{k}" for k in raw["runs"]] + [f"phone.{k}" for k in raw["phone"]]
    missing = [k for k in keys if k not in pools.KEY_MAP]
    assert not missing, f"runs.toml 里新增的键没登记进 KEY_MAP：{missing}"


def test_j20_every_pool_key_maps_back_to_its_pool_and_every_mapped_pool_exists():
    for name, p in pools.POOLS.items():
        for k in p.keys:
            if k.startswith(("runs.", "phone.")):
                assert pools.pool_of_key(k) == name, (name, k)
    for k, v in pools.KEY_MAP.items():
        assert v.startswith(("env:", "n/a:")) or v in pools.POOLS, (k, v)


def test_j20_every_pool_has_a_limit_reader_and_a_stated_reason_when_it_has_no_counter(app):
    for name, p in pools.POOLS.items():
        assert callable(p.limit), name
        assert p.limit(app) is None or isinstance(p.limit(app), int), name
        if p.owner_used is None:
            assert p.note, f"{name} 没有现占数计数器，要在 note 里写清下一阶段怎么补"


SEMAPHORES = {"model/engines.py": 1, "workflows/__init__.py": 1}  # 旧的白名单：迁完一个删一个


def test_j20_no_new_module_level_semaphores_outside_the_whitelist():
    got: dict[str, int] = {}
    for p in _src_files():
        n = len(re.findall(r"\bSemaphore\(", p.read_text()))
        if n:
            got[p.relative_to(SRC).as_posix()] = n
    assert got == SEMAPHORES, f"出现了新的信号量（或白名单里的少了）：{got}；新的并发上限要进 pam.jobs.pools，不要自己再造计数器"


def test_j20_the_manager_has_no_tier_table_of_its_own():
    """J28：档位只引用 origins.TIER / model_gate.TIERS。"""
    text = "\n".join(p.read_text() for p in (SRC / "jobs").glob("*.py"))
    assert "TIERS = (" not in text and "TIER = {" not in text


def test_j20_limits_come_from_the_same_readers_the_owners_use(app, monkeypatch):
    monkeypatch.setattr(concurrency, "n_of", lambda a: 4)
    app.compute_share.shared_cap = 2
    assert pools.POOLS["jobs"].limit(app) == app.job_manager.gate.capacity().total_cap == 8
    assert pools.POOLS["bg_agent"].limit(app) == app.background.capacity()
    assert pools.POOLS["subagent"].limit(app) == int(run_center.limit("runs.subagents", 12))
    assert pools.POOLS["subagent_session"].limit(app) == app.subagents._per_session(design.policy("subagent"))
    assert pools.POOLS["share_in"].limit(app) == app.compute_share.max_shared_concurrency() == 2
    assert pools.POOLS["model"].limit(app) == 4
    assert pools.POOLS["scheduled"].limit(app) == int(run_center.limit("runs.scheduled", 2))
    assert model_gate is not None
