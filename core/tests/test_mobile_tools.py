# 手机类工具（mobile_tools.py）与数据源上报（device_data.py）：action → 节点命令和参数、选节点与报错、sms 审批、device.data.publish 校验与事件。
# 跑：uv run pytest tests/test_mobile_tools.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import pytest

from pam.tools import phone as mt
from pam.ingest.device_data import DEVICE_DATA
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError
from pam.base.tool_api import ToolContext

ALL_CMDS = ["message.search", "message.attachment.get", "message.draft", "message.send", "call_log.search", "photos.search",
            "photos.upload", "photos.upload_status", "photos.upload_cancel", "photos.meta_summary", "photos.save", "photos.save_status", "location.get", "geofence.set", "geofence.list", "geofence.remove",
            *[f"{k}.{a}" for k in ("alarm", "reminder") for a in ("set", "update", "dismiss", "list", "dismiss_all")], "reminder.snooze",
            "notifications.get", "notifications.action", "health.read",
            "ui.navigate.chat", "ui.navigate.chat.session", "ui.navigate.thread.create", "ui.navigate.memory.item"]


def phone(node_id="phone-1", online=True, cmds=ALL_CMDS):
    return {"node_id": node_id, "platform": "android", "online": online, "commands": [{"name": c, "description": ""} for c in cmds]}


class FakeNodes:
    def __init__(self, nodes):
        self.nodes = nodes
        self.calls = []

    def list(self):
        return self.nodes

    async def invoke(self, node_id, command, params):
        self.calls.append((node_id, command, params))
        return {"ok": True}


class FakeModules:
    """高敏手机能力都开着：这里测 action → 命令的映射，模块关着的拦截在 test_phone_modules.py。"""

    def device_off(self, command):
        return None


class FakeApp:
    def __init__(self, nodes):
        self.nodes = FakeNodes(nodes)
        self.modules = FakeModules()


MAC = {"node_id": "mac-1", "platform": "macos", "online": True, "commands": [{"name": "location.get"}]}

