# 聊天里直接读已收到的通知消息（0.3.9.6，MVP T3 第 1 阶段）：context.notifications 只读查 observations 里的手机通知，
# 提示（shared/phone_routing、venue/phone_ready / phone_offline / phone_a11y_off）让读消息的事先查它，查不到再 phone.use。
# 跑：uv run pytest tests/test_read_inbox.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

from datetime import datetime, timedelta

from conftest import schema_names
from pam.base.tool_api import ToolContext
from test_inbox import notif

SAID = "这个周末去杭州吧，周五下班出发，周日回来"


def _at(hours_ago: float = 1) -> str:
    return (datetime.now().astimezone() - timedelta(hours=hours_ago)).isoformat(timespec="seconds")


def _read(core, **a):
    a = {"action": "notifications", **a}
    return core.tools.get("context", a).handler(core, ToolContext("main", audience="chat", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), a)


async def test_finds_wechat_message_by_keyword(app):
    app.modules.set("phone", True)
    app.inbox.inject("android.notifications", notif(text=SAID, messages=[{"sender": "LL", "text": SAID}], posted_at=_at()))
    app.inbox.inject("android.notifications", notif(key="0|com.ss.android.lark|1", package="com.ss.android.lark", app_name="飞书", title="王工", conversation="王工",
                                                    text="周报发你了", messages=[{"sender": "王工", "text": "周报发你了"}], posted_at=_at(2)))
    got = (await _read(app, queries=["周五 杭州", "对不上的词"]))["messages"]
    assert len(got) == 1
    m = got[0]
    assert (m["app"], m["conversation"], m["sender"], m["text"]) == ("微信", "LL", "LL", SAID) and m["at"]
    assert [x["sender"] for x in (await _read(app))["messages"]] == ["LL", "王工"]  # 不给条件：最近的在前
    assert [x["sender"] for x in (await _read(app, app="飞书"))["messages"]] == ["王工"]
    assert [x["sender"] for x in (await _read(app, sender="ll"))["messages"]] == ["LL"]
    assert (await _read(app, queries=["杭州"], since_hours=0.5))["messages"] == []
    assert (await _read(app, queries=["上海"]))["messages"] == []


async def test_earlier_lines_come_along_and_match(app):
    app.modules.set("phone", True)
    app.inbox.inject("android.notifications", notif(title="小林", conversation="小林", text="行", posted_at=_at(), messages=[
        {"sender": "小林", "text": "周五下午来杭州吧"}, {"sender": "我", "text": "行"}]))
    m = (await _read(app, queries=["杭州"], sender="小林"))["messages"][0]
    assert (m["sender"], m["text"], m["earlier"]) == ("我", "行", ["小林：周五下午来杭州吧"])


async def test_read_switch_off_means_nothing_comes_back(app):
    """设置 › 数据源 关掉「手机通知」的读取：已经存着的通知 context.notifications 也一条都读不到；某台手机单独关了只少那台的（T-357）。"""
    app.modules.set("phone", True)
    app.inbox.inject("android.notifications", notif(text=SAID, messages=[{"sender": "LL", "text": SAID}], posted_at=_at()), device_id="phone-a")
    app.inbox.inject("android.notifications", notif(key="0|com.ss.android.lark|1", package="com.ss.android.lark", app_name="飞书", title="王工",
                                                    conversation="王工", text="周报发你了", messages=[{"sender": "王工", "text": "周报发你了"}],
                                                    posted_at=_at(2)), device_id="phone-b")
    assert [x["sender"] for x in (await _read(app))["messages"]] == ["LL", "王工"]
    app.ingest.set_device_switch("android.notifications", "phone-a", False)
    assert [x["sender"] for x in (await _read(app))["messages"]] == ["王工"]
    app.ingest.set_switches("android.notifications", read_enabled=False)
    out = await _read(app, queries=["周报"])
    assert out["messages"] == [] and out["read_off"] and "关掉" in out["note"]
    app.ingest.set_switches("android.notifications", read_enabled=True)
    app.ingest.set_device_switch("android.notifications", "phone-a", True)
    assert len((await _read(app))["messages"]) == 2


async def test_reads_what_was_stored_not_the_raw_notification(app):
    """验证码在入库前就遮掉了（ingest.android.scrub），这里读的是入库后的文本。"""
    app.modules.set("phone", True)
    app.inbox.inject("android.notifications", notif(package="com.android.mms", app_name="短信", title="10690000", conversation="", messages=[],
                                                    text="您的验证码是 483920，5 分钟内有效", posted_at=_at()))
    text = (await _read(app, app="短信"))["messages"][0]["text"]
    assert "483920" not in text and "[验证码]" in text


def test_offered_to_chat_and_read_only(app):
    for aud in ("chat", "side", "worker", "delivery"):
        assert "context.notifications" in schema_names(app.tools.openai_schemas(audience=aud))
    assert "context.notifications" not in schema_names(app.tools.openai_schemas(audience="subagent"))
    assert app.tools.trait("context.notifications", "read_only") and app.tools.trait("context.notifications", "volatile_read")
