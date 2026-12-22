import json

import pytest

from pam.feeds.ideas import IdeaUnavailable
from test_inspiration import inspiration


def persist(app, catalog_id="sample"):
    brief = {"signal": "用户有报告需要核对", "lane": "synthesize", "domain": "work", "catalog_id": catalog_id}
    card = {"title": "核对报告", "summary": "逐项核对材料", "rationale": "有材料待核对",
            "self_ratings": {"personalization": 4, "novelty": 4, "feasibility": 4, "value": 4},
            "contract": {"success_criteria": ["报告已核对"]}}
    return app.ideas._persist("test-generation", brief, card, {"craft": 4}, "report-key")


def test_catalog_link_is_persisted_and_duplicate_is_rejected(app, inspiration):
    iid = persist(app)
    row = app.ideas.get(iid)
    assert row["catalog_id"] == "sample" and row["catalog_version"] == "1.0"
    assert app.ideas.brief(row)["catalog_id"] == "sample"
    assert app.ideas.card(iid)["catalog_version"] == "1.0"
    with pytest.raises(ValueError, match="已存在"):
        persist(app)


def test_missing_user_material_blocks_claim_without_session(app, inspiration):
    iid = persist(app)
    before = app.db.one("SELECT COUNT(*) AS n FROM sessions")["n"]
    with pytest.raises(IdeaUnavailable) as error:
        app.ideas.claim(iid)
    assert error.value.readiness["blockers"][0]["code"] == "material_required"
    assert app.ideas.get(iid)["build_status"] == "not_started"
    assert app.db.one("SELECT COUNT(*) AS n FROM sessions")["n"] == before


async def test_supplied_material_is_attached_to_linked_idea_session(app, inspiration, fake_llm):
    service, doc, _ = inspiration
    attachment = service._stage_fixture("sample", doc["fixture"])[0]
    iid = persist(app)
    status, sid, _ = app.ideas.claim(iid, {"source": attachment["file_id"]})
    assert status == "accepted"
    assert app.session_store.session(sid)["context"]["inspiration_materials"] == {"source": attachment["file_id"]}
    await app.ideas.do(iid, session_id=sid)
    sent = [json.loads(m["meta"]) for m in app.session_store.history(sid) if m["role"] == "user" and json.loads(m["meta"]).get("attachments")]  # 材料挂在点「就这么办」那条可见的话上（来源 click）
    assert sent[0]["input"]["via"] == "click" and sent[0]["attachments"][0]["file_id"] == attachment["file_id"]


async def test_direct_catalog_execution_obeys_module_gate(app, inspiration, fake_llm):
    iid = persist(app)
    app.modules.set("inspiration", False)
    with pytest.raises(IdeaUnavailable):
        await app.ideas.do(iid)
    assert not fake_llm.calls
    assert app.ideas.get(iid)["session_id"] is None


def test_dismiss_feedback_deduplicates_catalog_ideas(app, inspiration):
    service, _, _ = inspiration
    service.feedback("sample", "dismiss")
    with pytest.raises(ValueError, match="已忽略"):
        persist(app)
    assert app.db.one("SELECT COUNT(*) AS n FROM ideas")["n"] == 0


def test_unknown_catalog_cannot_be_linked(app, inspiration):
    with pytest.raises(KeyError):
        persist(app, "missing")
    assert app.db.one("SELECT COUNT(*) AS n FROM ideas")["n"] == 0
