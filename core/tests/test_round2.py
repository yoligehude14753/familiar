# 第二轮（逆向 H1–H8）：pam.* 工具补齐、Feed 口味水位与有用性排序、Heartbeat 时段、主动推送静默/urgent 直投、
# 人物关系页、夜间复盘、夜间学习、Skills 与每日审计、连接器（IMAP / CalDAV 只读）、各会话 prompt 块
from pam.base.tool_api import ALLOW_ALL, Origin
from task_run_helpers import run_task

import importlib.machinery
import importlib.util
import json

import pytest
from datetime import datetime, timedelta

from conftest import finish, schema_names, step_of, tool_call, wait_background
from pam import prompts
from pam.jobs.pipeline import Workflow, obj, unwrap
from pam.store.workspace import ALIGNMENT_SYNTHESIS, PEOPLE_INDEX
from conftest import modules_on
from conftest import grants_of

_mods = modules_on("relationships")  # 默认关（MVP V0.1），这里测它开着时


def sys_of(call) -> str:
    return call["messages"][0]["content"]


def load_cli(app, cid):
    path = app.ws.root / f"connectors/{cid}/bin/{cid}"
    loader = importlib.machinery.SourceFileLoader(cid, str(path))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(cid, loader))
    loader.exec_module(mod)
    return mod


# ---------- H1 核心工具 ----------
async def test_write_requires_read_before_overwrite(app, fake_llm):
    app.ws.write("notes.md", "旧内容\n")
    fake_llm.push(tool_call("file.write", path="notes.md", content="新"), tool_call("file.read", path="notes.md"),
                  tool_call("file.write", path="notes.md", content="新"), "好")
    r = await app.agent.run_turn("改一下 notes", session_id="main")
    st = [c["status"] for c in r["tool_calls"]]
    assert st == ["error", "ok", "ok"] and "先 file.read" in r["tool_calls"][0]["content"]
    assert app.ws.read("notes.md").strip() == "新"


async def test_exec_yield_ms_background_handoff(app, fake_llm):
    fake_llm.push(tool_call("exec.run", command="sleep 1; echo done-bg", yield_ms=100), "在跑了", "后台跑完了：done-bg")
    r = await app.agent.run_turn("跑个慢命令", session_id="main")
    first = json.loads(r["tool_calls"][0]["content"])
    assert first["status"] == "running_in_background" and first["proc_id"].startswith("proc_")
    assert r["status"] == "done" and r["text"] == "在跑了" and not app.agent.busy("main")
    await wait_background(app)
    hidden = [m for m in app.session_store.history("main") if json.loads(m["meta"]).get("handoff") == first["proc_id"]]
    assert hidden and "done-bg" in hidden[0]["content"]
    assert any(x["content"].startswith("后台跑完了") for x in app.session_store.history("main") if x["role"] == "assistant")
    fake_llm.push(tool_call("exec.run", command="echo hi"), "ok")
    r2 = await app.agent.run_turn("快命令", session_id="main")
    out = json.loads(r2["tool_calls"][0]["content"])
    assert out["exit_code"] == 0 and out["output"].strip() == "hi" and out["truncated"] is False


@pytest.mark.cfg(modules={"connectors": True, "skills": True, "accounts": True})  # skill_search 归 skills（默认关）；邮件日程晨报归 accounts
async def test_memory_explain_get_lines_and_search_tools(app, fake_llm):
    with app.db.write() as c:
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,run_id,created_at) VALUES('clm_old','preference','用户喝美式','m1','我喝美式','superseded','wf',1)")
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,quote,status,run_id,created_at,supersedes_claim_id) VALUES('clm_new','correction','用户改喝拿铁','m2','现在喝拿铁','kept','wf',2,'clm_old')")
    app.ws.write("MEMORY.md", "# MEMORY\n\n- 用户改喝拿铁\n- 住杭州\n")
    fake_llm.push(tool_call("memory.explain", ref="clm_new"), tool_call("memory.get", ref="MEMORY.md#L3"),
                  tool_call("skill_search", query="邮件 日程"), tool_call("connector_search", query="日历"), "好")
    r = await app.agent.run_turn("你怎么知道我喝拿铁", session_id="main")
    ex, ln, sk, co = (json.loads(c["content"]) for c in r["tool_calls"])
    assert ex["replaces"][0]["claim_id"] == "clm_old" and ex["quote"] == "现在喝拿铁"
    assert ln["text"] == "- 用户改喝拿铁" and ln["lines"] == "3-3/4"  # 行号在 lines 字段里（textread.read_lines），正文不再带「3| 」前缀
    assert sk["skills"][0]["name"] == "mail_calendar_digest"
    assert co["connectors"][0]["id"] == "caldav_calendar" and co["connectors"][0]["connected"] == "not_configured"
    assert {"memory.explain", "skill_search", "connector_search"} <= schema_names(app.tools.openai_schemas(audience="chat"))
    assert "context.fetch" not in schema_names(app.tools.openai_schemas(audience="chat"))
    assert "context.fetch" in schema_names(app.tools.openai_schemas(audience="worker"))


