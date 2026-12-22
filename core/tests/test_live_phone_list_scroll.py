# 真模型验证（live：PAM_LIVE=1 才跑，默认跳过）：截图引擎在「划不动的内嵌网页列表」上，收到新的「划了没动」提示后下一步怎么走。
#   PAM_LIVE=1 PAM_LIVE_SHOT=/tmp/shot-list.jpg uv run pytest -m live tests/test_live_phone_list_scroll.py -s -o addopts=""
# 真的：Core 的 phone_vision.system_prompt / observation / 12306 使用知识 / parse_action 全是真代码，模型是真视觉模型（phone_vision.status 选出的免费能看图模型）。
# 桩的：手机。截图是 11-16 真机 0.3.9.78 彩排留下的 12306 车次列表页（PAM_LIVE_SHOT），历史和「上一步结果」是照真机日志写的：往下划了两次、画面没变。
#   没有真的手机在划，所以这里只回答「模型看到提示后会不会换办法」，不回答「划动手势在真机上能不能动」。
from __future__ import annotations

from pam.phone.phone_knowledge import NO_CONSTRAINTS

import base64
import json
import os
import re
from pathlib import Path

import pytest

from pam.phone import phone_knowledge, phone_vision
from pam.phone.phone_vision import observation, parse_action, system_prompt
from test_live_proactive_phone_fix import dump, make_app

pytestmark = pytest.mark.live

SHOT = Path(os.environ.get("PAM_LIVE_SHOT", "/tmp/shot-list.jpg"))
RUNS = int(os.environ.get("PAM_LIVE_RUNS", "4"))
GOAL = ("在铁路12306 App 里查去程：乘车日期 2026-11-20（周五），北京南→杭州东，只要 17:00 之后发车的车次，带回车次、出发到达时间、历时、票价、二等座/一等座余票。"
        "只读、不下单，停在车次列表页即可。")
KOTLIN = Path(__file__).resolve().parents[2] / "android/app/src/main/java/dev/yoli/pam/hands/vision/VisionLoop.kt"


def stuck_note() -> str:
    """从 Kotlin 源码里取 SCROLL_STUCK_NOTE 原文（两段字符串拼接），保证测的就是端上发给模型的那句。"""
    m = re.search(r'const val SCROLL_STUCK_NOTE = ((?:"[^"\n]*"\s*\+?\s*)+)', KOTLIN.read_text("utf-8"))
    assert m, "VisionLoop.kt 里没找到 SCROLL_STUCK_NOTE"
    return "".join(re.findall(r'"([^"\n]*)"', m.group(1)))


async def ask(app, with_note: bool, knowledge: bool) -> dict:
    img = base64.b64encode(SHOT.read_bytes()).decode()
    system = system_prompt(GOAL, "铁路12306", [], "zh")
    if knowledge:
        kn = phone_knowledge.Use(goal=GOAL, constraints=list(NO_CONSTRAINTS))
        system += "\n\n" + phone_knowledge.block_for(app, kn, "com.MobileTicket", engine="vision")
    feedback = "界面没有变化。" + (" " + stuck_note() if with_note else "")
    p = {"package": "com.MobileTicket", "image_w": 460, "image_h": 1024, "screen_w": 1080, "screen_h": 2400, "history": [
        "点 (500,415) 「查询车票」", "等 3000 ms", "滚动 down", "滚动 down"], "notes": ["07:04 G815 北京南→杭州东 13:02 ¥601起；07:45 G817 13:54 ¥644起；07:52 G37 13:31 ¥748起；07:56 G39 12:33 ¥630起"],
         "feedback": feedback, "nodes": ""}
    st = await phone_vision.status(app)
    assert st["available"], st
    msgs = [{"role": "system", "content": system},
            {"role": "user", "content": [{"type": "text", "text": observation(p, 5, 30)},
                                         {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{img}"}}]}]
    res = await app.llm.chat(msgs, role="subagent", model=st["models"][0], fallback=False, max_tokens=phone_vision.MAX_TOKENS, temperature=0.1)
    a = parse_action(res.text or "", 460, 1024) or {}
    return {"model": res.model, "action": a.get("action"), "label": a.get("label"), "direction": a.get("direction"), "raw": (res.text or "")[:400]}


@pytest.mark.skipif(not SHOT.exists(), reason="PAM_LIVE_SHOT 没给截图")
async def test_live_stuck_scroll_changes_method(tmp_path, monkeypatch):
    app, _stub = make_app(tmp_path, monkeypatch, "water")
    try:
        out: dict = {}
        for name, with_note, knowledge in (("旧提示（只有界面没变）", False, False), ("新提示", True, False), ("新提示 + 12306 知识", True, True)):
            out[name] = [await ask(app, with_note, knowledge) for _ in range(RUNS)]
        dump("list-scroll", out)
        print(json.dumps({k: [x["action"] for x in v] for k, v in out.items()}, ensure_ascii=False))
    finally:
        await app.close()
