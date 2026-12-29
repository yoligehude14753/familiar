# 主动消息设置（B:proactive-design）：policy 默认值、RPC 读写往返与校验、.bak 与手调键保留、工具只认用户亲口的回合、
# 偏好/清单写保护、安静时段判断、主聊天与投递回合的块序和设置摘要注入。
# 跑：~/Documents/pam-muse-ref/tools/slot.sh pytest 3 env PAM_TEST_LAT_SCALE=3 uv run pytest tests/test_proactive_settings.py
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN

import tomllib
from datetime import datetime, timedelta

import pytest

from pam.base import design
from pam import prompts
from pam.initiative import proactive_settings as ps
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError
from pam.base.tool_api import ToolContext


@pytest.fixture(autouse=True)
def _restore_design_state():
    saved = dict(design._state)
    yield
    design._state.update(saved)


def _override(app):
    return app.cfg.data_dir / "design" / "policies" / "proactive.toml"


@pytest.mark.cfg(modules={"feed": True, "ideas": True})  # 类目全集测试显式打开默认关闭的 feed / ideas（关着时见 test_modules）
def test_policy_defaults_and_settings_shape(app):
    p = design.policy("proactive")
    assert p.get("daily_cap", 0) == 0 and p.get("quiet_hours.start", "") == "23:00" and p.get("urgent_sources", []) == ["heartbeat", "connector"]
    s = ps.settings(app)
    assert s["enabled"] is True and s["snooze_until"] == "" and s["speak_up"] == "worth"
    assert "quiet_down_until" not in s  # 恒为空的旧字段已从返回里删掉（0.6.1 契约清扫）
    assert "min_interval_minutes" not in s and p.get("min_interval_minutes", None) is None  # 两条之间的最小间隔删了（用户 11-12）
    assert not {"daily_cap", "daily_cap_presets", "today_cap", "today_cap_reason", "urgent_daily_max"} & set(s)  # 不按条数（用户 11-11）
    assert [c["key"] for c in s["categories"]] == ["goal", "task", "memory", "followup", "heartbeat", "studying", "share", "coldstart", "feed", "idea", "approval"]
    assert {c["key"] for c in s["categories"] if not c["enabled"]} == {"feed", "idea", "approval"}
    assert s["quiet_hours"] == {"enabled": True, "start": "23:00", "end": "08:00", "learned": False} and s["timezone"] and s["delivered_today"] == 0
    assert s["morning"] == {"enabled": True}


def test_settings_boundary_drops_expired_dont_rows(app, monkeypatch):
    monkeypatch.setattr(ps, "now", lambda: 1_000.0)
    monkeypatch.setattr("pam.initiative.proactive_dont.view", lambda _db, _en: [
        {"id": "zero", "until": 0},
        {"id": "expired", "until": 999_000},
        {"id": "boundary", "until": 1_000_000},
        {"id": "future", "until": 1_001_000},
        {"id": "forever", "until": None},
    ])
    assert [r["id"] for r in ps.settings(app)["dont"]] == ["future", "forever"]


@pytest.mark.cfg(modules={"ideas": True})
async def test_rpc_update_roundtrip_keeps_hand_keys_and_backup(app, monkeypatch):
    rpc = Rpc(app, background=lambda c: None)
    monkeypatch.setattr("pam.initiative.quiet_hours.now_local", lambda app=None: datetime(2026, 10, 30, 12, 0, tzinfo=app.tasks.tz))  # 不落在 23:00–09:00 的安静时段里
    f = _override(app)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("[pipeline]\ndedup_minutes = 600\n")
    before = f.read_text()
    q = app.bus.subscribe()
    out = await rpc.call("proactive.settings.update", {"speak_up": "urgent", "categories": [{"key": "idea", "enabled": True}],
                                                       "quiet_hours": {"start": "23:00", "end": "9:00"}, "daily_cap": 2, "min_interval_minutes": 60})  # 旧端还发 daily_cap / min_interval_minutes：不认、不写、不报错
    assert out["speak_up"] == "urgent" and "min_interval_minutes" not in out and {c["key"]: c["enabled"] for c in out["categories"]}["idea"] is True
    assert out["quiet_hours"] == {"enabled": True, "start": "23:00", "end": "09:00", "learned": False}
    data = tomllib.loads(f.read_text())
    assert data["pipeline"]["dedup_minutes"] == 600 and data["speak_up"] == "urgent" and "daily_cap" not in data and "min_interval_minutes" not in data and data["categories"] == {"idea": True}
    assert f.with_name("proactive.toml.bak").read_text() == before
    assert design.policy("proactive").get("pipeline.dedup_minutes", 0) == 600  # 热加载：下一次读就生效
    ev = q.get_nowait()
    assert ev["event"] == ps.SETTINGS_UPDATED and ev["payload"]["speak_up"] == "urgent"
    assert (await rpc.call("proactive.settings", {}))["speak_up"] == "urgent"
    # 旧覆盖文件里还留着 min_interval_minutes（线上就是这样）：照读照写别的键，不报错，这个键原样留着、没人读
    f.write_text("min_interval_minutes = 0\n" + f.read_text())
    out = await rpc.call("proactive.settings.update", {"speak_up": "interesting"})
    assert out["speak_up"] == "interesting" and "min_interval_minutes" not in out and app.proactive_exits._gate(False) is None


