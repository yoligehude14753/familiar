# 人设改动一键撤销（陪伴层 companion/design.md §1.6）：persona.changes.list / revert——撤旋钮、撤 SOUL 增补行、重复撤销、他撤销过的调整作为输入交给夜间成长。
# 跑：~/Documents/pam-muse-ref/tools/slot.sh pytest 3 env PAM_TEST_LAT_SCALE=3 uv run pytest tests/test_persona_undo.py
# 依赖 conftest 的 app / fake_llm 夹具；不连真模型。
import json
import re

import pytest

from conftest import finish, step_of
from pam.mem.alignment import CHANGELOG
from pam.chat.persona import tier_value
from pam.entry.rpc import Rpc
from pam.store.workspace import identity_fields
from conftest import modules_on

_mods = modules_on("companion")  # 默认关（MVP V0.1），这里测它开着时


@pytest.fixture(autouse=True)
def _companion_on(request):
    if "app" in request.fixturenames:  # companion 默认关（MVP V0.1）；这里测它开着时的行为
        request.getfixturevalue("app").modules.set("companion", True)


def _grow(fake_llm, dials=(), adds=()):
    fake_llm.responder = lambda m, role, t: finish(outcome="no_change") if step_of(m) == "alignment/reflect" else finish(
        dial_changes=list(dials), soul_additions=list(adds))


def _dial(app, k):
    return identity_fields(app.ws.read("IDENTITY.md"))["dials"][k]


async def test_revert_dial_and_soul_line(app, fake_llm):
    rpc = Rpc(app, background=lambda c: None)
    u = [app.session_store.add_message("main", "user", t) for t in ("多讲讲", "展开说", "详细点")]
    _grow(fake_llm, [{"dial": "verbosity", "to": "mid", "evidence": [f"msg:{x}" for x in u]}],
          [{"section": "speech", "text": "先给结论", "evidence": [f"msg:{u[0]}"]}])
    await app.alignment.run()
    # 第二晚另一个旋钮也动了：撤 verbosity 时不能碰它
    u2 = [app.session_store.add_message("main", "user", t) for t in ("哈哈", "好玩", "再来一个")]
    _grow(fake_llm, [{"dial": "playfulness", "to": "high", "evidence": [f"msg:{x}" for x in u2]}],
          [{"section": "preferences", "text": "喜欢下雨天", "evidence": [f"msg:{u2[0]}"]}])
    await app.alignment.run()
    hi = tier_value("playfulness", "high")
    assert _dial(app, "verbosity") == 0.5 and _dial(app, "playfulness") == hi
    r = await rpc.call("persona.changes.list", {"limit": 10})
    ch = r["changes"]
    assert [c["summary"] for c in ch] == ["记下一个偏好：喜欢下雨天", "更放得开、多开点玩笑", "记下一种说法：先给结论", "讲得更展开"]  # 新的在前
    v = ch[3]
    assert v["kind"] == "dial" and not v["reverted"] and v["evidence"] == {"count": 3, "quotes": ["多讲讲", "展开说", "详细点"]}
    assert "0.5" not in json.dumps(r) and "verbosity" not in json.dumps(r)  # 不给端数字和旋钮名

    out = await rpc.call("persona.changes.revert", {"change_id": v["change_id"]})
    assert out["status"] == "reverted" and out["change"]["reverted"]
    assert _dial(app, "verbosity") == 0.3 and _dial(app, "playfulness") == hi  # 只撤这一条
    assert "撤销「讲得更展开」（verbosity 0.50→0.30）" in app.ws.read(CHANGELOG) and any("persona revert" in x for x in app.ws.log(2))
    assert (await rpc.call("persona.changes.revert", {"change_id": v["change_id"]}))["status"] == "already_reverted"
    assert list(json.loads(app.db.kv_get("persona_change_mention"))) == ["playfulness"]  # 撤掉的那项不再提，别的照提

    s = next(c for c in ch if c["summary"].endswith("先给结论"))
    await rpc.call("persona.changes.revert", {"change_id": s["change_id"]})
    soul = app.ws.read("SOUL.md")
    assert "先给结论" not in soul and "- 喜欢下雨天（" in soul  # 只删这一行
    assert json.loads(app.db.kv_get("persona_soul_mention")) == ["喜欢下雨天"]  # 撤掉的不再提
    left = {c["summary"]: c["reverted"] for c in (await rpc.call("persona.changes.list", {}))["changes"]}
    assert left == {"记下一个偏好：喜欢下雨天": False, "更放得开、多开点玩笑": False, "记下一种说法：先给结论": True, "讲得更展开": True}


