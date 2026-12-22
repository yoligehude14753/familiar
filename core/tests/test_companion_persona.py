# 陪伴层 G3（companion/design.md §1.2、§1.5、§1.6）：旋钮指令与认识的情况、复盘读旁聊、夜间成长换档与写盘。
# 跑：~/Documents/pam-muse-ref/tools/slot.sh pytest 3 env PAM_TEST_LAT_SCALE=3 uv run pytest tests/test_companion_persona.py
# 依赖 conftest 的 app / fake_llm 夹具；不连真模型。
import json
import os
import re

import pytest
from datetime import datetime, timedelta

from conftest import finish, step_of
from pam import prompts
from pam.mem.alignment import CHANGELOG, STATE, soul_insert
from pam.store.db import now
from pam.chat.persona import segments, tier_of, tier_value
from pam.store.workspace import identity_fields
from conftest import modules_on

_mods = modules_on("companion")  # 默认关（MVP V0.1），这里测它开着时


@pytest.fixture(autouse=True)
def _companion_on(request):
    if "app" in request.fixturenames:  # companion 默认关（MVP V0.1）；这里测它开着时的行为
        request.getfixturevalue("app").modules.set("companion", True)


def _td(app) -> str:
    return app.agent.prompt.build_system("main", "", None).split("# 本轮指令")[-1]


def _days_ago(app, mid: str, days: float) -> None:
    with app.db.write() as c:
        c.execute("UPDATE messages SET created_at=? WHERE message_id=?", (now() - days * 86400, mid))


def test_dials_and_acquaintance_directives(app):
    td = _td(app)
    assert "平常说得短，能一句就一句" in td and "{{" not in td and "先说你的判断" not in td and "直接说结论" in td  # 默认 verbosity 0.3 低档、directness 0.7 高档
    assert "你们认识的情况" not in td and "0.3" not in td  # 他还没说过话：这一行不拼
    idt = app.ws.read("IDENTITY.md").replace("verbosity: 0.3", "verbosity: 0.7")
    app.ws.write("IDENTITY.md", idt)
    app.ws.write(STATE, json.dumps({"stage": "close"}))  # 旧版留下的阶段：没人读
    td = _td(app)
    assert "可以展开讲清来龙去脉，先给结论" in td and "你们很熟了" not in td and "你们刚认识不久" not in td
    # R-06：verbosity 只说偏短还是偏详细，不给句数；中档不加话
    seg = segments("blocks/turn_directives/persona_dials")
    assert "verbosity.mid" not in seg and not any(re.search(r"\d|句数|不超过", seg[f"verbosity.{t}"]) for t in ("low", "high"))
    o = app.cfg.data_dir / "design" / "policies" / "persona.toml"
    o.parent.mkdir(parents=True, exist_ok=True)
    o.write_text("[dials]\nverbosity_max_sentences = { high = 8 }\n")  # 旧的线上覆盖还留着被删的键：不报错、也不起作用
    st = o.stat()
    os.utime(o, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))
    assert "不超过" not in app.persona.dial_line() and "展开讲清" in app.persona.dial_line()
    app.ws.write("IDENTITY.md", "# IDENTITY\n名字：小P\n")  # 旧格式没有 frontmatter：按默认旋钮
    assert app.persona.dials()["verbosity"] == 0.3 and identity_fields(app.ws.read("IDENTITY.md"))["dials"] == {}
    app.ws.write("IDENTITY.md", "---\npreset: quiet\n---\n# IDENTITY\n名字：小P\n")  # 只有 preset：按预设补
    assert app.persona.dials()["playfulness"] == 0.2 and app.persona.dials()["warmth"] == 0.6


async def test_observe_reads_side_chats(app):
    sid = app.session_store.new_session("side")
    m = app.session_store.add_message("main", "user", "主聊天")
    s = app.session_store.add_message(sid, "user", "旁聊里的话")
    ob = app.alignment.observe()
    ids = {r["message_id"]: r for r in ob["rows"]}
    assert m in ids and s in ids and ids[s]["side"] and not ids[m]["side"]
    assert "·旁聊" in app.alignment._packet(ob, [])["transcript"]