@pytest.mark.parametrize("patch", [{"speak_up": "loud"}, {"speak_up": 2},
                                   {"quiet_hours": {"enabled": True, "start": "23:00", "end": "23:00"}}, {"quiet_hours": {"start": "25:00"}},
                                   {"categories": [{"key": "connector", "enabled": True}]}, {"snooze_until": "明天"}])
async def test_rpc_update_rejects_bad_values(app, patch):
    rpc = Rpc(app, background=lambda c: None)
    with pytest.raises(RpcError) as e:
        await rpc.call("proactive.settings.update", patch)
    assert e.value.code == "bad_request" and not _override(app).exists()


async def test_morning_rpc_roundtrip_preserves_hand_tuned_policy(app):
    rpc = Rpc(app, background=lambda c: None)
    f = _override(app)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text('[morning]\nwindow_minutes = 45\nmax_lines = 7\n')
    q = app.bus.subscribe()
    out = await rpc.call("proactive.settings.update", {"morning": {"enabled": False}})
    assert out["morning"] == {"enabled": False}
    assert (await rpc.call("proactive.settings", {}))["morning"] == {"enabled": False}
    assert tomllib.loads(f.read_text())["morning"] == {"enabled": False, "window_minutes": 45, "max_lines": 7}
    assert ps.pol().get("morning.enabled", True) is False
    assert q.get_nowait()["payload"]["morning"] == {"enabled": False}
    assert "- 晨间汇总：关" in app.ws.read(ps.PREFS)
    app.cfg.language = "en"
    out = await rpc.call("proactive.settings.update", {"morning": {"enabled": True, "window_minutes": 1, "max_lines": 1}})
    assert out["morning"] == {"enabled": True}
    assert tomllib.loads(f.read_text())["morning"] == {"enabled": True, "window_minutes": 45, "max_lines": 7}
    assert "- Morning summary: on" in app.ws.read(ps.PREFS)


@pytest.mark.parametrize("morning", [None, False, [], "off", {"enabled": 0}, {"enabled": "false"}, {"enabled": None}])
async def test_morning_rpc_rejects_invalid_patch_atomically(app, morning):
    rpc = Rpc(app, background=lambda c: None)
    await rpc.call("proactive.settings.update", {"speak_up": "urgent", "morning": {"enabled": False}})
    f = _override(app)
    before, prefs = f.read_text(), app.ws.read(ps.PREFS)
    q = app.bus.subscribe()
    with pytest.raises(RpcError) as e:
        await rpc.call("proactive.settings.update", {"speak_up": "interesting", "morning": morning})
    assert e.value.code == "bad_request"
    assert f.read_text() == before and app.ws.read(ps.PREFS) == prefs
    assert (await rpc.call("proactive.settings", {}))["speak_up"] == "urgent"
    assert q.empty()


async def test_morning_tool_uses_user_driven_guard(app):
    visible = ToolContext(session_id="main", origin="chat", audience="chat", turn_id=NO_TURN, allow=ALLOW_ALL)
    visible.turn["input_id"] = app.session_store.add_message("main", "user", "改一下主动消息")
    assert ps.tool_params()["morning"]["properties"]["enabled"] == {"type": "boolean"}
    assert (await ps._tool(app, visible, {"morning": {"enabled": False}}))["morning"] == {"enabled": False}
    hidden = ToolContext(session_id="main", origin="proactive", audience="chat", turn_id=NO_TURN, allow=ALLOW_ALL)
    assert "只能在用户的对话里做" in (await ps._tool(app, hidden, {"morning": {"enabled": True}}))["error"]
    assert ps.settings(app)["morning"] == {"enabled": False}


