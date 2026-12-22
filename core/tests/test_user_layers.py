# 记忆页、日记给用户看的那层（同动态卡片的思路，test_feed_card.py）：界面上是短句，写给模型的整句和依据留在后面。
# 记忆：不加字段。display 在出口按 policies/memory.toml page.display_chars 收短，完整那句放 detail；搜索摘录用 display，边界不露原文。
# 日记：不加库字段（diaries.* 出口多一个现算的 summary）。提示词登记在 steps/diary_write(_en)，长度从 policies/diary.toml 渲染；只读他本人说话的会话；超长按句子边界收短。
# 跑：REMOTE_PYTEST_FILES="tests/test_user_layers.py" ~/Documents/pam-muse-ref/tools/remote_test.sh core
from __future__ import annotations

import os
import re
import time

import pytest

from pam.mem import diary as diary_mod
from pam import prompts
from pam.mem.memory_files import brief, page_items
from pam.entry.rpc import Rpc
from pam.chat.user_text import measure

LONG = "他在 11 月 10 日用外卖应用买了一桶 4.5 升的桶装水，实付 12.9 元，送到公司前台，配送用了 35 分钟，备注写的是放前台不用打电话"
SHORT = "不吃香菜"


def _override(app, name: str, text: str) -> None:
    o = app.cfg.data_dir / "design" / "policies" / f"{name}.toml"
    o.parent.mkdir(parents=True, exist_ok=True)
    o.write_text(text)
    st = o.stat()
    os.utime(o, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))


def _claims(app, rows):
    with app.db.write() as c:
        for i, (cid, kind, text, quote) in enumerate(rows):
            c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,run_id,created_at) VALUES(?,?,?,?,?,?,?,?)",
                      (cid, kind, text, "m", quote, "kept", "r", 100 + i))
    return Rpc(app, background=lambda c: None)


# ---------- 记忆 ----------
async def test_memory_row_is_short_and_full_sentence_moves_to_detail(app):
    rpc = _claims(app, [("c1", "fact", LONG, "帮我买桶水"), ("c2", "preference", SHORT, "")])
    items = {i["claim_id"]: i for s in (await rpc.call("memory.page", {"sections": ["recent", "preference", "fact", "ongoing", "boundary", "portrait", "retracted", "changes", "unclaimed"], "limit": 500}, None))["sections"] for i in s["items"]}
    long, short = items["c1"], items["c2"]
    assert measure(long["display"]) <= 40 and long["display"].endswith("…") and long["display"].startswith("他在 11 月 10 日")
    assert not re.search(r"[A-Za-z0-9]…$", long["display"]), "不切在数字或单词中间"
    assert long["detail"].startswith("他在 11 月 10 日") and "放前台不用打电话" in long["detail"]  # 完整那句点开才看，代码不换人称（M45）
    assert long["text"] == LONG and long["quote"] == "帮我买桶水"  # 写给模型的原文和原话照旧，给「修改」和 Familiar 用
    assert short["display"] == SHORT and "detail" not in short  # 本来就短的不动、不多出 detail


async def test_memory_limit_is_hot_and_zero_turns_it_off(app):
    _claims(app, [("c1", "fact", LONG, "")])
    assert brief(LONG) != LONG and brief(LONG, "en") == LONG  # 英文实例按字符、上限 120
    _override(app, "memory", "[page]\ndisplay_chars = 20\n")
    it = page_items(app)["fact"][0]
    assert measure(it["display"]) <= 20 and "放前台" in it["detail"]
    _override(app, "memory", "[page]\ndisplay_chars = 0\n")
    it = page_items(app)["fact"][0]
    assert "放前台不用打电话" in it["display"] and "detail" not in it


async def test_memory_boundary_and_folded_numbers_keep_their_own_detail(app):
    rpc = _claims(app, [("b1", "boundary", "别主动提：" + LONG, ""), ("s1", "fact", "他这个月工资到手 23500 元，比上个月多 1200 元，因为补发了三季度的绩效，另外公积金基数也调了", "")])
    items = {i["claim_id"]: i for s in (await rpc.call("memory.page", {"sections": ["recent", "preference", "fact", "ongoing", "boundary", "portrait", "retracted", "changes", "unclaimed"], "limit": 500}, None))["sections"] for i in s["items"]}
    assert "桶装水" not in items["b1"]["display"] and "桶装水" in items["b1"]["detail"]  # 边界：照旧只露通用的一句
    s1 = items["s1"]
    assert "23500" not in s1["display"] and measure(s1["display"]) <= 40 and "23500" in s1["detail"]  # 折了数字又收短：detail 仍是原文


