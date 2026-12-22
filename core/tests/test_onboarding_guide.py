# 首次打开引导 v2（CONTRACT-1plusn §3.2 / proto/CONTRACT.md「首次打开引导」）：严格三步
# 数据源 → 目标 → 主要聊天，某步看过了就跳过，completed 之后永不再出，重新看一遍只重看没看过的步。
# 另外钉死三件在合流时最容易踩的事：
#   ① 回包恒四键 {version:2, answered, completed, completed_at}，answered 只可能有 data_sources / goals（chat 不写）；
#   ② 老数据：v1 的 naming / connect / model / permissions 不再参与判定，但 v1 的 completed_at 必须被继承（升级不重弹）；
#   ③ 该端要哪几步由纯函数 pam.onboarding.state.step_list 定：completed 为真 → 空表，否则恒为完整三步
#      （v2 不中途续播，answered 只当记录不缩屏）；穷举 2^2 × completed 两种逐条比对。
# 怎么跑：cd core && PYTHONPATH=src .venv/bin/python -m pytest tests/test_onboarding_guide.py -q
from __future__ import annotations

import asyncio
import itertools
import json
import os
import subprocess  # 只在测试里起一个干净解释器验两版都能装配，不执行任何外部命令
import sys
from pathlib import Path

import pytest


from pam.app import App
from pam.entry.rpc import Rpc
from pam.onboarding import state as ob

CORE = Path(__file__).resolve().parents[1]  # core/
STEPS = ("data_sources", "goals", "chat")
ANSWERABLE = ("data_sources", "goals")
LEGACY = ("naming", "connect", "model", "permissions")


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


def add_msg(app, role: str, content: str = "x", session: str = "main", ts: float = 1.0) -> None:
    """往会话里塞一条消息（判「老用户」用）：主会话 + assistant 才算跑起来过，口径见 ob.has_history。"""
    if session != "main":
        with app.db.write() as c:
            c.execute("INSERT OR IGNORE INTO sessions(session_id, kind, created_at, updated_at) VALUES(?,?,?,?)",
                      (session, "side", ts, ts))
    with app.db.write() as c:
        c.execute("INSERT INTO messages(message_id, session_id, role, content, created_at) VALUES(?,?,?,?,?)",
                  (f"m{ts}{role}{session}", session, role, content, ts))


def _subsets() -> list[list[str]]:
    return [[s for s, pick in zip(ANSWERABLE, combo) if pick] for combo in itertools.product((False, True), repeat=len(ANSWERABLE))]


# ---------- 1 最多三步、chat 恒在最后 ----------
def test_guide_has_at_most_three_steps():
    """任意 state 组合（2^2 个 answered 子集 × completed 两种）：completed 为真 → 空表；否则恒为完整三步，
    顺序固定、chat 恒在最后。**v2 不中途续播**，所以 answered 不缩短屏数。"""
    checked = 0
    for answered in _subsets():
        for completed in (False, True):
            st = {"version": 2, "answered": answered, "completed": completed,
                  "completed_at": "2026-12-15T00:00:00Z" if completed else None}
            got = ob.step_list(st)
            if completed:
                assert got == [], f"completed 之后永不再出：{st} → {got}"
            else:
                assert got == list(STEPS), f"没做完就恒为完整三步（不续播）：{answered} → {got}"
                assert got[-1] == ob.LAST_STEP == "chat", f"最后一步一定是主要聊天：{got}"
            assert len(got) <= 3, f"{st} → {got}"
            assert set(got) <= set(STEPS), f"只认固定三步：{got}"
            checked += 1
    assert checked == 8  # 2^2 × 2：穷举到位，不是抽查


