# device 工具：已配对设备节点（列出、详情、电量网络、调命令、移除配对）。（X35 拆分，纯搬家）
from __future__ import annotations

import json
from datetime import datetime
from typing import TYPE_CHECKING

from ...guard import credpaths
from ...base import locale as i18n
from ...mesh.nodes import FAKE_NODES, NodeError, ask_switch, away, ranked, rouse, row_of
from ...base.tool_api import Action, ToolContext, action_tool
from .. import ToolRegistry
from .._shell_gate import finish, guard
from .._common import device_label, device_names, node_call
from .._schema import STR

if TYPE_CHECKING:
    from ...app import App


def resolve_invoke_node(app, a: dict) -> tuple[str | None, dict | None, str | None]:
    """device.invoke 选目标节点 -> (node_id, 错误, None)。
    规则（bugs-0.3.7 A3、DEC-33）：指定的节点在线就用它；指定的离线、同平台有别的在线节点且登记了该命令，不自己换，回一句让模型先问用户；
    没指定就在登记了该命令的在线节点里选最近活跃的；全都离线才报不在线，并把每台设备的名字说清。"""

    nid = str(a.get("node_id") or a.get("device_id") or "").strip()
    command = str(a.get("command") or "")
    if nid in FAKE_NODES:
        return nid, None, None
    names = device_names(app)
    nodes = [n for n in app.nodes.list() if n.get("platform") != "fake"]
    given = next((n for n in nodes if n["node_id"] == nid), None) if nid else None
    if nid and given is None:
        return None, {"error": f"没有设备 {nid}（device.list 看）"}, None
    if given is not None and given.get("online"):
        return nid, None, None
    plat = given.get("platform") if given is not None else None
    alts = app.nodes.candidates(plat, command)
    if alts and given is None:
        return alts[0]["node_id"], None, None
    if alts:
        best = alts[0]
        return None, {"error": ask_switch(device_label(app, given, names), device_label(app, best, names), "node_id", best["node_id"], bool(given.get("silent"))),
                      "node_id": nid, "online": False, "switch_to": best["node_id"]}, None
    same = [n for n in nodes if plat is None or n.get("platform") == plat]
    if given is not None:
        others = [n for n in same if n["node_id"] != nid]
        online_other = [n for n in others if n.get("online")]
        msg = f"{device_label(app, given, names)} {away(app, nid)}"
        if online_other:  # 在线但没这条命令
            msg += "；在线的还有 " + "、".join(device_label(app, n, names) for n in online_other) + f"，但没有登记命令 {command}"
        elif others:
            msg += ("；" if given.get("silent") else "，") + "、".join(device_label(app, n, names) for n in others) + " 也不在线"
        return None, {"error": msg, "node_id": nid, "online": False,
                      "devices": [{"node_id": n["node_id"], "display_name": names.get(n["node_id"]) or n.get("display_name"), "online": bool(n.get("online"))}
                                  for n in ranked(same)]}, None
    # 没指定 node_id 且没有在线候选
    if not nodes:
        return None, {"error": "还没有配对任何设备（device.list 看）"}, None
    have = [n for n in nodes if app.nodes.command(n["node_id"], command) is not None]
    if have:
        quiet = next((n for n in ranked(have) if n.get("silent")), None)
        if quiet:  # 有一台连接还在、只是没响应：照实说，不混成「都不在线」
            return None, {"error": f"{device_label(app, quiet, names)} {away(app, quiet['node_id'])}", "node_id": quiet["node_id"], "online": False}, None
        return None, {"error": f"能执行 {command} 的设备都不在线：" + "、".join(device_label(app, n, names) for n in ranked(have)),
                      "online": False}, None
    return None, {"error": f"没有在线设备登记了命令 {command}（device.list 看）"}, None


SMS_COMMANDS = ("sms.send", "message.send")
SHELL_COMMANDS = {"system.run": "shell", "system.applescript": "applescript"}  # 在 Mac 上跑命令的节点命令：和 exec.run{device_id} 是同一件事，同一道危险命令闸


def _shell_text(p: dict) -> str:
    return str(p.get("cmd") or p.get("command") or p.get("script") or "")