async def test_grow_sees_reverted_changes_as_facts(app, fake_llm):
    # R-08：不再设「撤销后 7 天内不许朝那边改」的禁区；他撤销过什么作为输入交给写手，由它判断
    rpc = Rpc(app, background=lambda c: None)
    o = app.cfg.data_dir / "design" / "policies" / "persona.toml"
    o.parent.mkdir(parents=True, exist_ok=True)
    o.write_text("[revert]\nblock_days = 7\n")  # 旧的线上覆盖还留着被删的键：不报错、也不起作用
    seen = []

    def grow(dials=(), adds=()):
        def r(m, role, t):
            if step_of(m) == "alignment/reflect":
                return finish(outcome="no_change")
            seen.append(m[0]["content"])
            return finish(dial_changes=list(dials), soul_additions=list(adds))
        fake_llm.responder = r

    u = [app.session_store.add_message("main", "user", t) for t in ("哈哈", "好玩", "再来一个")]
    grow([{"dial": "playfulness", "to": "high", "evidence": [f"msg:{x}" for x in u]}],
         [{"section": "speech", "text": "先给结论", "evidence": [f"msg:{u[0]}"]}])
    await app.alignment.run()
    assert "他撤销过的调整" in seen[-1] and "（无）" in seen[-1].split("他撤销过的调整")[1].split("只能输出两类")[0]  # 没撤销过：说清是空的
    for c in (await rpc.call("persona.changes.list", {}))["changes"]:
        await rpc.call("persona.changes.revert", {"change_id": c["change_id"]})
    assert _dial(app, "playfulness") == 0.4 and "先给结论" not in app.ws.read("SOUL.md")
    # 写手这晚看得到他撤过什么（白话，不带数字和旋钮名）
    u2 = [app.session_store.add_message("main", "user", "今天天气不错")]
    grow()
    await app.alignment.run()
    facts = seen[-1].split("他撤销过的调整")[1].split("只能输出两类")[0]
    assert "更放得开、多开点玩笑" in facts and "记下一种说法：先给结论" in facts and "playfulness" not in facts and "0.4" not in facts
    assert not re.search(r"7 ?天", seen[-1])
    assert _dial(app, "playfulness") == 0.4
    # 他后来自己又提了：写手判断要改，程序照改，不拦
    u3 = [app.session_store.add_message("main", "user", t) for t in ("还是放开点吧，之前那样挺好", "先给结论那个也加回来")]
    grow([{"dial": "playfulness", "to": "high", "evidence": [f"msg:{u3[0]}"]}],
         [{"section": "speech", "text": "先给结论", "evidence": [f"msg:{u3[1]}"]}])
    await app.alignment.run()
    assert _dial(app, "playfulness") == tier_value("playfulness", "high") and "- 先给结论（" in app.ws.read("SOUL.md")
    assert u2


async def test_legacy_changelog_lines_listed_and_revertible(app):
    """本功能之前只写了 IDENTITY_CHANGELOG.md：从旧行读出改前值，照样能撤。"""
    rpc = Rpc(app, background=lambda c: None)
    app.ws.write("IDENTITY.md", app.ws.read("IDENTITY.md").replace("verbosity: 0.3", "verbosity: 0.25"))
    app.ws.write(CHANGELOG, "# IDENTITY_CHANGELOG\n\n- 2026-10-30 旋钮 verbosity 0.30→0.25（msg:a, msg:b, msg:c）run=r1\n"
                 "- 2026-10-30 SOUL「说话方式」+ 先给结论（msg:a）run=r1\n")
    ch = (await rpc.call("persona.changes.list", {}))["changes"]
    assert [(c["day"], c["summary"]) for c in ch] == [("2026-10-30", "记下一种说法：先给结论"), ("2026-10-30", "说得更简短")]
    assert (await rpc.call("persona.changes.revert", {"change_id": ch[1]["change_id"]}))["status"] == "reverted"
    assert _dial(app, "verbosity") == 0.3
    try:
        await rpc.call("persona.changes.revert", {"change_id": "pc_nope"})
        raise AssertionError
    except Exception as e:  # noqa: BLE001
        assert getattr(e, "code", "") == "not_found"


def test_revert_soul_exact_line_only(app):
    """SOUL 里同时有「- 喜欢咖啡因饮料」和「- 喜欢咖啡」：撤后者只删它自己（老记录没存原样行也一样）。"""
    from pam.chat import persona_changes as pc

    app.ws.write("SOUL.md", "## 偏好\n- 喜欢咖啡因饮料\n- 喜欢咖啡\n")
    app.ws.write(pc.STORE, json.dumps([{"change_id": "pc_x", "kind": "soul", "day": "2026-11-01", "at": 0, "run_id": "r",
                                        "section": "preferences", "text": "喜欢咖啡", "evidence": []}], ensure_ascii=False))
    out = pc.revert(app, "pc_x")
    assert out["status"] == "reverted"
    soul = app.ws.read("SOUL.md")
    assert "- 喜欢咖啡因饮料" in soul and "- 喜欢咖啡\n" not in soul


def test_corrupt_store_is_not_overwritten(app):
    """存储坏了：record 抛错、不写；原内容改名成 .bad 原样留着。"""
    from pam.chat import persona_changes as pc

    bad = "{not json"
    app.ws.write(pc.STORE, bad)
    with pytest.raises(pc.CorruptStore):
        pc.record(app, "2026-11-01", "r", [], [{"section": "speech", "text": "先给结论"}])
    assert app.ws.path(pc.STORE + ".bad").read_text() == bad
    assert not app.ws.path(pc.STORE).exists()


def test_revert_dial_twice_is_idempotent(app, monkeypatch):
    """写完 IDENTITY 之后崩了，再撤一次：旋钮只退一次。"""
    from pam.chat import persona_changes as pc
    from pam.chat.persona import resolve_dials

    cur = resolve_dials(identity_fields(app.ws.read("IDENTITY.md")))["verbosity"]
    app.ws.write(pc.STORE, json.dumps([{"change_id": "pc_d", "kind": "dial", "day": "2026-11-01", "at": 0, "run_id": "r",
                                        "dial": "verbosity", "from": round(cur - 0.2, 3), "to": cur, "evidence": []}]))
    real_save, calls = pc._save, {"n": 0}

    def crash_on_second(app_, items):
        calls["n"] += 1
        if calls["n"] == 2:  # 第一次：记目标值；第二次：标已撤销（此时 IDENTITY 已写）
            raise RuntimeError("boom")
        real_save(app_, items)

    monkeypatch.setattr(pc, "_save", crash_on_second)
    with pytest.raises(RuntimeError):
        pc.revert(app, "pc_d")
    monkeypatch.setattr(pc, "_save", real_save)
    assert pc.revert(app, "pc_d")["status"] == "reverted"
    assert _dial(app, "verbosity") == round(cur - 0.2, 3)
