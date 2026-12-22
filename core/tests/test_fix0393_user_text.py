# 面向用户的文本（bugs-0.3.9.1 Mac 第二轮 M17 / M23 / M24）：标题 / 摘要 / 原因 / 提示进三端前去掉内部 id、日志标记、
# 英文内部字段、Markdown、重复句，；对用户说「你 / 我」由产出文字的提示词要求（M45 起代码不再换人称）；动态兜底理由不写原因码；
# 记忆页条目给 display 和总条数 count。
# 跑：uv run pytest tests/test_fix0393_user_text.py
from __future__ import annotations

from pam.chat import user_text
from pam.entry.rpc import Rpc


def test_strips_internal_ids_marks_and_fields():
    """线上原句：目标页「背景[clm_…]显示他…」、产物「art 42e3ae60ac38 …」、动态「（ungrounded）」。"""
    s = user_text.clean("背景[clm_475caae047df]显示他刚收到一份报价单。")
    assert "clm_" not in s and "[" not in s and s.startswith("背景显示")
    assert user_text.title("art 42e3ae60ac38 下载文件夹视频总览 预览") == "下载文件夹视频总览 预览"
    assert user_text.title("art_42e3ae60ac38_下载文件夹视频总览") != ""
    assert user_text.clean("这帖没过审稿（ungrounded），请核实。") == "这帖没过审稿，请核实。"
    assert user_text.clean("[运行时] **整理好了** `报价单`") == "整理好了 报价单"
    assert user_text.clean("提醒你开会 [[remind:abc]]，Asia/Shanghai") == "提醒你开会"
    # 英文正文里的括号不当内部字段删
    assert user_text.clean("Check the draft (urgent).") == "Check the draft (urgent)."
    # 正文里的十六进制不是 Core 的 id 前缀，不删
    assert "deadbeef00" in user_text.clean("颜色码 deadbeef00 记一下")


def test_dedupe():
    s = "你上周存了西藏路书。你上周存了西藏路书。你上周存了西藏路书。"
    assert user_text.clean(s) == "你上周存了西藏路书。"
    assert user_text.clean("长" * 50, n=10).endswith("…") and len(user_text.clean("长" * 50, n=10)) == 10


async def test_memory_page_display_and_count(app):
    """条目原文留在 text 供「修改」；display 是去掉内部记号后给他看的（M45：代码不再把第三人称换成「你 / 我」）；count 和实际条目数一致。"""
    rows = [("c1", "preference", "他偏好先看结论"), ("c2", "event", "助手为用户制作了 [clm_475caae047df] 周报"), ("c3", "person", "小王说他下月搬家")]
    with app.db.write() as c:
        for cid, kind, text in rows:
            c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,run_id,created_at) VALUES(?,?,?,?,?,?,?,?)",
                      (cid, kind, text, "m", "", "kept", "r", 10))
    r = await Rpc(app, background=lambda c: None).call("memory.page", {"sections": ["recent", "preference", "fact", "ongoing", "boundary", "portrait", "retracted", "changes", "unclaimed"], "limit": 500}, None)
    items = {i["claim_id"]: i for s in r["sections"] for i in s["items"]}
    assert r["count"] == len(items)
    assert items["c1"]["text"] == "他偏好先看结论" and items["c1"]["display"] == "他偏好先看结论"
    assert items["c2"]["display"] in ("助手为用户制作了 周报", "助手为用户制作了周报")
    assert items.get("c3") is None or items["c3"]["display"] == "小王说他下月搬家"


# ---------- M45：换人称改由提示词保证（代码不兜底）：每个产出「给用户看的字」的提示词都要求用「你 / 我」 ----------
RULE = "不写「用户」「他」「助手」（英文界面写 you / I）"
PERSON_PROMPTS = {  # 调用点（proactive_exits.post / fit_say / update_card）的字段 → 产出它的提示词块
    "steps/proactive_judge": "seen / say（proactive_exits.post 的 seen、did，经 fit_say）",
    "steps/proactive_offer": "text（差一步的卡，proactive_exits.offer 的 did）",
    "steps/proactive_work_act": "最后写给他的说明（done 卡的 did / summary）",
    "steps/proactive_work_make": "summary（done 卡的 summary）",
    "blocks/goal_loop/how_this_round_ends": "goal.loop_finish 的 say（last_step 卡的 did）",
}


def test_person_rule_is_in_every_prompt_that_writes_user_facing_text():
    from pam import prompts

    for block in PERSON_PROMPTS:
        assert RULE in prompts.load(block), block


def test_no_person_swapping_code_left():
    import re
    from pathlib import Path

    src = Path(user_text.__file__).parent
    hits = [f"{p.name}:{i}" for p in src.rglob("*.py") for i, line in enumerate(p.read_text("utf-8").splitlines(), 1)
            if re.search(r"second_person|person=", line)]
    assert hits == []
    assert not hasattr(user_text, "second_person") and "person" not in user_text.clean.__code__.co_varnames[:user_text.clean.__code__.co_argcount]