# (工具, 参数, 期望命令, 期望透传参数)
CASES = [
    ("sms", {"action": "search", "query": "快递", "limit": 5}, "message.search", {"query": "快递", "limit": 5}),
    ("sms", {"action": "get_attachment", "attachment_ids": ["a1"]}, "message.attachment.get", {"attachment_ids": ["a1"]}),
    ("sms", {"action": "draft", "body": "到了", "recipients": ["10086"]}, "message.draft", {"body": "到了", "recipients": ["10086"]}),
    ("sms", {"action": "send", "body": "到了", "contact_ids": ["7"]}, "message.send", {"body": "到了", "contact_ids": ["7"]}),
    ("call_log", {"action": "search", "type": "missed"}, "call_log.search", {"type": "missed"}),
    ("photos", {"action": "search", "labels": ["Dog"]}, "photos.search", {"labels": ["Dog"]}),
    ("photos", {"action": "upload", "photo_ids": ["p1"]}, "photos.upload", {"photo_ids": ["p1"]}),
    ("photos", {"action": "upload_status", "upload_id": "u1"}, "photos.upload_status", {"upload_id": "u1"}),
    ("photos", {"action": "upload_cancel", "upload_id": "u1"}, "photos.upload_cancel", {"upload_id": "u1"}),
    ("photos", {"action": "meta_summary", "start_date": "2026-10-01"}, "photos.meta_summary", {"start_date": "2026-10-01"}),
    ("photos", {"action": "save_status", "save_id": "ps_1"}, "photos.save_status", {"save_id": "ps_1"}),
    ("location", {"action": "get"}, "location.get", {}),
    ("location", {"action": "geofence_set", "label": "家", "latitude": 1.5, "longitude": 2.5}, "geofence.set", {"label": "家", "latitude": 1.5, "longitude": 2.5}),
    ("location", {"action": "geofence_list"}, "geofence.list", {}),
    ("location", {"action": "geofence_remove", "id": "g1"}, "geofence.remove", {"id": "g1"}),
    ("alarm", {"action": "set", "alarms_json": [{"hour": 7, "minute": 0}]}, "alarm.set", {"alarms_json": [{"hour": 7, "minute": 0}]}),
    ("alarm", {"action": "update", "kind": "alarm", "updates_json": "[]"}, "alarm.update", {"updates_json": "[]"}),
    ("alarm", {"action": "dismiss", "targets_json": [{"alarm_id": "a"}]}, "alarm.dismiss", {"targets_json": [{"alarm_id": "a"}]}),
    ("alarm", {"action": "list"}, "alarm.list", {}),
    ("alarm", {"action": "dismiss_all"}, "alarm.dismiss_all", {}),
    ("alarm", {"action": "set", "kind": "reminder", "reminders_json": [{"title": "喝水", "time": "2026-11-04T09:00:00+08:00"}]}, "reminder.set",
     {"reminders_json": [{"title": "喝水", "time": "2026-11-04T09:00:00+08:00"}]}),
    ("alarm", {"action": "update", "kind": "reminder", "updates_json": []}, "reminder.update", {"updates_json": []}),
    ("alarm", {"action": "dismiss", "kind": "reminder", "targets_json": []}, "reminder.dismiss", {"targets_json": []}),
    ("alarm", {"action": "snooze", "kind": "reminder", "targets_json": [{"reminder_id": "r1"}]}, "reminder.snooze", {"targets_json": [{"reminder_id": "r1"}]}),
    ("alarm", {"action": "list", "kind": "reminder"}, "reminder.list", {}),
    ("alarm", {"action": "dismiss_all", "kind": "reminder"}, "reminder.dismiss_all", {}),
    ("notifications", {"action": "list", "package": "com.tencent.mm"}, "notifications.get", {"package": "com.tencent.mm"}),
    ("notifications", {"action": "reply", "key": "k", "reply_text": "好"}, "notifications.action", {"action": "reply", "key": "k", "reply_text": "好"}),
    ("notifications", {"action": "dismiss", "key": "k"}, "notifications.action", {"action": "dismiss", "key": "k"}),
    ("notifications", {"action": "dismiss_all"}, "notifications.action", {"action": "dismiss_all"}),
    ("notifications", {"action": "tap", "key": "k", "action_index": 1}, "notifications.action", {"action": "tap_action", "key": "k", "action_index": 1}),
    ("health", {"action": "read", "metrics": ["steps"]}, "health.read", {"metrics": ["steps"]}),
    ("ui", {"action": "navigate", "screen": "memory.item", "path": "MEMORY.md"}, "ui.navigate.memory.item", {"path": "MEMORY.md"}),
    ("ui", {"action": "open_chat", "session_id": "s1"}, "ui.navigate.chat.session", {"session_id": "s1"}),
    ("ui", {"action": "open_chat"}, "ui.navigate.chat", {}),
    ("ui", {"action": "create_chat", "text": "hi"}, "ui.navigate.thread.create", {"text": "hi"}),
]


@pytest.fixture
def on(app):
    app.modules.set("phone", True)  # 模块默认关：关着时 tools.get 拿不到
    return app


def handler(app, key):
    t = app.tools.get(mt.TOOL_NAMES[key])
    assert t is not None
    return t.handler


@pytest.mark.parametrize("key,args,cmd,params", CASES)
async def test_action_maps_to_node_command(on, key, args, cmd, params):
    fake = FakeApp([MAC, phone("phone-off", online=False), phone()])
    out = await handler(on, key)(fake, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), args)
    assert out == {"ok": True}
    assert fake.nodes.calls == [("phone-1", cmd, params)]


async def test_every_action_covered(on):
    """每个工具 schema 里的 action 都在 CASES 里出现过（alarm 的 kind=reminder 另算）。"""
    # save 要真产物，在 test_t4_media_chain；audio 要真 ingest 源 + media_text 开关（假 App 撑不起），在 test_phone_audio.py
    # transcript 是 Core 本地动作（不下发手机，假 App 撑不起），在 test_phone_audio.py 里测
    seen = {(k, a["action"]) for k, a, _, _ in CASES} | {("photos", "save"), ("audio", "list"), ("audio", "fetch"), ("audio", "transcript")}
    for key, name in mt.TOOL_NAMES.items():
        for action in on.tools.get(name).parameters["properties"]["action"]["enum"]:
            assert (key, action) in seen, (key, action)


