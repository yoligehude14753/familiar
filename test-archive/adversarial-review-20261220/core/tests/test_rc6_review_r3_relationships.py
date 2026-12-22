# RC6 第三轮 W31：修复稿新增合并依赖的原子拒绝，以及同圈无关 apart 不误拦正常合并。
from __future__ import annotations

import json

import pytest

from conftest import finish, modules_on, step_of
from pam.entry.rpc import Rpc
from pam.jobs.pipeline import StepError
from pam.mem import people_graph as pg
from pam.mem.relationships import member_slugs, parse_page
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


async def people_same_rpc(app, pair_id, same):
    return await Rpc(app, background=lambda c: None).call("people.same", {"pair_id": pair_id, "same": same}, None)


def seed_ann_pair(app):
    rs = app.relationships
    person(app, "ann-a", "Ann", rank=1, facts="- old source fact")
    person(app, "ann-b", "Ann", rank=2, facts="- old target fact")
    group(app, "volunteers", "Volunteers", [("ann-a", "Ann")], rank=1)
    group(app, "neighbors", "Neighbors", [("ann-a", "Ann")], rank=2)
    assert pg.ask(rs, "ann-a", "ann-b", "Both pages list Ann", recent_texts=["Ann called"])
    return pg.page(rs)["ask"][0]["pair_id"]


def tracked_state(app, paths):
    return {
        "pages": {path: app.relationships.page_text(*path) for path in paths},
        "people_index": app.ws.read(PEOPLE_INDEX),
        "groups_index": app.ws.read(GROUPS_INDEX),
        "watermark": app.db.kv_get("relationships.watermark"),
        "writes": app.relationships.writes,
        "merged": app.db.all("SELECT * FROM people_same WHERE state='merged'"),
    }


@pytest.mark.parametrize(
    "reject_at",
    ["relationships/repair_pages", "relationships/verify_pages_recheck"],
    ids=["rejected-during-repair", "rejected-during-recheck-after-repair"],
)
async def test_repair_introduced_merge_cannot_bypass_latest_user_refusal(app, fake_llm, reject_at):
    rs = app.relationships
    pair_id = seed_ann_pair(app)
    app.db.kv_set("relationships.watermark", "123.0")
    app.session_store.add_message("main", "user", "Ann called about the volunteers circle")
    paths = [("person", "ann-a"), ("person", "ann-b"), ("group", "volunteers"), ("group", "neighbors")]
    before = tracked_state(app, paths)
    rejected = {"done": False}

    async def hook(messages):
        if step_of(messages) == reject_at and not rejected["done"]:
            rejected["done"] = True
            assert await people_same_rpc(app, pair_id, False) == {"slug": ""}

    fake_llm.hook = hook

    def responder(messages, role, tools):
        step = step_of(messages)
        if step == "relationships/pages":
            # 初稿只更新 A 和圈子，没有任何合并关系；修复稿才首次加入 A → B 并返回混合过的 B。
            return finish(
                people=[{"slug": "ann-a", "display_name": "Ann", "summary": "Draft source update", "evidence": ["msg:x"]}],
                groups=[{"slug": "volunteers", "display_name": "Volunteers", "summary": "Draft circle update",
                         "members": "- [Ann](../people/ann-a.md)\n", "evidence": ["msg:x"]}],
            )
        if step == "relationships/verify_pages":
            return finish(verdicts=[
                {"reading": "evidence_grounded", "verdict": "pass"},
                {"reading": "preservation", "verdict": "fail",
                 "failing": [{"slug": "ann-a", "reason": "the repair must incorporate the target profile"}]},
            ])
        if step == "relationships/repair_pages":
            return finish(
                people=[
                    {"slug": "ann-b", "display_name": "Ann", "summary": "Mixed target profile",
                     "facts": "- old target fact\n- old source fact", "evidence": ["msg:x"]},
                    {"slug": "ann-a", "display_name": "Ann", "summary": "Source pending merge",
                     "merge_into": "ann-b", "evidence": ["msg:x"]},
                ],
                groups=[{"slug": "volunteers", "display_name": "Volunteers", "summary": "Repair circle update",
                         "members": "- [Ann](../people/ann-a.md)\n", "evidence": ["msg:x"]}],
            )
        if step == "relationships/verify_pages_recheck":
            return PASS
        return finish(outcome="no_change")

    fake_llm.responder = responder
    result = await rs.run()

    assert rejected["done"]
    assert result["outcome"] == "user_changed" and result["pages"] == []
    assert tracked_state(app, paths) == before
    assert pg.apart(app) == {frozenset(("ann-a", "ann-b"))}
    assert not app.db.one("SELECT 1 FROM people_same WHERE state='merged'")
    steps = [step_of(c["messages"]) for c in fake_llm.calls]
    for step in ("relationships/pages", "relationships/verify_pages", "relationships/repair_pages", reject_at):
        assert step in steps


