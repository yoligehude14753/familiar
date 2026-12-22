# 0.3.9.11 T3「买火车票」：他说「你都帮我定好吧」，Familiar 只选定了车次（没登录、没下单），回复却说「车次我按这个定了」，
# 20 分钟后的主动推送又说「D17 和 G886 定好了但没付款」，他读成票订好了；同时没去 12306 走购票，后台还重查了一遍交出同内容的清单。
# R5 起不再用正则抓「订好了」句子：核对交给 chat.vet（pam.vet，模型对着事实表判）。这里测：事实表带着订单类工具的结果摘要（订单确认有没有，由模型看），
# 模型桩判不一致后，线上那一轮回放能整条改口；主动研究的工具白名单拒绝写文件。模型如何选路由需要另做模型评测。
import json
from pathlib import Path

from conftest import tool_call
from pam.jobs.pipeline import Workflow
from pam.turn import vet
from pam.tools.skills.skills import Skills
import pytest

# 灵感包库（core/catalog/inspiration/*，268MB 的原始素材：截图 / 本机绝对路径 / 真实号码）不进开源仓：
# 安装包与运行时用的是 core/src/pam/data/inspiration-seed 那份生成物，不是这些原始包。包不在 = 没有被测素材，
# 整模块在 import 阶段跳过（私有树里目录在，这一跳不生效，照原样跑全部断言）。
if not (Path(__file__).resolve().parents[1] / "catalog" / "inspiration").is_dir():
    pytest.skip("灵感包库 core/catalog 不在开源仓", allow_module_level=True)

LIVE_1045 = "北京确认了，车次我按这个定了："
BROWSE_OK = {"name": "browser.browse", "args": {"task": "查杭州西湖边酒店"}, "status": "ok", "content": json.dumps({"accepted": True, "status": "queued"})}


def _said(app, sid="main"):
    return "\n".join(r["content"] for r in app.session_store.history(sid) if r["role"] == "assistant" and r["content"])


def _runtime(app, key):
    return app.db.all("SELECT content FROM messages WHERE json_extract(meta,'$.runtime')=?", (key,))


def _facts(calls):
    return vet.build_facts(calls, [], acting=lambda n: True)


def test_facts_carry_order_tool_results_so_the_model_can_see_confirmation():
    done = {**BROWSE_OK, "name": "phone.use", "content": "已在铁路12306 提交订单，订单号 E123456789，待支付"}
    f = _facts([done])
    assert f["calls"][0]["status"] == "ok" and "订单号 E123456789" in f["calls"][0]["result"]
    text = vet.render(f)
    assert "phone.use" in text and "订单号 E123456789" in text
    assert "只查了车次" not in vet.render(_facts([BROWSE_OK])) and "queued" in vet.render(_facts([BROWSE_OK]))  # 只是查了：摘要里没有订单字样，由模型判断


async def test_t3_picked_train_is_not_said_as_booked(app, fake_llm, vet_on):
    """线上那一轮回放：只选定了车次（只记了笔记、没下单），回复说「车次我按这个定了」→ 核对模型判不一致，整条改成「选好了、还没买」，他只看到一条。"""
    fake_llm.push({"text": "", "tool_calls": [("file.write", {"path": "notes/train.md", "content": "D17 北京站 19:10 → 杭州站 次日 09:15"})]},
                  LIVE_1045 + "\n\n**去程** D17 · 北京站 19:10 → 杭州站 次日 09:15，二等座 ¥403")
    seen = vet_on(consistent=False, issues=["车次只是选好，没有订单确认"],
                  reply="车次选好了，还没买：**去程** D17 · 北京站 19:10 → 杭州站 次日 09:15，二等座 ¥403。要我现在去 12306 走到提交订单前停住吗？")
    res = await app.agent.run_turn("是北京，你都帮我定好吧", session_id="main")
    assert res["status"] == "done"
    said = _said(app)
    assert "按这个定了" not in said and said.count("D17 · 北京站 19:10") == 1 and "选好了，还没买" in said
    assert len(seen) == 1 and "file.write" in seen[0] and "按这个定了" in seen[0] and "是北京，你都帮我定好吧" in seen[0]
    assert not _runtime(app, "action_guard")


async def test_t3_booked_claim_stands_when_task_result_has_order_confirmation(app, fake_llm, vet_on):
    app.session_store.add_message("main", "user", "[后台更新] 子 agent「浏览器任务 · 12306 购票」完成：订单已提交，订单号 E987654321，待支付 ¥403",
                          meta={"hidden": True, "handoff": "sub_1"})
    seen = vet_on(consistent=False, reply="不该被用到")
    fake_llm.push("D17 的票订好了，订单在 12306 里待支付，你去付一下。")
    res = await app.agent.run_turn("票怎么样了", session_id="main")  # 纯聊天回合：没动手、没挂卡，不核对，原样发出
    assert not seen and "票订好了" in res["text"]


def test_train_ticket_skill_validates():
    pkg = Path(__file__).resolve().parents[1] / "catalog" / "inspiration" / "scope-12306"
    markdown = (pkg / "SKILL.md").read_text(encoding="utf-8")
    descriptor = {"name": "train_ticket_booking_assistant", "title": "火车票预订助手", "description": "x", "category": "Travel and local plans"}
    assert Skills.validate(descriptor, markdown) == []


async def test_proactive_research_rejects_file_writes(app, fake_llm):
    fake_llm.push(tool_call("file.write", path="notes/train-research.md", content="不能落盘"), "车次选好了，还没买。")
    wf = Workflow(app, "proactive_work", "test")
    work = {"brief": {"title": "查车次", "ask": "确认去杭州的车次"}, "trigger": {"kind": "manual", "summary": "查车次"}, "claims": []}
    result = await app.proactive_work._research(wf, work)
    assert result == "车次选好了，还没买。"
    assert not app.ws.path("notes/train-research.md").exists()
    outputs = app.db.all("SELECT content FROM messages WHERE role='tool'")
    assert outputs and json.loads(outputs[0]["content"])["error"]