async def _danger_gate(app, ctx, a: dict, p: dict, nid: str) -> tuple[dict | None, str | None]:
    """device.invoke 直接发 system.run / system.applescript：命中危险清单照样先出危险命令卡（exec.run 在 Mac 上跑的闸，不能绕这条路过去）。
    批准时那台已掉线就不发，卡上写「设备离线，没有执行」。"""
    cmd = _shell_text(p).strip()
    if not cmd:
        return None, None
    n = row_of(app, nid) or {"node_id": nid}
    where = device_names(app).get(nid) or n.get("display_name") or nid
    def online() -> bool:  # 等批准的工夫它可能掉线了
        cur = row_of(app, nid)
        return bool(cur and cur.get("online"))

    return await guard(app, ctx, _shell_text(p), SHELL_COMMANDS[a["command"]], str(p.get("cwd") or "~"), nid, where, online,
                       lambda: {"error": f"{where} 现在{away(app, nid)}。危险命令批准了但没有执行", "node_id": nid})


def _shell_outcome(r) -> dict:
    """节点命令的回包拍平成 danger.ran 认的样子（exit_code / error 在顶层）。"""
    r = r if isinstance(r, dict) else {}
    err = r.get("error")
    return {**(r.get("result") if isinstance(r.get("result"), dict) else {}), **({"error": (err.get("message") if isinstance(err, dict) else err) or "失败"} if err or r.get("ok") is False else {})}


def _device_self_error(a: dict) -> str | None:
    """直接下发的发短信命令把收件人写成用户本人：和 message.use / phone.sms 一样在工具层拒绝（bugs-0.3.7 A4）。"""
    if a.get("command") in SMS_COMMANDS:
        from ..outward import SELF_NOTE, is_self

        p = a.get("params") or {}
        if is_self(p.get("to")) or is_self(p.get("recipients")):
            return SELF_NOTE
    return None


async def _device_invoke(app, ctx, a):
    err = _device_self_error(a)
    if err:
        return {"error": err}
    from ...phone.phone_use import guard_invoke

    if (refused := guard_invoke(a)) is not None:
        return refused
    p = a.get("params") if isinstance(a.get("params"), dict) else {}
    if str(a.get("command") or "").startswith("fs."):
        for k in ("path", "to"):
            if p.get(k) and credpaths.denied(str(p[k])):
                return {"error": credpaths.refusal(str(p[k]), i18n.effective(app))}
    if a.get("command") in ("system.run", "system.applescript") and (hit := credpaths.command_hit(str(p.get("cmd") or p.get("command") or p.get("script") or ""), p.get("cwd") or None)):
        return {"error": credpaths.refusal(hit, i18n.effective(app))}
    if a.get("command") == "notify":  # 设备上弹系统通知是站外通知：只有他这轮亲口要的、他自建的定时任务里的才弹（push.py）
        from ...initiative import push

        if push.device_notify(app, ctx) is None:
            return {"skipped": True, "reason": push.skip_reason(app)}
    if not str(a.get("node_id") or a.get("device_id") or "").strip():
        await rouse(app, None, str(a.get("command") or ""))
    nid, err, _ = resolve_invoke_node(app, a)
    if err:
        return err
    aid = None
    if a.get("command") in SHELL_COMMANDS:
        block, aid = await _danger_gate(app, ctx, a, p, nid)
        if block is not None:
            return block
    try:
        r = await app.nodes.invoke(nid, a["command"], a.get("params") or {})
    except NodeError as e:
        res = {**e.as_result(app), "node_id": nid}
        finish(app, aid, res)
        return res
    finish(app, aid, _shell_outcome(r))
    if a.get("command") == "message.search":  # 和 sms.search 一样，现查短信抹掉验证码、密码的值
        from ...guard import credentials

        r = credentials.redact_all(r)
    return r


async def _device_list(app, ctx, a):
    # 同 devices.list：不给用户看 Echo 假节点；名字用用户在设备页改过的（A4:settings-devices §8.8），已移除的设备 nodes 行已删
    # 在线的排前面、同状态按最近活跃排（A3：模型按列表顺序挑设备，离线的不能排在前面）
    # 命令只列名字（说明和参数用 describe 看）：带说明时一台 Android 就上万字，整段被截在 10000 字，排在后面的在线 Mac 整条丢了、模型以为没有 Mac（bugs-0.3.9.2 N3）
    names = device_names(app)
    rows = ranked([n for n in app.nodes.list() if n.get("platform") != "fake"])
    out = {"devices": [{**n, "display_name": names.get(n["node_id"]) or n["display_name"],
                        "commands": [c["name"] if isinstance(c, dict) else c for c in n.get("commands") or []]} for n in rows],
           "commands_note": "commands 只列命令名；参数和说明用 device(action=describe, node_id=…) 看"}
    quiet = [device_label(app, n, names) for n in rows if n.get("silent")]
    offline = [device_label(app, n, names) for n in rows if not n.get("online") and not n.get("silent")]
    notes = ["在线的排在前面"]
    if quiet:
        notes.append("没响应的（silent：连接还在、心跳没回音，可能正忙或睡着了；用到它时会先试一次）：" + "、".join(quiet))
    if offline:
        notes.append("离线的设备收不到命令：" + "、".join(offline))
    if len(notes) > 1:
        out["note"] = "；".join(notes)
    return out