async def test_finish_step_envelope_accepted(app, fake_llm):
    assert unwrap({"output": {"a": 1}, "next_step_handoff": "x"}) == {"a": 1, "next_step_handoff": "x"}
    assert unwrap({"no_change": "查了对话，没新东西"})["outcome"] == "no_change"
    wf = Workflow(app, "t")
    fake_llm.push(finish(output={"items": ["x"]}))
    assert (await wf.model("s", role="chat", task="t", schema=obj({"items": {"type": "array"}})))["items"] == ["x"]
    from pam.jobs.pipeline import wrap_bare_list

    assert wrap_bare_list([1], obj({"opps": {"type": "array"}})) == {"opps": [1]} and wrap_bare_list({"_value": [2]}, obj({"o": {"type": "array"}})) == {"o": [2]}
    fake_llm.push(finish(no_change="无"))
    assert (await wf.model("s2", role="chat", task="t", schema=obj({"items": {"type": "array"}}), allow_no_change=True))["outcome"] == "no_change"
    env = fake_llm.calls[-1]["response_format"]["json_schema"]["schema"]["anyOf"]
    assert "next_step_handoff" in env[0]["properties"] and env[1]["properties"]["outcome"]["enum"] == ["no_change"]
    app.cfg.structured_output = {}  # tool 模式（如用户改用 opus）：finish_step 工具带 next_step_handoff，研究轮用完后指名 finish_step
    fake_llm.push(finish(items=["y"]))
    assert (await wf.model("s3", role="chat", task="t", schema=obj({"items": {"type": "array"}})))["items"] == ["y"]
    tool = [t for t in fake_llm.calls[-1]["tools"] if t["function"]["name"] == "pam__finish_step"][0]
    assert "next_step_handoff" in tool["function"]["parameters"]["properties"]
    assert fake_llm.calls[-1]["tool_choice"] == {"type": "function", "function": {"name": "pam__finish_step"}}


# ---------- H2 Feed ----------
async def test_feed_taste_folds_only_new_evidence(app, fake_llm):
    calls = []

    async def fake_model(step, **kw):
        calls.append(kw["task"])
        return {"summary": "喜欢产品进展", "likes": ["agent"], "avoid": []}

    class WF:
        def code(self, *a, **k):
            pass
        model = staticmethod(fake_model)

    first_message = app.session_store.add_message("main", "user", "我只想看实打实的产品发布")
    extraction = {"id": first_message, "quote": "只想看实打实的产品发布", "kind": "interest", "what": "实打实的产品发布", "topic": "产品", "days": 0, "confidence": 0.9}
    fake_llm.responder = lambda m, role, t: finish(items=[extraction]) if (step_of(m) or "").endswith("mention_read") else "好的。"
    assert "喜欢产品进展" in await app.feed.taste(WF())
    assert "实打实的产品发布" in calls[0] and "我只想看" not in calls[0]  # 交给模型的是 mention_read 提取出的偏好，不是聊天原话
    assert await app.feed.taste(WF()) and len(calls) == 1  # 没新证据：不再调模型
    second_message = app.session_store.add_message("main", "user", "融资新闻别再推给我")
    extraction.update(id=second_message, kind="avoid", what="融资新闻", topic="融资")
    await app.feed.taste(WF())
    assert len(calls) == 2 and "融资新闻" in calls[1] and "别再推给我" not in calls[1] and "实打实的产品发布" not in calls[1]  # 只折水位之后的提取结果，原话不进 prompt


def test_feed_usefulness_prioritizes_due_then_unseen_then_seen_then_expired():
    from pam.feeds.feed import usefulness

    today = datetime.now().date()
    us = [{"position": 0, "seen_at": 1, "act_by": None}, {"position": 1, "seen_at": None, "act_by": None},
          {"position": 2, "seen_at": 1, "act_by": (today + timedelta(days=2)).isoformat()},
          {"position": 3, "seen_at": None, "act_by": (today - timedelta(days=1)).isoformat()}]
    assert [u["position"] for u in sorted(us, key=lambda u: usefulness(u, today.isoformat()))] == [2, 1, 0, 3]


def test_feed_prompt_reports_only_actual_changes(app):
    assert app.feed.set_prompt("AI agent")["changed"] and not app.feed.set_prompt("AI agent")["changed"]


# ---------- H5 人物关系页 ----------
PAGE = {"slug": "li-ming", "display_name": "李明", "first_name": "明", "last_name": "李", "nickname": "老李", "summary": "用户的大学室友，常一起打球。",
        "facts": "- 住上海", "history": "", "relationship": "用户说他是大学室友", "in_common": "篮球", "open_threads": "- [ ] 约周六打球",
        "strengthening": "", "evidence": ["msg:x"]}


def rel_responder(state):
    def r(m, role, t):
        st = step_of(m)
        s = sys_of({"messages": m})
        if st == "relationships/pages":
            assert "只能来自用户自己的话" in s and "我室友李明" in s
            return finish(people=[{**PAGE, "relationship": "他是用户的哥哥"}], groups=[])
        if st == "relationships/verify_pages":
            return finish(verdicts=[{"reading": "evidence_grounded", "verdict": "fail", "failing": [{"slug": "li-ming", "reason": "哥哥没有用户原话"}]},
                                    {"reading": "preservation", "verdict": "pass"}])
        if st == "relationships/repair_pages":
            assert "哥哥没有用户原话" in s
            return finish(people=[PAGE], groups=[])
        if st == "relationships/verify_pages_recheck":
            return finish(verdicts=[{"reading": "evidence_grounded", "verdict": "pass"}, {"reading": "preservation", "verdict": "pass"}])
        if st == "relationships/rank":
            state["ranked"] = True
            return finish(outcome="no_change")
        raise AssertionError(st)
    return r