async def test_model_can_call_short_name(on):
    assert on.tools.get("sms") is on.tools.get("phone.sms")
    assert on.tools.get("phone__notifications").name == "phone.notifications"


async def test_no_online_android(on):
    fake = FakeApp([MAC, phone(online=False)])
    out = await handler(on, "sms")(fake, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "search"})
    assert "error" in out and "手机都不在线" in out["error"]
    assert fake.nodes.calls == []


async def test_device_id_mac_or_offline_or_unknown(on):
    fake = FakeApp([MAC, phone(), phone("phone-2", online=False)])
    h = handler(on, "location")
    for did, word in (("mac-1", "只能发给手机"), ("nope", "找不到")):
        out = await h(fake, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "get", "device_id": did})
        assert word in out["error"], out
    assert fake.nodes.calls == []
    assert await h(fake, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "get", "device_id": "phone-1"}) == {"ok": True}
    # 指定的手机离线、另一台在线：不自己换，先问用户（DEC-33）
    n = len(fake.nodes.calls)
    out = await h(fake, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "get", "device_id": "phone-2"})
    assert "phone-2" in out["error"] and "phone-1" in out["error"] and "不要自己换" in out["error"]
    assert len(fake.nodes.calls) == n


async def test_command_not_reported(on):
    fake = FakeApp([phone(cmds=["message.search", "message.draft"])])
    out = await handler(on, "sms")(fake, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "send", "body": "x"})
    assert "message.send" in out["error"] and "默认助手" in out["error"] and "draft" in out["error"]
    assert fake.nodes.calls == []


async def test_bad_action_and_kind(on):
    fake = FakeApp([phone()])
    ctx = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    assert "error" in await handler(on, "sms")(fake, ctx, {"action": "delete"})
    assert "snooze" in (await handler(on, "alarm")(fake, ctx, {"action": "snooze"}))["error"]
    assert "kind" in (await handler(on, "alarm")(fake, ctx, {"action": "list", "kind": "timer"}))["error"]
    assert "screen" in (await handler(on, "ui")(fake, ctx, {"action": "navigate"}))["error"]
    assert "error" in await handler(on, "notifications")(fake, ctx, {"action": "open"})
    assert fake.nodes.calls == []


def test_sms_approval(on):
    t = on.tools.get("phone.sms")
    assert t.approval_fn(on, {"action": "send"}) == "ask"
    for a in ("search", "get_attachment", "draft"):
        assert t.approval_fn(on, {"action": a}) == "never"
    # 回复通知也是替用户对外说话：reply 先问，清除 / 点按钮 / 列表不问；其余手机工具没有审批
    nt = on.tools.get("phone.notifications")
    assert nt.approval_fn(on, {"action": "reply"}) == "ask"
    assert all(nt.approval_fn(on, {"action": a}) == "never" for a in ("list", "dismiss", "dismiss_all", "tap"))
    assert all(on.tools.get(n).approval_fn is None for k, n in mt.TOOL_NAMES.items() if k not in ("sms", "notifications"))


@pytest.mark.parametrize("args", [{"recipients": ["self"]}, {"recipients": "我"}, {"recipients": ["10086", "user"]}, {"contact_ids": ["me"]}])
async def test_sms_to_self_rejected_without_card(on, args):
    """bugs-0.3.7 A4：收件人写成用户本人 → 不弹审批、不下发节点命令，直接告诉模型改用通知。"""
    t = on.tools.get("phone.sms")
    fake = FakeApp([phone()])
    for action in ("send", "draft"):
        a = {"action": action, "body": "reminder-037", **args}
        assert t.approval_fn(on, a) == "never"
        out = await t.handler(fake, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), a)
        assert "用户本人" in out["error"] and "notify" in out["error"]
    assert fake.nodes.calls == []
    assert t.approval_fn(on, {"action": "send", "body": "x", "recipients": ["10086"]}) == "ask"  # 真号码照旧审批


