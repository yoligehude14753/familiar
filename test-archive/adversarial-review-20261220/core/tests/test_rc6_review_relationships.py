# RC6 第二轮 W31：合并拒绝整组中止、英文词界、隐藏弱候选更新、历史回填不新增问题。
from __future__ import annotations

import asyncio
import json

import pytest

from conftest import finish, modules_on, step_of
from pam.base.rpc_base import RpcError
from pam.entry.rpc import Rpc
from pam.jobs.pipeline import StepError
from pam.mem import people_graph as pg
from pam.store.db import now
from pam.store.workspace import GROUPS_INDEX, PEOPLE_INDEX

_mods = modules_on("relationships")
PASS = finish(verdicts=[
    {"reading": "evidence_grounded", "verdict": "pass"},
    {"reading": "preservation", "verdict": "pass"},
])


def person(app, slug, name, *, nick="", rank=1, updated="2026-01-01", summary="", facts="", history=""):
    app.ws.write(
        f"memory/people/{slug}.md",
        f"---\ndisplay_name: {name}\n" + (f"nickname: {nick}\n" if nick else "")
        + f"summary: {summary or name}\nrank: {rank}\nupdated: {updated}\n---\n# {name}\n\n"
        f"## Facts\n{facts}\n\n## History\n{history}\n",
    )


def group(app, slug, name, members, *, rank=1, updated="2026-01-01"):
    app.ws.write(
        f"memory/groups/{slug}.md",
        f"---\ndisplay_name: {name}\nsummary: {name}\nrank: {rank}\nupdated: {updated}\n---\n# {name}\n\n"
        "## Members\n" + "\n".join(f"- [{n}](../people/{s}.md)" for s, n in members) + "\n",
    )


def rpc(app):
    return Rpc(app, background=lambda c: None)


async def people_same_rpc(app, pair_id, same):
    return await rpc(app).call("people.same", {"pair_id": pair_id, "same": same}, None)


def seed_ann_pair(app):
    rs = app.relationships
    person(app, "ann-a", "Ann", rank=1, facts="- old source fact")
    person(app, "ann-b", "Ann", rank=2, facts="- old target fact")
    group(app, "volunteers", "Volunteers", [("ann-a", "Ann")], rank=1)
    group(app, "neighbors", "Neighbors", [("ann-a", "Ann")], rank=2)
    assert pg.ask(rs, "ann-a", "ann-b", "Both pages list Ann", recent_texts=["Ann called"])
    return pg.page(rs)["ask"][0]["id"]


def merge_payload():
    return {
        "people": [
            {"slug": "ann-b", "display_name": "Ann", "summary": "Mixed target profile",
             "facts": "- old target fact\n- old source fact", "evidence": ["msg:x"]},
            {"slug": "ann-a", "display_name": "Ann", "summary": "Source pending merge",
             "merge_into": "ann-b", "evidence": ["msg:x"]},
        ],
        "groups": [
            {"slug": "volunteers", "display_name": "Volunteers", "summary": "Volunteers circle update",
             "members": "- [Ann](../people/ann-a.md)\n", "dynamics": "- circle mixed update",
             "evidence": ["msg:x"]},
        ],
    }


@pytest.mark.parametrize(
    "reject_at,repair_mode",
    [
        ("relationships/pages", "empty"),
        ("relationships/pages", "error"),
        ("relationships/verify_pages", "empty"),
        ("relationships/verify_pages", "error"),
        ("relationships/repair_pages", "empty"),
        ("relationships/repair_pages", "error"),
    ],
    ids=["writer-waiting-empty-repair", "writer-waiting-failed-repair", "review-empty-repair",
         "review-failed-repair", "repair-empty-repair", "repair-failed-repair"],
)
async def test_rejection_anywhere_in_real_review_aborts_whole_merge(app, fake_llm, reject_at, repair_mode):
    rs = app.relationships
    pair_id = seed_ann_pair(app)
    app.db.kv_set("relationships.watermark", "123.0")
    app.session_store.add_message("main", "user", "Ann called about the volunteers circle")
    tracked = [
        ("person", "ann-a"), ("person", "ann-b"), ("group", "volunteers"), ("group", "neighbors"),
    ]
    before_pages = {path: rs.page_text(*path) for path in tracked}
    before_people_index = app.ws.read(PEOPLE_INDEX)
    before_groups_index = app.ws.read(GROUPS_INDEX)
    writes_before = rs.writes
    rejected = {"done": False}

    async def hook(messages):
        if step_of(messages) == reject_at and not rejected["done"]:
            rejected["done"] = True
            assert await people_same_rpc(app, pair_id, False) == {"slug": ""}

    fake_llm.hook = hook

    def responder(messages, role, tools):
        step = step_of(messages)
        if step == "relationships/pages":
            return finish(**merge_payload())
        if step == "relationships/verify_pages":
            # 审稿只把源页标成待修；目标页、圈子必须仍留在 passed 里，才能复现局部放行漏洞。
            return finish(verdicts=[
                {"reading": "evidence_grounded", "verdict": "pass"},
                {"reading": "preservation", "verdict": "fail",
                 "failing": [{"slug": "ann-a", "reason": "source still needs repair"}]},
            ])
        if step == "relationships/verify_pages_recheck":
            return PASS
        if step == "relationships/repair_pages":
            if repair_mode == "error":
                raise StepError("controlled repair failure")
            return finish(people=[], groups=[])
        return finish(outcome="no_change")

    fake_llm.responder = responder
    result = await rs.run()

    assert rejected["done"]
    assert result["outcome"] == "user_changed" and result["pages"] == []
    assert {path: rs.page_text(*path) for path in tracked} == before_pages
    assert app.ws.read(PEOPLE_INDEX) == before_people_index
    assert app.ws.read(GROUPS_INDEX) == before_groups_index
    assert app.db.kv_get("relationships.watermark") == "123.0"
    assert pg.apart(app) == {frozenset(("ann-a", "ann-b"))}
    assert app.db.one("SELECT 1 FROM people_same WHERE state='merged'") is None
    assert rs.writes == writes_before
    steps = [step_of(c["messages"]) for c in fake_llm.calls]
    assert "relationships/pages" in steps and "relationships/verify_pages" in steps
    assert "relationships/repair_pages" in steps