async def test_grow_changes_tier_writes_changelog_and_mentions(app, fake_llm):
    # R-07：换不换档、凭几条证据由写手判断；程序只核对证据追得到、是他那一侧的，不再裁幅度、不数证据条数、不限每晚几行
    o = app.cfg.data_dir / "design" / "policies" / "persona.toml"
    o.parent.mkdir(parents=True, exist_ok=True)  # 旧的线上覆盖还留着被删的键：不报错、也不起作用
    o.write_text("[grow]\ndial_step_max = 0.01\ndial_week_max = 0.01\ndial_evidence_min = 9\ncue_days = 9\nsoul_additions_per_night = 0\n"
                 "mention_change_threshold = 9\n[grow.cues]\nverbosity_down = ['x']\n")
    u = [app.session_store.add_message("main", "user", t) for t in ("简短点", "别端着，随便点", "说重点", "以后叫我老王")]
    a = app.session_store.add_message("main", "assistant", "好")
    seen = {}

    def r(m, role, t):
        st = step_of(m)
        if st == "alignment/reflect":
            return finish(outcome="no_change")
        if st == "alignment/grow":
            seen["task"] = m[0]["content"]
            return finish(dial_changes=[{"dial": "playfulness", "to": "high", "evidence": [f"msg:{u[1]}"]},  # 他明确提了：一条就够
                                        {"dial": "verbosity", "to": "low", "evidence": [f"msg:{u[0]}"]},  # 本来就在这一档：不动
                                        {"dial": "warmth", "to": "high", "evidence": [f"msg:{a}", "用户说要热情"]},  # 没有他那一侧追得到的证据
                                        {"dial": "directness", "to": "low", "evidence": [f"msg:{u[2]}"]}],  # 这一项没有低档
                          soul_additions=[{"section": "user_set", "text": "称呼他老王", "evidence": [f"msg:{u[3]}"]},  # 后台不写「用户定下的」
                                          {"section": "speech", "text": "先给结论", "evidence": [f"msg:{u[0]}"]},
                                          {"section": "preferences", "text": "喜欢下雨天", "evidence": [f"msg:{u[2]}"]},
                                          {"section": "preferences", "text": "爱吃热汤面", "evidence": [f"msg:{u[1]}"]}])
        raise AssertionError(st)

    fake_llm.responder = r
    res = await app.alignment.run()
    assert res["outcome"] == "no_change" and "旁聊" in seen["task"]
    assert "verbosity: low" in seen["task"] and "playfulness: mid" in seen["task"] and "0.3" not in seen["task"].split("最近的调整记录")[0]  # 只给档
    assert "initiative" not in seen["task"] and not re.search(r"0\.05|≥ ?3|最多 2", seen["task"])
    f = identity_fields(app.ws.read("IDENTITY.md"))
    hi = tier_value("playfulness", "high")
    assert f["dials"]["playfulness"] == hi and tier_of(hi) == "high" and f["name"] == "mili"
    assert f["dials"]["verbosity"] == 0.3 and f["dials"]["warmth"] == 0.6 and f["dials"]["directness"] == 0.7
    soul = app.ws.read("SOUL.md")
    assert "称呼他老王" not in soul and "- 先给结论（" in soul.split("## 说话方式")[1].split("## 偏好")[0]
    assert "- 喜欢下雨天（" in soul.split("## 偏好")[1] and "- 爱吃热汤面（" in soul.split("## 偏好")[1]
    log = app.ws.read(CHANGELOG)
    assert f"playfulness 0.40→{hi:.2f}" in log and "先给结论" in log and "称呼他老王" not in log and f"run={res['run_id']}" in log
    assert json.loads(app.db.kv_get("persona_soul_mention")) == ["先给结论", "喜欢下雨天", "爱吃热汤面"]
    assert any("persona grow" in x for x in app.ws.log(3))
    st = json.loads(app.ws.read(STATE))
    assert st["grow_watermark"]
    assert list(json.loads(app.db.kv_get("persona_change_mention"))) == ["playfulness"]  # 换了档：下次对话提一句
    td = _td(app)
    assert "更放得开" in td and "先给结论" in td and not re.search(r"0\.\d", td) and "设置页" not in td
    assert "更放得开" not in _td(app)  # 只提一次
    # 第二晚：同一窗口不重复看；他又明确提了，照样换，不看上次什么时候调过
    u2 = [app.session_store.add_message("main", "user", t) for t in ("正经点", "多讲讲")]
    fake_llm.responder = lambda m, role, t: finish(outcome="no_change") if step_of(m) == "alignment/reflect" else finish(
        dial_changes=[{"dial": "playfulness", "to": "mid", "evidence": [f"msg:{u2[0]}"]},
                      {"dial": "verbosity", "to": "high", "evidence": [f"msg:{u2[1]}", f"msg:{u[0]}"]}], soul_additions=[])
    await app.alignment.run()
    f = identity_fields(app.ws.read("IDENTITY.md"))
    assert f["dials"]["playfulness"] == 0.5 and f["dials"]["verbosity"] == tier_value("verbosity", "high")  # 窗口外的证据不算，窗口里那条算
    assert set(json.loads(app.db.kv_get("persona_change_mention"))) == {"playfulness", "verbosity"}
    td = _td(app)
    assert "更正经一点" in td and "讲得更展开" in td


def test_tier_value_stays_in_range_and_tier():
    from pam.chat.persona import dial_range
    for k in ("warmth", "playfulness", "directness", "verbosity"):
        for t in ("low", "mid", "high"):
            v = tier_value(k, t)
            assert v is None or (dial_range(k)[0] <= v <= dial_range(k)[1] and tier_of(v) == t)
    assert tier_value("directness", "low") is None and tier_value("verbosity", "mid") == 0.5


