# 手机节点命令出口（tools/phone.send）的三种结局与付款卡改单金额（07 块 R2 / R4）：
#   不该重试的失败码带 retry=false；spec 标 durable 的命令断线等重连交真实结果；改单金额 .5 进位（读 proto/vectors/pay-edited-total.json，三端同一份用例）。
# 跑：uv run pytest tests/test_phone_send_outcomes.py -q
import asyncio
import json
from pathlib import Path

import pytest

from pam.phone import phone_pay
from pam.tools import phone as mt

VECTORS = Path(__file__).resolve().parents[2] / "proto/vectors/pay-edited-total.json"


def phone_node(cmds):
    return {"node_id": "phone-1", "platform": "android", "online": True, "commands": [{"name": c} for c in cmds]}


class ReplyNodes:
    """回一个固定回包的假节点表；记下每次 invoke 带的关键字参数。"""

    def __init__(self, reply, spec=None):
        self.reply, self.spec, self.kwargs = reply, spec, []

    def list(self):
        return [phone_node(["message.send", "location.get"])]

    def command(self, node_id, command):
        return self.spec

    async def invoke(self, node_id, command, params, **kwargs):
        self.kwargs.append(kwargs)
        return self.reply


class AllOn:
    """模块全开：main 加的高敏手机模块闸门（Modules.device_off）在这里不挡，只测出口本身。"""

    def device_off(self, command):
        return None


class FakeApp:
    def __init__(self, nodes):
        self.nodes = nodes
        self.modules = AllOn()


@pytest.mark.parametrize("code", ["denied", "no_answer", "permission_denied"])
async def test_phone_send_marks_no_retry_codes(code):
    reply = {"ok": False, "error": {"code": code, "message": "用户没有同意"}}
    out = await mt.send(FakeApp(ReplyNodes(reply)), {}, "location.get", {})
    assert out["retry"] is False and out["note"] == mt.NO_RETRY_NOTE
    assert out["error"] == reply["error"]


@pytest.mark.parametrize("reply", [{"ok": True, "result": {}}, {"ok": False, "error": {"code": "timeout"}}, {"ok": False, "error": "x"}])
async def test_phone_send_leaves_other_replies_alone(reply):
    assert await mt.send(FakeApp(ReplyNodes(reply)), {}, "location.get", {}) == reply


async def test_phone_send_passes_survive_only_for_durable_spec():
    plain = ReplyNodes({"ok": True}, spec={"name": "location.get"})
    await mt.send(FakeApp(plain), {}, "location.get", {})
    durable = ReplyNodes({"ok": True}, spec={"name": "message.send", "durable": True})
    await mt.send(FakeApp(durable), {}, "message.send", {})
    assert plain.kwargs == [{}] and durable.kwargs == [{"survive_s": mt.DURABLE_SURVIVE_S}]


def _recorder(frames: list):
    async def send_frame(frame):
        frames.append(frame)
    return send_frame


async def _first_frame(frames: list) -> dict:
    for _ in range(200):
        if frames:
            return frames[-1]
        await asyncio.sleep(0.01)
    raise AssertionError("invoke 没发出去")


@pytest.mark.parametrize("durable, expect_unknown", [(True, False), (False, True)])
async def test_side_effect_command_survives_short_disconnect(app, durable, expect_unknown):
    """真 Nodes：spec 标 durable 的命令发出后连接断开、随即重连并交结果，工具拿到真实结果；没标的照旧当场判「结果未知」。"""
    node_id = "android-durable"
    spec = {"name": "message.send", "timeout_ms": 10_000, **({"durable": True} if durable else {})}
    app.nodes.register(node_id, "Note 13", "android", [spec])
    frames: list = []
    first = _recorder(frames)
    app.nodes.attach(node_id, first)
    job = asyncio.ensure_future(mt.send(app, {"device_id": node_id}, "message.send", {"body": "到了"}))
    frame = await _first_frame(frames)
    app.nodes.detach(node_id, first)  # 网络抖一下
    await asyncio.sleep(0.05)
    if expect_unknown:
        out = await asyncio.wait_for(job, 2)
        assert out.get("outcome") == "unknown"
        return
    assert not job.done()
    app.nodes.attach(node_id, _recorder(frames))
    assert app.nodes.resolve(frame["id"], True, {"sent": True}, owner={node_id})
    out = await asyncio.wait_for(job, 2)
    assert out["ok"] is True and out["result"] == {"sent": True}


def test_edited_total_rounds_half_up_shared_vectors():
    doc = json.loads(VECTORS.read_text())
    assert doc["rule"] == "pay-edited-total" and doc["cases"]
    for case in doc["cases"]:
        given = case["input"]
        lines = [{"keep": True, **line} for line in given["lines"]]
        assert phone_pay.estimate(given["page_total_minor"], lines, given["keep"]) == case["expect"], case["name"]