def test_guide_does_not_resume_midway():
    """看点过的步**不**缩短屏数（2026-12-15 裁定）：同一份 completed=false + answered=['data_sources','goals']，
    Core 必须回完整三步，与 Web / Android「从第 1 步重来」一致；answered 只当记录。

    为什么不能缩：Core 说「只剩 chat」而端上从第 1 步开始挂载，两边对不上——端上门禁只看 completed，
    屏数由它自己的固定表补，Core 这边一旦按 answered 剪，任何「上次看到一半就退出」的人都会撞到两套屏序。
    """
    assert ob.step_list({"version": 2, "answered": ["data_sources"], "completed": False}) == list(STEPS)
    assert ob.step_list({"version": 2, "answered": ANSWERABLE, "completed": False}) == list(STEPS)
    assert ob.step_list({"version": 2, "answered": [], "completed": False}) == list(STEPS)
    # 脏数据 / 不认识的步 id 不许影响结果
    assert ob.step_list({"version": 2, "answered": ["nope", 3, None], "completed": False}) == list(STEPS)
    assert ob.step_list(None) == list(STEPS)
    # v1 的端上事实（naming_asked / bound / has_models / unauthorized）不参与判定：配置归 ModelGate
    old_facts = {"naming_asked": False, "bound": False, "has_models": False, "unauthorized": ["notifications"]}
    assert ob.step_list({"version": 2, "answered": [], "completed": False, **old_facts}) == list(STEPS)


# ---------- 2 进入某步即写 answered，chat 不写，completed 只由 complete 写 ----------
async def test_entering_a_step_is_recorded_and_chat_is_not(app):
    """§7-2：进 data_sources / goals 各写一次 answered（幂等：同一步重复进不加第二遍、不发第二个事件）；
    第三步主要聊天不写 answered；completed 只由 onboarding.complete 写，中途任何一步都不会把它置真。"""
    r = rpc(app)
    one = await r.call("onboarding.state", {"version": 2, "answer": "data_sources"}, None)
    assert one["version"] == 2 and one["answered"] == ["data_sources"] and one["completed"] is False and one["completed_at"] is None
    seq = app.bus.last_seq()
    again = await r.call("onboarding.state", {"version": 2, "answer": "data_sources"}, None)
    assert again == one and app.bus.last_seq() == seq, "同一步重复进：不报错、不加第二遍、不发事件"
    two = await r.call("onboarding.state", {"version": 2, "answer": "goals"}, None)
    assert two["answered"] == ["data_sources", "goals"] and two["completed"] is False
    # 端上就算把最后一步也报上来：收下、不写 answered、不报错（它的完成信号是 onboarding.complete）
    last = await r.call("onboarding.state", {"version": 2, "answer": "chat"}, None)
    assert last["answered"] == ["data_sources", "goals"] and last["completed"] is False
    assert (await r.call("onboarding.state", {}, None))["completed"] is False, "走到第三步本身不等于收尾"
    done = await r.call("onboarding.complete", {"version": 2}, None)
    assert done["completed"] is True and done["completed_at"] and done["answered"] == ["data_sources", "goals"], "收尾不删 answered"
    assert ob.step_list(done) == []


async def test_unknown_step_id_is_refused_without_writing(app):
    from pam.base.rpc_base import RpcError

    r = rpc(app)
    await r.call("onboarding.state", {"version": 2, "answer": "goals"}, None)
    for bad in ({"version": 2, "answer": "try"}, {"version": 2, "answer": "naming"}, {"version": 2, "answer": "unknown"}):
        with pytest.raises(RpcError) as e:
            await r.call("onboarding.state", bad, None)
        assert e.value.code == "bad_request", bad
    assert (await r.call("onboarding.state", {}, None))["answered"] == ["goals"], "被拒的写什么都不改"


async def test_step_key_is_still_accepted_as_an_alias(app):
    """Android 53f5f703 发的键名是 step：两个键名都收，同时带上时以 answer 为准。"""
    r = rpc(app)
    assert (await r.call("onboarding.state", {"version": 2, "step": "data_sources"}, None))["answered"] == ["data_sources"]
    mixed = await r.call("onboarding.state", {"version": 2, "answer": "goals", "step": "data_sources"}, None)
    assert mixed["answered"] == ["data_sources", "goals"]
    assert (await r.call("onboarding.state", {"version": 2, "answer": "goals", "step": "naming"}, None))["answered"] == ["data_sources", "goals"]


