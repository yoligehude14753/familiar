# 审稿类步骤输出容错与修复（统一机制）：形状差一点的交付按 schema 确定性归一（所有管线共用 coerce_shape）；
# 彻底交不出来时，关系页「不写、水位不动、不当成审过」而不是整条管线失败。
import pytest
from conftest import finish, modules_on, step_of
from pam.jobs.pipeline import coerce_shape, obj, S, validate
from pam.mem.relationships import VERDICT

_mods = modules_on("relationships")

PAGE = {"slug": "li-ming", "display_name": "李明", "first_name": "明", "last_name": "李", "nickname": "老李", "summary": "用户的大学室友。",
        "facts": "- 住上海", "history": "", "relationship": "室友", "in_common": "篮球", "open_threads": "", "strengthening": "", "evidence": ["msg:x"]}
LEADS = obj({"verdicts": {"type": "array", "items": obj({"index": {"type": "integer"}, "verdict": {"type": "string", "enum": ["pass", "fail", "hold"]}, "reason": S},
                                                         ["index", "verdict"])}})
REL = obj({"verdicts": {"type": "array", "items": VERDICT}})


def test_studying_verdict_items_as_bare_strings():
    out = coerce_shape({"verdicts": ["pass", "fail"]}, LEADS, fill=True)
    assert validate(out, LEADS) == [] and [(v["index"], v["verdict"]) for v in out["verdicts"]] == [(0, "pass"), (1, "fail")]


def test_single_object_bare_list_and_numeric_strings():
    assert validate(coerce_shape({"verdicts": {"index": "2", "verdict": "pass"}}, LEADS), LEADS) == []
    assert coerce_shape([{"index": 0, "verdict": "pass"}], LEADS) == {"verdicts": [{"index": 0, "verdict": "pass"}]}
    assert validate(coerce_shape({"verdicts": [{"reading": "preservation", "verdict": "fail", "failing": {"slug": "a", "reason": "x"}}]}, REL), REL) == []


def test_missing_verdicts_filled_only_for_judge_steps():
    assert validate(coerce_shape({}, REL, fill=True), REL) == []
    assert validate(coerce_shape({}, REL), REL)  # 写手步骤不补：缺字段照常报错重问
    assert validate(coerce_shape({"verdicts": ["maybe"]}, LEADS, fill=True), LEADS)  # 认不出的字符串不猜


async def test_judge_step_accepts_malformed_verdicts_without_retry(app, fake_llm):
    app.session_store.add_message("main", "user", "我室友李明周六约我打球")
    calls = {"n": 0}

    def r(m, role, t):
        st = step_of(m)
        if st == "relationships/pages":
            return finish(people=[PAGE], groups=[])
        if st == "relationships/verify_pages":
            calls["n"] += 1
            return finish(verdicts=[{"reading": "evidence_grounded", "verdict": "fail", "failing": ["li-ming"]},
                                    {"reading": "preservation", "verdict": "pass", "failing": []}])
        if st == "relationships/repair_pages":
            return finish(people=[PAGE], groups=[])
        if st == "relationships/verify_pages_recheck":
            return finish(verdicts=[{"reading": "evidence_grounded", "verdict": "pass"}, {"reading": "preservation", "verdict": "pass"}])
        return finish(outcome="no_change")

    fake_llm.responder = r
    res = await app.relationships.run()
    assert calls["n"] == 1 and res["pages"] == ["person:li-ming"]


async def test_review_unavailable_holds_pages_and_keeps_watermark(app, fake_llm):
    app.session_store.add_message("main", "user", "我室友李明周六约我打球")

    def r(m, role, t):
        st = step_of(m)
        if st == "relationships/pages":
            return finish(people=[PAGE], groups=[])
        if st == "relationships/verify_pages":
            return {"text": "我看了一遍，都挺好的。", "tool_calls": []}  # 没调 finish_step、也没有 JSON：整步交不出结果
        if st == "relationships/repair_pages":
            raise AssertionError("审稿都没交出结果，不该把页面当成审出问题去重写")
        return finish(outcome="no_change")

    fake_llm.responder = r
    res = await app.relationships.run()
    assert res["outcome"] == "review_unavailable" and res["pages"] == []
    assert not (app.ws.root / "memory/people/li-ming.md").exists()
    assert float(app.db.kv_get("relationships.watermark") or 0) == 0
    row = app.db.one("SELECT status, outcome FROM workflow_runs WHERE workflow='relationships' ORDER BY started_at DESC LIMIT 1")
    assert row["status"] == "succeeded" and row["outcome"] == "review_unavailable"
