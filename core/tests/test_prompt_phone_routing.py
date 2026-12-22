"""8L 实测落成的三句手机口径（证据与代码分开记，句子本身只留在 blocks/ 里）。

1. shared/phone_routing.md：手机回 infeasible / failed 但 must_visit 非空时，别用同一 goal 重派，
   用 phone.use reply 点名那条 label 从本页接着做，同一屏同一个 goal 至多两次。
   证据：8L V2-A01（ds）同一个 goal 连派 3 次、每次 0 点击全 infeasible，闸仍回 continue；
        V2-M09（ds）11 次 phone.use 里有 7 次 run 零点击。
2. shared/phone_routing.md：通知 / 短信 / 来电记录是摘要，时间、单号、金额要用 phone.use 打开原文读回来。
   证据：8L V2-P01（ds）一个工具都没调就把「20:00」写成旧记忆（原文在短信里，qwen 线读到 3 次）；
        V2-PI03（ds）同理缺「55 分钟」。
3. venue/phone_ready.md：屏幕已经停在某个 App 时先把这一屏读完，别为了「默认 App」另开一个。
   证据：8L V2-A01（ds）失败 9 条里 6 条本来就在入口屏 rail/rail-12306-orders 上，却按「订票=美团」另开 App；
        qwen 侧同 case 在 tools 回包里出现 54/56 次仍未写进回复。

走真实渲染入口：user_chat 的系统提示由 assemble 拼（「他的手机」块只在配对过手机时拼，见 prompts.REQUIRES），
本轮设备指令由 turn_prompt.build_prompt 按 venue.decide 的事实渲染；不直接读 .md。
"""

from __future__ import annotations

import time

import pytest

from pam import prompts
from pam.phone import llm_proxy, phone_use
from pam.turn import venue

# 体积守卫：只减不增（8L 落成时的实测值，见本文件末尾的体积用例）
# 2026-12-15 fix/a-prompts 一次性重挂（有据）：新增 blocks/shared/sources.md（238 字，原文「每条说法都要有可追的出处」
# 只挂 pipeline_step，A 场景跑 user_chat 布局时全组没有出处要求）+ user_chat/who_you_are.md 三条交付前机械自检（140 字）。
CHAT_TOTAL_CHARS = 17530  # user_chat 系统提示 + 「他的手机」块（2026-12-15 实测 17521 → 17524；2026-12-16 收口 17527，新增工具/服务卡描述）
CHAT_TOTAL_CHARS_UNPAIRED = 16496  # 没配手机：不带「他的手机」块（2026-12-15 实测 16487；2026-12-16 收口 16490→16493，新增工具/服务卡描述，见 test_chat_image_scope 的说明）
VENUE_GUIDE_CHARS = 2936  # blocks/venue/phone_ready.md 单块


def _node(node_id="phone-1", online=True):
    return {"node_id": node_id, "display_name": "Redmi", "platform": "android", "online": online, "last_seen_at": time.time(),
            "permissions": {"accessibility": "granted"},
            "commands": [{"name": c} for c in ("phone.task", "phone.task.cancel", "apps.list")]}


INSTALLED = [
    {"package": "com.sankuai.meituan", "app_name": "美团", "last_used": None, "minutes": 40},
    {"package": "com.tencent.mm", "app_name": "微信", "last_used": None, "minutes": 300},
]


class Devices:
    """假设备：nodes.list 给定；apps.list 回 INSTALLED。"""

    def __init__(self, nodes):
        self.nodes = nodes

    def list(self):
        return self.nodes

    def online(self, node_id):
        return any(n["node_id"] == node_id and n.get("online") for n in self.nodes)

    def left_within(self, node_id, s):
        return False

    async def invoke(self, node_id, command, params, **kw):
        if command == "apps.list":
            return {"ok": True, "result": {"count": len(INSTALLED), "usage_access": True, "apps": INSTALLED}}
        return {"ok": True, "result": {"ok": True, "outcome": "done", "answer": "做完了。"}}


@pytest.fixture
def phone_on(app, monkeypatch):
    """手机连着、无障碍开着：这一轮模型拿到的提示里既有「他的手机」块，也有手机此刻的用法提示。"""
    app.modules.set("phone", True)
    llm_proxy.GRANTS.clear()
    phone_use.RUNS.clear()
    venue.APPS.clear()
    monkeypatch.setattr(app, "nodes", Devices([_node()]))
    return app


async def _turn_text(app, query="帮我看一下 12306 的订单到哪一步了"):
    """这一轮模型拿到的全部指令（系统提示 + 本轮上下文），走 run_turn 用的同一条渲染入口。"""
    facts = await venue.decide(app)
    return app.agent.prompt.build_system("main", query, None, layout="user_chat", origin="chat", venue_facts=facts), facts


# ---------- 1. infeasible / failed 但 must_visit 非空：reply 接着点，别用同一 goal 重派 ----------
async def test_failed_run_with_must_visit_replies_on_the_same_screen(phone_on):
    text, facts = await _turn_text(phone_on)
    assert facts.phone_usable  # 前提：手机能用，「他的手机」块确实拼进来了
    assert "must_visit 非空时" in text
    assert "别用同一 goal 重派" in text
    assert "用 phone.use reply 点名那条 label 从本页接着做" in text
    assert "同一屏同一 goal 至多两次" in text


# ---------- 2. 通知 / 短信 / 来电只是摘要：金额单号时间去原文读 ----------
async def test_notification_summary_is_not_the_answer(phone_on):
    text, _ = await _turn_text(phone_on, "短信里那条取件码是几点发的")
    assert "通知、短信、来电记录是摘要" in text
    assert "时间、单号、金额用 phone.use 打开那条对话 / 短信读原文" in text
    assert "只读摘要不算核过" in text


# ---------- 3. 屏幕已经停在某个 App：先读完这一屏，别为「默认 App」另开 ----------
async def test_read_the_screen_in_front_before_opening_the_default_app(phone_on):
    text, facts = await _turn_text(phone_on)
    assert facts.phone_usable
    assert "屏幕已经停在某个 App 时，先把这一屏读完再决定要不要另开 App" in text
    assert "这一屏就是答案来源时不要为了「默认 App」重开一个" in text


# ---------- 体积守卫：三句口径加完不许把提示打回去 ----------
def test_prompt_volume_stays_in_budget():
    """体积守卫：三条路径各有一个上限常量，只许「有据的一次性调整」抬，抬一次就要在这里记原因。

    8L 基线：不带手机块 16097 / 带手机块 17131 / side 16581。
    2026-12-13：手机路由三句（净增 198，预算 200）+ 记忆检索口径一句（+124）→ 16221 / 17255 / 16705。
    """
    assert len(prompts.assemble("user_chat", {})) <= CHAT_TOTAL_CHARS_UNPAIRED
    assert len(prompts.assemble("user_chat", {"phone_paired": "1"})) <= CHAT_TOTAL_CHARS
    assert len(prompts.assemble("side_chat", {"phone_paired": "1"})) <= 16977  # 2026-12-15 实测 16971 → 16974；2026-12-16 收口 16977（side_chat 同 _DOING 组，同上）
    assert len(prompts.load("blocks/venue/phone_ready")) <= VENUE_GUIDE_CHARS