# ---------- 3 completed 之后不再出 ----------
async def test_guide_completed_never_shows_again(app):
    r = rpc(app)
    await r.call("onboarding.state", {"version": 2, "answer": "data_sources"}, None)
    got = await r.call("onboarding.complete", {"version": 2}, None)
    assert got["version"] == 2 and got["completed"] is True and got["completed_at"]
    assert got["answered"] == ["data_sources"], "收尾不删 answered"
    st = await r.call("onboarding.state", {}, None)
    assert st["completed"] is True and ob.step_list(st) == []
    # 幂等：再收一次不改时间、不发事件
    seq = app.bus.last_seq()
    again = await r.call("onboarding.complete", {"version": 2}, None)
    assert again == got and app.bus.last_seq() == seq


# ---------- 4 版本：2 现行、1 兼容旧构建、别的明确拒 ----------
async def test_version_gate_applies_but_keeps_old_clients_alive(app):
    """端上发 {version:2} 必须放行（WP-3 / WP-5 的 v2 请求就靠这个）；
    version 缺省按 2 算；合流期还没重发的旧构建发 1 也放行（回包仍是 v2 口径，端上按 §7-4 静默不挂导览）；
    别的值明确 bad_request，不猜。"""
    from pam.base.rpc_base import RpcError

    r = rpc(app)
    assert (await r.call("onboarding.state", {}, None))["version"] == 2
    assert (await r.call("onboarding.state", {"version": 2}, None))["version"] == 2
    assert (await r.call("onboarding.state", {"version": 1}, None))["version"] == 2, "旧构建的读请求照旧能拿到状态"
    for bad in ({"version": 3}, {"version": "2"}, {"version": True}):
        with pytest.raises(RpcError) as e:
            await r.call("onboarding.state", bad, None)
        assert e.value.code == "bad_request", bad


# ---------- 5 老用户：v1 completed_at 继承 + 已有历史聊天记录视为已完成 ----------
async def test_v1_completed_at_is_inherited(app):
    """升级不重弹：v1 写过 onboarding.completed_at（同一个 kv 键）就是完成；v1 的 answered 里那几个屏不再参与判定。"""
    app.db.kv_set(ob.KV_ANSWERED, json.dumps(list(LEGACY)))
    st = ob.view(app)
    assert st["answered"] == [], "v1 的 naming / connect / model / permissions 不再算数"
    assert st["completed"] is False, "只有 answered 没有 completed_at：还没收尾"
    app.db.kv_set(ob.KV_COMPLETED_AT, "2026-12-13T00:00:00Z")
    st = ob.view(app)
    assert st["completed"] is True and st["completed_at"] == "2026-12-13T00:00:00Z"
    assert ob.step_list(st) == []
    # 老 answered 写回后也不能把 v2 的两步顶掉，只忽略、不删（老版本回退时还读得懂）
    app.db.kv_set(ob.KV_COMPLETED_AT, None)
    app.db.kv_set(ob.KV_ANSWERED, json.dumps([*LEGACY, "goals"]))
    assert ob.view(app)["answered"] == ["goals"]


async def test_history_means_completed_but_reopen_wins(app):
    """已有历史聊天记录（主会话里有过 assistant 消息，或除主会话外还有别的会话）→ 视为已完成、不强弹；
    「重新看一遍」之后必须真的回到未完成，否则有历史的老用户永远看不到导览（reopen 成了空动作）。"""
    r = rpc(app)
    assert ob.view(app)["completed"] is False  # 干净新核
    add_msg(app, "user", "只打了字、没等到回复")  # 只有 user 行：那不是「跑起来过」
    assert ob.view(app)["completed"] is False
    add_msg(app, "assistant", "回过了", ts=2.0)
    assert ob.view(app)["completed"] is True and ob.view(app)["completed_at"] is None, "判据成立但没写 completed_at（读不许写库）"
    got = await r.call("onboarding.reopen", {"version": 2}, None)
    assert got["completed"] is False and got["completed_at"] is None
    assert ob.step_list(got) == ["data_sources", "goals", "chat"], "重看之后三步都在"
    # 再收尾一次：completed_at 写下来，重看标记不再起作用
    done = await r.call("onboarding.complete", {"version": 2}, None)
    assert done["completed"] is True and done["completed_at"]
    assert (await r.call("onboarding.state", {}, None))["completed"] is True