@pytest.mark.parametrize("repair_failure", ["empty", "error"])
async def test_empty_or_failed_repair_keeps_original_merge_refusal(app, fake_llm, repair_failure):
    rs = app.relationships
    pair_id = seed_ann_pair(app)
    app.db.kv_set("relationships.watermark", "123.0")
    app.session_store.add_message("main", "user", "Ann called about the volunteers circle")
    paths = [("person", "ann-a"), ("person", "ann-b"), ("group", "volunteers"), ("group", "neighbors")]
    before = tracked_state(app, paths)
    rejected = {"done": False}

    async def hook(messages):
        if step_of(messages) == "relationships/repair_pages" and not rejected["done"]:
            rejected["done"] = True
            assert await people_same_rpc(app, pair_id, False) == {"slug": ""}

    fake_llm.hook = hook

    def responder(messages, role, tools):
        step = step_of(messages)
        if step == "relationships/pages":
            return finish(
                people=[
                    {"slug": "ann-b", "display_name": "Ann", "summary": "Mixed target profile",
                     "facts": "- old target fact\n- old source fact", "evidence": ["msg:x"]},
                    {"slug": "ann-a", "display_name": "Ann", "summary": "Source pending merge",
                     "merge_into": "ann-b", "evidence": ["msg:x"]},
                ],
                groups=[{"slug": "volunteers", "display_name": "Volunteers", "summary": "Volunteers circle update",
                         "members": "- [Ann](../people/ann-a.md)\n", "evidence": ["msg:x"]}],
            )
        if step == "relationships/verify_pages":
            return finish(verdicts=[
                {"reading": "evidence_grounded", "verdict": "pass"},
                {"reading": "preservation", "verdict": "fail",
                 "failing": [{"slug": "ann-a", "reason": "source needs repair"}]},
            ])
        if step == "relationships/repair_pages":
            if repair_failure == "error":
                raise StepError("controlled repair failure")
            return finish(people=[], groups=[])
        if step == "relationships/verify_pages_recheck":
            return PASS
        return finish(outcome="no_change")

    fake_llm.responder = responder
    result = await rs.run()

    assert rejected["done"]
    assert result["outcome"] == "user_changed" and result["pages"] == []
    assert tracked_state(app, paths) == before
    assert pg.apart(app) == {frozenset(("ann-a", "ann-b"))}