def device_approval(app: "App", a: dict) -> str:
    """照 Muse：节点命令直接执行；只有代表用户对外发送 / 付款的命令（nodes.OUTWARD）要审批。收件人是用户本人的发短信不弹卡，handler 直接拒绝。"""
    if _device_self_error(a):
        return "never"
    if a.get("command") == "notifications.action":  # 用通知自带的回复框回复 = 替用户对外说话，和发消息一样先问；点发送 / 回拨 / 删除按钮同（T-037）
        return "ask" if str((a.get("params") or {}).get("action") or "") == "reply" or a.get("notif_risk") in ("outbound", "destructive") else "never"
    return app.nodes.approval_for(a.get("command", ""))


async def device_prepare(app: "App", ctx: "ToolContext", a: dict) -> dict:
    """点通知上的按钮（notifications.action tap_action）送审前先在那台手机上读出按钮上的字，和 phone.notifications tap 同一套判断（mobile_tools.tap_facts）：
    卡上的内容写在顶层（只给审批卡显示），expect_title 下发给手机，按钮变了手机不点。"""
    from ..phone import find_notif, tap_facts
    from ...base.tool_api import Refused

    p = a.get("params") if isinstance(a.get("params"), dict) else {}
    if a.get("command") != "notifications.action" or str(p.get("action") or "") != "tap_action" or not p.get("key") or p.get("action_index") is None:
        return a
    nid, err, _ = resolve_invoke_node(app, a)
    if err:
        return a  # handler 照常报不在线，不会点
    try:
        r = await app.nodes.invoke(nid, "notifications.get", {"limit": 200})
    except NodeError as e:
        raise Refused({"error": f"没能读到手机通知栏（{e}），认不出这个按钮是什么，没有点"}) from e
    facts = tap_facts(find_notif(r if isinstance(r, dict) else {}, str(p["key"])), p.get("action_index"), p.get("risk"))
    title = facts.pop("expect_title")
    return {**a, **facts, "params": {**{k: v for k, v in p.items() if k != "risk"}, "expect_title": title}}


DEVICE_READ = frozenset({"chat", "side", "worker", "delivery"})  # 投递回合核实“设备上线了再告诉他”这类提醒（只读）


STATE_CMDS = {"battery": ("device.battery", "battery.get"), "network": ("device.network", "network.state")}


def _node_id(a) -> str:
    return str(a.get("node_id") or a.get("device_id") or "").strip()


async def _device_describe(app, ctx, a):
    nid = _node_id(a)
    d = app.nodes.describe(nid) if nid else None
    if not d:
        return {"error": f"没有设备 {nid}（device.list 看）" if nid else "缺少参数 node_id"}
    names = {x["node_id"]: x["name"] for x in app.auth.devices()}
    return {**d, "display_name": names.get(nid) or d["display_name"]}


async def _device_state(app, ctx, a):
    """电量、网络：节点有哪个命令就调哪个（Android device.battery / device.network，或契约里的 battery.get / network.state），没有的字段不给。"""
    nid = _node_id(a)
    d = app.nodes.describe(nid) if nid else None
    if not d:
        return {"error": f"没有设备 {nid}（device.list 看）" if nid else "缺少参数 node_id"}
    out = {"node_id": nid, "platform": d["platform"], "online": d["online"], "last_seen_at": d.get("last_seen_at")}
    if not d["online"]:
        return {**out, "note": f"设备{away(app, nid)}，拿不到电量和网络" if d.get("silent") else "设备不在线，拿不到电量和网络"}
    have = {c["name"] for c in d["commands"]}
    missing = []
    for field_, cmds in STATE_CMDS.items():
        cmd = next((c for c in cmds if c in have), None)
        if not cmd:
            missing.append(field_)
            continue
        res, e = await node_call(app, nid, cmd, {})
        out[field_] = res if e is None else {"error": e["error"]}
    if missing:
        out["unavailable"] = missing
    return out


def _sender_node(app, ctx) -> str:
    """这一轮用户是从哪台设备发的（rpc.chat_stream 记在输入消息 meta.from_node）；取不到为空。"""
    row = app.db.one("SELECT meta FROM messages WHERE message_id=?", (ctx.turn.get("input_id") or "",))
    try:
        return str(json.loads((row or {}).get("meta") or "{}").get("from_node") or "")
    except ValueError:
        return ""


