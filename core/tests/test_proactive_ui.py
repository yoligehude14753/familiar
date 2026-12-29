# A3 proactive-ui 的 Core 部分：设置写进 PROACTIVE_PREFERENCES.md 受管块（PU-16）、通知预览是纯文字（PU-38）、
# 投递时按来源预建卡片（PU-29–32，目标 → navigation 卡；不发就删）、后台来源的设备 notify 受总开关/安静时段约束（PU-40）。
# 跑：~/Documents/pam-muse-ref/tools/slot.sh pytest 3 env PAM_TEST_LAT_SCALE=3 uv run pytest tests/test_proactive_ui.py
from __future__ import annotations


import pytest
from test_proactive_pipeline import _companion_defaults, goal, responder, send_all  # noqa: F401  阶段与活跃夹具

from pam.base import design
from pam.initiative import proactive_settings as ps
from pam.store.events import BOT_MESSAGE
from pam.chat.presentations import plain_preview
from pam.entry.rpc import Rpc
from conftest import modules_on

_mods = modules_on("companion")  # 默认关（MVP V0.1），这里测它开着时


@pytest.fixture(autouse=True)
def _restore_design_state():
    saved = dict(design._state)
    yield
    design._state.update(saved)


async def test_settings_block_only_touches_markers_and_is_not_a_noted_preference(app):
    rpc = Rpc(app, background=lambda c: None)
    app.ws.write(ps.PREFS, "# 主动消息偏好\n\n## 时机\n- 早上别提醒我\n")
    await rpc.call("proactive.settings.update", {"speak_up": "interesting", "categories": [{"key": "goal", "enabled": False}]})
    text = app.ws.read(ps.PREFS)
    assert text.startswith("# 主动消息偏好\n\n## 时机\n- 早上别提醒我\n")
    assert ps.BLOCK_BEGIN in text and "- 主动消息量：正常（滚动 24 小时内非紧急的最多约 6 条" in text and "两条通知" not in text and "- 什么算值得说：有意思的也说。" in text and "不想收到：目标进展" in text and "安静时段 23:00–08:00" in text
    app.ws.write(ps.PREFS, text + "\n- 别聊天气\n")  # 模型在块后追加的偏好
    s = await rpc.call("proactive.settings.update", {"quiet_hours": {"enabled": False}})
    text2 = app.ws.read(ps.PREFS)
    assert text2.count(ps.BLOCK_BEGIN) == 1 and "- 没有安静时段" in text2 and text2.endswith("- 别聊天气\n")
    assert s["noted_preferences"] == ["早上别提醒我", "别聊天气"]  # 受管块不算用户偏好


def test_preview_is_plain_text():
    p = plain_preview("## 今天\n**周五** 的高铁 [12306](https://x.cn)\n- 8:05 发车 `G1` [[widget:idea_0123456789ab]]")
    assert p == "今天 周五 的高铁 12306 8:05 发车 G1"
    assert len(plain_preview("字" * 300)) == 140


def test_learned_quiet_hours_shown_as_effective(app, monkeypatch):
    """学到作息后：设置页、受管块和拦截用同一个时段，并标明是学到的。"""
    monkeypatch.setattr("pam.initiative.quiet_hours.learn_quiet", lambda _app, persist=True: ps.set_learned((60, 9 * 60)))
    ps.set_learned(None)
    ps._learned.pop(str(design.design_dir()), None)
    s = ps.settings(app)
    assert s["quiet_hours"] == {"enabled": True, "start": "01:00", "end": "09:00", "learned": True}
    assert "安静时段 01:00–09:00（按你平时的作息）" in ps.block_text(app, s)
    ps.update(app, {"quiet_hours": {"enabled": True}})  # 只开关不改时间：仍按作息
    assert ps.settings(app)["quiet_hours"]["learned"] is True
    ps.update(app, {"quiet_hours": {"start": "22:30", "end": "07:00"}})
    assert ps.settings(app)["quiet_hours"] == {"enabled": True, "start": "22:30", "end": "07:00", "learned": False}


async def test_block_restored_and_live_for_model(app):
    """从没保存过设置也有块；聊天里整份覆盖删掉块后补回；注入模型的是现算的块。"""
    assert ps.BLOCK_BEGIN not in app.ws.read(ps.PREFS)
    assert "- 主动消息量：正常（滚动 24 小时内非紧急的最多约 6 条" in ps.prefs_for_model(app) and "- 主动消息：开" in ps.prefs_for_model(app)
    ps.refresh_block(app)
    assert ps.BLOCK_BEGIN in app.ws.read(ps.PREFS)
    from pam.tools.file.local import after_write as _after_write

    app.ws.write(ps.PREFS, "# 主动消息偏好\n- 别聊天气\n")
    await _after_write(app, ps.PREFS)
    text = app.ws.read(ps.PREFS)
    assert text.startswith("# 主动消息偏好\n- 别聊天气\n") and text.count(ps.BLOCK_BEGIN) == 1
    ps.update(app, {"snooze_until": "2099-01-01T00:00+08:00"})
    live = ps.prefs_for_model(app)
    assert "- 暂停到 1月1日周四 00:00" in live and "- 主动消息量：正常" in live and "每天最多" not in live


def test_settings_tz_offset_and_all_noted():
    """固定偏移时给 ±HH:MM 不给 CST（PU-05）；偏好行全给，客户端才有「展开全部」（PU-07）。"""
    from datetime import timezone, timedelta as _td

    from pam.initiative import proactive_settings as ps
    from zoneinfo import ZoneInfo

    assert ps.tz_name(timezone(_td(hours=8), "CST")) == "+08:00"
    assert ps.tz_name(timezone(-_td(hours=5, minutes=30))) == "-05:30"
    assert ps.tz_name(ZoneInfo("Asia/Shanghai")) == "Asia/Shanghai"

    class _WS:
        def read(self, _p):
            return "\n".join(f"- 偏好 {i}" for i in range(25))

    class _App:
        ws = _WS()

    assert len(ps.noted_preferences(_App())) == 25