async def test_repair_first_merge_respects_apart_through_existing_merged_alias(app, fake_llm):
    rs = app.relationships
    person(app, "ann-a", "Ann", rank=1, facts="- old source fact")
    person(app, "ann-b", "Ann", rank=2, facts="- old target fact")
    person(app, "ann-c", "Ann C", rank=3, facts="- old alias fact")
    pg.merge_pages(rs, "ann-c", "ann-b")
    t = now() - 60
    with app.db.write() as c:
        c.execute(
            "INSERT INTO people_same(pair_id,kind,a,b,state,made_by,reason,created_at,updated_at) "
            "VALUES('apart-a-c','person','ann-a','ann-c','apart','user','user rejected alias pair',?,?)",
            (t, t),
        )
    assert pg.ask(rs, "ann-a", "ann-b", "Both pages list Ann", recent_texts=["Ann called"])
    app.db.kv_set("relationships.watermark", "321.0")
    app.session_store.add_message("main", "user", "Ann called about the circle")
    paths = [("person", "ann-a"), ("person", "ann-b"), ("group", "volunteers"), ("group", "neighbors")]
    group(app, "volunteers", "Volunteers", [("ann-a", "Ann")], rank=1)
    before = tracked_state(app, paths)

    def responder(messages, role, tools):
        step = step_of(messages)
        if step == "relationships/pages":
            return finish(people=[{"slug": "ann-a", "display_name": "Ann", "summary": "Draft source update", "evidence": ["msg:x"]}], groups=[])
        if step == "relationships/verify_pages":
            return finish(verdicts=[
                {"reading": "evidence_grounded", "verdict": "pass"},
                {"reading": "preservation", "verdict": "fail",
                 "failing": [{"slug": "ann-a", "reason": "repair should merge into ann-b"}]},
            ])
        if step == "relationships/repair_pages":
            return finish(people=[
                {"slug": "ann-b", "display_name": "Ann", "summary": "Mixed target profile",
                 "facts": "- old target fact\n- old source fact\n- old alias fact", "evidence": ["msg:x"]},
                {"slug": "ann-a", "display_name": "Ann", "summary": "Source pending merge",
                 "merge_into": "ann-b", "evidence": ["msg:x"]},
            ], groups=[])
        if step == "relationships/verify_pages_recheck":
            return PASS
        return finish(outcome="no_change")

    fake_llm.responder = responder
    result = await rs.run()

    assert result["outcome"] == "user_changed" and result["pages"] == []
    assert tracked_state(app, paths) == before
    assert pg.apart(app) == {frozenset(("ann-a", "ann-c"))}


async def test_grounded_merge_first_proposed_by_repair_still_succeeds(app, fake_llm):
    rs = app.relationships
    seed_ann_pair(app)
    app.db.kv_set("relationships.watermark", "123.0")
    app.session_store.add_message("main", "user", "Ann called about the volunteers circle")

    def responder(messages, role, tools):
        step = step_of(messages)
        if step == "relationships/pages":
            return finish(
                people=[{"slug": "ann-a", "display_name": "Ann", "summary": "Draft source update", "evidence": ["msg:x"]}],
                groups=[{"slug": "volunteers", "display_name": "Volunteers", "summary": "Volunteers draft update",
                         "members": "- [Ann](../people/ann-a.md)\n", "evidence": ["msg:x"]}],
            )
        if step == "relationships/verify_pages":
            return finish(verdicts=[
                {"reading": "evidence_grounded", "verdict": "pass"},
                {"reading": "preservation", "verdict": "fail",
                 "failing": [{"slug": "ann-a", "reason": "merge after repair"}]},
            ])
        if step == "relationships/repair_pages":
            return finish(people=[
                {"slug": "ann-b", "display_name": "Ann", "summary": "Mixed target profile",
                 "facts": "- old target fact\n- old source fact", "evidence": ["msg:x"]},
                {"slug": "ann-a", "display_name": "Ann", "summary": "Source pending merge",
                 "merge_into": "ann-b", "evidence": ["msg:x"]},
            ], groups=[])
        if step == "relationships/verify_pages_recheck":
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
    row = app.db.one("SELECT * FROM people_same WHERE state='merged'")
    assert (row["a"], row["b"], row["made_by"]) == ("ann-a", "ann-b", "model")
    assert {"volunteers", "neighbors"} <= set(json.loads(row["extra"])["groups"])
    assert float(app.db.kv_get("relationships.watermark")) > 123.0
    assert pg.apart(app) == set()