def test_audiences_and_off(app):
    assert app.modules.enabled("phone") is True  # MVP V0.1 默认开；这里测关着时
    app.modules.set("phone", False)
    assert all(app.tools.get(n) is None for n in mt.TOOL_NAMES.values())
    app.modules.set("phone", True)
    assert all(app.tools.get(n).audiences == frozenset({"chat", "side", "worker"}) for n in mt.TOOL_NAMES.values())


# ---------- device.data.publish ----------
class Conn:
    def __init__(self, node_ids):
        self.node_ids = set(node_ids)


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


async def test_publish_emits_event(on):
    seen = []
    on.bus.observe(lambda ev: seen.append(ev) if ev["event"] == DEVICE_DATA else None)
    items = [{"level": 80, "charging": True}]
    out = await rpc(on).call("device.data.publish", {"device_id": "phone-1", "source": "battery", "items": items}, Conn({"phone-1"}))
    assert out == {"accepted": 1}
    assert len(seen) == 1 and seen[0]["payload"] == {"device_id": "phone-1", "source": "battery", "items": items}
    await rpc(on).call("device.data.publish", {"device_id": "other", "source": "sms", "items": []})  # 进程内调用不校验 device_id
    assert len(seen) == 2


async def test_publish_rejects(on):
    r = rpc(on)
    ok = {"device_id": "phone-1", "source": "sms", "items": [{"id": "1"}]}
    with pytest.raises(RpcError) as e:
        await r.call("device.data.publish", ok, Conn({"phone-2"}))
    assert e.value.code == "forbidden"
    for bad in ({**ok, "source": "network_state"}, {**ok, "items": [{"id": str(i)} for i in range(201)]},
                {**ok, "items": ["x"]}, {**ok, "items": {"id": 1}}, {"device_id": "phone-1", "items": []}):
        with pytest.raises(RpcError) as e:
            await r.call("device.data.publish", bad, Conn({"phone-1"}))
        assert e.value.code == "bad_request", bad
    out = await r.call("device.data.publish", {**ok, "items": [{"id": str(i)} for i in range(200)]}, Conn({"phone-1"}))
    assert out == {"accepted": 200}


async def test_publish_module_off(app):
    app.modules.set("phone", False)
    with pytest.raises(RpcError) as e:
        await rpc(app).call("device.data.publish", {"device_id": "p", "source": "sms", "items": []})
    assert e.value.code == "module_disabled"
    assert app.bus.emit(DEVICE_DATA, {}).get("muted") is True


async def test_register_capabilities_keeps_data_sources(app):
    ds = {"battery": {"description": "电量", "emits_proactively": True}}
    await rpc(app).call("client.register_capabilities", {"client_id": "phone-9", "platform": "android",
                                                         "capabilities": {"device_commands": {}, "data_sources": ds}})
    import json
    assert json.loads(app.db.kv_get("data_sources:phone-9")) == ds


# ---------- 送审前把收件人解析清楚（G-D04-27、G-C9-07）----------
class AnswerNodes(FakeNodes):
    def __init__(self, nodes, answers):
        super().__init__(nodes)
        self.answers = answers

    async def invoke(self, node_id, command, params):
        self.calls.append((node_id, command, params))
        return self.answers.get(command, {"ok": True})


def answering(answers):
    fake = FakeApp([phone(cmds=ALL_CMDS + ["contacts.search"])])
    fake.nodes = AnswerNodes(fake.nodes.nodes, answers)
    return fake


def contacts(*rows):
    return {"contacts.search": {"ok": True, "result": {"contacts": list(rows)}}}


async def test_sms_name_becomes_the_number_on_the_card(on):
    fake = answering(contacts({"name": "张三", "phones": [{"number": "13800000001", "type": "mobile"}, {"number": "010-1234", "type": "work"}]}))
    a = await mt.sms_prepare(fake, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "send", "body": "到了", "recipients": ["张三"]})
    assert a["recipients"] == ["13800000001"] and "13800000001" in a["recipient_display"] and "张三" in a["recipient_display"]
    assert fake.nodes.calls[0][1:] == ("contacts.search", {"query": "张三", "limit": 10})