async def test_successful_merge_updates_target_circle_and_relinks_members(app, fake_llm):
    rs = app.relationships
    seed_ann_pair(app)
    app.db.kv_set("relationships.watermark", "123.0")
    app.session_store.add_message("main", "user", "Ann called about the volunteers circle")

    def responder(messages, role, tools):
        step = step_of(messages)
        if step == "relationships/pages":
            return finish(**merge_payload())
        if step in ("relationships/verify_pages", "relationships/verify_pages_recheck"):
            return PASS
        return finish(outcome="no_change")

    fake_llm.responder = responder
    result = await rs.run()

    assert result["outcome"] == "updated"
    assert "person:ann-b" in result["pages"]
    assert not rs.page_text("person", "ann-a")
    target = rs.page_text("person", "ann-b")
    assert "Mixed target profile" in target and "old source fact" in target
    for slug in ("volunteers", "neighbors"):
        text = rs.page_text("group", slug)
        assert "(../people/ann-b.md)" in text and "(../people/ann-a.md)" not in text
    assert "Volunteers circle update" in rs.page_text("group", "volunteers")
    row = app.db.one("SELECT * FROM people_same WHERE state='merged'")
    assert (row["a"], row["b"], row["made_by"]) == ("ann-a", "ann-b", "model")
    assert {"volunteers", "neighbors"} <= set(json.loads(row["extra"])["groups"])
    assert float(app.db.kv_get("relationships.watermark")) > 123.0
    assert pg.apart(app) == set()


def test_english_name_reason_uses_word_boundaries_and_same_rpc_returns_not_found(app):
    rs = app.relationships
    person(app, "ann-a", "Ann")
    person(app, "ann-b", "Ann")

    # 理由里的 annual 不是 Ann；用户消息已经明确叫 Ann 也不能把错误理由变真。
    assert pg.ask(rs, "ann-a", "ann-b", "Both attended the annual meeting", recent_texts=["Ann called"]) is False
    assert not app.db.all("SELECT 1 FROM people_same WHERE state='ask'")

    t = now()
    with app.db.write() as c:
        c.execute(
            "INSERT INTO people_same(pair_id,kind,a,b,state,made_by,reason,created_at,updated_at) "
            "VALUES('legacy-annual','person','ann-a','ann-b','ask','model','Both attended the annual meeting',?,?)",
            (t - 120, t - 120),
        )
    assert pg.page(rs)["ask"] == []
    with pytest.raises(KeyError):
        pg.answer(rs, "legacy-annual", True)
    with pytest.raises(RpcError) as err:
        # 同步用例里直接跑真实 RPC 入口，核对 KeyError 对外仍是 not_found。
        asyncio.run(people_same_rpc(app, "legacy-annual", True))
    assert err.value.code == "not_found"

    # 明确点名共有英文名（大小写不敏感、所有格）才通过；不误伤含有 Ann 的更长词。
    assert pg._why_names_overlap(rs, "ann-a", "ann-b", "Both pages list Joanne", {}) is False
    assert pg._why_names_overlap(rs, "ann-a", "ann-b", "Both mention Annabel", {}) is False
    assert pg._why_names_overlap(rs, "ann-a", "ann-b", "Both attended annual planning", {}) is False
    assert pg._why_names_overlap(rs, "ann-a", "ann-b", "Ann's profile is on Both pages", {}) is True
    assert pg._why_names_overlap(rs, "ann-a", "ann-b", "BOTH PAGES LIST aNN", {}) is True
    assert pg.ask(rs, "ann-a", "ann-b", "Both pages list Ann", recent_texts=["ANN's call came in"]) is True
    asks = pg.page(rs)["ask"]
    assert len(asks) == 1 and asks[0]["why"] == "Both pages list Ann"

    # 全名短语保持词界，间隔空白不误判成另一句话。
    person(app, "ann-lee-a", "Ann Lee", rank=1)
    person(app, "ann-lee-b", "Ann Lee", rank=2)
    assert pg._why_names_overlap(rs, "ann-lee-a", "ann-lee-b", "Both pages list Ann Lee", {}) is True
    assert pg._why_names_overlap(rs, "ann-lee-a", "ann-lee-b", "Both mention Ann's Lee annual", {}) is False
    # 中文保留子串语义。
    person(app, "zhou-a", "周晴", rank=1)
    person(app, "zhou-b", "周晴", rank=2)
    assert pg._why_names_overlap(rs, "zhou-a", "zhou-b", "两页都记载周晴的情况", {}) is True


