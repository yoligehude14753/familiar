# 画像收尾的两条约定（docs/design/portrait.md §C.4.2、§D.2）：
# 工资、体检照常记、带数字，记忆页上数字先折起来、点开详情才看到（画像页、撤回列表同样折，存的原文和给模型的不变）；
# 只在聊天截图里看到的结论把握压低、标「待印证」、不进画像，另一张聊天截图不算印证，不是聊天截图的材料印证后才升级。
from __future__ import annotations

import time

from conftest import finish, step_of
from test_memory_infer import add_claim, add_item, claims, rpc
from test_memory_review import same_as
from test_proactive_pipeline import _companion_defaults, _restore_design_state  # noqa: F401

DAY = 86400
NOW = time.time()
SHOT = "android.screenshots"


def shot(app, name: str, typ: str, at: float) -> str:
    """一张读过的截图观察（entities 带读图判出的类型），返回观察 id。"""
    if not app.ingest.get_source(SHOT):
        app.ingest.register_source(SHOT, platform="android", origin_kind="image")
    app.ingest.put_observations(SHOT, [{"kind": "image", "text": f"截图 {name}", "observed_at": at, "dedup_key": f"image:{name}",
                                        "entities": [{"type": "image_type", "value": typ}]}])
    return app.db.one("SELECT id FROM observations WHERE source=? ORDER BY created_at DESC, rowid DESC LIMIT 1", (SHOT,))["id"]


def writes(app, responder, text: str):
    """写手把这条写进 MEMORY.md（文件里还没有时）：写进文件才算记住（T-104），记忆页、待印证都按已记住的条目算。"""
    def r(m, role, t):
        st = step_of(m)
        if st == "memory/reconcile" and text not in (app.ws.read("MEMORY.md") or ""):
            return finish(edits=[{"op": "insert_after", "line": 1, "text": f"- {text}"}])
        if st == "memory/review":
            return finish(reviews=[{"index": 0, "approve": True}])
        return responder(m, role, t)
    return r


def item(page: dict, cid: str) -> dict:
    return next(i for s in page["sections"] for i in s["items"] if i["claim_id"] == cid)


async def test_pay_and_checkup_numbers_fold_until_opened(app):
    add_claim(app, "clm_pay", "他 9 月工资到手 18,520 元", kind="fact", conf=0.8, hyp=0)
    add_claim(app, "clm_bp", "他 2026-11-02 体检，血压 128/82，体重 71.5kg", kind="fact", conf=0.8, hyp=0)
    add_claim(app, "clm_run", "他每周跑 3 次步", kind="fact", conf=0.8, hyp=0)
    app.ws.write("memory/portrait.md", "你 9 月工资到手 18,520 元，每周跑 3 次步。")
    page = await rpc(app).call("memory.page", {"sections": ["recent", "preference", "fact", "ongoing", "boundary", "portrait", "retracted", "changes", "unclaimed"], "limit": 500}, None)
    pay, bp, run = item(page, "clm_pay"), item(page, "clm_bp"), item(page, "clm_run")
    assert "18,520" not in pay["display"] and "••" in pay["display"] and "18,520" in pay["detail"] and "9 月" in pay["display"]
    assert "128/82" not in bp["display"] and "2026-11-02" in bp["display"] and "71.5" in bp["detail"]
    assert run["display"].endswith("3 次步") and "detail" not in run  # 不是工资、体检这类：照常显示
    assert "18,520" not in page["portrait"]["text"] and "18,520" in app.portrait.get()["text"]  # 存的画像不变，只是页面上折
    await rpc(app).call("memory.retract", {"claim_id": "clm_pay"}, None)
    page = await rpc(app).call("memory.page", {"sections": ["recent", "preference", "fact", "ongoing", "boundary", "portrait", "retracted", "changes", "unclaimed"], "limit": 500}, None)
    assert [("18,520" in x["display"]) for x in page["retracted"] if x["claim_id"] == "clm_pay"] == [False]


async def test_chat_screenshot_claim_waits_for_an_independent_source(app, fake_llm):
    text = "用户下个月去成都出差"
    s1, s2 = shot(app, "c1", "chat", NOW - 3 * DAY), shot(app, "c2", "chat", NOW - 2 * DAY)
    add_item(app, f"聊天截图：{text}", source=f"image:{SHOT}", kind="image", ref=f"obs:{s1}", seen=NOW - 3 * DAY)
    fake_llm.responder = writes(app, same_as(text, "出差"), text)
    await app.memory.consolidate()
    c = next(c for c in claims(app) if c["text"] == text)
    assert c["confidence"] == 0.3 and c["hypothesis"] == 1
    app.ws.write("MEMORY.md", f"# 记忆\n\n- {text}\n- 用户喜欢喝美式\n")
    assert text not in app.portrait.source("MEMORY.md") and "美式" in app.portrait.source("MEMORY.md")
    assert item(await rpc(app).call("memory.page", {"sections": ["recent", "preference", "fact", "ongoing", "boundary", "portrait", "retracted", "changes", "unclaimed"], "limit": 500}, None), c["claim_id"])["pending"] is True

    add_item(app, f"另一张聊天截图：{text}", source=f"image:{SHOT}", kind="image", ref=f"obs:{s2}", seen=NOW - 2 * DAY)  # 同类来源不算印证
    await app.memory.consolidate()
    c = next(x for x in claims(app) if x["claim_id"] == c["claim_id"])
    assert c["confidence"] == 0.3 and app.memory_review.pending() == {c["claim_id"]}

    add_item(app, f"日历：{text}", source="calendar:mac.eventkit_calendar", kind="calendar", ref="obs:cal1", seen=NOW - DAY)  # 不是聊天截图的材料
    await app.memory.consolidate()
    c = next(x for x in claims(app) if x["claim_id"] == c["claim_id"])
    assert c["confidence"] > 0.3 and app.memory_review.pending() == set()
    assert item(await rpc(app).call("memory.page", {"sections": ["recent", "preference", "fact", "ongoing", "boundary", "portrait", "retracted", "changes", "unclaimed"], "limit": 500}, None), c["claim_id"])["pending"] is False
    assert text in app.portrait.source("MEMORY.md")


async def test_non_chat_screenshot_is_not_held_back(app, fake_llm):
    s = shot(app, "o1", "order", NOW - DAY)
    add_item(app, "订单截图：用户买了一台空气净化器", source=f"image:{SHOT}", kind="image", ref=f"obs:{s}", seen=NOW - DAY)
    fake_llm.responder = same_as("用户买了一台空气净化器", "家电")
    await app.memory.consolidate()
    c = next(c for c in claims(app) if c["text"])
    assert c["confidence"] > 0.3 and app.memory_review.pending() == set()