async def test_acquaintance_is_facts_not_stage(app, fake_llm):
    # R-01：不再按「活跃 7 天 + 80 句 + 5 次好评」算熟不熟；认识多久、聊过多少、他点过什么表情现取，作为事实给模型
    assert app.alignment.acquaintance() == {} and app.alignment.acquaintance_text() == ""  # 他还没说过话
    o = app.cfg.data_dir / "design" / "policies" / "relationship.toml"
    o.parent.mkdir(parents=True, exist_ok=True)  # 旧的线上覆盖还留着被删的键：不报错、也不起作用
    o.write_text('familiar = { active_days = 1, user_messages = 1, positive_signals = 0 }\nclose = { active_days = 1, user_messages = 1, rupture_free_days = 0 }\n'
                 'demote_on_rupture = true\nrecover_after_repair_days = 7\nrupture_cue_min = 1\nrupture_cues = ["你别这样"]\n')
    for d in range(3):
        for i in range(2):
            _days_ago(app, app.session_store.add_message("main", "user", f"第{d}天第{i}句"), d + 0.01)
    a = app.session_store.add_message("main", "assistant", "好的")
    app.session_store.add_message("main", "user", "内部", meta={"hidden": True})  # 隐藏消息不算他说的话
    got = app.alignment.acquaintance()
    assert got["days"] == 3 and got["active_days"] == 3 and got["user_messages"] == 6 and got["feedback"] == []
    t = app.alignment.acquaintance_text()
    assert "第 3 天" in t and "3 天说过话" in t and "6 句" in t and "还没给你的回复点过表情" in t  # 没有的照实说没有
    app.reactions.set(a, "user", "👍")
    assert "点的表情：👍（" in app.alignment.acquaintance_text() and [x["emoji"] for x in app.alignment.acquaintance()["feedback"]] == ["👍"]
    td = _td(app)
    assert "你们认识的情况：" in td and "第 3 天" in td and "👍" in td and "{{" not in td and not re.search(r"familiar|close|stage", td.split("你们认识的情况：")[1][:300])
    app.cfg.language = "en"
    assert "Day 3 since" in app.alignment.acquaintance_text() and "👍" in app.alignment.acquaintance_text()
    app.cfg.language = "zh"
    app.session_store.add_message("main", "user", "你别这样")
    app.ws.write(STATE, json.dumps({"stage": "familiar", "stage_base": "familiar", "positive_signals": 5, "rel_watermark": 1.0}))
    fake_llm.responder = lambda m, role, t: finish(outcome="no_change") if step_of(m) == "alignment/reflect" else finish(dial_changes=[], soul_additions=[])
    await app.alignment.run()
    assert "stage_evidence" not in prompts.load("steps/align_grow")


def _promise(app, sentence: str, handling: str, hours_ago: float = 0.0) -> None:
    ts = (datetime.now().astimezone() - timedelta(hours=hours_ago)).isoformat()
    with open(app.cfg.data_dir / "promises.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": ts, "session_id": "main", "turn_id": "t", "sentence": sentence, "kept": handling in ("in_turn", "created"),
                            "handling": handling}, ensure_ascii=False) + "\n")


def test_promise_ledger_into_reflect_and_summary(app):
    """§5.1：observe 读过去 24h 的 promises.jsonl，没兑现的带原句进 reflect 信号；相处总结只为 none 写一句事实，corrected 不算。"""
    _promise(app, "明天早上我提醒你交房租。", "none", 2)
    _promise(app, "到时候告诉你结果。", "corrected", 3)
    _promise(app, "我会提醒你吃药。", "in_turn", 1)
    _promise(app, "回头我再看看。", "none", 30)  # 超过 24h 不算
    with open(app.cfg.data_dir / "promises.jsonl", "a") as f:
        f.write("坏行\n[1]\n")
    ob = app.alignment.observe()
    led = ob["promises"]
    assert led["total"] == 3 and led["by_handling"] == {"none": 1, "corrected": 1, "in_turn": 1}
    assert [r["sentence"] for r in led["broken"]] == ["明天早上我提醒你交房租。"] and len(led["unkept"]) == 2
    sig = app.alignment._packet(ob, [])["signals"]
    assert "共 3 次" in sig and "“明天早上我提醒你交房租。”（没设上也没改口）" in sig and "“到时候告诉你结果。”（当面改口说做不到）" in sig
    md = app.alignment.render({"sections": {}}, [])
    assert "## 答应的事\n过去 24 小时有 1 次说了会提醒或跟进但没设上：“明天早上我提醒你交房租。”" in md
    assert "到时候告诉你结果" not in md and "吃药" not in md
    app.cfg.language = "en"
    assert "## Promises\nIn the last 24 hours, 1 time(s) I said I'd follow up but didn't set it up: \"明天早上我提醒你交房租。\"" in app.alignment.render({"sections": {}}, [])
    (app.cfg.data_dir / "promises.jsonl").unlink()
    assert "## Promises" not in app.alignment.render({"sections": {}}, [])  # 没有就不写这节


def test_soul_insert():
    t = "# SOUL\n\n## 偏好\n（占位）\n\n## 用户定下的\n（说明）\n"
    out = soul_insert(t, "偏好", "- 喜欢下雨天")
    assert out.index("（占位）") < out.index("- 喜欢下雨天") < out.index("## 用户定下的")
    assert soul_insert("# SOUL\n", "说话方式", "- x").endswith("## 说话方式\n- x\n")
