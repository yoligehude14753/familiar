# 进门一屏勾的两组（「下面哪些说的是你」「想先把哪些事交给我」）和「我自己说一句」是 Familiar 对他最初的了解（intro.remember_picks）：
# 每项记成一条他自己说的记忆，走现有记忆这条路（记忆页能看、能改、能删；整理时并进 USER.md / MEMORY.md）。
# 改勾选跟着增删；他在记忆页删掉或改过的不写回来；跳过不记；升级前就勾过的启动时补记一次、可重入。
from __future__ import annotations

import itertools
import json

import pytest

from conftest import finish, step_of
from pam.chat import intro
from pam.store.events import MEMORY_UPDATED
from pam.base.textsim import overlap
from pam.mem.memory import pol
from pam.entry.rpc import Rpc

HIDDEN = ("forgotten", "superseded", "rejected", "dropped", "demoted", "expired", "retracted")


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


def live(app) -> dict[str, dict]:
    """还算数的条目：正文 → 行。"""
    rows = app.db.all("SELECT * FROM memory_claims WHERE source='first_open' AND run_id IN ('intro_picks','intro_self') AND text!='' ORDER BY created_at, rowid")
    return {r["text"]: r for r in rows if r["status"] not in HIDDEN}


def events(app) -> list[dict]:
    return [json.loads(r["payload"]) for r in app.db.all("SELECT payload FROM events WHERE type=? ORDER BY seq", (MEMORY_UPDATED,))]


async def pick(app, traits=(), tasks=(), me=""):
    return await rpc(app).call("naming.set", {"picks": {"traits": list(traits), "tasks": list(tasks), "self": me}})


async def page_ids(app) -> dict[str, dict]:
    page = await rpc(app).call("memory.page", {"sections": ["recent", "preference", "fact", "ongoing", "boundary", "portrait", "retracted", "changes", "unclaimed"], "limit": 500}, None)
    return {i["claim_id"]: {**i, "section": s["key"]} for s in page["sections"] for i in s["items"]}


async def test_each_pick_is_one_thing_he_said(app):
    user_before = app.ws.read("USER.md")
    await pick(app, ["coder", "writer"], ["remind"], "在做一档播客")
    got = live(app)
    assert list(got) == ["他说：我每天要写很多东西", "他说：我写代码", "他想交办：到点提醒我", "他说：在做一档播客"]  # 原文照搬，只加固定的短前缀
    for text, r in got.items():
        assert (r["origin"], r["explicit"], r["confidence"], r["status"], r["hypothesis"], r["basis"]) == ("user_said", 1, 1.0, "accepted", 0, "user"), text
        assert r["quote"] and text.endswith(r["quote"])  # 原话 = 选项原文
    assert got["他说：我写代码"]["kind"] == "fact" and got["他说：我写代码"]["target"] == "user"
    assert got["他想交办：到点提醒我"]["kind"] == "preference" and got["他想交办：到点提醒我"]["target"] == "memory"
    assert got["他说：在做一档播客"]["run_id"] == "intro_self" and got["他说：我写代码"]["run_id"] == "intro_picks"  # 来路：进门时自己选的 / 自己说的
    assert app.ws.read("USER.md") == user_before  # 不绕过整理直接写文件
    assert events(app)[-1] == {"picks": {"added": 4, "removed": 0}}
    # 和别的记忆一样到模型那里：还没并进文件前每轮带上；系统提示里没有单独的一块
    hits = app.agent.prompt.memory_hits()
    assert "他说：我写代码" in hits and "他说：在做一档播客" in hits and "他想交办：到点提醒我" in hits
    assert "他说：我写代码" not in app.agent.prompt.build_system("main", "好的", None).split("记忆要点（", 1)[0]
    # 记忆页：列在该在的那一节，写成对他说的话，出处是他自己说的
    items = await page_ids(app)
    code, remind = items[got["他说：我写代码"]["claim_id"]], items[got["他想交办：到点提醒我"]["claim_id"]]
    assert code["display"] == "他说：我写代码" and code["source"]["kind"] == "user" and not code["unverified"] and not code["hypothesis"]
    assert remind["display"] == "他想交办：到点提醒我" and (code["section"], remind["section"]) == ("fact", "preference")


@pytest.mark.cfg(language="en")
async def test_english_instance_gets_english_sentences(app):
    await pick(app, ["coder"], ["remind", "learn"], "I host a podcast")
    assert list(live(app)) == ["Says: I write code", "Wants: Remind me on time", "Wants: Help me learn something", "Says: I host a podcast"]