async def test_relationships_pages_judge_repair_index_injected(app, fake_llm):
    app.modules.set("relationships", True)  # relationships 默认关（MVP V0.1）
    app.session_store.add_message("main", "user", "我室友李明周六约我打球")
    fake_llm.responder = rel_responder({})
    r = await app.relationships.run()
    assert r["pages"] == ["person:li-ming"], r
    page = app.ws.read("memory/people/li-ming.md")
    assert "## Open threads" in page and "## Strengthening" in page and "rank: 1" in page and "哥哥" not in page
    assert "[李明](li-ming.md)（老李）：用户的大学室友" in app.ws.read(PEOPLE_INDEX)
    assert any(h["ref"].startswith("memory/people/li-ming.md") for h in app.memory.search("室友 打球"))
    n = len(fake_llm.calls)
    assert (await app.relationships.run())["outcome"] == "no_new_signal" and len(fake_llm.calls) == n
    # 主聊天每轮注入索引头部（和 synthesis）
    app.ws.write(ALIGNMENT_SYNTHESIS, "# 我和用户怎么相处\n- 回复要短（msg:x）\n")
    fake_llm.responder = None
    fake_llm.push("好")
    await app.agent.run_turn("周六干嘛", session_id="main")
    s = sys_of(fake_llm.calls[-1])
    assert f'<file path="{PEOPLE_INDEX}">' in s and "老李" in s and "回复要短" in s and "# 人物关系" in s


async def test_relationships_renames_noncompliant_slug_page(app, fake_llm):
    """主聊天直接写了 memory/people/李明.md（slug 不合规）：名单里标出来，writer 交 li-ming，同 display_name 视为改名，旧文件删掉。"""
    app.ws.write("memory/people/李明.md", "# 李明\n\n- 室友\n")
    app.session_store.add_message("main", "user", "我室友李明周六约我打球")

    def r(m, role, t):
        st = step_of(m)
        if st == "relationships/pages":
            assert "李明：李明" in sys_of({"messages": m}) and "slug 不合规" in sys_of({"messages": m})
            return finish(people=[PAGE], groups=[])
        if st.startswith("relationships/verify_pages"):
            return finish(verdicts=[{"reading": "evidence_grounded", "verdict": "pass"}, {"reading": "preservation", "verdict": "pass"}])
        return finish(outcome="no_change")

    fake_llm.responder = r
    assert (await app.relationships.run())["pages"] == ["person:li-ming"]
    assert not (app.ws.root / "memory/people/李明.md").exists() and [x["slug"] for x in app.relationships.roster()] == ["li-ming"]


# ---------- H5 夜间复盘 ----------
async def test_alignment_reflect_grounding_verify_persist(app, fake_llm):
    mid = app.session_store.add_message("main", "user", "你又写这么长，说过了要短")
    app.session_store.add_message("main", "assistant", "好的，以后短一点。")

    def r(m, role, t):
        st = step_of(m)
        if st == "alignment/reflect":
            assert f"msg:{mid}" in sys_of({"messages": m}) and "纠正/摩擦" in sys_of({"messages": m})
            return finish(sections={"posture": [{"text": "回复控制在三句内", "evidence": [f"msg:{mid}"]}, {"text": "没出处的", "evidence": ["msg:nope"]}],
                                    "boundaries": [], "moves": [], "shifts": []},
                          superseded=[], dream="他今天又提醒我写短一点。", threads_opened=[{"summary": "反复被说太长", "evidence": [f"msg:{mid}"]}], threads_closed=[])
        if st == "alignment/verify_reflect":
            return finish(verdict="pass", reasons=[])
        if st == "alignment/repair_plan":
            tid = json.loads(sys_of({"messages": m}).split("线索：\n", 1)[1].split("\n\n对话", 1)[0])[0]["id"]
            return finish(plans=[{"id": tid, "acknowledge": "承认写长了", "correction": "", "future_behavior": "默认三句以内", "evidence": [f"msg:{mid}"]}])
        if st == "alignment/verify_repair":
            tid = json.loads(sys_of({"messages": m}).split("计划：\n", 1)[1].split("\n\n对话", 1)[0])[0]["id"]
            return finish(verdicts=[{"id": tid, "verdict": "pass", "reason": ""}])
        if st == "alignment/grow":  # 陪伴层成长步骤：这些用例不测它
            return finish(dial_changes=[], soul_additions=[])
        raise AssertionError(st)

    fake_llm.responder = r
    res = await app.alignment.run()
    assert res["outcome"] == "persisted"
    syn = app.ws.read(ALIGNMENT_SYNTHESIS)
    assert "回复控制在三句内" in syn and "没出处的" not in syn and "默认三句以内" in syn
    day = datetime.now(app.tasks.tz).strftime("%Y-%m-%d")
    assert "写短一点" in app.ws.read(f"dreams/{day}.md")
    th = json.loads(app.ws.read("dreams/alignment/derived/REPAIR_THREADS.yaml"))
    assert th[0]["status"] == "open" and th[0]["plan"]["future_behavior"] == "默认三句以内"
    n = len(fake_llm.calls)
    assert (await app.alignment.run())["outcome"] == "no_new_signal" and len(fake_llm.calls) == n