async def test_unrelated_apart_pair_in_modified_circle_does_not_block_merge(app, fake_llm):
    rs = app.relationships
    person(app, "ann-a", "Ann", rank=1, facts="- old source fact")
    person(app, "ann-b", "Ann", rank=2, facts="- old target fact")
    person(app, "cara", "Cara", rank=3, facts="- Cara fact")
    person(app, "drew", "Drew", rank=4, facts="- Drew fact")
    group(app, "team", "Team", [("cara", "Cara"), ("ann-a", "Ann"), ("drew", "Drew")], rank=1)
    group(app, "club", "Club", [("ann-b", "Ann"), ("ann-a", "Ann"), ("cara", "Cara")], rank=2)
    t = now() - 120
    with app.db.write() as c:
        c.execute(
            "INSERT INTO people_same(pair_id,kind,a,b,state,made_by,reason,created_at,updated_at) "
            "VALUES('apart-c-d','person','cara','drew','apart','user','user rejected unrelated pair',?,?)",
            (t, t),
        )
    app.db.kv_set("relationships.watermark", "123.0")
    app.session_store.add_message("main", "user", "Ann called about Team and Club")
    cara_before, drew_before = rs.page_text("person", "cara"), rs.page_text("person", "drew")

    def responder(messages, role, tools):
        step = step_of(messages)
        if step == "relationships/pages":
            return finish(
                people=[
                    {"slug": "ann-b", "display_name": "Ann", "summary": "Mixed target profile",
                     "facts": "- old target fact\n- old source fact", "evidence": ["msg:x"]},
                    {"slug": "ann-a", "display_name": "Ann", "summary": "Source pending merge",
                     "merge_into": "ann-b", "evidence": ["msg:x"]},
                ],
                groups=[{"slug": "team", "display_name": "Team", "summary": "Team circle updated",
                         "members": "- [Cara](../people/cara.md)\n- [Ann](../people/ann-a.md)\n- [Drew](../people/drew.md)\n",
                         "dynamics": "- Team update", "evidence": ["msg:x"]}],
            )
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
    team_meta, team_secs = parse_page(rs.page_text("group", "team"))
    club_meta, club_secs = parse_page(rs.page_text("group", "club"))
    assert member_slugs(team_secs.get("Members", "")) == ["cara", "ann-b", "drew"]
    assert member_slugs(club_secs.get("Members", "")) == ["ann-b", "cara"]
    assert team_meta.get("summary") == "Team circle updated" and "- Team update" in team_secs.get("Dynamics", "")
    assert rs.page_text("person", "cara") == cara_before and rs.page_text("person", "drew") == drew_before
    assert pg.apart(app) == {frozenset(("cara", "drew"))}
    row = app.db.one("SELECT * FROM people_same WHERE state='merged'")
    assert (row["a"], row["b"], row["made_by"]) == ("ann-a", "ann-b", "model")
    assert {"team", "club"} <= set(json.loads(row["extra"])["groups"])
    people_index = app.ws.read(PEOPLE_INDEX)
    groups_index = app.ws.read(GROUPS_INDEX)
    assert "ann-b.md" in people_index and "ann-a.md" not in people_index
    assert "- [Team](team.md)" in groups_index and "- [Club](club.md)" in groups_index
    assert float(app.db.kv_get("relationships.watermark")) > 123.0