async def test_tool_only_in_user_driven_main_chat(app):
    tool = app.tools.get("proactivity.settings")
    assert tool.audiences == frozenset({"chat"})
    visible = ToolContext(session_id="main", origin="chat", audience="chat", turn_id=NO_TURN, allow=ALLOW_ALL)
    visible.turn["input_id"] = app.session_store.add_message("main", "user", "改一下主动消息")
    r = await tool.handler(app, visible, {"snooze_days": 1, "categories": [{"key": "goal", "enabled": False}]})
    tomorrow = (datetime.now(app.tasks.tz) + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    assert ps.parse_iso(r["snooze_until"], app.tasks.tz) == tomorrow and r["enabled"] is True and "定时任务" in r["note"]
    assert ps.snoozed_until(app) == tomorrow and not ps.category_on("goal")
    for ctx in (ToolContext(session_id="main", origin="proactive", audience="chat", turn_id=NO_TURN, allow=ALLOW_ALL), ToolContext(session_id="main", origin="schedule", audience="chat", turn_id=NO_TURN, allow=ALLOW_ALL)):
        assert "只能在用户的对话里做" in (await tool.handler(app, ctx, {"enabled": False}))["error"]
    hidden = ToolContext(session_id="main", origin="chat", audience="chat", turn_id=NO_TURN, allow=ALLOW_ALL)
    hidden.turn["hidden_input"] = True
    assert "只能在用户的对话里做" in (await tool.handler(app, hidden, {"enabled": False}))["error"]
    assert ps.settings(app)["enabled"] is True
    assert "speak_up" in await tool.handler(app, hidden, {})  # 读不受限
    assert (await tool.handler(app, visible, {"snooze_until": ""}))["snooze_until"] == ""


async def test_preferences_and_heartbeat_write_protection(app):
    edit = app.tools.get("file.edit").handler
    for rel in ("PROACTIVE_PREFERENCES.md", "HEARTBEAT.md"):
        for aud in ("delivery", "worker", "subagent"):
            with pytest.raises(PermissionError):
                await edit(app, ToolContext(session_id="main", origin="chat", audience=aud, turn_id=NO_TURN, allow=ALLOW_ALL), {"path": rel, "old_string": "#", "new_string": "##"})
        hidden = ToolContext(session_id="main", origin="chat", audience="chat", turn_id=NO_TURN, allow=ALLOW_ALL)
        hidden.turn["hidden_input"] = True
        with pytest.raises(PermissionError):
            await edit(app, hidden, {"path": rel, "old_string": "#", "new_string": "##"})
    typed = ToolContext(session_id="main", origin="chat", audience="chat", turn={"input_id": app.session_store.add_message("main", "user", "别提醒我喝水")}, turn_id=NO_TURN, allow=ALLOW_ALL)
    ok = await edit(app, typed,
                    {"path": "PROACTIVE_PREFERENCES.md", "old_string": "## 话题\n", "new_string": "## 话题\n- 不提醒喝水，其他健康话题照常\n"})
    assert ok["replaced"] == 1 and ps.noted_preferences(app) == ["不提醒喝水，其他健康话题照常"]


def test_quiet_window(app):
    d = datetime(2026, 10, 30, 23, 0, tzinfo=app.tasks.tz)
    assert ps.in_quiet(d) and ps.in_quiet(d.replace(hour=7, minute=59)) and not ps.in_quiet(d.replace(hour=8, minute=0))
    assert ps.quiet_end_after(d) == datetime(2026, 10, 31, 8, 0, tzinfo=app.tasks.tz)
    f = _override(app)
    f.parent.mkdir(parents=True, exist_ok=True)
    for body in ('[quiet_hours]\nstart = "25:00"\n', '[quiet_hours]\nstart = "08:00"\n', "[quiet_hours]\nenabled = false\n"):
        f.write_text(body)
        assert ps.quiet_window() is None and not ps.in_quiet(d)


@pytest.mark.cfg(modules={"feed": True, "ideas": True})  # 类目全集测试显式打开默认关闭的 feed / ideas（关着时见 test_modules）
def test_block_order_and_settings_summary(app):
    lay = prompts.LAYOUTS
    uc = lay["user_chat"]
    # 0.3.9.5 提示词瘦身后 taking_ownership、follow_through 删除，offer_options 并入 shared/presentations：主动消息仍在提醒和定时任务之后、卡片和选项之前
    assert uc.index("user_chat/recurring_work") < uc.index("user_chat/proactivity") < uc.index("shared/presentations")
    pd = lay["proactive_delivery"]
    assert pd[0] == "proactive_delivery/intro" and pd[-4:] == ["proactive_delivery/handoff", "proactive_delivery/present", "user_chat/alignment_pointer", "shared/runtime_files"]
    assert "user_chat/proactivity" not in lay["side_chat"]
    system = app.agent.prompt.build_system(app.session_store.main_session_id(), "", None)
    assert system.index("# 提醒和定时任务") < system.index("# 主动消息") < system.index("# 卡片和选项")
    assert "当前主动设置：开着；什么算值得说：值得的才说；主动消息量：正常（滚动 24 小时内非紧急的最多约 6 条，超出的先存着、之后合成一条发，紧急的照发）；安静时段 23:00–08:00（这段时间非紧急的先存着，时段结束合成一条发；不响通知）" in system and "两条通知至少隔" not in system and "不限条数" not in system  # 软预算（用户 Q12）：不按固定间隔，按滚动窗口的量
    assert "关掉的类别：动态里的截止日期、新点子、等你确认的事" in system and "巡检约每 30 分钟一次" in system and "安静时段不巡检" not in system
    app.cfg.language = "en"
    assert "categories turned off: Deadlines in Feed, New ideas, Waiting for your OK" in ps.summary(app)
    sys_d = app.agent.prompt.build_system(app.session_store.main_session_id(), "", None, layout="proactive_delivery")
    assert sys_d.index("# 这一轮是什么") < sys_d.index("# 要不要发") < sys_d.index("# 怎么说") and "device.invoke" not in sys_d.split("# 要不要发")[1]