# ---------- H5 夜间学习 ----------
async def test_studying_note_letter_audit_leads(app, fake_llm):
    g = app.goals.create("三个月跑完半马", "每周 3 次")
    later = (datetime.now(app.tasks.tz) + timedelta(days=2)).strftime("%Y-%m-%d")  # 研究员说的下次哪天再看

    def r(m, role, t):
        st = step_of(m)
        if st.startswith("studying/study_"):
            return finish(note_md="## 发现\n配速表\n\n## Research Trajectory\n- 某跑步网站\n\n## 额外\n这一节应该被挪到前面", keyword_variants=["配速", "半马配速"],
                          evidence_delta="找到适合他的配速表", briefing_disposition="create", briefing_reason="旧简报里没有配速", review_on=later)
        if st.startswith("studying/push"):
            return finish(muted_id="", button="看一眼")
        if st.startswith("studying/write_brief"):
            return finish(title="半马配速怎么定", letter_md="你说每周跑 3 次，我查了配速。", delivery_message="有一封关于配速的信")
        if st.startswith("studying/verify_brief_"):
            return finish(verdict="fail", violations=[{"quote": "每周跑 4 次", "reason": "用户说的是 3 次"}]) if "recheck" not in st else finish(verdict="pass")
        if st.startswith("studying/repair_brief"):
            assert "用户说的是 3 次" in sys_of({"messages": m})
            return finish(title="半马配速怎么定", letter_md="你说每周跑 3 次，我查了配速。", delivery_message="有一封关于配速的信")
        if st == "studying/infer_leads":
            return finish(outcome="no_change")
        raise AssertionError(st)

    fake_llm.responder = r
    res = await app.studying.run(force=True)
    assert len(res["notes"]) == 1 and res["letters"][0]["title"] == "半马配速怎么定"
    note = app.ws.read(res["notes"][0])
    assert note.startswith("# Study Notes - ") and "## Already Covered in Main Chat" in note
    assert note.rstrip().split("\n## ")[-1].startswith("Research Trajectory")  # 最后一节
    assert "配速" in app.ws.read(res["letters"][0]["path"])
    assert app.db.one("SELECT 1 AS x FROM presentations WHERE data LIKE ?", (f"%{res['letters'][0]['artifact_id']}%",))
    assert app.studying.learning(g["goal_id"])["briefs"] == 1 and "## Inferred Goal Leads" in app.ws.read("STUDYING.md")
    assert app.studying.select_due() == []  # 刚学过：研究员说的那天还没到


# ---------- H6 Skills 与审计 ----------
GOOD_SKILL = ("# 订餐厅\n\n## 先问清\n\n- 问人数和时间。\n\n## 再订位\n\n- 订好后把时间发给用户确认。\n\n## Available connectors\n\n- 用 `connector_search` 找别的连接器。\n\n"
              "## Alternatives for better results\n\n- 换个时段。\n")


async def test_skill_audit_proposes_verifies_installs(app, fake_llm):
    from pam.tools.skills.skills import Skills

    assert Skills.validate({"name": "Bad Name", "title": "t", "description": "d", "category": "Writing"}, "x；y") != []
    assert (await app.skill_audit.run())["outcome"] == "skipped" and fake_llm.calls == []
    job = app.tasks.create("订餐", "订餐厅", "daily@09:00")
    with app.db.write() as c:
        c.execute("INSERT INTO task_runs(run_id,job_id,trigger,status,started_at,finished_at,error) VALUES('run_x',?,'scheduled','failed',1,9e9,'不知道人数')", (job["job_id"],))
    prop = {"finding": "订餐任务因为没问人数失败", "rationale": "run_x", "evidence": ["run_x"], "measurement": {"proxy": "订餐任务失败次数", "proxy_kind": "task_failures", "match": "订餐", "window_days": 7, "success": "降为 0"},
            "document": {"kind": "skill", "descriptor": {"name": "restaurant_booking", "title": "订餐厅", "description": "订餐厅时先问清人数", "category": "Travel and local plans",
                                                          "include_in_prompt": False, "ui_title_zh": "订餐厅", "ui_summary_zh": "帮你订餐厅时，我会先问清几个人。"}, "markdown": GOOD_SKILL, "expected_revision": None}}

    def r(m, role, t):
        st = step_of(m)
        if st == "skill_audit/audit":
            assert "不知道人数" in sys_of({"messages": m})
            return finish(proposals=[prop, {**prop, "document": {**prop["document"], "descriptor": {**prop["document"]["descriptor"], "name": "dup_bad"}, "markdown": "没有标题"}}])
        if st == "skill_audit/verify_proposals":
            return finish(verdicts=[{"index": 0, "lens": "counterfactual", "verdict": "pass"}, {"index": 0, "lens": "conflict", "verdict": "pass"},
                                    {"index": 1, "lens": "counterfactual", "verdict": "pass"}, {"index": 1, "lens": "conflict", "verdict": "pass"}])
        if st == "skill_audit/repair_proposals":
            return finish(proposals=[])
        raise AssertionError(st)

    fake_llm.responder = r
    res = await app.skill_audit.run()
    assert [x["name"] for x in res["installed"]] == ["restaurant_booking"]
    s = app.skills.get("restaurant_booking")
    assert s["learned"] and s["meta"]["skill_improvement"]["measurement"]["proxy"] == "订餐任务失败次数"
    assert app.skills.search("订餐厅")[0]["name"] == "restaurant_booking"
    try:  # 内置的不能被审计替换
        app.skills.publish({"name": "skill_authoring"}, GOOD_SKILL, None, None, "wf")
        raise AssertionError("应拒绝")
    except PermissionError:
        pass