async def test_memory_changes_line_is_short(app):
    rpc = _claims(app, [("c1", "fact", LONG, ""), ("c2", "fact", SHORT, "")])
    with app.db.write() as c:
        c.execute("INSERT INTO memory_changes(change_id, claim_id, action, text, reason, created_at) VALUES(?,?,?,?,?,?)", ("h1", "c1", "merged", LONG, LONG, time.time()))
        c.execute("INSERT INTO memory_changes(change_id, claim_id, action, text, reason, created_at) VALUES(?,?,?,?,?,?)", ("h2", "c2", "corroborated", SHORT, "短信也这么说", time.time()))
    ch = {c["claim_id"]: c for c in (await rpc.call("memory.page", {"sections": ["recent", "preference", "fact", "ongoing", "boundary", "portrait", "retracted", "changes", "unclaimed"], "limit": 500}, None))["changes"]}
    assert measure(ch["c1"]["display"]) <= 40 and measure(ch["c1"]["reason"]) <= 40  # 合并的原因是另一条的整句：也收短
    assert ch["c2"]["display"] == SHORT and ch["c2"]["reason"] == "短信也这么说"


async def test_search_snippet_uses_the_user_layer(app):
    rpc = _claims(app, [("c1", "fact", "他养了一只叫团子的橘猫", ""), ("b1", "boundary", "别主动提：他和老东家的仲裁", "")])
    hit = lambda q: [i["snippet"] for g in app.search.query(q, types=["memory"])["groups"] for i in g["items"]]  # noqa: E731
    assert hit("团子") == ["他养了一只叫团子的橘猫"]  # 代码不换人称（M45）
    got = hit("仲裁")
    assert got and all("仲裁" not in s and "老东家" not in s for s in got)  # 边界在记忆页上遮着，搜索摘录里也不露


# ---------- 日记 ----------
pytestmark_diary = pytest.mark.cfg(modules={"diaries": True})
OUT = '{"title": "排查 relay", "diary": "今天陪用户查了 relay 502。"}'


def _msg(app, sid, role, content, ts, meta="{}"):
    with app.db.write() as c:
        c.execute("INSERT INTO messages(message_id, session_id, role, content, meta, created_at) VALUES(?,?,?,?,?,?)",
                  (f"m{ts}{sid}{role}", sid, role, content, meta, ts))


def test_diary_prompts_zh_en_same_variables_and_no_fixed_numbers():
    zh, en = prompts.load("steps/diary_write"), prompts.load("steps/diary_write_en")
    assert set(re.findall(r"\{\{(\w+)\}\}", zh)) == set(re.findall(r"\{\{(\w+)\}\}", en)) != set()
    assert not re.search(r"[\u4e00-\u9fff]", en) and zh.count("\n- ") == en.count("\n- ")
    for t in (zh, en):
        assert not re.search(r"\d", re.sub(r"\{\{\w+\}\}", "", t)), "长度从 policy 渲染，不写死在提示词里"
    from agent_diary.generator import SYSTEM_PROMPT  # 改前写死在包里的那份：送到模型的字数只许更短
    lim = diary_mod.ZH
    new = prompts.fill(zh, {"agent_name": "mili", "user_name": "用户", "title_max": lim["title_max_chars"], "body_min": lim["body_min_chars"],
                            "body_max": lim["body_max_chars"], "body_sentences": lim["body_max_sentences"]})
    assert len(new.strip()) < len(SYSTEM_PROMPT.format(agent_name="mili", user_name="用户"))


def test_diary_packaged_policy_matches_code_defaults(app):
    from pam.base import design
    pol = design.policy("diary")
    for k, v in diary_mod.ZH.items():
        assert pol.get(f"text.{k}") == v, k
    for k, v in diary_mod.EN.items():
        assert pol.get(f"text.en.{k}") == v, k
    assert pol.get("input.session_kinds") == diary_mod.KINDS