async def test_sidebar_sessions_alone_count_as_history(app):
    """除主会话之外还有别的会话行（人自己开过第二个会话）也算用过：那种人不会被导览拦住。"""
    add_msg(app, "user", "旁聊一句", session="side1", ts=3.0)
    assert ob.view(app)["completed"] is True


# ---------- 6 纯读不写库 ----------
async def test_state_read_writes_nothing(app):
    r = rpc(app)
    add_msg(app, "assistant", "回过了")
    before = (app.db.kv_get(ob.KV_ANSWERED), app.db.kv_get(ob.KV_COMPLETED_AT), app.db.kv_get(ob.KV_REOPENED_AT))
    seq = app.bus.last_seq()
    for _ in range(3):
        st = await r.call("onboarding.state", {}, None)
        assert st["version"] == 2 and st["completed"] is True
    assert (app.db.kv_get(ob.KV_ANSWERED), app.db.kv_get(ob.KV_COMPLETED_AT), app.db.kv_get(ob.KV_REOPENED_AT)) == before
    assert app.bus.last_seq() == seq, "纯读不发事件"


# ---------- 7 引导不挡主界面 ----------
async def test_guide_does_not_block_shell(app):
    """引导挂起（刚读完状态、还没收尾）时并发发一条 sessions.list：两条都成功，主界面不等引导。"""
    r = rpc(app)
    await r.call("onboarding.state", {"version": 2, "answer": "data_sources"}, None)
    pairs = await asyncio.gather(
        r.call("onboarding.state", {}, None),
        r.call("sessions.list", {}, None),
        r.call("onboarding.state", {}, None),
        r.call("sessions.list", {}, None),
    )
    states, sessions = pairs[0::2], pairs[1::2]
    assert all(s["version"] == 2 and s["completed"] is False for s in states)
    assert all(isinstance(s["sessions"], list) for s in sessions), "引导进行中主界面照样能拉会话列表"


# ---------- 8 两版都装配得起来 ----------
_BOOT = r"""
import json, os, sys
wanted, root = sys.argv[1], sys.argv[2]
os.environ["FAMILIAR_EDITION"] = wanted
from pathlib import Path
from pam.conf.config import load_config
from pam.app import App
from pam.entry.rpc import Rpc
cfg = load_config(Path(root) / "pam")
cfg.include_machine_status = False
cfg.auto_login = True
cfg.relay_auto = False
app = App(cfg)
app.init()
r = Rpc(app, background=lambda c: None)
names = set(r.route_names())
out = {
    "edition": app.edition,
    "guide_methods": sorted(n for n in names if n.startswith("onboarding.")),
    "module_on": bool(app.modules.enabled("onboarding")),
    "state": app.db.kv_get("onboarding.answered") is None,
    "version": __import__("pam.onboarding.state", fromlist=["VERSION"]).VERSION,
    "ok": True,
}
sys.stdout.write("BOOT_RESULT " + json.dumps(out, ensure_ascii=False) + "\n")
sys.stdout.flush()
os._exit(0)
"""


def boot_once(tmp_path: Path, edition: str) -> dict:
    env = {k: v for k, v in os.environ.items() if k != "FAMILIAR_EDITION"}
    env["PYTHONPATH"] = str(CORE / "src")
    env["PAM_MIN_DISK_GB"] = "0"
    env["PAM_DISK_TIERS"] = "0"
    env["PAM__ENGINES__AUTOSETUP"] = "false"
    proc = subprocess.run(  # 固定 sys.executable + 本文件里的脚本，没有外部输入进 shell
        [sys.executable, "-c", _BOOT, edition, str(tmp_path)],
        capture_output=True, text=True, env=env, cwd=str(CORE), timeout=180,
    )
    assert proc.returncode == 0, f"{edition} 版装配抛异常了：\n{proc.stdout}\n{proc.stderr}"
    line = next((ln for ln in proc.stdout.splitlines() if ln.startswith("BOOT_RESULT ")), None)
    assert line, f"{edition} 版没打出结论：\n{proc.stdout}\n{proc.stderr}"
    return json.loads(line.removeprefix("BOOT_RESULT "))