async def test_changing_picks_adds_and_removes(app):
    await pick(app, ["coder", "writer"], ["remind"], "在做一档播客")
    first = {t: r["claim_id"] for t, r in live(app).items()}
    await pick(app, ["writer", "lead"], ["remind", "files"], "在做一档讲历史的播客")
    now = {t: r["claim_id"] for t, r in live(app).items()}
    assert set(now) == {"他说：我每天要写很多东西", "他说：我带着一个团队", "他想交办：到点提醒我", "他想交办：整理文件和表格", "他说：在做一档讲历史的播客"}
    assert now["他说：我每天要写很多东西"] == first["他说：我每天要写很多东西"] and now["他想交办：到点提醒我"] == first["他想交办：到点提醒我"]  # 没动的不重记
    gone = app.db.all("SELECT status, text, quote FROM memory_claims WHERE claim_id IN (?,?)", (first["他说：我写代码"], first["他说：在做一档播客"]))
    assert gone == [{"status": "forgotten", "text": "", "quote": ""}] * 2  # 取消的：去掉，不留正文
    assert events(app)[-1] == {"picks": {"added": 3, "removed": 2}}
    await pick(app, ["writer", "lead"], ["remind", "files"], "在做一档讲历史的播客")  # 原样再存一遍：什么都不变
    assert {t: r["claim_id"] for t, r in live(app).items()} == now and events(app)[-1] == {"picks": {"added": 3, "removed": 2}}
    await pick(app)  # 全不选、那句也清掉
    assert not live(app)
    await pick(app, ["coder"])  # 取消后又勾上：算重新选了一次
    assert list(live(app)) == ["他说：我写代码"] and live(app)["他说：我写代码"]["claim_id"] != first["他说：我写代码"]


async def test_what_he_deleted_or_edited_on_the_memory_page_stays_his(app):
    await pick(app, ["coder", "writer", "lead"], ["remind"], "在做一档播客")
    ids = {t: r["claim_id"] for t, r in live(app).items()}
    r = rpc(app)
    await r.call("memory.forget", {"claim_id": ids["他说：我写代码"]}, None)  # 记忆页删掉
    new = await r.call("memory.claims.update", {"claim_id": ids["他说：我每天要写很多东西"], "text": "他每天要写两篇公众号"}, None)  # 记忆页改过
    await r.call("memory.claims.mute", {"claim_id": ids["他想交办：到点提醒我"]}, None)  # 转成别再提
    assert set(live(app)) == {"他说：我带着一个团队", "他说：在做一档播客"}
    n = app.db.one("SELECT COUNT(*) AS n FROM memory_claims")["n"]
    await pick(app, ["coder", "writer", "lead"], ["remind"], "在做一档播客")  # 勾选还在：不写回来
    app.init()
    assert app.db.one("SELECT COUNT(*) AS n FROM memory_claims")["n"] == n and set(live(app)) == {"他说：我带着一个团队", "他说：在做一档播客"}
    await pick(app, ["lead"], [], "在做一档播客")  # 再取消勾选：他改过的那条、别再提的那条是他自己的，不跟着去掉
    kept = {x["claim_id"]: x for x in (await page_ids(app)).values()}
    assert kept[new["claim_id"]]["text"] == "他每天要写两篇公众号"
    assert [x["kind"] for x in kept.values() if "到点提醒我" in x["text"]] == ["boundary"]
    assert app.db.one("SELECT status FROM memory_claims WHERE claim_id=?", (ids["他说：我写代码"],))["status"] == "forgotten"


async def test_deleting_one_on_the_memory_page_leaves_the_rest(app):
    """记忆页删一条会连带删字面重合过半的条目：同一组的不能被前缀带着一起删。"""
    await pick(app, [k for k, _ in intro.TRAITS], [k for k, _ in intro.TASKS])
    got = live(app)
    assert len(got) == 22
    await rpc(app).call("memory.forget", {"claim_id": got["他说：我写代码"]["claim_id"]}, None)
    await rpc(app).call("memory.forget", {"claim_id": got["他想交办：到点提醒我"]["claim_id"]}, None)
    assert len(live(app)) == 20


def test_sentences_of_one_group_do_not_look_alike():
    """前缀短到两两重合不过 forget.claim_overlap；选项原文自己就过半的那一对（英文「I write…」）不算前缀的事。"""
    thr = pol("forget.claim_overlap", 0.5)
    for i in (0, 1):
        rows = [(intro.PICK_NOTE[g][i].format(lab[i]), lab[i]) for g, pool in (("traits", intro.TRAITS), ("tasks", intro.TASKS)) for _, lab in pool]
        bad = [(a[0], b[0]) for a, b in itertools.combinations(rows, 2) if overlap(a[0], b[0]) >= thr and overlap(a[1], b[1]) < thr]
        assert not bad, bad