@pytestmark_diary
async def test_diary_reads_only_what_the_user_and_familiar_said(app, fake_llm):
    now = time.time()
    task = app.session_store.new_session("task", title="每日巡检")
    main = app.db.one("SELECT session_id FROM sessions WHERE kind='main'")["session_id"]
    _msg(app, main, "user", "relay 又 502 了", now - 50)
    _msg(app, main, "assistant", "查到是上游超时，已经切到备用线路", now - 40)
    _msg(app, main, "user", "[早前对话摘要]\n内部摘要 XYZ", now - 30, '{"hidden": true, "compaction": true}')
    _msg(app, task, "user", "这是一次定时运行：按清单巡检所有来源并写结果", now - 20)
    _msg(app, task, "assistant", "巡检完成，无变化", now - 10)
    fake_llm.responder = lambda m, r, t: OUT
    assert await app.diary.generate(app.diary.gen.today(), force=True)
    system, material = (m["content"] for m in fake_llm.calls[-1]["messages"])
    assert "relay 又 502 了" in material and "已经切到备用线路" in material
    assert "内部摘要" not in material and "定时运行" not in material and "巡检完成" not in material
    assert system.startswith("你是 mili。") and "不超过 12 字" in system and "100–200 字" in system and "今天的对话" in material

    _override(app, "diary", "[text]\ntitle_max_chars = 8\n\n[input]\nsession_kinds = [\"main\", \"task\"]\n")  # 热改：下一篇就按新的
    assert await app.diary.generate(app.diary.gen.today(), force=True)
    system, material = (m["content"] for m in fake_llm.calls[-1]["messages"])
    assert "不超过 8 字" in system and "巡检完成" in material and "内部摘要" not in material


@pytestmark_diary
async def test_diary_overlong_output_is_cut_at_sentence_boundaries(app, fake_llm):
    main = app.db.one("SELECT session_id FROM sessions WHERE kind='main'")["session_id"]
    _msg(app, main, "user", "hi", time.time() - 5)
    body = "".join(f"第{i}件事是把第{i}个接口的超时从三十秒调到了六十秒并且补了一条回归用例。" for i in range(1, 13))
    fake_llm.responder = lambda m, r, t: '{"title": "把十二个接口的超时逐个调大并且都补上了回归用例。", "diary": "%s"}' % body
    d = await app.diary.generate(app.diary.gen.today(), force=True)
    assert measure(d.diary) <= 300 and d.diary.endswith("。") and body.startswith(d.diary)  # 留开头放得下的整句
    assert measure(d.title) <= 18 and not d.title.endswith("。") and not re.search(r"[A-Za-z0-9]…$", d.title)

    fake_llm.responder = lambda m, r, t: OUT  # 没超的原样
    d = await app.diary.generate(app.diary.gen.today(), force=True)
    assert (d.title, d.diary) == ("排查 relay", "今天陪用户查了 relay 502。")


@pytestmark_diary
async def test_diary_english_instance_uses_english_prompt(app, fake_llm):
    main = app.db.one("SELECT session_id FROM sessions WHERE kind='main'")["session_id"]
    _msg(app, main, "user", "relay returns 502 again", time.time() - 5)
    fake_llm.responder = lambda m, r, t: '{"title": "Relay 502", "diary": "Looked into the relay 502 with the user."}'
    app.cfg.language = "en"
    try:
        assert await app.diary.generate(app.diary.gen.today(), force=True)
    finally:
        app.cfg.language = "zh"
    system, material = (m["content"] for m in fake_llm.calls[-1]["messages"])
    assert system.startswith("You are ") and "at most 40 characters" in system and not re.search(r"[\u4e00-\u9fff]", system)
    assert material.startswith("Date: ") and "Today's conversations:" in material


@pytestmark_diary
async def test_diary_summary_is_computed_on_the_way_out(app, fake_llm):
    """列表卡片上的一句：出口现算（不入库，旧日记也有），上限从 policy 读、能热改，0 = 不给。"""
    main = app.db.one("SELECT session_id FROM sessions WHERE kind='main'")["session_id"]
    _msg(app, main, "user", "hi", time.time() - 5)
    first = "今天陪用户把 relay 的 502 查到了上游超时。"
    fake_llm.responder = lambda m, r, t: '{"title": "排查 relay", "diary": "%s后来又一起把重试次数、退避间隔和告警阈值挨个对了一遍。"}' % first
    day = app.diary.gen.today()
    await app.diary.generate(day, force=True)
    rpc = Rpc(app, background=lambda c: None)
    one = (await rpc.call("diaries.get", {"date": day}, None))["diary"]
    assert one["summary"] == first and one["diary"].startswith(first) and len(one["diary"]) > len(first)
    assert (await rpc.call("diaries.list", {}, None))["diaries"][0]["summary"] == first
    _override(app, "diary", "[text]\nsummary_chars = 12\n")
    cut = (await rpc.call("diaries.get", {"date": day}, None))["diary"]["summary"]
    assert measure(cut) <= 12 and cut.endswith("…") and not re.search(r"[A-Za-z0-9]…$", cut)
    _override(app, "diary", "[text]\nsummary_chars = 0\n")
    assert "summary" not in (await rpc.call("diaries.get", {"date": day}, None))["diary"]