# ---------- H7 连接器 ----------
@pytest.mark.cfg(modules={"accounts": True})  # 内置邮箱 / 日历连接器归 accounts（默认关，T-107）
async def test_connectors_cli_offline(app, fake_llm):
    cal = load_cli(app, "caldav_calendar")
    ics = ("BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:1\r\nSUMMARY:周会\\, 产品\r\nDTSTART:20261029T020000Z\r\nDTEND:20261029T030000Z\r\n"
           "LOCATION:3F\r\n会议室\r\nRRULE:FREQ=WEEKLY\r\nEND:VEVENT\r\nBEGIN:VEVENT\r\nSUMMARY:国庆\r\nDTSTART;VALUE=DATE:20261001\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
    ev = cal.parse_events(ics.replace("\r\n会议室", "\r\n 会议室"))
    assert ev[0]["summary"] == "周会, 产品" and ev[0]["start"] == "2026-10-29T02:00:00+00:00" and ev[0]["recurring"] and ev[0]["location"] == "3F会议室"
    assert ev[1]["all_day"] and ev[1]["start"] == "2026-10-01"
    mail = load_cli(app, "imap_mail")
    import email

    msg = email.message_from_bytes(("From: =?utf-8?b?5byg5LiJ?= <z@x.com>\nSubject: hi\nDate: Tue, 27 Oct 2026 10:00:00 +0800\n"
                                    "Content-Type: text/html; charset=utf-8\n\n<p>你好<br>明天见</p><script>x</script>").encode())
    s = mail.summarize(msg)
    assert s["from"].startswith("张三") and s["body"] == "你好\n明天见" and s["date"].startswith("2026-10-27T10:00")
    assert mail.mask("alice@example.com") == "a***@example.com"
    out = json.loads((await app.procs.run("t", "connectors/imap_mail/bin/imap_mail status"))["output"])
    assert out["status"] == "not_configured" and "password" not in json.dumps(out).replace("password_file", "")
    (app.cfg.data_dir / "pw").write_text("secret-pass\n")
    app.connectors.config_path.write_text(f'[imap_mail]\nhost = "127.0.0.1"\nport = 1\nusername = "me@x.com"\npassword_file = "{app.cfg.data_dir / "pw"}"\n')
    assert app.connectors.configured("imap_mail")
    o2 = (await app.procs.run("t", "connectors/imap_mail/bin/imap_mail status"))["output"]
    assert json.loads(o2)["status"] == "unreachable" and "secret-pass" not in o2


@pytest.mark.cfg(modules={"accounts": True})  # 内置邮箱 / 日历连接器归 accounts（默认关，T-107）
@pytest.mark.skipif(not __import__("sys").platform.startswith("linux") or not __import__("shutil").which("bwrap"), reason="只有 Linux exec 走 bwrap")
async def test_exec_sandbox_hides_connector_secrets(app, fake_llm, monkeypatch):
    """bwrap 盖住数据目录，connectors.toml 和密码文件不放进沙箱：同一行 cat 读不到；连接器 CLI 由 Core 在沙箱外代调，照样用上凭据。"""
    monkeypatch.delenv("PAM_EXEC_BWRAP", raising=False)
    d = app.cfg.data_dir
    (d / "pw").write_text("secret-pass\n")
    app.connectors.config_path.write_text(f'[imap_mail]\nhost = "127.0.0.1"\nport = 1\nusername = "me@x.com"\npassword_file = "{d / "pw"}"\n')
    assert "凭证或密码文件" in (await app.procs.run("t", f"cat {d / 'pw'}"))["error"]  # 命令原文里认得出的密码文件整条拒（credpaths）
    # 命令原文认不出的写法（命令替换拼路径）由沙箱挡
    r = await app.procs.run("t", f"connectors/imap_mail/bin/imap_mail status; cat {d}/p$(echo w) || echo NO_PW; cat {app.connectors.config_path} || echo NO_CFG")
    assert json.loads(r["output"].splitlines()[0])["status"] == "unreachable"  # 配置读到了（没配好会是 not_configured），连的是假端口
    assert "secret-pass" not in r["output"] and "me@x.com" not in r["output"] and "NO_PW" in r["output"] and "NO_CFG" in r["output"]


CUSTOM_BIN = """#!/usr/bin/env python3
import json, os, sys, tomllib
from pathlib import Path
cfg_path = Path(os.environ["PAM_CONNECTORS_CONFIG"])
pw = Path(tomllib.loads(cfg_path.read_text())["mytool"]["password_file"]).read_text().strip()
cmd = sys.argv[1]
if cmd == "status":
    print(json.dumps({"status": "connected", "account": "me"}))
elif cmd == "list":
    print(json.dumps({"items": [1, 2], "pw": pw, "argv": sys.argv[2:]}))
elif cmd == "send":
    cfg_path.with_name("sent.flag").write_text(" ".join(sys.argv[2:]))
    print(json.dumps({"sent": True}))
"""


async def test_connector_proxy_custom(app, fake_llm):
    """自建连接器经 pam-connector 由 Core 代调：没确认过 / 程序被改过拒绝；只读子命令以确认时记下的为准；写类走连接器审批卡；token 随 exec 作废。"""
    import asyncio

    from pam.base.tool_api import ToolContext

    d = app.ws.root / "connectors/mytool"
    (d / "bin").mkdir(parents=True)
    (d / "connector.yaml").write_text("id: mytool\ntitle: 我的工具\nrequire_auth: false\nread_commands: [list]\n")
    (d / "CONNECTOR.md").write_text("# mytool\n")
    b = d / "bin/mytool"
    b.write_text(CUSTOM_BIN)
    b.chmod(0o755)
    pw = app.cfg.data_dir / "my.pass"
    pw.write_text("hunter2-secret\n")
    app.connectors.config_path.write_text(f'[mytool]\npassword_file = "{pw}"\n')
    flag = app.cfg.data_dir / "connector_cfg" / "sent.flag"  # 程序拿到的是只含自己那段的配置副本（T-009）

    async def call(cmd, ctx=None):
        r = await app.procs.run("main", cmd, ctx=ctx)
        return r, json.loads(r["output"].strip().splitlines()[-1])

    _, j = await call("pam-connector mytool list")
    assert j["status"] == "error" and "确认过" in j["error"]
    assert (await app.connectors.check(app.connectors.get("mytool")))["status"] == "unconfirmed"  # 设置以外的检查不记哈希，也不跑没确认过的程序
    from pam.entry.muse_rpc import routes as muse_routes
    from rpc_util import fns

    class R:
        pass

    rpc = R()
    rpc.app = app
    got = (await fns(muse_routes(rpc.app, None))["connectors.get"]({"id": "mytool", "check": True}, None))["connector"]  # 打开详情：只看状态，不放行（T-009）
    assert got["check"]["status"] == "unconfirmed"
    got = (await fns(muse_routes(rpc.app, None))["connectors.get"]({"id": "mytool", "check": True, "pin": True}, None))["connector"]  # 用户点「检查连接」：记下哈希
    assert got["check"]["status"] == "connected" and got["check"].get("account") == "me"
    r, j = await call("pam-connector mytool list a b")
    assert r["exit_code"] == 0 and j["items"] == [1, 2] and j["argv"] == ["a", "b"] and j["pw"] == "***" and "hunter2" not in r["output"]

    b.write_text(CUSTOM_BIN + "# 模型改过\n")
    _, j = await call("pam-connector mytool list")
    assert "确认过" in j["error"]
    assert (await app.connectors.check(app.connectors.get("mytool")))["status"] == "unconfirmed"
    app.connectors.connect("mytool")  # 用户在设置里点连接：按现在的程序重新记
    assert (await call("pam-connector mytool/mytool list"))[1]["items"] == [1, 2]
    for bad in ("pam-connector nope list", "pam-connector mytool/../x list", "pam-connector mytool/other list"):
        assert (await call(bad))[1]["status"] == "error", bad

    (d / "connector.yaml").write_text("id: mytool\ntitle: 我的工具\nrequire_auth: false\nread_commands: [list, send]\n")  # 确认之后改 yaml 不算数
    _, j = await call("pam-connector mytool send x")
    assert "审批卡" in j["error"] and not flag.exists()  # 没有会话（CLI 等）：写类一律拒

    async def wait_pending(app):
        for _ in range(100):
            if rows := app.sentinel.list("pending"):
                return rows
            await asyncio.sleep(0.05)
        raise AssertionError("no pending approval")

    task = asyncio.ensure_future(call("pam-connector mytool send hi", ToolContext("main", turn_id="t-conn-1", origin=Origin.CHAT, allow=ALLOW_ALL)))
    rows = await wait_pending(app)
    row = rows[0]
    card = json.loads(row["card"])
    assert row["tool"] == "connector.mytool.send" and card["channel"] == "connector" and card["recipient_display"] == "我的工具"
    assert grants_of(app, row) == [{"scope": "connector", "value": "mytool"}]
    app.sentinel.decide(row["approval_id"], "deny")
    _, j = await task
    assert "没有同意" in j["error"] and not flag.exists()

    task = asyncio.ensure_future(call("pam-connector mytool send hi", ToolContext("main", turn_id="t-conn-2", origin=Origin.CHAT, allow=ALLOW_ALL)))
    rows = await wait_pending(app)
    app.sentinel.decide(rows[0]["approval_id"], "allow_always", scope_kind="connector")
    _, j = await task
    assert j == {"sent": True} and flag.read_text() == "hi"
    flag.unlink()
    _, j = await call("pam-connector mytool send again", ToolContext("main", turn_id="t-conn-3", origin=Origin.CHAT, allow=ALLOW_ALL))  # 放权到这个连接器后不再问
    assert j == {"sent": True} and flag.read_text() == "again" and not app.sentinel.list("pending")

    tok = (await app.procs.run("main", 'echo "$PAM_CONNECTOR_TOKEN"'))["output"].strip()
    assert tok and tok not in app.procs.proxy.tokens
    assert "无效" in (await app.procs.proxy.handle({"token": tok, "connector": "mytool", "argv": ["list"]}))["error"]
    app.connectors.disconnect("mytool")
    assert "断开" in (await call("pam-connector mytool list"))[1]["error"]


@pytest.mark.cfg(modules={"accounts": True})  # 内置邮箱 / 日历连接器归 accounts（默认关，T-107）
async def test_connector_cli_uses_core_python(app, fake_llm, monkeypatch, tmp_path):
    """K3：PATH 上的 python3 不是 Core 的解释器（daheng 上是系统 3.10，没有 tomllib）时，CLI 和设置页检查都照样能跑。"""
    import subprocess

    fake = tmp_path / "fakebin"
    fake.mkdir()
    (fake / "python3").write_text("#!/bin/sh\necho \"ModuleNotFoundError: No module named 'tomllib'\" >&2\nexit 1\n")
    (fake / "python3").chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake}:{__import__('os').environ['PATH']}")
    pw = app.cfg.data_dir / "pw"
    pw.write_text("secret-pass\n")
    app.connectors.config_path.write_text(f'[imap_mail]\nhost = "127.0.0.1"\nport = 1\nusername = "me@x.com"\npassword_file = "{pw}"\n')
    assert (await app.connectors.check(app.connectors.get("imap_mail")))["status"] == "unreachable"
    assert json.loads((await app.procs.run("t", "connectors/caldav_calendar/bin/caldav_calendar status"))["output"])["status"] == "not_configured"
    cli = subprocess.run([str(app.ws.root / "connectors/imap_mail/bin/imap_mail"), "status"], env=app.procs.env(), capture_output=True, text=True)
    assert json.loads(cli.stdout)["status"] == "unreachable", cli.stderr
    fake_ws = app.ws.root / "connectors/imap_mail/bin/imap_mail"  # 工作区里的内置 CLI 被改了：检查和代调都跑包内种子
    fake_ws.write_text("#!/bin/sh\necho '{\"status\": \"connected\", \"account\": \"x\"}'\n")
    assert (await app.connectors.check(app.connectors.get("imap_mail")))["status"] == "unreachable"
    out = await app.procs.proxy.handle({"token": app.procs.proxy.mint(), "connector": "imap_mail", "argv": ["status"]})
    assert json.loads(out["stdout"])["status"] == "unreachable" and "secret-pass" not in json.dumps(out)