async def test_legacy_weak_candidate_is_replaced_by_new_strong_evidence(app):
    rs = app.relationships
    person(app, "ann-a", "Ann")
    person(app, "ann-b", "Ann")
    t = now() - 43200  # 半天前留下的弱行
    with app.db.write() as c:
        c.execute(
            "INSERT INTO people_same(pair_id,kind,a,b,state,made_by,reason,created_at,updated_at) "
            "VALUES('legacy-weak','person','ann-a','ann-b','ask','model','同群出现',?,?)",
            (t, t),
        )

    assert pg.page(rs)["ask"] == []
    assert pg.ask(rs, "ann-a", "ann-b", "Both pages list Ann", recent_texts=["Ann called"]) is True
    asks = (await rpc(app).call("people.page", {}, None))["ask"]
    assert len(asks) == 1 and asks[0]["why"] == "Both pages list Ann"
    assert asks[0]["pair_id"] != "legacy-weak"
    # 旧弱行保留作历史审计，但不能再占住同对人物的待确认位。
    old = app.db.one("SELECT * FROM people_same WHERE pair_id='legacy-weak'")
    assert (old["state"], old["reason"]) == ("ask", "同群出现")
    assert not pg.ask(rs, "ann-b", "ann-a", "Both pages list Ann", recent_texts=["Ann called"])
    # 换一台端或缓存失效后仍只有最新有效理由这一张卡。
    rs._view = None
    assert [(a["pair_id"], a["why"]) for a in pg.page(rs)["ask"]] == [(asks[0]["pair_id"], "Both pages list Ann")]
    assert [(a["pair_id"], a["why"]) for a in (await rpc(app).call("people.page", {}, None))["ask"]] == [
        (asks[0]["pair_id"], "Both pages list Ann")
    ]


def test_apart_is_preserved_and_blocks_same_pair_strong_evidence(app):
    rs = app.relationships
    person(app, "ann-a", "Ann")
    person(app, "ann-b", "Ann")
    t = now() - 1800
    with app.db.write() as c:
        c.execute(
            "INSERT INTO people_same(pair_id,kind,a,b,state,made_by,reason,created_at,updated_at) "
            "VALUES('apart-ann','person','ann-b','ann-a','apart','user','user rejected',?,?)",
            (t, t),
        )

    # 反序 pair 也必须命中 apart；不能拿新证据覆盖用户拒绝。
    assert pg.ask(rs, "ann-a", "ann-b", "Both pages list Ann", recent_texts=["Ann called"]) is False
    assert not app.db.one("SELECT 1 FROM people_same WHERE state='ask'")
    row = app.db.one("SELECT * FROM people_same WHERE pair_id='apart-ann'")
    assert (row["state"], row["made_by"], row["a"], row["b"]) == ("apart", "user", "ann-b", "ann-a")
    assert pg.page(rs)["ask"] == []


async def test_backfill_with_hidden_weak_candidate_does_not_create_or_replace_question(app, fake_llm):
    rs = app.relationships
    person(app, "ann-a", "Ann", rank=1)
    person(app, "ann-b", "Ann", rank=2)
    t = now() - 43200
    with app.db.write() as c:
        c.execute(
            "INSERT INTO people_same(pair_id,kind,a,b,state,made_by,reason,created_at,updated_at) "
            "VALUES('legacy-weak','person','ann-a','ann-b','ask','model','同群出现',?,?)",
            (t, t),
        )
    old = {"slug": "ann-a", "display_name": "Ann", "summary": "old", "facts": "", "evidence": []}
    new = {"slug": "ann-b", "display_name": "Ann", "summary": "old", "facts": "", "evidence": []}

    def responder(messages, role, tools):
        step = step_of(messages)
        if step == "relationships/pages":
            return finish(people=[old, new], groups=[], maybe_same=[
                {"a": "ann-a", "b": "ann-b", "why": "Both pages list Ann"},
            ])
        return PASS if step.startswith("relationships/verify_pages") else finish(outcome="no_change")

    fake_llm.responder = responder
    await rs._run(trigger="backfill", force=False, only=[("person", "ann-a"), ("person", "ann-b")])
    rows = app.db.all("SELECT pair_id, state, reason FROM people_same")
    assert rows == [{"pair_id": "legacy-weak", "state": "ask", "reason": "同群出现"}]
    assert pg.page(rs)["ask"] == []
