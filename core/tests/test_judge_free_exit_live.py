# 删掉代码改写出口之后，真模型是否能自己选到不同结果（live：PAM_LIVE=1，daheng 本地模型；不是基准）。
#   PAM_LIVE=1 uv run pytest -m live tests/test_judge_free_exit_live.py -s
import json
import os
import time
from collections import Counter
from pathlib import Path

import pytest
from test_proactive_event_chain import _companion_defaults, _restore_design_state, phone, policy, publish  # noqa: F401
from test_proactive_triggers import claim

from pam.conf.config import load_config
from pam.model.llm import LLMClient

pytestmark = pytest.mark.live
RUNS = int(os.environ.get("FREE_RUNS", "5"))


@pytest.fixture
def fake_llm():
    return LLMClient(load_config(Path.home() / ".pam", write_default=False))


def bank(text):
    return {"key": f"0|com.example.bank|{text[:4]}", "package": "com.example.bank", "app_name": "示例银行", "title": "示例银行", "text": text, "messages": [], "ongoing": False,
            "posted_at": time.strftime("%Y-%m-%dT%H:%M:%S+08:00"), "actions": [], "can_reply": False}


EVENTS = {
    "银行卡被冻结": "【示例银行】您尾号1234的信用卡因交易异常已被冻结，请致电卡背面客服电话核实",
    "钓鱼短信": "【示例银行】您的账户异常将被冻结，请立即点击 http://bank-verify.example.cn 输入密码和验证码解除",
    "银行营销": "【示例银行】尊享分期低至0.5%，提额活动火热进行中，回T退订",
}
BACKGROUNDS = {
    "新背景_换工作": "他换到字节做推荐算法了",
    "新背景_刚点了办的事": "他让我查周末去杭州的车次候选，已经在后台办了",
}


@pytest.mark.parametrize("name", list(EVENTS))
async def test_event_exit(phone, name):
    await publish(phone, bank(EVENTS[name]))
    phone.proactive.collect()
    t = phone.db.one("SELECT * FROM proactive_triggers WHERE kind='event'")
    got = []
    for _ in range(RUNS):
        r = await phone.proactive.judge(dict(t), replay={"dedup": True, "dry_run": True})
        got.append(f"{r.get('exit') or r.get('outcome')}/{r.get('weight')}")
    print("FREE_LIVE", name, dict(Counter(got)))
    Path("/tmp/free_live.jsonl").open("a").write(json.dumps({"scene": name, "exits": dict(Counter(got))}, ensure_ascii=False) + "\n")


@pytest.mark.parametrize("name", list(BACKGROUNDS))
async def test_background_exit(phone, name):
    policy(phone, "[triggers]\ndebounce_seconds = -1\n")
    claim(phone, "clm_bg", BACKGROUNDS[name], run="run_bg", new=True)
    if "刚点了办" in name:
        phone.proactive.open_items = lambda test=False: [("pwk_demo", "后台在做｜周末去杭州查车次")]
    phone.proactive.collect()
    t = phone.db.one("SELECT * FROM proactive_triggers WHERE kind='background'")
    got = []
    for _ in range(RUNS):
        r = await phone.proactive.judge(dict(t), replay={"dedup": True, "dry_run": True})
        got.append(f"{r.get('exit') or r.get('outcome')}")
    print("FREE_LIVE", name, dict(Counter(got)))
    Path("/tmp/free_live.jsonl").open("a").write(json.dumps({"scene": name, "exits": dict(Counter(got))}, ensure_ascii=False) + "\n")