async def test_apart_pair_actually_involved_in_merge_still_refuses_whole_batch(app, fake_llm):
    rs = app.relationships
    person(app, "ann-a", "Ann", rank=1, facts="- old source fact")
    person(app, "ann-b", "Ann", rank=2, facts="- old target fact")
    person(app, "cara", "Cara", rank=3, facts="- Cara fact")
    person(app, "drew", "Drew", rank=4, facts="- Drew fact")
    group(app, "team", "Team", [("cara", "Cara"), ("ann-a", "Ann"), ("drew", "Drew")], rank=1)
    t = now() - 120
    with app.db.write() as c:
        c.execute(
            "INSERT INTO people_same(pair_id,kind,a,b,state,made_by,reason,created_at,updated_at) "
            "VALUES('apart-a-b','person','ann-b','ann-a','apart','user','user rejected merge pair',?,?)",
            (t, t),
        )
    app.db.kv_set("relationships.watermark", "123.0")
    app.session_store.add_message("main", "user", "Ann called about Team")
    paths = [("person", "ann-a"), ("person", "ann-b"), ("person", "cara"), ("person", "drew"), ("group", "team")]
    before = tracked_state(app, paths)

    def responder(messages, role, tools):
        step = step_of(messages)
        if step == "relationships/pages":
            return finish(
                people=[
                    {"slug": "ann-b", "display_name": "Ann", "summary": "Mixed target profile",
                     "facts": "- old target fact\n- old source fact", "evidence": ["msg:x"]},
                    {"slug": "ann-a", "display_name": "Ann", "summary": "Source pending merge",
                     "merge_into": "ann-b", "evidence": ["msg:x"]},
                ],
                groups=[{"slug": "team", "display_name": "Team", "summary": "Team circle updated",
                         "members": "- [Cara](../people/cara.md)\n- [Ann](../people/ann-a.md)\n- [Drew](../people/drew.md)\n",
                         "evidence": ["msg:x"]}],
            )
        if step in ("relationships/verify_pages", "relationships/verify_pages_recheck"):
            return PASS
        return finish(outcome="no_change")

    fake_llm.responder = responder
    result = await rs.run()

    assert result["outcome"] == "user_changed" and result["pages"] == []
    assert tracked_state(app, paths) == before
    assert pg.apart(app) == {frozenset(("ann-a", "ann-b"))}


async def test_apart_pair_in_merged_alias_closure_still_refuses_whole_batch(app, fake_llm):
    rs = app.relationships
    person(app, "ann-a", "Ann", rank=1, facts="- old source fact")
    person(app, "ann-b", "Ann", rank=2, facts="- old target fact")
    person(app, "ann-c", "Ann C", rank=3, facts="- old alias fact")
    pg.merge_pages(rs, "ann-c", "ann-b")
    group(app, "team", "Team", [("ann-a", "Ann"), ("ann-b", "Ann")], rank=1)
    t = now() - 120
    with app.db.write() as c:
        # 真实涉及关系为 ann-a 与 ann-c（历史并入 ann-b 的别名）；不把拒绝只写成直接 merge_into 的一对。
        c.execute(
            "INSERT INTO people_same(pair_id,kind,a,b,state,made_by,reason,created_at,updated_at) "
            "VALUES('apart-a-c','person','ann-a','ann-c','apart','user','user rejected alias pair',?,?)",
            (t, t),
        )
    app.db.kv_set("relationships.watermark", "123.0")
    app.session_store.add_message("main", "user", "Ann called about Team")
    paths = [("person", "ann-a"), ("person", "ann-b"), ("group", "team")]
    before = tracked_state(app, paths)

    def responder(messages, role, tools):
        step = step_of(messages)
        if step == "relationships/pages":
            return finish(
                people=[
                    {"slug": "ann-b", "display_name": "Ann", "summary": "Mixed target profile",
                     "facts": "- old target fact\n- old source fact", "evidence": ["msg:x"]},
                    {"slug": "ann-a", "display_name": "Ann", "summary": "Source pending merge",
                     "merge_into": "ann-b", "evidence": ["msg:x"]},
                ],
                groups=[{"slug": "team", "display_name": "Team", "summary": "Team circle updated",
                         "members": "- [Ann](../people/ann-a.md)\n- [Ann](../people/ann-b.md)\n", "evidence": ["msg:x"]}],
            )
        if step in ("relationships/verify_pages", "relationships/verify_pages_recheck"):
            return PASS
        return finish(outcome="no_change")

    fake_llm.responder = responder
    result = await rs.run()

    assert result["outcome"] == "user_changed" and result["pages"] == []
    assert tracked_state(app, paths) == before