async def test_sms_numbers_pass_through_untouched(on):
    fake = answering({})
    a = {"action": "send", "body": "到了", "recipients": ["10086"]}
    assert await mt.sms_prepare(fake, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), a) == a and fake.nodes.calls == []


@pytest.mark.parametrize("answers,args,why", [
    (contacts({"name": "张三", "phones": [{"number": "1"}]}, {"name": "张三", "phones": [{"number": "2"}]}), {"recipients": ["张三"]}, "几个人"),
    (contacts({"name": "张三", "phones": [{"number": "1", "type": "mobile"}, {"number": "2", "type": "mobile"}]}), {"recipients": ["张三"]}, "几个号码"),
    (contacts(), {"recipients": ["张三"]}, "没有「张三」"),
    ({}, {"contact_ids": ["7"]}, "recipients"),
])
async def test_sms_unclear_recipient_makes_no_card(on, answers, args, why):
    from pam.base.tool_api import Refused

    with pytest.raises(Refused) as e:
        await mt.sms_prepare(answering(answers), ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "send", "body": "到了", **args})
    assert why in e.value.result["error"]


async def test_sms_handler_does_not_send_display_to_phone(on):
    fake = FakeApp([phone()])
    await handler(on, "sms")(fake, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "send", "body": "到了", "recipients": ["10086"], "recipient_display": "移动 <10086>"})
    assert fake.nodes.calls == [("phone-1", "message.send", {"body": "到了", "recipients": ["10086"]})]


async def test_notification_reply_card_names_the_conversation(on):
    fake = answering({"notifications.get": {"ok": True, "result": {"notifications": [
        {"key": "k0", "title": "别人"}, {"key": "k1", "app_name": "微信", "title": "家人群", "conversation": "家人群", "text": "今晚  回来吃饭吗"}]}}})
    a = await mt.notif_prepare(fake, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "reply", "key": "k1", "reply_text": "回", "to": "妈妈"})
    assert a["to"] == "家人群" and a["notif_app"] == "微信" and a["notif_text"] == "今晚 回来吃饭吗"
    gone = await mt.notif_prepare(fake, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "reply", "key": "k9", "reply_text": "回"})
    assert gone == {"action": "reply", "key": "k9", "reply_text": "回"}


# ---------- 点手机通知上的按钮：风险只来自模型报的 risk，没报一律出卡（T-037 / M62）----------
def notifs(*buttons, key="k1", app_name="某银行", package="com.example.bank", text="尾号 1234 有一笔待确认"):
    return {"notifications.get": {"ok": True, "result": {"notifications": [
        {"key": key, "app_name": app_name, "package": package, "title": "提醒", "text": text,
         "actions": [{"index": i, "title": t, "is_reply": False} for i, t in enumerate(buttons)]}]}}}


@pytest.mark.parametrize("label,said,risk,approval", [
    ("回复", "outbound", "outbound", "ask"), ("回拨", "outbound", "outbound", "ask"), ("Call back", "outbound", "outbound", "ask"),
    ("删除", "destructive", "destructive", "ask"), ("标为已读", "none", "", "never"), ("稍后提醒", "none", "", "never"),
    # 缺字段 / 取值不认识：不管按钮上写什么，一律出卡（保守默认）；按钮文字不影响判断
    ("标为已读", None, "outbound", "ask"), ("删除", None, "outbound", "ask"), ("回复", "", "outbound", "ask"), ("稍后提醒", "safe", "outbound", "ask"),
    ("删除", 3, "outbound", "ask"), ("删除", [], "outbound", "ask"),
])
async def test_notification_button_risk_comes_only_from_the_model(on, label, said, risk, approval):
    args = {"action": "tap", "key": "k1", "action_index": 0, **({"risk": said} if said is not None else {})}
    a = await mt.notif_prepare(answering(notifs(label)), ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), args)
    assert a["notif_risk"] == risk and a["notif_button"] == label and a["expect_title"] == label
    assert on.tools.get("phone.notifications").approval_fn(on, a) == approval