async def test_skipping_writes_nothing(app):
    r = rpc(app)
    await r.call("naming.set", {})  # 跳过
    await r.call("naming.set", {"user_name": "老板"})  # 只改称呼
    app.init()
    assert not app.db.all("SELECT 1 AS x FROM memory_claims WHERE run_id IN ('intro_picks','intro_self')") and not app.db.kv_get(intro.KV_PICK_CLAIMS)
    assert not [e for e in events(app) if "picks" in e]


async def test_secret_looking_sentence_is_not_remembered(app):
    await pick(app, ["coder"], [], "我的密码是 hunter2abc")
    assert list(live(app)) == ["他说：我写代码"] and intro.picks(app)["self"] == "我的密码是 hunter2abc"
    app.init()
    assert list(live(app)) == ["他说：我写代码"]


async def test_old_user_gets_them_once_after_upgrade(app):
    """升级前就勾过的：kv 里只有 intro.picks，没记过记忆。启动时补记一次，再启动不重记。"""
    app.db.kv_set(intro.KV_PICKS, json.dumps({"traits": ["home", "nope"], "tasks": ["accounts"], "self": "周末带孩子上课"}, ensure_ascii=False))
    assert not live(app)
    app.init()
    first = {t: r["claim_id"] for t, r in live(app).items()}
    assert list(first) == ["他说：我管着家里一摊事", "他想交办：记账和对账", "他说：周末带孩子上课"]  # 不认识的 id 跳过
    app.init()
    app.init(recover=False)
    assert {t: r["claim_id"] for t, r in live(app).items()} == first
    assert app.db.one("SELECT COUNT(*) AS n FROM memory_claims WHERE run_id IN ('intro_picks','intro_self')")["n"] == 3
    await rpc(app).call("memory.forget", {"claim_id": first["他说：周末带孩子上课"]}, None)
    app.init()  # 补过之后他删掉的：下次启动也不写回来
    assert set(live(app)) == {"他说：我管着家里一摊事", "他想交办：记账和对账"}


def test_backfill_failure_does_not_stop_startup(app, monkeypatch):
    app.db.kv_set(intro.KV_PICKS, json.dumps({"traits": ["home"], "tasks": [], "self": ""}))
    monkeypatch.setattr(intro, "_claim", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("disk")))
    app.init()  # 补不上：不抛，事务回滚，什么都没记
    assert not live(app) and not app.db.kv_get(intro.KV_PICK_CLAIMS)
    monkeypatch.undo()
    app.init()  # 下次启动补上
    assert list(live(app)) == ["他说：我管着家里一摊事"]


async def test_merged_into_files_then_unticked_takes_the_line_out(app, fake_llm):
    app.ws.write("USER.md", "# USER\n称呼：\n\n## 他在意的事\n- 他养了一只猫\n")
    md = app.ws.read("MEMORY.md").splitlines()
    pref = next(i for i, ln in enumerate(md, 1) if ln.startswith("## 偏好"))
    await pick(app, ["coder", "lead"], ["remind"])

    def r(m, role, t):
        st = step_of(m)
        if st == "memory/user_reconcile":
            return finish(edits=[{"op": "insert_after", "line": 5, "text": "- 他说：我写代码\n- 他说：我带着一个团队"}])
        if st == "memory/reconcile":
            return finish(edits=[{"op": "insert_after", "line": pref, "text": "- 他想交办：到点提醒我"}])
        if st.endswith("review"):
            return finish(reviews=[{"index": 0, "approve": True}])
        return finish(edits=[], reviews=[], claims=[], verdicts=[])

    fake_llm.responder = r
    res = await app.memory.consolidate()
    assert res["outcome"] == "applied", res
    assert {r["status"] for r in live(app).values()} == {"kept"}  # 并进文件了
    assert "- 他说：我写代码" in app.ws.read("USER.md") and "- 他想交办：到点提醒我" in app.ws.read("MEMORY.md")
    diary = lambda: "\n".join(p.read_text(encoding="utf-8") for p in sorted((app.ws.root / "memory").glob("????-??-??.md")))  # noqa: E731
    assert "我写代码" in diary() and "我带着一个团队" in diary()  # 明说的整理时也记进当天日记
    await pick(app, ["lead"], [])
    assert list(live(app)) == ["他说：我带着一个团队"]
    user, mem = app.ws.read("USER.md"), app.ws.read("MEMORY.md")
    assert "我写代码" not in user and "- 他说：我带着一个团队" in user and "- 他养了一只猫" in user and "到点提醒我" not in mem
    assert "我写代码" not in diary() and "到点提醒我" not in diary() and "我带着一个团队" in diary()  # 日记里同一句也删，别的不动
    assert "我写代码" not in app.agent.prompt.memory_hits()