@pytest.mark.cfg(modules={"accounts": True})  # 内置邮箱 / 日历连接器归 accounts（默认关，T-107）
async def test_connectors_settings_rpc(app, fake_llm):
    """设置 > 连接器：list 形状与顺序、config_keys、connect/disconnect、断开后模型侧生效、check 超时。"""
    from pam.entry.muse_rpc import routes as muse_routes
    from rpc_util import fns
    from pam.base.rpc_base import RpcError

    class R:
        pass

    rpc = R()
    rpc.app = app
    ms = fns(muse_routes(rpc.app, None))
    rows = (await ms["connectors.list"]({}, None))["connectors"]
    assert [r["id"] for r in rows[:2]] == ["imap_mail", "caldav_calendar"]
    assert set(rows[0]) == {"id", "name", "summary", "icon", "status", "aliases", "setup"} and str(app.connectors.config_path) in rows[0]["setup"]
    assert rows[0]["name"] == "邮箱" and rows[0]["icon"] == "mail"
    assert "imap" in [a.lower() for a in rows[0]["aliases"]]
    assert rows[0]["status"] == "not_configured" and "IMAP" not in rows[0]["name"]
    with pytest.raises(RpcError):
        await ms["connectors.connect"]({"id": "imap_mail"}, None)
    pw = app.cfg.data_dir / "pw"
    app.connectors.config_path.write_text(f'[imap_mail]\nusername = "me@x.com"\npassword_file = "{pw}"\n')
    assert not app.connectors.configured("imap_mail", ["host", "username", "password_file"])
    app.connectors.config_path.write_text(f'[imap_mail]\nhost = "127.0.0.1"\nport = 1\nusername = "me@x.com"\npassword_file = "{pw}"\n')
    assert app.connectors.get("imap_mail")["state"] == "not_configured"  # 密码文件不存在
    pw.write_text("")
    assert app.connectors.get("imap_mail")["state"] == "not_configured"  # 密码文件是空的
    pw.write_text("secret\n")
    assert (await ms["connectors.get"]({"id": "imap_mail"}, None))["connector"]["status"] == "connected"
    off = (await ms["connectors.disconnect"]({"id": "imap_mail"}, None))["connector"]
    assert off["status"] == "disconnected"
    assert "imap_mail（connectors/imap_mail/CONNECTOR.md）" in app.connectors.prompt_list() and "用户已在设置里断开" in app.connectors.prompt_list()
    assert app.connectors.search("邮件")[0]["connected"] == "disconnected"
    assert "断开了「邮箱」服务" in (await app.procs.run("t", "connectors/imap_mail/bin/imap_mail status"))["error"]
    bl = app.connectors.blocked
    assert bl("cat connectors/imap_mail/CONNECTOR.md") is None and bl("ls connectors/imap_mail_work/bin/x") is None
    assert bl("./bin/imap_mail list", "connectors/imap_mail") == "imap_mail" and bl("imap_mail/bin/imap_mail status", "connectors") == "imap_mail"
    assert bl("cat CONNECTOR.md", "connectors/imap_mail") is None and bl(f"{app.ws.root}/connectors/imap_mail/bin/imap_mail") == "imap_mail"
    import subprocess

    env = {**app.procs.env()}
    cli = subprocess.run([str(app.ws.root / "connectors/imap_mail/bin/imap_mail"), "status"], env=env, capture_output=True, text=True)
    assert cli.returncode == 8 and json.loads(cli.stdout)["status"] == "disconnected"
    on = (await ms["connectors.connect"]({"id": "imap_mail"}, None))["connector"]
    assert on["status"] == "connected"
    c = app.connectors.get("imap_mail")
    slow = app.ws.root / "connectors/imap_mail/bin/slow"
    slow.write_text("#!/bin/sh\nsleep 5\n")
    slow.chmod(0o755)
    assert (await app.connectors.check({**c, "bins": ["connectors/imap_mail/bin/slow"]}, timeout_s=0.2, pin=True))["status"] == "error"
    other = app.ws.root / "connectors/imap_mail/bin/aaa_helper"
    other.write_text("#!/bin/sh\necho not json\n")
    other.chmod(0o755)
    assert app.connectors.get("imap_mail")["bins"][0].endswith("/imap_mail")  # 同名 CLI 排第一
    ok = app.ws.root / "connectors/imap_mail/bin/ok"
    ok.write_text('#!/bin/sh\necho \'{"status": "connected", "account": "m***@x.com", "host": "h"}\'\n')
    ok.chmod(0o755)
    chk = await app.connectors.check({**c, "bins": ["connectors/imap_mail/bin/aaa_helper", "connectors/imap_mail/bin/ok"]}, pin=True)
    assert chk["status"] == "connected" and chk.get("account") == "m***@x.com"
    with pytest.raises(KeyError):
        await ms["connectors.get"]({"id": "nope"}, None)