async def test_notification_pay_button_is_never_tapped(on):
    """模型报 money：不点（和以前一样）；模型没报：出卡由用户看着批，不会直接点。"""
    from pam.base.tool_api import Refused

    with pytest.raises(Refused) as e:
        await mt.notif_prepare(answering(notifs("稍后", "立即支付")), ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL),
                               {"action": "tap", "key": "k1", "action_index": 1, "risk": "money"})
    assert e.value.result["risk"] == "money" and "没有点" in e.value.result["error"]
    a = await mt.notif_prepare(answering(notifs("稍后", "立即支付")), ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "tap", "key": "k1", "action_index": 1})
    assert a["notif_risk"] == "outbound" and on.tools.get("phone.notifications").approval_fn(on, a) == "ask"


@pytest.mark.parametrize("args,answers", [
    ({"action": "tap", "key": "k9", "action_index": 0}, notifs("删除")),  # 通知已经没了
    ({"action": "tap", "key": "k1", "action_index": 3}, notifs("删除")),  # 没这个按钮
])
async def test_unknown_notification_button_is_not_tapped(on, args, answers):
    from pam.base.tool_api import Refused

    with pytest.raises(Refused):
        await mt.notif_prepare(answering(answers), ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), args)


async def test_notification_button_card_and_handler(on):
    """卡和 App 里点按钮同一种（channel=app、同一 App 同一类动作一个范围、可勾以后不问）；卡上那几项不下发，按钮文字下发给手机核对。"""
    from pam.jobs.approval_card import card_of
    from pam.tasking.sentinel import Sentinel, scope_of

    fake = answering(notifs("删除"))
    a = await mt.notif_prepare(fake, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "tap", "key": "k1", "action_index": 0, "risk": "destructive"})
    t = on.tools.get("phone.notifications")
    card, scope = card_of(t.name, a, "ask"), scope_of(t, a)
    assert card["channel"] == "app" and card["intent"] == "删除" and card["recipient_display"] == "某银行" and "尾号" in card["body"]
    assert scope == {"channel": "app", "recipient": "com.example.bank:destructive", "risk": "destructive"}
    assert [g["scope"] for g in Sentinel.grant_options(t.name, card, scope)] == ["batch", "app", "kind"]
    assert Sentinel.grant_tool(t.name, scope, "risk", "destructive") == "channel:app"  # 「所有 App 里删除都不问」和 App 里的按钮共用
    fake.nodes.calls.clear()
    await t.handler(fake, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), a)
    assert fake.nodes.calls == [("phone-1", "notifications.action", {"action": "tap_action", "key": "k1", "action_index": 0, "expect_title": "删除"})]


async def test_device_invoke_notification_button_same_rules(on):
    from pam.tools.device import device_approval as _device_approval, device_prepare as _device_prepare
    from pam.base.tool_api import Refused

    class Nodes(AnswerNodes):
        def candidates(self, plat, command):
            return [n for n in self.nodes if n.get("online")]

    fake = answering(notifs("回拨", "立即支付"))
    fake.nodes = Nodes(fake.nodes.nodes, fake.nodes.answers)
    fake.auth = type("A", (), {"devices": staticmethod(lambda: [])})()
    base = {"node_id": "phone-1", "command": "notifications.action", "params": {"action": "tap_action", "key": "k1", "action_index": 0, "risk": "outbound"}}
    a = await _device_prepare(fake, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), base)
    assert a["notif_risk"] == "outbound" and a["params"]["expect_title"] == "回拨" and "notif_button" not in a["params"] and "risk" not in a["params"]
    assert _device_approval(on, a) == "ask"
    noreport = await _device_prepare(fake, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {**base, "params": {k: v for k, v in base["params"].items() if k != "risk"}})
    assert noreport["notif_risk"] == "outbound" and _device_approval(on, noreport) == "ask"  # 没报风险：一律出卡
    with pytest.raises(Refused):
        await _device_prepare(fake, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {**base, "params": {**base["params"], "action_index": 1, "risk": "money"}})