@pytest.mark.parametrize("edition", ["standard", "enterprise"])
def test_guide_assembles_in_both_editions(tmp_path, edition):
    """个人版（标准版）与企业版各起一次：装配不抛异常，三个方法都登记上，引导模块默认开，状态机是 v2。"""
    out = boot_once(tmp_path, edition)
    assert out["edition"] == edition
    assert out["guide_methods"] == ["onboarding.complete", "onboarding.reopen", "onboarding.state"]
    assert out["module_on"] is True, "引导是两版都有的基础功能（default = true），不许只在企业版里出现"
    assert out["version"] == 2, "全新数据目录读到的也是 v2"


# ---------- 9 设置里「重新看一遍」：onboarding.reopen ----------
async def test_guide_reopen_keeps_answered(app):
    """设置 › 重新看一遍：completed 置回 false、completed_at 清空、**answered 原样保留**（不从第 1 步重来），
    广播一次 onboarding.updated；本来就未完成时再调一次幂等（不报错、不改 answered、不发事件）。"""
    r = rpc(app)
    for step in ANSWERABLE:
        await r.call("onboarding.state", {"version": 2, "answer": step}, None)
    done = await r.call("onboarding.complete", {"version": 2}, None)
    assert done["completed"] is True and ob.step_list(done) == [], "收尾后一步都不出"

    seq = app.bus.last_seq()
    got = await r.call("onboarding.reopen", {"version": 2}, None)
    assert got["completed"] is False and got["completed_at"] is None
    assert got["answered"] == list(ANSWERABLE), "重看不动 answered"
    assert ob.step_list(got) == list(STEPS), "重看之后三步都在（v2 不中途续播，answered 只是记录）"
    events = [row["type"] for row in app.db.all("SELECT type FROM events WHERE seq > ? ORDER BY seq", (seq,))]
    assert events == [ob.UPDATED], f"重开只广播一次：{events}"
    payload = json.loads(app.db.one("SELECT payload FROM events WHERE type = ? ORDER BY seq DESC LIMIT 1", (ob.UPDATED,))["payload"])
    assert payload["change"] == "reopened" and payload["completed"] is False and payload["completed_at"] is None
    # 幂等：本来就 completed=false，再调一次什么都不变、不发事件
    seq = app.bus.last_seq()
    again = await r.call("onboarding.reopen", {"version": 2}, None)
    assert again == got and app.bus.last_seq() == seq
    assert (await r.call("onboarding.state", {}, None))["answered"] == list(ANSWERABLE)


# ---------- 10 写 answered 不许清掉 v1 的旧记录（忽略、不删） ----------
async def test_answering_a_step_keeps_v1_records_in_kv(app):
    """kv 里留着 v1 的 naming / connect / model / permissions：读（onboarding.state 的 answered）要把它们过滤掉，
    **写回时必须原样留着**（docs/design/onboarding.md：忽略、不删——老版本回退还得读得懂自己的旧数据）。"""
    r = rpc(app)
    app.db.kv_set(ob.KV_ANSWERED, json.dumps(["model", "connect"]))
    got = await r.call("onboarding.state", {"version": 2, "answer": "data_sources"}, None)
    assert got["answered"] == ["data_sources"], "读出去的只有 v2 的两步"
    saved = json.loads(app.db.kv_get(ob.KV_ANSWERED))
    assert "model" in saved and "connect" in saved, f"v1 的旧记录被抹掉了：{saved}"
    assert "data_sources" in saved
    # 再写一步：旧记录仍在（顺序不变，新步追加）
    await r.call("onboarding.state", {"version": 2, "answer": "goals"}, None)
    assert json.loads(app.db.kv_get(ob.KV_ANSWERED)) == ["model", "connect", "data_sources", "goals"]
    assert (await r.call("onboarding.state", {}, None))["answered"] == ["data_sources", "goals"]
    # 收尾 / 重看都不动它们
    await r.call("onboarding.complete", {"version": 2}, None)
    await r.call("onboarding.reopen", {"version": 2}, None)
    assert json.loads(app.db.kv_get(ob.KV_ANSWERED)) == ["model", "connect", "data_sources", "goals"]
