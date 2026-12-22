# 夜间学习简报的主动推送（docs/design/self_improvement.md）：简报 → push 步骤 → 工作单（brief.ready）→ 主动卡
# 跑：cd core && nice -n 15 uv run pytest tests/test_studying_push.py -q
from __future__ import annotations

import json
from datetime import datetime, timedelta

import pytest
from conftest import finish, step_of

from pam.initiative import proactive_dont
from pam.initiative import proactive_settings as ps
from pam.initiative import proactive_work as pw

STUDY = dict(note_md="## 发现\n九点前人少\n\n## Research Trajectory\n- 市集官网", keyword_variants=["市集", "人流"], evidence_delta="早上人少",
             briefing_disposition="create", briefing_reason="新")
SAY = "我查了你说想去的周六市集，早上九点前去人最少。"


@pytest.fixture(autouse=True)
def daytime(monkeypatch):
    monkeypatch.setattr(pw.ProactiveWork, "foreground", lambda self: False)
    monkeypatch.setattr("pam.initiative.quiet_hours.now_local", lambda app: datetime.now(ps.tz(app)).replace(hour=15, minute=0, second=0, microsecond=0))


def script(fake_llm, muted_id="", until="", button="看看人流", asked=None):
    def r(m, role, t):
        st = step_of(m)
        if st.startswith("studying/study_"):
            return finish(**STUDY)
        if st.startswith("studying/write_brief"):
            return finish(title="周六中央市集", letter_md="九点前去人最少。", delivery_message=SAY, valid_until=until)
        if st.startswith("studying/verify_brief"):
            return finish(verdict="pass")
        if st.startswith("studying/push"):
            if asked is not None:
                asked.append(m[0]["content"])
            return finish(muted_id=muted_id, button=button)
        if st == "studying/infer_leads":
            return finish(outcome="no_change")
        raise AssertionError(st)

    fake_llm.responder = r


def works(app) -> list[dict]:
    return app.db.all("SELECT * FROM proactive_work")


async def test_letter_becomes_card_with_model_words(app, fake_llm):
    g = app.goals.create("周六去中央市集", "")
    script(fake_llm)
    res = await app.studying.run(force=True)
    await app.proactive_work.wait_idle()
    aid = res["letters"][0]["artifact_id"]
    (w,) = works(app)
    assert w["status"] == "succeeded" and json.loads(w["artifact_ids"]) == [aid] and w["goal_id"] == g["goal_id"]
    card = app.db.one("SELECT * FROM proactive_exits WHERE work_id=?", (w["work_id"],))
    assert card["artifact_id"] == aid and card["kind"] == "studying" and card["button_label"] == "看看人流" and SAY in card["did"] and card["message_id"]


async def test_letter_artifact_is_not_collected_as_new_material(app, fake_llm):
    app.goals.create("周六去中央市集", "")
    script(fake_llm)
    res = await app.studying.run(force=True)
    app.proactive.collect()
    key = f"artifact:{res['letters'][0]['artifact_id']}"
    assert app.db.one("SELECT 1 AS x FROM proactive_triggers WHERE key=?", (key,)) is None


async def test_muted_class_is_pointed_out_by_model_and_not_pushed(app, fake_llm):
    app.goals.create("周六去中央市集", "")
    row = proactive_dont.add(app.db, "muted", "work:old", label="周末出行", scope="kind", extra={"seen": "市集"})
    asked = []
    script(fake_llm, muted_id=row["id"], asked=asked)
    res = await app.studying.run(force=True)
    assert res["letters"] and works(app) == [] and f"[{row['id']}]" in asked[0] and "周末出行" in asked[0]


async def test_unknown_muted_id_does_not_block(app, fake_llm):
    app.goals.create("周六去中央市集", "")
    script(fake_llm, muted_id="编出来的")
    await app.studying.run(force=True)
    assert len(works(app)) == 1


async def test_category_off_or_thumbs_down_or_expired_skip_the_push_without_model(app, fake_llm, monkeypatch):
    app.goals.create("周六去中央市集", "")
    asked = []
    script(fake_llm, asked=asked)
    on = ps.category_on
    monkeypatch.setattr(ps, "category_on", lambda key: key != "studying")
    await app.studying.run(force=True)
    monkeypatch.setattr(ps, "category_on", on)
    proactive_dont.add(app.db, "thumbs", "studying", label="studying", scope="kind", days=14)
    await app.studying.run(force=True)
    proactive_dont.remove(app.db, lambda r: r["key"] == "studying")
    past = (datetime.now(app.tasks.tz) - timedelta(days=1)).isoformat()
    script(fake_llm, until=past, asked=asked)
    await app.studying.run(force=True)
    assert works(app) == [] and asked == []


async def test_expired_while_queued_is_skipped_by_executor(app, fake_llm):
    app.goals.create("周六去中央市集", "")
    script(fake_llm)
    res = await app.studying.run(force=True)
    await app.proactive_work.wait_idle()
    aid = res["letters"][0]["artifact_id"]
    w = app.proactive_work.enqueue({"kind": "studying", "key": "studying:late", "title": "x", "summary": "x"}, [],
                                   {"topic": "x", "title": "x", "ask": "x", "ready": {"artifact_id": aid, "summary": "x", "valid_until": 1.0}})
    await app.proactive_work.wait_idle()
    row = app.proactive_work.get(w["work_id"])
    assert row["status"] == "cancelled" and row["reason_code"] == "skipped"


async def test_push_step_failure_keeps_letter_but_no_push(app, fake_llm):
    app.goals.create("周六去中央市集", "")
    script(fake_llm)
    base = fake_llm.responder

    def r(m, role, t):
        if step_of(m).startswith("studying/push"):
            return {"text": "not json"}
        return base(m, role, t)

    fake_llm.responder = r
    res = await app.studying.run(force=True)
    assert res["letters"] and app.ws.path(res["letters"][0]["path"]).exists() and works(app) == []