async def _device_unpair(app, ctx, a):
    """移除一台设备（同设置页 devices.remove）：只在用户本人的对话轮里发起（tools.source_error），一律出卡由用户确认（DEC-19，
    sentinel.EVERY_TIME：不看授权、不留授权）；正在用的这台和唯一的一台不能移除。确认后吊销令牌、作废它的加入码和申请、断开它的连接。"""
    from ...mesh.nodes import FAKE_NODES
    from .. import source_error

    if err := source_error(app, ctx, "device.unpair", "移除设备"):
        return {"error": err}
    nid = _node_id(a)
    if not nid:
        return {"error": "缺少参数 node_id"}
    d = app.auth.device(nid)
    if nid in FAKE_NODES or (not d and not app.auth.has_tokens(nid)):
        return {"error": f"没有设备 {nid}（device.list 看）"}
    if d and d["removed_at"]:
        return {"node_id": nid, "removed": True, "note": "这台设备之前已经移除了"}
    if nid == _sender_node(app, ctx):
        return {"error": "这是用户现在正在用的这台，不能移除；要移除请他换一台设备再说，或在设置 › 设备里自己操作"}
    if d and len(app.auth.devices()) <= 1:
        return {"error": "这是唯一一台登录着的设备，移除后就没有设备能用 Familiar 了，不能移除"}
    name = (d and (d.get("custom_name") or (d["display_name"] if d["display_name"] != nid else ""))) or nid
    last = d.get("last_seen_at") if d else None
    from dataclasses import replace

    tool = replace(app.tools.get("device.unpair"), approval="ask")
    card_args = {"node_id": nid, "display_name": name,
                 **({"last_seen": datetime.fromtimestamp(last).strftime("%Y-%m-%d %H:%M")} if last else {})}
    gate = await app.sentinel.gate_for_turn(tool, card_args, ctx)
    if not gate.allowed:
        return {"node_id": nid, "removed": False, "decision": gate.decision, "note": f"{gate.refusal('移除')}，设备保留"}
    app.auth.remove_device(nid)
    app.nodes.detach(nid)  # 等结果的 invoke 立即失败、不再算在线
    gw = app.hybrid.gateway
    if gw is not None:
        await gw.close_node(nid)  # 断开那台的连接（同设置页移除）
    from ...store.events import DEVICES_UPDATED

    app.bus.emit(DEVICES_UPDATED, {"change": "removed", "node_id": nid})
    return {"node_id": nid, "removed": True}


def register(reg: ToolRegistry) -> None:
    T = reg.register
    # T12 device
    T(action_tool("device", "已配对的设备节点（手机、电脑）：列出、看详情、看电量网络、调用节点命令、移除配对。", {
        "list": Action(_device_list, {}, [], "列出已配对设备节点、在线状态和可用命令（在线的排前面，离线的收不到命令）", audiences=DEVICE_READ),
        "describe": Action(_device_describe, {"node_id": STR}, ["node_id"], "一个节点的详情和完整命令表（含参数说明、权限）", audiences=DEVICE_READ),
        "state": Action(_device_state, {"node_id": STR}, ["node_id"], "设备现在的电量和网络（设备不支持的字段不返回）", audiences=DEVICE_READ),
        "invoke": Action(_device_invoke, {"node_id": {**STR, "description": "目标设备；不给就发给登记了这条命令、最近活跃的在线设备。指定的设备离线而同类设备在线时不会自己换，结果里写着在线的是哪台：先问用户一句「那台不在线，用另一台可以吗」，他同意再换"},
                                          "command": STR, "params": {"type": "object"}}, ["command"],
                         "调用节点命令（command 只能用 list 里这台设备 commands 列出的名字，没列的不调；拿不准先 describe）。只发在线设备：用户没点名哪台就不填 node_id，不要凭记忆填旧设备的 id。直接执行；只有对外发送 / 付款类命令会要用户审批",
                         audiences=frozenset({"chat", "side", "worker"}), approval_fn=device_approval, location="node", prepare=device_prepare),
        "unpair": Action(_device_unpair, {"node_id": STR, "confirmed": {"type": "boolean"}}, ["node_id", "confirmed"],
                         "移除一台设备的配对（吊销登录、之后要重新配对）。先问用户，他明确同意后带 confirmed=true", audiences=frozenset({"chat", "side"})),
    }, resident=True, read_only=("list", "describe", "state"), volatile=("list", "state"), approval="never"))