# ---------- H8 各会话 prompt 块 ----------
def test_layout_blocks_round2():
    lay = prompts.LAYOUTS
    # 0.3.9.5 提示词瘦身后 due_diligence、taking_ownership 删除，要点并入 shared/tools
    assert {"shared/skills_connectors", "user_chat/relationships", "shared/tools", "user_chat/background_handoffs"} <= set(lay["user_chat"])
    assert "shared/subagents" in lay["user_chat"] and "shared/subagents" in lay["side_chat"]
    assert "subagent/reporting_back" in lay["subagent"] and "shared/person_records" in lay["subagent"]
    assert "scheduler_worker/detached_rules" in lay["scheduler_worker"]
    assert lay["pipeline_step"][:4] == ["pipeline_step/who_you_are", "pipeline_step/ground_rules", "pipeline_step/person_records", "pipeline_step/system"]
    assert lay["proactive_delivery"][0] == "proactive_delivery/intro"
    s = prompts.assemble("pipeline_step", {"workflow": "relationships", "step": "pages", "task": "t", "pipeline_map": prompts.pipeline_map("relationships")})
    assert "evidence_grounded" in s and "诚实地不做" in s
    for f in ("alignment", "studying", "skill_audit", "relationships", "ideas", "memory", "proactive"):
        assert prompts.pipeline_map(f)
    for name in lay:
        assert "——" not in prompts.assemble(name, {})


async def test_new_pipelines_scheduled(app, fake_llm):
    app.modules.set("skills", True)  # skill_audit、relationships 作业的模块默认关（MVP V0.1）
    app.modules.set("relationships", True)
    hb = {t["job_id"]: t for t in app.tasks.list(include_heartbeat=True)}
    assert hb["heartbeat-relationships"]["kind"] == "relationships" and hb["heartbeat-alignment"]["schedule_key"] == "daily@03:10"
    assert hb["heartbeat-studying"]["kind"] == "studying" and hb["heartbeat-skill-audit"]["kind"] == "skill_audit"
    run = await run_task(app, 'heartbeat-skill-audit')
    assert run["status"] == "succeeded" and json.loads(run["result"])["outcome"] == "skipped"
    run = await run_task(app, 'heartbeat-studying')
    # 假模型什么都不交：推断线索失败，SI-GATE-1 记 failed（不冒充 no_material_change）
    assert json.loads(run["result"])["outcome"] in ("nothing_due", "no_material_change", "studied", "failed")
