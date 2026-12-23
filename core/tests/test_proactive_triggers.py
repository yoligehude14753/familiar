# C1'-1 事件触发（proactive_triggers.py，契约 status/mvp/contracts/proactive-work.md；0.3.9.8 主动判断与出口）：确定性触发 → 一步 judge
# （done / one_step / suggest / notice / quiet）→ done 入队工作单、新背景 notice 直接进出口卡；不要求先有画像 claim；
# 7 天同一件事去重、[quiet] 记录、只凭推测只许低承诺、产出节制（不限条数；间隔 / 安静时段 / 👎 冷却 / 不相关 / 别再做这类）、
# sweep 省调用门已去掉、不新增固定时段推送作业。假模型。
from __future__ import annotations

import asyncio
import json
import re
import time
import tomllib
from pathlib import Path

import pytest
from conftest import finish, step_of, tool_call, prompt_of
from test_proactive_pipeline import _companion_defaults, _restore_design_state, at, policy, responder  # noqa: F401

from pam.store.events import DELTA_TURN_DONE, MESSAGE_REACTION
from pam.jobs.consts import QUIET
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError
from pam.initiative import proactive_ledger as ledger

BASE = "[triggers]\ndebounce_seconds = -1\n"


@pytest.fixture(autouse=True)
def _manual_ticks(app):
    policy(app, BASE)  # 测试里手动 tick，不起去抖后台任务
    app.proactive._executor = None  # 不接 C1'-2 的真执行器（它有自己的测试）；要执行器的用例自己登记


def claim(app, cid: str, text: str, kind: str = "fact", run: str | None = None, hyp: bool | None = None, status: str = "kept", new: bool = False) -> None:
    """new=False：启用触发之前就有的背景（不算新背景触发）。"""
    if hyp is not None:
        _hyp_col(app)
    with app.db.write() as c:
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,status,run_id,created_at) VALUES(?,?,?,?,?,?)",
                  (cid, kind, text, status, run, time.time() if new else time.time() - 86400))
        if hyp is not None:
            c.execute("UPDATE memory_claims SET hypothesis=? WHERE claim_id=?", (int(hyp), cid))


def _hyp_col(app) -> None:
    """C0-1 的 hypothesis 列（还没合入时测试自己补）。"""
    cols = {r["name"] for r in app.db.all("PRAGMA table_info(memory_claims)")}
    if "hypothesis" not in cols:
        with app.db.write() as c:
            c.execute("ALTER TABLE memory_claims ADD COLUMN hypothesis INTEGER NOT NULL DEFAULT 0")
    app.proactive._cols.clear()


def _obs_table(app) -> None:
    """C0-1 的 observations 表（ingest-schema §2.1），没合入时测试自己建。"""
    with app.db.write() as c:
        c.execute("CREATE TABLE IF NOT EXISTS observations (id TEXT PRIMARY KEY, source TEXT NOT NULL, kind TEXT NOT NULL, observed_at REAL NOT NULL, text TEXT NOT NULL,"
                  " entities TEXT NOT NULL DEFAULT '[]', raw_ref TEXT, device_id TEXT, content_hash TEXT NOT NULL UNIQUE, created_at REAL NOT NULL, ttl_until REAL, summarized_at REAL)")
    app.proactive._cols.clear()


def obs(app, oid: str, source: str, kind: str, text: str, observed_at: float | None = None, entities: str = "[]", created_at: float | None = None,
        raw_ref: str | None = None) -> None:
    _obs_table(app)
    with app.db.write() as c:
        c.execute("INSERT INTO observations(id,source,kind,observed_at,entities,raw_ref,content_hash,created_at) VALUES(?,?,?,?,?,?,?,?)",
                  (oid, source, kind, observed_at or time.time(), entities, raw_ref, oid, created_at or time.time()))
        c.execute("INSERT INTO observation_bodies(obs_id, text) VALUES(?,?)", (oid, text))


def upload(app, fid: str, name: str) -> None:
    with app.db.write() as c:
        c.execute("INSERT INTO uploads(file_id,session_id,name,mime,size,path,created_at) VALUES(?,?,?,?,?,?,?)",
                  (fid, None, name, "application/pdf", 204800, f"uploads/{fid}", time.time()))


def judge_out(d: dict) -> dict:
    """decide 交回旧 worth_it 格式（有 worth 键）时转成 judge 的：worth=True → done、False → quiet，deliverable → plan，
    topic / reason / claim_ids 原样，value_now / commitment 丢掉（承诺高低现在由代码按信号强弱定）。新格式（有 exit、没有 worth）原样交。"""
    if "worth" not in d:
        return d
    out = {k: v for k, v in d.items() if k not in ("worth", "deliverable", "value_now", "commitment")}
    out["exit"] = "done" if d["worth"] else "quiet"
    out.setdefault("plan", str(d.get("deliverable") or ""))
    return out


def recognises(app, inner):
    """假模型外面包一层：像照着提示词做的模型那样，这次的主题和给它看的「还开着的 / 最近办过、提过的」里某一件一样时点那一件的名（same_as），
    并且觉得同一份东西再到一次不值得再说（exit=quiet）。这次说不说归模型（用户 11-12 / 11-13）；不包这一层的假模型等于每次都说「这是新的一件事，值得做」。"""
    def r(m, role, tools):
        out = inner(m, role, tools)
        if step_of(m) == "proactive/judge" and isinstance(out, dict) and out.get("tool_calls"):
            args, task = out["tool_calls"][0][1], "\n".join(str(x.get("content")) for x in m)
            for x in app.proactive.priors("material", test=True):
                hit = next((i for i in (x["id"], x["work"], x["job"]) if i and f"[{i}]" in task), None)  # 只认提示里给它看了的
                if hit and x["state"] != "void" and x["topic"] and x["topic"] == args.get("topic"):
                    args.update(same_as=hit, exit="quiet", reason="同一件事又到了一次，不值得再说")
                    break
        return out
    return r


def worth_responder(decide=None, seen=None):
    """proactive/judge 默认 done（做一页摘要）、引用给它的第一条 claim、topic = 信号标题前 8 字；decide(task, ids, out) 可改 out，
    交旧格式（worth / deliverable）也认（judge_out 转）。判断的提示按调用顺序记在 seen["worth"]（= seen["judge"]）。
    其余步骤（sweep 默认 no_change）交给 test_proactive_pipeline.responder。"""
    seen = seen if seen is not None else {}
    base = responder(seen=seen)

    def r(m, role, tools):
        st = step_of(m)
        if st == "proactive/judge":
            task = m[0]["content"]
            seen.setdefault("worth", seen.setdefault("judge", [])).append(task)
            ids = re.findall(r"- \[(\w+)\] \(", task)
            title = re.search(r"信号（[^）]+）：\n(?:<<<外部内容[^\n]*\n来源：[^\n]*\n)?(.+)", task)[1]  # 信号原文包了外部内容标记（T-008）
            out = {"worth": True, "reason": "现在整理正好", "topic": title[:8], "claim_ids": ids[:1], "value_now": "材料刚到", "deliverable": "一页摘要 md",
                   "seen": title[:40], "standing": "open", "commitment": "normal"}
            return finish(**judge_out(decide(task, ids, out) if decide else out))
        if st == "proactive/sweep":
            seen.setdefault("sweeps", []).append(m[0]["content"])
            return finish(outcome="no_change", reason="查过")
        return base(m, role, tools)
    return r


def steps(fake_llm) -> list[str]:
    return [step_of(c["messages"]) for c in fake_llm.calls]


def work_rows(app) -> list[dict]:
    return app.db.all("SELECT * FROM proactive_work ORDER BY created_at")


def last_log(app, like: str = "trg:%") -> dict:
    return app.db.one("SELECT * FROM proactive_log WHERE item_key LIKE ? ORDER BY id DESC LIMIT 1", (like,))


# ---------- 触发 → judge → done 入队 ----------
async def test_upload_material_judged_done_enqueues_work(app, fake_llm):
    claim(app, "clm_tibet", "他在准备十月去西藏自驾")
    events: list[dict] = []
    app.bus.observe(lambda ev: events.append(ev) if ev["event"] == "proactive.work_queued" else None)
    upload(app, "file_t1", "西藏自驾路书.pdf")
    seen: dict = {}
    fake_llm.responder = worth_responder(seen=seen)
    r = await app.proactive.tick()
    assert r["collected"] == 1 and r["results"][0]["outcome"] == "enqueued" and r["results"][0]["exit"] == "done"
    assert steps(fake_llm) == ["proactive/judge"]
    assert "[clm_tibet]" in seen["worth"][0] and "西藏自驾路书.pdf" in seen["worth"][0] and "信号强度" not in seen["worth"][0]
    w = app.proactive.get_work(r["results"][0]["work_id"])
    # 引的是他确认过的背景：照常承诺，不因为是材料就压成低承诺（P-27）
    assert w["status"] == "queued" and w["kind"] == "material" and w["claim_ids"] == ["clm_tibet"] and w["commitment"] == "normal"
    assert w["brief"]["exit"] == "done" and w["brief"]["deliverable"] == "一页摘要 md" and w["brief"]["signal"] == "material"
    assert w["trigger"]["refs"] == ["upload:file_t1"] and w["claims"][0]["text"] == "他在准备十月去西藏自驾"
    assert events and events[0]["payload"]["work_id"] == w["work_id"]
    assert last_log(app)["outcome"] == "enqueued" and last_log(app)["category"] == "W"


def test_published_report_is_not_new_material(app):
    from pam.annual_report import rpc

    title, body = "同名报告", "<html><body>报告</body></html>"
    report = rpc._publish(app, body, title=title, state={})
    draft = app.artifacts.create(title, body, "html")
    assert app.proactive.collect() == 1
    assert [t["key"] for t in trigs(app)] == [f"artifact:{draft['artifact_id']}"]
    assert app.presentations.get(report["presentation_id"])["data"]["artifact_id"] == report["artifact_id"]
    assert app.proactive.collect() == 0


async def test_ingest_observations_and_agent_session_and_new_artifact(app, fake_llm):
    claim(app, "clm_familiar", "他在做 Familiar 项目的主动产出功能")
    obs(app, "obs_a1", "agent.claude_code", "session", "在 Familiar 项目里实现主动产出触发器")
    obs(app, "obs_c1", "android.contacts", "contact", "张三 138…")  # 联系人不算材料
    app.bus.emit("ingest.updated", {"source": "agent.claude_code", "added": 1})
    app.artifacts.create("Familiar 主动产出周报", "# 周报")
    fake_llm.responder = worth_responder()
    r = await app.proactive.tick()
    trig = {t["key"]: t for t in app.db.all("SELECT * FROM proactive_triggers")}
    assert set(k.split(":")[0] for k in trig) == {"ingest", "artifact"} and r["collected"] == 2
    ag = next(t for k, t in trig.items() if k.startswith("ingest:agent.claude_code:"))
    assert ag["subtype"] == "agent_session" and ag["origin"] == "ingest:agent.claude_code"
    assert [x["outcome"] for x in r["results"]] == ["enqueued", "enqueued"]


# ---------- 0.3.9 C3：端上报的带点 kind、回填不触发、同类合并、worth_it 上限 ----------
def trigs(app) -> list[dict]:
    return app.db.all("SELECT * FROM proactive_triggers ORDER BY created_at")


def test_material_kinds_match_dotted_kinds_reported_by_clients(app):
    from pam.initiative.proactive_triggers import MATERIAL_KINDS, MATERIAL_SKIP, material_class

    pol = tomllib.loads((Path(__file__).parents[1] / "src/pam/prompts/policies/proactive.toml").read_text())["triggers"]
    assert pol["material_kinds"] == MATERIAL_KINDS and pol["material_skip_suffixes"] == MATERIAL_SKIP
    got = {k: material_class(k, MATERIAL_KINDS, MATERIAL_SKIP) for k in (
        "file.meta", "browser.bookmark", "mail.message", "agent.project", "session", "file", "document",
        "file.removed", "file.dir_meta", "browser.bookmark.removed", "browser.visit", "contact", "calendar.event", "screen.app", "imessage.message", "agent.transcript", "profile")}
    assert {k: v for k, v in got.items() if v} == {"file.meta": "file", "browser.bookmark": "bookmark", "mail.message": "mail",
                                                   "session": "session", "file": "file", "document": "document"}
    obs(app, "o_f1", "mac.fs", "file.meta", "~/Documents/西藏路书.pdf")
    obs(app, "o_b1", "mac.bookmarks", "browser.bookmark", "Familiar 设计文档 https://example.com/familiar")
    obs(app, "o_m1", "mac.mail", "mail.message", "发件人：蓝湖 主题：合作方案")
    obs(app, "o_v1", "mac.chrome_history", "browser.visit", "V2EX https://v2ex.com")
    obs(app, "o_r1", "mac.fs", "file.removed", "~/Documents/旧.pdf")
    obs(app, "o_d1", "mac.fs", "file.dir_meta", "~/Library/Caches")
    obs(app, "o_c1", "mac.contacts", "contact", "张三")
    assert app.proactive.collect() == 3
    assert {t["origin"]: t["subtype"] for t in trigs(app)} == {"ingest:mac.fs": "observations", "ingest:mac.bookmarks": "observations",
                                                                 "ingest:mac.mail": "observations"}
    fs = next(t for t in trigs(app) if t["origin"] == "ingest:mac.fs")
    assert fs["key"] == "ingest:mac.fs:o_f1" and fs["refs"] == '["obs:o_f1"]' and "新增 1 条" in fs["title"]


async def test_agent_project_metadata_never_becomes_a_trigger_or_a_model_call(app, fake_llm):
    """其他 AI 工具的会话摘要（目录 / 分支 / 工具用量，agent.project）不是主动信号：不建触发、不调模型（11-19 一天 100 条 Cursor 新会话元信息各调一次 proactive.judge，全判 quiet）。
    同一个工具的会话正文（session）照常算。"""
    obs(app, "o_cur1", "agent.cursor", "agent.project", "agent：Cursor\n工作目录：未知\n第一句：先读 /Users/x/plan.md\n用户回合：3")
    obs(app, "o_cur2", "agent.cursor", "agent.project", "agent：Cursor\n工作目录：/Users/x/proj\n用户回合：5")
    assert app.proactive.collect() == 0 and trigs(app) == []
    r = await app.proactive.tick()
    assert r["collected"] == 0 and not [c for c in fake_llm.calls if c["role"] == "proactive_judge"]
    obs(app, "o_cur3", "agent.cursor", "session", "在 Familiar 项目里实现主动产出触发器")
    assert app.proactive.collect() == 1 and [t["subtype"] for t in trigs(app)] == ["agent_session"]


def test_trigger_windows_skip_old_observations(app):
    """只有一条新材料，未来日程按全局时间取前两条。往年的同源观察不应被逐行访问。"""
    t = time.time()
    tr = app.proactive
    tr._set_cursor(obs=t)
    with app.db.write() as c:
        c.executemany("INSERT INTO observations(id,source,kind,observed_at,content_hash,created_at) VALUES(?, 'agent.codex', 'session', ?, ?, ?)",
                      [(f"old{i}", t - i, f"old{i}", t - i) for i in range(1, 4097)])
    obs(app, "new", "agent.codex", "session", "新会话", t + 1, created_at=t + 1)
    for oid, source, offset in [("late", "a", 30), ("second", "b", 20), ("first", "z", 10), ("past", "z", 0)]:
        obs(app, oid, source, "calendar.event", oid, t + offset, created_at=t - 1)
    # 在同一连接上统计实际 SQLite 指令，避免依赖机器速度或 EXPLAIN 的版本措辞。
    steps = []
    with app.db.write() as c:
        c.set_progress_handler(lambda: steps.append(1), 100)
        try:
            assert tr._observation_batch() == (t + 1, [("agent.codex", ["agent.codex"], 1, ["new"])])
            ids = tr._calendar_rows(t, t + 30, 2, "o.id")
            texts = tr._calendar_rows(t, t + 20, 3, "b.text")
        finally:
            c.set_progress_handler(None, 0)
    assert [r["id"] for r in ids] == ["first", "second"]
    assert [r["text"] for r in texts] == ["first", "second"]
    assert len(steps) < 100


def test_backfilled_history_is_not_material(app):
    """回填：入库时观察自身的发生时间已经过去很久（文件 mtime、邮件时间）。只有新发生的算，和采集落后多久无关。"""
    t = time.time()
    for i in range(30):
        obs(app, f"o_old{i}", "mac.fs", "file.meta", f"~/.codex/.tmp/git-{i}/HEAD", observed_at=t - 86400 * (i + 1))
    obs(app, "o_edge", "mac.mail", "mail.message", "两小时前的邮件", observed_at=t - 7200)
    tr = app.proactive
    assert tr.collect() == 0 and trigs(app) == []
    assert tr._cursor()["obs"] >= t  # 水位照样推进，不会每次重扫
    # 采集落后（两小时前入库、当时是新发生的）仍算；窗口可调
    obs(app, "o_lag", "mac.fs", "file.meta", "~/Documents/刚改的.md", observed_at=t + 1, created_at=t + 2)
    assert tr.collect() == 1
    policy(app, BASE + "material_fresh_minutes = 180\n")
    obs(app, "o_edge2", "mac.mail", "mail.message", "两小时前的另一封", observed_at=t - 7200, created_at=t + 3)
    assert tr.collect() == 1


def _run_window(app, run_id: str, started: float, ended: float) -> None:
    with app.db.write() as c:
        c.execute("UPDATE phone_runs SET started_at=?, ended_at=? WHERE run_id=?", (started, ended, run_id))


def test_media_left_by_a_phone_task_is_not_material(app):
    """真机 0.3.9.77：手机任务进行中（付款页）留下的截图 / 录屏被当「新文件」，出了一张无关的「帮你点支付」卡。
    任务进行中、结束后一小段时间内这台手机上新出现的画面是 Familiar 自己在办的事，不是他本人新给的材料。"""
    from pam.phone import phone_tasks

    t = time.time()
    phone_tasks.record(app, "prun_t1", "phone-1", "ses_x", "chat", "买桶装水", "美团")
    phone_tasks.update(app, "prun_t1", status="done")
    _run_window(app, "prun_t1", t - 60, t)
    tr = app.proactive
    # 任务期间（开始后 30 秒）：不触发
    obs(app, "o_in", "android.files", "file.meta", "Screenshots/Screenshot_景田桶装水订单.jpg", observed_at=t - 30)
    # 结束后 60 秒（宽限内）：也不触发
    obs(app, "o_after", "android.files", "file.meta", "Screenshots/Screenshot_付款页.jpg", observed_at=t + 60)
    assert tr.collect() == 0 and trigs(app) == []
    # 结束 10 分钟之后他自己截的图：照常触发
    obs(app, "o_later", "android.files", "file.meta", "Screenshots/Screenshot_自己截的.jpg", observed_at=t + 600, created_at=t + 601)
    assert tr.collect() == 1
    # 另一台手机上的任务不挡这台（device_id 对不上）
    assert phone_tasks.made_during_run(app, t - 30, "phone-1") and not phone_tasks.made_during_run(app, t - 30, "phone-2")
    # 读图识别回来的入口同样不收：任务期间的截图读出的描述不进主动，之外的照常进
    assert tr.material_from_read({"id": "o_img_in", "source": "android.screenshots", "observed_at": t - 20, "device_id": "phone-1"}, [{"text": "订单停在支付页"}]) == 0
    assert tr.material_from_read({"id": "o_img_out", "source": "android.screenshots", "observed_at": t + 900, "device_id": "phone-1"}, [{"text": "一张自己拍的风景"}]) == 1


def test_screenshot_taken_during_a_phone_task_is_not_read_into_memory(app):
    """同一件事在记忆这一头：任务期间的截图读图前就跳过（不调视觉模型、不出条目、不记成他的事）。"""
    from pam.phone import phone_tasks
    phone_tasks.record(app, "prun_t2", "phone-1", "ses_x", "chat", "买桶装水", "美团")
    assert phone_tasks.live(app) and phone_tasks.made_during_run(app, time.time() + 1, "phone-1")  # 在途的任务：到现在都算
    t = time.time()
    phone_tasks.update(app, "prun_t2", status="done")
    _run_window(app, "prun_t2", t - 1100, t - 1000)
    assert not phone_tasks.made_during_run(app, t, "phone-1") and phone_tasks.made_during_run(app, t - 1050, "phone-1")
    assert not phone_tasks.made_during_run(app, 0, "phone-1") and not phone_tasks.made_during_run(app, None, "phone-1")


async def test_same_class_material_merges_into_one_judgement(app, fake_llm):
    claim(app, "clm_k", "他在整理 Familiar 的设计文档")
    tr = app.proactive
    obs(app, "o_s1", "mac.bookmarks", "browser.bookmark", "Familiar 设计文档（Safari）")
    obs(app, "o_s2", "win.bookmarks", "browser.bookmark", "Familiar 设计文档（Edge）")
    for i in range(8):
        obs(app, f"o_fa{i}", "mac.fs", "file.meta", f"~/Documents/Familiar 设计文档 {i}.md")
    assert tr.collect() == 2
    by = {t["origin"]: t for t in trigs(app)}
    assert set(by) == {"ingest:bookmark", "ingest:mac.fs"} and "新增 8 条" in by["ingest:mac.fs"]["title"]
    assert "mac.bookmarks、win.bookmarks" in by["ingest:bookmark"]["title"] and "新增 2 条" in by["ingest:bookmark"]["title"]
    # 上一个还没判，又来一批：并进去，不另起触发
    for i in range(3):
        obs(app, f"o_fb{i}", "mac.fs", "file.meta", f"~/Documents/Familiar 设计文档 续 {i}.md")
    assert tr.collect() == 0 and len(trigs(app)) == 2
    fs = next(t for t in trigs(app) if t["origin"] == "ingest:mac.fs")
    assert "新增 11 条" in fs["title"] and fs["detail"].count("\n") == 5 and "续" in fs["detail"].split("\n")[0]
    assert len(set(tomllib.loads("x=" + fs["refs"])["x"])) == 11
    fake_llm.responder = worth_responder(lambda task, ids, out: {**out, "topic": "文件" if "mac.fs" in task else "书签"})
    r = await tr.tick()
    assert steps(fake_llm) == ["proactive/judge"] * 2 and [x["outcome"] for x in r["results"]] == ["enqueued", "enqueued"]
    w = tr.get_work(next(x["work_id"] for x in r["results"] if tr.get_work(x["work_id"])["origin"] == "ingest:mac.fs"))
    assert w["trigger"]["count"] == 11 and w["trigger"]["sources"] == ["mac.fs"]
    # 判完之后再来的是新的一个
    obs(app, "o_fc", "mac.fs", "file.meta", "~/Documents/另一份.md")
    assert tr.collect() == 1


async def test_worth_it_has_no_call_caps_and_drains_all_batches(app, fake_llm):
    """判断不设每小时 / 每天次数：每个触发都判；判完一条重新选优先项，直到判完。"""
    pol = tomllib.loads((Path(__file__).parents[1] / "src/pam/prompts/policies/proactive.toml").read_text())
    assert not {"worth_it_hourly_cap", "worth_it_daily_cap"} & set(pol["triggers"]) and pol["triggers"]["material_fresh_minutes"] == 60
    assert not {"daily_cap", "daily_cap_presets"} & set(pol) and "stage_share" not in pol["budget"] and "urgent_daily_max" not in pol["budget"]
    policy(app, BASE)
    claim(app, "clm_c", "他在研究量化交易策略")
    tr = app.proactive
    for i in range(4):
        upload(app, f"file_c{i}", f"量化交易回测 {i}.pdf")
    assert tr.record("reaction", "open:pwk_x", origin="reaction:pwk_x", title="他打开了「量化交易回测」", claim_hints=["clm_c"])
    fake_llm.responder = worth_responder(lambda task, ids, out: {**out, "topic": re.search(r"回测 (\d)", task)[0] if "回测 " in task else "反应"})
    r = await tr.tick()
    assert [x["outcome"] for x in r["results"]] == ["enqueued"] * 5 and len(fake_llm.calls) == 5 and r["pending"] == 0
    assert app.db.one("SELECT COUNT(*) AS n FROM proactive_triggers WHERE reason LIKE '%上限%'")["n"] == 0


async def test_device_claims_are_not_new_background(app, fake_llm, monkeypatch):
    """首开按设备写的时区 / 语言 / 机型（origin device:*）不算新背景：全新的本机核里不为它们调模型。"""
    from pam.chat.intro import DEVICE_ORIGIN

    at(app, monkeypatch, 10)
    for cid, text in (("clm_tz", "时区是 UTC+8"), ("clm_loc", "设备语言是 zh-CN")):
        claim(app, cid, text, new=True)
        with app.db.write() as c:
            c.execute("UPDATE memory_claims SET origin=? WHERE claim_id=?", (DEVICE_ORIGIN, cid))
    await app.proactive.tick()
    assert app.db.all("SELECT key FROM proactive_triggers") == [] and fake_llm.calls == []


async def test_background_claims_one_trigger_per_run_skips_hypothesis_and_notice_goes_to_chat(app, fake_llm, monkeypatch):
    """新背景：一次整理一个触发（hypothesis / 失效的不算）；说不说由判断定（给它的话：默认不来说，会改变以后做法的才说一次）。
    判成 notice 的直接进主聊天出口卡、不入队；判成 notice 却没写要说的那句的不出；判成不出声的照它的。"""
    at(app, monkeypatch, 10)
    _hyp_col(app)
    claim(app, "clm_b1", "他换了新工作，在字节做推荐", run="run_1", new=True)
    claim(app, "clm_b2", "他下个月搬去杭州", run="run_1", new=True)
    claim(app, "clm_h1", "可能在关注西藏旅行", run="run_2", hyp=True, new=True)
    claim(app, "clm_old", "旧的", run="run_3", status="superseded", new=True)
    seen: dict = {}
    fake_llm.responder = worth_responder(lambda task, ids, out: {"exit": "notice", "reason": "工作变了", "topic": "换工作", "seen": "你换到字节做推荐了",
                                                                 "plan": "以后整理行业资料按推荐方向来", "claim_ids": ["clm_b1"],
                                                                 "button": "记下了", "no": "这条不准"}, seen=seen)
    r = await app.proactive.tick()
    keys = [t["key"] for t in app.db.all("SELECT key FROM proactive_triggers")]
    assert keys == ["claims:run_1"] and r["results"][0]["outcome"] == "posted" and r["results"][0]["exit"] == "notice"
    assert "用一句话告诉他一次" in seen["worth"][0] and "不改变做法的不说" in seen["worth"][0] and work_rows(app) == []
    it = app.db.one("SELECT * FROM proactive_exits")
    assert it["exit"] == "notice" and it["kind"] == "background" and json.loads(it["payload"])["claim_ids"] == ["clm_b1"]
    # 选项：主按钮是肯定项（收下，动作 ack），次要按钮撤回认知；两个字都是判断那一步写的（button / no），代码里没有兜底字
    assert it["button_action"] == "ack" and it["button_label"] == "记下了" and it["dismiss_label"] == "这条不准"
    out = app.proactive_exits.get(it["item_id"])
    assert out["button"] == {"label": "记下了", "action": "ack"} and out["dismiss"] == {"label": "这条不准"} and out["mute"]["label"] == "不再提醒"
    assert it["presentation_id"] and app.presentations.get(it["presentation_id"])["kind"] == "proactive_card"
    meta = json.loads(app.db.one("SELECT meta FROM messages WHERE message_id=?", (it["message_id"],))["meta"])
    assert meta["category"] == "proactive_card" and meta["item_ids"] == [it["item_id"]]
    # 判成 notice 却没写要说的那句：不出；模型自己交不出声：照它的
    claim(app, "clm_b3", "他养了一只猫", run="run_4", new=True)
    claim(app, "clm_b4", "他开始学吉他", run="run_5", new=True)
    fake_llm.responder = worth_responder(lambda task, ids, out: {"exit": "notice", "reason": "养猫了", "topic": "养猫"} if "养了一只猫" in task
                                         else {"exit": "quiet", "reason": "不改变做法", "topic": "学吉他"})
    r = await app.proactive.tick()
    assert [x["outcome"] for x in r["results"]] == ["quiet", "quiet"] and work_rows(app) == []
    assert any("没写要说的那句" in x["reason"] for x in r["results"]) and len(app.db.all("SELECT 1 FROM proactive_exits")) == 1


async def test_dev_session_claims_and_dev_rule_for_background(app, fake_llm, monkeypatch):
    """开发工作细节不当成「了解到的你」：别的 AI 工具会话（agent_runtime:*）读来的 claim 不触发新背景；
    给判断的话里写明：他开发 / 维护的软件的工作细节（启动、构建、部署、模型下载、代码改动）不是他这个人的背景，交不出声。"""
    at(app, monkeypatch, 10)
    claim(app, "clm_dev1", "Mac/Windows 本机核启动时会后台下载中文语音识别模型", run="run_dev", new=True)
    with app.db.write() as c:
        c.execute("UPDATE memory_claims SET origin='agent_runtime:agent.claude_code' WHERE claim_id='clm_dev1'")
    await app.proactive.tick()
    assert app.db.all("SELECT key FROM proactive_triggers") == [] and fake_llm.calls == []
    seen: dict = {}
    claim(app, "clm_me1", "他换了新工作，在字节做推荐", run="run_me", new=True)
    fake_llm.responder = worth_responder(lambda task, ids, out: {"exit": "quiet", "reason": "不改变做法", "topic": "换工作"}, seen=seen)
    await app.proactive.tick()
    assert "关于他这个人的" in seen["worth"][0] and "工作细节不是了解到的他，交 quiet" in seen["worth"][0]


async def test_hypothesis_only_forces_low_commitment(app, fake_llm):
    """只凭推测的背景：done 只做低承诺；有确认过的背景就照常。"""
    claim(app, "clm_h", "可能在和蓝湖谈合作（来源：文件 蓝湖.pdf）", hyp=True)
    t = time.time()
    obs(app, "obs_h1", "mac.eventkit_calendar", "event", "和蓝湖开会 地点：望京 SOHO", t + 3 * 3600, '[{"type": "org", "value": "蓝湖"}]')
    fake_llm.responder = worth_responder()  # 模型照样 done、引用这条推测
    r = await app.proactive.tick()
    assert r["results"][0]["outcome"] == "enqueued" and r["results"][0]["commitment"] == "low"
    w = app.proactive.get_work(r["results"][0]["work_id"])
    assert w["commitment"] == "low" and w["brief"]["commitment"] == "low" and w["claims"][0]["hypothesis"] is True
    claim(app, "clm_k", "他在和飞书谈合作")
    obs(app, "obs_h2", "mac.eventkit_calendar", "event", "和飞书开会 地点：中关村", t + 4 * 3600, '[{"type": "org", "value": "飞书"}]')
    r = await app.proactive.tick()
    assert r["results"][0]["outcome"] == "enqueued" and r["results"][0]["commitment"] == "normal"


async def test_calendar_within_24h_with_preparable_items(app, fake_llm):
    claim(app, "clm_m", "他在和蓝湖谈合作")
    t = time.time()
    obs(app, "obs_e1", "mac.eventkit_calendar", "event", "和蓝湖开会 地点：望京 SOHO", t + 3 * 3600, '[{"type": "org", "value": "蓝湖"}]')
    obs(app, "obs_e2", "mac.eventkit_calendar", "event", "和蓝湖复盘 地点：望京", t + 30 * 3600)  # 超过 24 小时
    obs(app, "obs_e3", "mac.eventkit_calendar", "event", "健身", t + 2 * 3600)  # 没有可准备项
    fake_llm.responder = worth_responder()
    r = await app.proactive.tick()
    keys = [x["key"] for x in app.db.all("SELECT key FROM proactive_triggers")]
    assert keys == ["cal:obs_e1"] and r["results"][0]["outcome"] == "enqueued"
    assert work_rows(app)[0]["kind"] == "calendar"


def mac_event(app, oid: str, title: str, start: float, ref: str | None = None, kind: str = "calendar.event",
              location: str = "望京 SOHO", attendees: tuple[str, ...] = ("张三 <zhang@lanhu.com>",), organizer: str = "") -> None:
    """Mac EventKit 快照项照 IngestPIM.swift / IngestCore.swift 拼：正文 = 标题 / 起止 / 地点 / 与会人，末行 `[meta] k=v; …`（键排序）；
    entities = [地点, 组织者] + 与会人，按长相补 type，只会是 email / phone / url / mention。"""
    t0, t1 = "2026-11-11T10:00:00+08:00", "2026-11-11T11:00:00+08:00"
    meta = {"all_day": "false", "calendar": "工作", "end": t1, "start": t0, "title": title}
    meta |= {"location": location} if location else {}
    meta |= {"attendees": "[" + ", ".join(f'"{a}"' for a in attendees) + "]"} if attendees else {}
    meta |= {"organizer": organizer} if organizer else {}
    lines = [title, f"{t0} – {t1}"] + ([location] if location else []) + ([", ".join(attendees)] if attendees else [])
    text = "\n".join(lines) + "\n[meta] " + "; ".join(f"{k}={meta[k]}" for k in sorted(meta))
    ents = [{"type": "email" if re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", v) else "mention", "value": v} for v in [location, organizer, *attendees] if v]
    obs(app, oid, "mac.eventkit_calendar", kind, text, start, json.dumps(ents, ensure_ascii=False), raw_ref=ref or f"calendar:{oid}")


def test_mac_calendar_location_or_attendees_are_preparable(app):
    """Mac 日程的地点 / 与会人只在 mention / email 实体和 [meta] 行里：只写了地点、只有与会人的都触发，可准备项里分出地点和人；两样都没有的不触发。"""
    from pam.initiative.proactive_triggers import calendar_items

    t = time.time()
    mac_event(app, "o_loc", "看房", t + 2 * 3600, location="朝阳区大望路 1 号; 3 号楼", attendees=())
    mac_event(app, "o_att", "周会", t + 3 * 3600, location="", attendees=("李四", "wang@lanhu.com"), organizer="李四")
    mac_event(app, "o_none", "健身", t + 4 * 3600, location="", attendees=())
    tr = app.proactive
    assert tr.collect() == 2
    by = {x["refs"]: x for x in trigs(app)}
    assert set(by) == {'["obs:o_loc"]', '["obs:o_att"]'}
    assert "\n可准备项：place: 朝阳区大望路 1 号; 3 号楼" in by['["obs:o_loc"]']["detail"]
    assert "\n可准备项：person: 李四；person: wang@lanhu.com" in by['["obs:o_att"]']["detail"]
    # 和地点同名的才算地点；没有 [meta] 行（拿不准）当人；Android 的 place 原样
    assert calendar_items("会\n[meta] location=望京 SOHO; title=会", '[{"type": "mention", "value": "望京"}]') == [{"type": "person", "value": "望京"}]
    assert calendar_items("会", '[{"type": "mention", "value": "望京"}, {"type": "url", "value": "lanhu.com"}, {"type": "mention", "value": " "}]') == \
        [{"type": "person", "value": "望京"}]
    assert calendar_items("日程：吃饭；地点：望京", '[{"type": "place", "value": "望京"}]') == [{"type": "place", "value": "望京"}]


def test_calendar_matches_mac_and_android_kinds(app):
    from pam.initiative.proactive_triggers import CALENDAR_KINDS, CALENDAR_SKIP, material_class

    pol = tomllib.loads((Path(__file__).parents[1] / "src/pam/prompts/policies/proactive.toml").read_text())["triggers"]
    assert pol["calendar_kinds"] == CALENDAR_KINDS
    got = {k: material_class(k, CALENDAR_KINDS, CALENDAR_SKIP) for k in ("event", "calendar.event", "calendar.event.removed", "calendar.events", "reminder", "eventkit")}
    assert {k for k, v in got.items() if v} == {"event", "calendar.event"}
    t = time.time()
    mac_event(app, "o_mac", "和蓝湖开会", t + 3 * 3600)
    obs(app, "o_and", "android.calendar", "event", "日程：和蓝湖吃饭；时间：明天 12:00；地点：望京", t + 5 * 3600, '[{"type": "place", "value": "望京"}]',
        raw_ref="row:android.calendar:42")
    mac_event(app, "o_rm", "和蓝湖开会（已删）", t + 3 * 3600, kind="calendar.event.removed")
    tr = app.proactive
    assert tr.collect() == 2
    by = {x["origin"]: x for x in trigs(app)}
    assert set(by) == {"calendar:mac.eventkit_calendar", "calendar:android.calendar"}
    assert by["calendar:mac.eventkit_calendar"]["key"] == f"cal:mac.eventkit_calendar:calendar:o_mac@{int(t + 3 * 3600)}"
    assert by["calendar:android.calendar"]["refs"] == '["obs:o_and"]'
    assert "望京" in tr.background_terms() and "蓝湖" in tr.background_terms()  # 外部信息命中用的背景词也读得到 Mac 日历
    # 端上改了备注：同一个日程落了一条新观察，不再触发；改了开始时间算新的
    mac_event(app, "o_mac2", "和蓝湖开会（补了议题）", t + 3 * 3600, ref="calendar:o_mac")
    assert tr.collect() == 0
    mac_event(app, "o_mac3", "和蓝湖开会（改期）", t + 4 * 3600, ref="calendar:o_mac")
    assert tr.collect() == 1


async def test_mac_calendar_bulk_sync_is_bounded(app, fake_llm):
    """Mac 第一次同步是 [-7d, +30d] 的整份快照：过去的、24 小时以外的不记；24 小时内的照记、都判（判断不设次数上限）；等判的时候已经开始的不再调模型。"""
    policy(app, BASE)
    claim(app, "clm_m", "他在和蓝湖谈合作")
    t = time.time()
    for i in range(200):
        mac_event(app, f"o_past{i}", f"和蓝湖周会 {i}", t - 3600 * (i + 1))
    for i in range(80):
        mac_event(app, f"o_far{i}", f"和蓝湖月会 {i}", t + 86400 + 3600 * (i + 1))
    for i in range(20):
        mac_event(app, f"o_soon{i}", f"和蓝湖开会 {i}", t + 600 * (i + 1))
    tr = app.proactive
    assert tr.collect() == 20 and tr.collect() == 0
    fake_llm.responder = worth_responder(lambda task, ids, out: {**out, "topic": re.search(r"开会 \d+", task)[0]})
    r = await tr.tick()
    assert [x["outcome"] for x in r["results"]] == ["enqueued"] * 20 and len(fake_llm.calls) == 20 and r["pending"] == 0
    # 还没判就已经开始的：直接记 quiet、不调模型
    for i in range(3):
        mac_event(app, f"o_late{i}", f"和蓝湖晚会 {i}", t + 600 * (i + 1))
    assert tr.collect() == 3
    with app.db.write() as c:
        c.execute("UPDATE proactive_triggers SET payload=? WHERE status='queued' AND work_id IS NULL", ('{"starts_at": %f}' % (t - 60),))
    r = await tr.tick()
    assert {x["outcome"] for x in r["results"]} == {"quiet"} and len(r["results"]) == 3 and len(fake_llm.calls) == 20
    assert r["results"][0]["reason"] == QUIET + "日程已经开始，来不及做会前准备"


async def test_reaction_thumbs_up_continue_and_open(app, fake_llm):
    claim(app, "clm_r", "他在学日语，准备 JLPT N2")
    tr = app.proactive
    w = app.proactive.enqueue_work({"kind": "material", "key": "manual:1", "origin": "upload", "title": "JLPT 真题整理"}, ["clm_r"], {"topic": "JLPT真题", "title": "JLPT 真题整理"})
    sid = app.session_store.main_session_id()
    mid = app.session_store.add_message(sid, "assistant", "给你整理了 JLPT N2 近三年真题的语法点。")
    app.proactive.delivered(w["work_id"], mid)
    app.bus.emit(MESSAGE_REACTION, {"session_id": sid, "message_id": mid, "by": "user", "emoji": "👍"})
    app.session_store.add_message(sid, "user", "继续")  # 用户说「继续」只是一条普通消息，交给主模型，不再有固定规则接走（M48）
    app.session_store.add_message(sid, "assistant", "好的")
    app.bus.emit(DELTA_TURN_DONE, {"session_id": sid, "origin": "chat", "status": "done"})
    app.proactive.feedback(w["work_id"], "open")
    trig = {t["key"]: t for t in app.db.all("SELECT * FROM proactive_triggers WHERE kind='reaction'")}
    assert set(trig) == {f"react:{mid}:👍", f"open:{w['work_id']}"}
    assert all("clm_r" in t["claim_hints"] for t in trig.values())
    fake_llm.responder = worth_responder(lambda task, ids, out: {**out, "topic": "JLPT真题", "claim_ids": ["clm_r"]})
    r = await tr.tick()
    outs = [x["outcome"] for x in r["results"]]
    assert outs == ["enqueued"] * 2
    assert len({x["work_id"] for x in r["results"]}) == 1  # 两个反应同一主题：那一单还排着，后一个并进同一单，只做一次下一步


async def test_feed_items_all_reach_the_judge(app, fake_llm):
    """P-10：外面的新消息不再要求字面命中 2 个背景词才判断；对得上的词只是附在信号后面的事实。"""
    app.goals.create("考过 JLPT N2", summary="")
    claim(app, "clm_f", "他在准备 JLPT N2 考试")
    with app.db.write() as c:
        for iid, title in (("hi_1", "JLPT N2 考试报名今天开始"), ("hi_2", "新款手机发布会")):
            c.execute("INSERT INTO harvest_items(item_id,source,url,title,summary,fetched_at) VALUES(?,?,?,?,?,?)", (iid, "rss", f"https://x/{iid}", title, "", time.time()))
    app.bus.emit("feed.updated", {"change": "stream_ready", "ready": 2})
    fake_llm.responder = worth_responder()
    r = await app.proactive.tick()
    rows = {x["key"]: x["detail"] for x in app.db.all("SELECT key, detail FROM proactive_triggers")}
    assert set(rows) == {"feed:hi_1", "feed:hi_2"} and "字面对得上的词" in rows["feed:hi_1"] and "字面对得上的词" not in rows["feed:hi_2"]
    assert len(r["results"]) == 2 and work_rows(app)[0]["kind"] == "feed"


# ---------- 去重、幂等、quiet ----------
async def test_same_topic_is_merged_while_queued_and_left_to_the_model_after(app, fake_llm):
    """同一件事的单还排着：后来的并进那一单。做完之后同主题又来：代码不按「几天内做过」压掉——模型说不值得再说才不出声，
    它说值得就照常再做（用户 11-12 / 11-13）。"""
    claim(app, "clm_d", "他在准备十月去西藏自驾")
    upload(app, "file_d1", "西藏自驾路书.pdf")
    upload(app, "file_d2", "西藏自驾路书（第二版）.pdf")
    topic = lambda task, ids, out: {**out, "topic": "西藏自驾路书"}  # noqa: E731
    fake_llm.responder = worth_responder(topic)
    r = await app.proactive.tick()
    assert [x["outcome"] for x in r["results"]] == ["enqueued", "enqueued"] and r["results"][0]["work_id"] == r["results"][1]["work_id"]
    assert len(work_rows(app)) == 1 and r["results"][1]["merged"] and app.proactive._pending() == 0  # 并进去的那个触发也算处理完，不留着下一轮再判
    app.proactive.work_update(r["results"][0]["work_id"], status="running")
    app.proactive.work_update(r["results"][0]["work_id"], status="succeeded", summary="一页摘要")
    upload(app, "file_d3", "西藏自驾路书（第三版）.pdf")
    fake_llm.responder = recognises(app, worth_responder(topic))
    r = await app.proactive.tick()
    assert [x["outcome"] for x in r["results"]] == ["quiet"]
    assert "同一件事" in r["results"][0]["reason"]
    upload(app, "file_d4", "西藏自驾路书（第四版）.pdf")
    fake_llm.responder = worth_responder(topic)  # 模型说值得做
    r = await app.proactive.tick()
    assert [x["outcome"] for x in r["results"]] == ["enqueued"] and len(work_rows(app)) == 2


def test_trigger_key_is_idempotent(app):
    tr = app.proactive
    assert tr.record("material", "upload:x", title="a")
    assert tr.record("material", "upload:x", title="a") is None
    upload(app, "file_i", "a.pdf")
    assert tr.collect() == 1 and tr.collect() == 0
    policy(app, BASE + "[triggers.kinds]\nmaterial = false\n")
    assert tr.record("material", "upload:y") is None


async def test_new_event_is_reselected_before_old_weak_batch(app, monkeypatch):
    """一条判断期间到的新消息，不能继续排在预取的旧 feed / material 后面。"""
    tr, order = app.proactive, []
    first = tr.record("feed", "priority:first", title="first")
    second = tr.record("feed", "priority:second", title="second")
    material = tr.record("material", "priority:material", title="material")
    event = None

    async def judge(t):
        nonlocal event
        order.append(t["trigger_id"])
        if t["trigger_id"] == first:
            event = tr.record("event", "priority:event", title="new message")
        with app.db.write() as c:
            c.execute("UPDATE proactive_triggers SET status='cancelled', reason_code='quiet' WHERE trigger_id=?", (t["trigger_id"],))
        return {"trigger_id": t["trigger_id"], "outcome": "quiet"}

    monkeypatch.setattr(tr, "judge", judge)
    await tr.process()
    assert order == [first, event, second, material]


async def test_event_yields_slow_weak_judge_without_losing_or_duplicating(app, fake_llm, monkeypatch):
    """真实判断链被假模型挂起，新消息撤下弱判断，出一张卡；旧触发仍可补判，workflow不泄漏。"""
    from pam.jobs.pipeline import ACTIVE

    tr, order = app.proactive, []
    policy(app, "[triggers]\ndebounce_seconds = 3600\n")
    started = asyncio.Event()
    weak = tr.record("feed", "slow:weak", title="slow-weak")
    tr.record("feed", "slow:second", title="second-weak")
    stalled = False

    async def hook(messages):
        nonlocal stalled
        if step_of(messages) != "proactive/judge":
            return
        signal = prompt_of(messages).split("信号（")[-1].split("信号强度：")[0]
        name = "new-event" if "new-event" in signal else "slow-weak" if "slow-weak" in signal else "second-weak"
        order.append(name)
        if name == "slow-weak" and not stalled:
            stalled = True
            started.set()
            await asyncio.Event().wait()  # 只有取消才会返回；不连模型或设备

    fake_llm.hook = hook
    fake_llm.responder = lambda m, *_: finish(exit="suggest", weight="useful", reason="新消息值得告诉他", topic="新事件",
                                            seen="我看到一条新消息", say="要我帮你查一下吗？") if "new-event" in prompt_of(m).split("信号（")[-1].split("信号强度：")[0] \
        else finish(exit="quiet", reason="没有值得说的", topic="资料")
    tr.kick(0)
    tick = tr._kick_task
    try:
        await asyncio.wait_for(started.wait(), 2)
        event = tr.record("event", "slow:event", title="new-event", detail="请帮我看看今天的安排", payload={"cls": "message", "body": "请帮我看看今天的安排"})
        tr.kick(0)
        tr.kick(0)  # 连着唤醒不能重复判同一条事件
        monkeypatch.setattr(tr, "kick", lambda *args: None)  # 本轮后不自动补跑，先核对让路保留的状态
        await asyncio.wait_for(tick, 3)
        assert order[:3] == ["slow-weak", "new-event", "second-weak"]
        assert order.count("new-event") == 1
        r = app.db.one("SELECT status,attempts FROM proactive_triggers WHERE trigger_id=?", (weak,))
        assert r == {"status": "queued", "attempts": 0}
        assert app.db.one("SELECT status FROM proactive_triggers WHERE trigger_id=?", (event,))["status"] != "queued"
        assert app.db.one("SELECT COUNT(*) AS n FROM proactive_exits")["n"] == 1
        assert not tr.judging and not [w for w in ACTIVE.values() if w.app is app]
        await tr.tick()
        assert order.count("slow-weak") == 2 and order.count("new-event") == 1
        assert app.db.one("SELECT status FROM proactive_triggers WHERE trigger_id=?", (weak,))["status"] == "cancelled"
        assert not [w for w in ACTIVE.values() if w.app is app]
    finally:
        if tick and not tick.done():
            tick.cancel()
            await asyncio.gather(tick, return_exceptions=True)
        if tr._event_wake:
            tr._event_wake.cancel()


async def test_event_priority_after_model_returned_does_not_cancel_judge_or_round(app, fake_llm, monkeypatch):
    """取消信号在模型已经返回之后才到（判断正在落库 / 出卡）：这条照常判完，不被撤成 yielded，
    CancelledError 也不冒到 process 把整轮杀掉，处理循环接着判新消息和后面的弱信号。"""
    from pam.jobs.pipeline import ACTIVE

    tr = app.proactive
    monkeypatch.setattr(tr, "kick", lambda *a, **k: None)  # 只测这一轮 process，不另起去抖任务
    weak = tr.record("feed", "late:weak", title="late-weak")
    second = tr.record("feed", "late:second", title="late-second")
    fake_llm.responder = lambda m, *_: finish(exit="quiet", reason="没有值得说的", topic="资料")
    loop = asyncio.get_running_loop()
    wakes, handles, real_call_later = [], [], loop.call_later

    def call_later(delay, cb, *args, **kw):  # 拿到事件到点要跑的那个回调，由测试在指定时刻直接跑
        wakes.append(cb)
        h = real_call_later(3600, cb, *args, **kw)
        handles.append(h)
        return h

    monkeypatch.setattr(loop, "call_later", call_later)
    orig_quiet, event = tr._quiet, None

    def quiet(t, *a, **kw):  # 模型已经返回、正在落「不出声」时，新消息的去抖到点
        nonlocal event
        if t["trigger_id"] == weak and event is None:
            event = tr.record("event", "late:event", title="late-event", detail="明天几点到？", payload={"cls": "message", "body": "明天几点到？"})
            tr._yield_for_event(0)
            assert wakes, "弱信号在判时来了新消息，应当排上让路"
            wakes[-1]()
        return orig_quiet(t, *a, **kw)

    monkeypatch.setattr(tr, "_quiet", quiet)
    try:
        r = await asyncio.wait_for(tr.process(), 5)
    finally:
        for h in handles:
            h.cancel()
    kinds = [x["kind"] for x in r["results"]]
    assert kinds == ["feed", "event", "feed"]
    assert r["results"][0]["outcome"] == "quiet"  # 已过可撤点：照常判完，不是 yielded
    assert app.db.one("SELECT status,attempts FROM proactive_triggers WHERE trigger_id=?", (weak,)) == {"status": "cancelled", "attempts": 0}
    assert app.db.one("SELECT status FROM proactive_triggers WHERE trigger_id=?", (event,))["status"] != "queued"
    assert app.db.one("SELECT status FROM proactive_triggers WHERE trigger_id=?", (second,))["status"] == "cancelled"
    assert tr._judge_task is None and not tr.judging and not [w for w in ACTIVE.values() if w.app is app]


async def test_judge_cancelled_by_itself_does_not_kill_round(app, monkeypatch):
    """某条判断自己以取消结束（不是这一轮被叫停）：留着下一轮再判，不把后面的触发一起带走。"""
    tr, order = app.proactive, []
    monkeypatch.setattr(tr, "kick", lambda *a, **k: None)
    first = tr.record("feed", "selfcancel:first", title="first")
    second = tr.record("feed", "selfcancel:second", title="second")

    async def judge(t):
        order.append(t["trigger_id"])
        if t["trigger_id"] == first:
            raise asyncio.CancelledError("somewhere-inside")
        with app.db.write() as c:
            c.execute("UPDATE proactive_triggers SET status='cancelled', reason_code='quiet' WHERE trigger_id=?", (t["trigger_id"],))
        return {"trigger_id": t["trigger_id"], "outcome": "quiet"}

    monkeypatch.setattr(tr, "judge", judge)
    r = await asyncio.wait_for(tr.process(), 5)
    assert order == [first, second]
    assert [x["outcome"] for x in r["results"]] == ["yielded", "quiet"]
    assert app.db.one("SELECT status FROM proactive_triggers WHERE trigger_id=?", (first,))["status"] == "queued"


async def test_quiet_reasons_recorded_and_claims_not_required(app, fake_llm):
    """不要求先有画像 claim：没有相关背景照样交给 judge 判（背景写「（无）」）；模型的 quiet 理由原样进 proactive_log；
    引用了没给它的 claim id 只是丢掉那个 id，不因此静默。"""
    tr = app.proactive
    seen: dict = {}
    upload(app, "file_q0", "完全无关的文件.pdf")
    fake_llm.responder = worth_responder(lambda task, ids, out: {"exit": "quiet", "reason": "他用不上这份文件", "topic": "无关文件"}, seen=seen)
    r = await tr.tick()
    assert r["results"][0]["outcome"] == "quiet" and steps(fake_llm) == ["proactive/judge"]
    assert "他说过的边界（方括号里是 id；「推测」= 他没确认过）：\n（无）" in seen["worth"][0]
    assert last_log(app)["reason"] == QUIET + "他用不上这份文件" and last_log(app)["outcome"] == "quiet"
    claim(app, "clm_q", "他在研究量化交易策略")
    upload(app, "file_q1", "量化交易回测.pdf")
    fake_llm.responder = worth_responder(lambda task, ids, out: {**out, "worth": False, "reason": "只是一份旧的公开资料，和他现在做的无关"})
    await tr.tick()
    row = last_log(app)
    assert row["outcome"] == "quiet" and row["reason"] == QUIET + "只是一份旧的公开资料，和他现在做的无关" and row["category"] == "W"
    assert work_rows(app) == [] and app.db.one("SELECT COUNT(*) AS n FROM proactive_triggers WHERE status='cancelled'")["n"] == 2
    upload(app, "file_q2", "量化交易因子.pdf")
    fake_llm.responder = worth_responder(lambda task, ids, out: {**out, "claim_ids": ["clm_not_given"]})
    r = await tr.tick()
    assert r["results"][0]["outcome"] == "enqueued" and r["results"][0]["claim_ids"] == []
    assert tr.get_work(r["results"][0]["work_id"])["claim_ids"] == []
    upload(app, "file_q3", "另一份无关的表.pdf")  # 没有相关背景、模型说值得：照样做
    fake_llm.responder = worth_responder(lambda task, ids, out: {**out, "topic": "无关的表"})
    r = await tr.tick()
    assert r["results"][0]["outcome"] == "enqueued" and len(work_rows(app)) == 2


async def test_model_failure_retries_then_quiet(app, fake_llm):
    """判不出来（服务商不收这个请求）连着 3 次才算了；算力暂时用不了（连不上、朋友今天的额度用完）不记次数，一直留着等算力回来再判。"""
    from pam.model.llm import LLMError

    claim(app, "clm_e", "他在研究量化交易策略")
    upload(app, "file_e", "量化交易回测.pdf")
    tr = app.proactive
    for kind in ("connect", "share_daily"):
        fake_llm.responder = lambda m, role, tools, k=kind: (_ for _ in ()).throw(LLMError(k, None, k))
        for _ in range(4):
            app.db.kv_set("jobs.card.probe", "{}")  # 算力探针开着时退避窗口里不再逐条试（jobs 契约 J17 守）；这里要的是「每一次真的试了都不记失败次数」
            assert (await tr.tick())["results"][0]["outcome"] == "wait"
    row = app.db.one("SELECT status, attempts, reason FROM proactive_triggers")
    assert row["status"] == "queued" and not row["attempts"] and row["reason"].startswith("等算力")

    def boom(m, role, tools):
        raise LLMError("bad request", 400, "bad_request")
    fake_llm.responder = boom
    for _ in range(2):
        app.db.kv_set("jobs.card.probe", "{}")
        assert (await tr.tick())["results"][0]["outcome"] == "retry"
    app.db.kv_set("jobs.card.probe", "{}")
    assert (await tr.tick())["results"][0]["outcome"] == "quiet"


async def test_busy_main_chat_yields(app, fake_llm, monkeypatch):
    claim(app, "clm_y", "他在研究量化交易策略")
    upload(app, "file_y", "量化交易回测.pdf")
    monkeypatch.setattr(app.background, "user_busy", lambda: True)
    r = await app.proactive.tick()
    assert r["results"] == [] and r["pending"] == 1 and fake_llm.calls == []


# ---------- 产出节制 ----------
async def test_irrelevant_never_and_thumbs_down(app, fake_llm):
    claim(app, "clm_n", "他在准备十月去西藏自驾")
    tr = app.proactive
    rpc = Rpc(app, background=lambda c: None)
    w = app.proactive.enqueue_work({"kind": "material", "key": "m:1", "origin": "upload", "title": "西藏"}, ["clm_n"], {"topic": "西藏路线"})
    assert (await rpc.call("proactive.work.feedback", {"work_id": w["work_id"], "action": "irrelevant"}))["ok"]
    upload(app, "file_n1", "西藏路线.pdf")
    fake_llm.responder = worth_responder(lambda task, ids, out: {**out, "topic": "西藏路线"})
    r = await tr.tick()
    assert r["results"][0]["outcome"] == "enqueued"  # 标过「不相关」只记在那一单上，同来源同主题不再静 14 天（P-09）
    w1b = r["results"][0]["work_id"]
    # 👎 预览卡：这一类 14 天冷却，不调模型
    w2 = app.proactive.enqueue_work({"kind": "material", "key": "m:2", "origin": "artifact", "title": "x"}, ["clm_n"], {"topic": "别的"})
    mid = app.session_store.add_message(app.session_store.main_session_id(), "assistant", "给你准备了一份")
    app.proactive.delivered(w2["work_id"], mid)
    app.bus.emit(MESSAGE_REACTION, {"session_id": app.session_store.main_session_id(), "message_id": mid, "by": "user", "emoji": "👎"})
    upload(app, "file_n2", "西藏住宿.pdf")
    fake_llm.calls.clear()
    r = await tr.tick()
    assert "被点了 👎" in r["results"][0]["reason"] and fake_llm.calls == []
    assert "被点了 👎" in app.proactive.notify_gate(w2["work_id"])["reason"]
    await rpc.call("proactive.work.reopen", {"kind": "material"})
    # 预览卡上的「这类事以后不用管」（旧的 never）：记下是哪一类交给模型认，不再把这一大类整个关掉；升级前按大类关掉的照旧由程序挡
    w3 = app.proactive.enqueue_work({"kind": "material", "key": "m:3", "origin": "upload", "title": "y"}, ["clm_n"], {"topic": "第三件"})
    await rpc.call("proactive.work.feedback", {"work_id": w3["work_id"], "action": "never"})
    from pam.initiative import proactive_dont

    assert [d["label"] for d in proactive_dont.muted(app.db)] == ["第三件"] and proactive_dont.active(app.db, "never") == []
    proactive_dont.add(app.db, "never", "material", label="material", scope="kind")
    upload(app, "file_n3", "西藏美食.pdf")
    fake_llm.calls.clear()
    r = await tr.tick()
    assert "已被关掉" in r["results"][0]["reason"] and fake_llm.calls == []
    with pytest.raises(RpcError):
        await rpc.call("proactive.work.feedback", {"work_id": w3["work_id"], "action": "bogus"})
    items = (await rpc.call("proactive.work.list", {}))["items"]
    assert {x["work_id"] for x in items} == {w["work_id"], w1b, w2["work_id"], w3["work_id"]} and isinstance(items[0]["created_at"], int)


async def test_thumbs_down_falls_back_to_message_meta_category(app):
    """A22-003：👎 打在**不走卡**的出口上（每日两问 / 投递回合）时，按 messages.meta.category 记 `cat:<类别>` 冷却。
    改之前只查 proactive_exits：这两条出口没有卡行，👎 什么都不记，用户点了之后照样每天被问。"""
    from pam.initiative import proactive_dont
    from pam.store.events import MESSAGE_REACTION

    sid = app.session_store.main_session_id()
    mid = app.session_store.post_agent_message(sid, "今天想聊聊哪件事？",
                                               meta={"source": "proactive", "category": "coldstart", "proactive_category": "G", "route": "in_app"})
    app.bus.emit(MESSAGE_REACTION, {"session_id": sid, "message_id": mid, "by": "user", "emoji": "👎"})
    cd = proactive_dont.cat_cooldowns(app.db)
    assert list(cd) == ["coldstart"] and cd["coldstart"]["until"] > time.time()
    assert [r["key"] for r in proactive_dont.active(app.db, "thumbs")] == ["cat:coldstart"]

    # 不是出口登记过的类别（主动卡自己的 kind、用户自己交办的任务）：不猜，什么都不记
    other = app.session_store.post_agent_message(sid, "这张卡你看一眼",
                                                 meta={"source": "proactive", "category": "proactive_card", "proactive_category": "proactive_card"})
    app.bus.emit(MESSAGE_REACTION, {"session_id": sid, "message_id": other, "by": "user", "emoji": "👎"})
    assert list(proactive_dont.cat_cooldowns(app.db)) == ["coldstart"]


async def test_notify_gate_no_quiet_hours_no_interval_no_daily_cap(app, fake_llm, monkeypatch):
    claim(app, "clm_g", "他在准备十月去西藏自驾")
    w = app.proactive.enqueue_work({"kind": "material", "key": "g:1", "origin": "upload", "title": "a"}, ["clm_g"], {"topic": "一"})
    at(app, monkeypatch, 23, 30)
    assert app.proactive.notify_gate(w["work_id"]) is None  # 安静时段不压卡，只是不往外推通知（用户 11-12）
    at(app, monkeypatch, 10)
    assert app.proactive.notify_gate(w["work_id"]) is None
    app.proactive.delivered(w["work_id"], app.session_store.add_message(app.session_store.main_session_id(), "assistant", "预览卡"))
    assert app.proactive.notify_gate(w["work_id"]) is None  # 刚发过一条：不挡（没有两条之间的最小间隔，用户 11-12）
    assert ledger.delivered_today(app) == 1
    policy(app, "daily_cap = 1\nmin_interval_minutes = 120\n" + BASE)  # 旧覆盖文件里的 daily_cap / min_interval_minutes 不再读：不报错、不挡
    assert app.proactive.notify_gate(w["work_id"]) is None


# ---------- 执行器（C1'-2 的接口） ----------
async def test_executor_dispatch_attaches_own_artifacts(app, fake_llm):
    claim(app, "clm_x", "他在准备十月去西藏自驾")
    done = asyncio.Event()

    async def run(app_, work):
        app_.proactive.work_update(work["work_id"], status="running")
        app_.artifacts.create("西藏路书摘要", "# 摘要")
        app_.proactive.work_update(work["work_id"], status="succeeded", summary="一页摘要")
        done.set()
    app.proactive.register_executor(run)
    w = app.proactive.enqueue_work({"kind": "material", "key": "x:1", "origin": "upload", "title": "路书"}, ["clm_x"], {"topic": "路书"})
    await asyncio.wait_for(done.wait(), 5)
    got = app.proactive.get_work(w["work_id"])
    assert got["status"] == "succeeded" and len(got["artifact_ids"]) == 1
    assert app.proactive.collect() == 0  # 工作单自己的产物不当新材料
    with pytest.raises(ValueError):
        app.proactive.work_update(w["work_id"], status="bogus")


def test_trigger_follows_its_work_to_the_end(app):
    """转成工作单的触发跟着工作单走：做完 / 没做成 / 取消了记同一个状态，重新排上记回 queued；不再做完了还写着 queued（看起来像一直排着）。
    判完的时间不动。以前留下的（工作单早到头、触发还写 queued）登记执行器时补上。"""
    claim(app, "clm_x", "他在准备十月去西藏自驾")
    trg = lambda w: app.db.one("SELECT status, handled_at FROM proactive_triggers WHERE work_id=?", (w["work_id"],))  # noqa: E731
    w = app.proactive.enqueue_work({"kind": "material", "key": "x:1", "origin": "upload", "title": "路书"}, ["clm_x"], {"topic": "路书"})
    judged = trg(w)["handled_at"]
    assert trg(w)["status"] == "queued"
    app.proactive.work_update(w["work_id"], status="running")
    assert trg(w)["status"] == "queued"
    app.proactive.work_update(w["work_id"], status="failed", error="没做成")
    assert trg(w)["status"] == "failed"
    app.proactive.work_update(w["work_id"], status="queued")  # 再试一次
    assert trg(w)["status"] == "queued"
    app.proactive.work_update(w["work_id"], status="succeeded", summary="一页摘要")
    assert trg(w) == {"status": "succeeded", "handled_at": judged}
    old = app.proactive.enqueue_work({"kind": "material", "key": "x:2", "origin": "upload", "title": "攻略"}, ["clm_x"], {"topic": "攻略"})
    with app.db.write() as c:  # 旧版留下的样子
        c.execute("UPDATE proactive_work SET status='cancelled' WHERE work_id=?", (old["work_id"],))
    assert trg(old)["status"] == "queued"
    app.proactive.register_executor(app.proactive._executor)
    assert trg(old)["status"] == "cancelled" and trg(w)["status"] == "succeeded"


async def test_executor_registration_redispatches_queued(app):
    claim(app, "clm_z", "x")
    w = app.proactive.enqueue_work({"kind": "material", "key": "z:1", "origin": "upload", "title": "z"}, ["clm_z"], {"topic": "z"})
    seen = asyncio.Event()

    async def run(app_, work):
        assert work["work_id"] == w["work_id"] and work["trigger"]["key"] == "z:1"
        seen.set()
    app.proactive.register_executor(run)
    await asyncio.wait_for(seen.wait(), 5)


async def test_end_to_end_with_c1_2_executor(app, fake_llm, monkeypatch):
    """上传 → judge（done）→ 工作单 → C1'-2 真执行器做出文件 → 状态与产物写回工作单。"""
    from pam.initiative import proactive_work as pw

    monkeypatch.setattr(pw.ProactiveWork, "foreground", lambda self: False)
    app.proactive_work.attach()
    claim(app, "clm_tibet", "他在准备十月去西藏自驾")
    upload(app, "file_e2e", "西藏自驾路书.pdf")
    base = worth_responder()
    wrote: list[str] = []

    def r(m, role, tools):
        st = step_of(m)
        if st == "proactive_work/make":
            return finish(title="西藏自驾资料包", format="md", summary="沿途海拔与补给。", content="# 西藏自驾资料包\n- 理塘 4014m")
        if role == "tasks" and not st:  # 上传的材料走动手那一轮（act_origins 里有裸 upload）：先写成品，再标「成品：」
            if any(x.get("role") == "tool" for x in m):
                return f"整理了他上传的路书。\n成品：{wrote[-1]}"
            path = f"outputs/act-e2e/{len(wrote) + 1}/上传材料整理.md"
            wrote.append(path)
            return tool_call("file.write", path=path, content="# 上传材料整理\n- 理塘 4014m")
        if st in ("proactive/judge", "proactive/sweep"):
            return base(m, role, tools)
        return "一句话结论：整理了沿途海拔。\n出处：https://example.com/route"
    fake_llm.responder = r
    res = await app.proactive.tick()
    wid = res["results"][0]["work_id"]
    await app.proactive_work.wait_idle()
    w = app.proactive.get_work(wid)
    assert w["status"] == "succeeded", w["error"]
    assert w["artifact_ids"] and w["goal_id"] and app.proactive_work.get(wid)["artifact_id"] == w["artifact_ids"][0]


def test_proactive_policy_has_no_dead_sections_or_call_saving_gates():
    pol = tomllib.loads((Path(__file__).parents[1] / "src/pam/prompts/policies/proactive.toml").read_text())
    assert not {"sweep", "pipeline", "producers"} & set(pol)  # 没有代码读取，已删
    assert set(pol["triggers"]["kinds"]) == {"material", "background", "calendar", "reaction", "feed", "event"}
    assert "daily_cap" not in pol and "min_interval_minutes" not in pol and pol["backoff"]["category_thumbs_down_cooldown_days"] == 14
    assert not {"window_days", "ask_gap_hours", "ask_max"} & set(pol["dedup"]) and pol["dedup"]["history_max"] > 0  # 不按天数窗口、问句间隔和次数（用户 11-12）


# ---------- 不新增固定时段推送作业 ----------
BUILTIN_TIMED = {"heartbeat-ideas", "heartbeat-memory", "heartbeat-proactive", "heartbeat-check", "heartbeat-relationships", "heartbeat-alignment",
                 "heartbeat-studying", "heartbeat-skill-audit", "heartbeat-diary", "heartbeat-trash-purge", "heartbeat-memory-portrait", "heartbeat-goals-bookkeeping"}
# 按钟点跑、但不是按钟点给用户发消息的检查作业：没有新东西就不出声，有了每样只说一次
NOT_PUSH_TIMED = {
    "heartbeat-self-update",  # T-142 每天查一次公开站点的 Core 清单，每个新 build 只说一次（test_selfupdate::test_check_says_once_per_version）
}


async def test_no_new_fixed_time_push_jobs(app, fake_llm):
    claim(app, "clm_t", "他在准备十月去西藏自驾")
    upload(app, "file_t", "西藏自驾路书.pdf")
    fake_llm.responder = worth_responder()
    await app.proactive.tick()
    timed = {r["job_id"] for r in app.db.all("SELECT job_id, schedule_key FROM tasks WHERE schedule_key LIKE 'daily@%' OR schedule_key LIKE 'hourly@%'")}
    assert not {j for j in timed if j.startswith("heartbeat-feed-")}  # 动态不再有早报 / 午报 / 晚报这种固定时刻作业（按新内容和闲时写，interval 查条件）
    ours = {j for j in timed if not j.startswith("heartbeat-ingest-")} - NOT_PUSH_TIMED  # ingest 整理是别的包的后台作业
    assert ours <= BUILTIN_TIMED and not any(re.search(r"trigger|work|worth|morning", j) for j in ours)
    reg = tomllib.loads((Path(__file__).parents[1] / "src/pam/modules/REGISTRY.toml").read_text())
    pro = next(m for m in reg["module"] if m["id"] == "proactive")
    assert pro["owns"]["jobs"] == ["proactive", "heartbeat"]
    kinds = {r["kind"] for r in app.db.all("SELECT kind FROM tasks")}
    assert not kinds & {"proactive_work", "worth_it", "triggers_push"}


# ---------- MVP 核心集 C1 / D3：三个不同触发三份产出、同一触发可重放；说了不要之后重放不再提，别的照常 ----------
def _three_triggers(app) -> None:
    claim(app, "clm_tibet", "他在准备十月去西藏自驾")
    claim(app, "clm_lanhu", "他在和蓝湖谈合作")
    app.goals.create("考过 JLPT N2", summary="")
    claim(app, "clm_jlpt", "他在准备 JLPT N2 考试")
    upload(app, "file_c1", "西藏自驾路书.pdf")
    obs(app, "obs_c1", "mac.eventkit_calendar", "event", "和蓝湖开会 地点：望京 SOHO", time.time() + 3 * 3600, '[{"type": "org", "value": "蓝湖"}]')
    with app.db.write() as c:
        c.execute("INSERT INTO harvest_items(item_id,source,url,title,summary,fetched_at) VALUES(?,?,?,?,?,?)",
                  ("hi_c1", "rss", "https://x/hi_c1", "JLPT N2 考试报名今天开始", "", time.time()))


async def test_three_triggers_make_three_outputs_and_replay_is_judged_again(app, fake_llm, monkeypatch):
    """上传、日程、外部信息三个触发 → 三张工作单 → C1'-2 真执行器各做出一份文件，三份内容各不相同；
    同一个触发再来一次（同名文件再传一遍）：照样走 judge 判一次，模型认出是做过的那件、没有新东西，不再出第四份。"""
    from pam.initiative import proactive_work as pw

    monkeypatch.setattr(pw.ProactiveWork, "foreground", lambda self: False)
    app.proactive_work.attach()
    _three_triggers(app)
    base = recognises(app, worth_responder())
    topics = {"西藏": "西藏自驾资料包", "蓝湖": "蓝湖会前准备", "JLPT": "JLPT 报名提醒"}
    act_done: list[str] = []

    def r(m, role, tools):
        st = step_of(m)
        if st == "proactive_work/make":
            name = next(v for k, v in topics.items() if k in m[0]["content"])
            return finish(title=name, format="md", summary=f"{name}摘要", content=f"# {name}\n- 正文只属于{name}")
        if role == "tasks" and not st:  # 上传的材料走动手那一轮（act_origins 里有裸 upload），成品由 worker 自己写
            if any(x.get("role") == "tool" for x in m):
                return f"整理了他上传的材料。\n成品：{act_done[-1]}"
            n = len(act_done) + 1
            path = f"outputs/act-three/{n}/上传材料整理.md"
            act_done.append(path)
            return tool_call("file.write", path=path, content=f"# 上传材料整理\n- 第 {n} 份：正文只属于上传那一路")
        if st in ("proactive/judge", "proactive/sweep"):
            return base(m, role, tools)
        return "一句话结论：整理好了。\n出处：https://example.com/x"
    fake_llm.responder = r
    res = await app.proactive.tick()
    assert [x["outcome"] for x in res["results"]] == ["enqueued"] * 3
    await app.proactive_work.wait_idle()
    works = [app.proactive.get_work(x["work_id"]) for x in res["results"]]
    assert all(w["status"] == "succeeded" and len(w["artifact_ids"]) == 1 for w in works), [w["error"] for w in works]
    assert {w["kind"] for w in works} == {"material", "calendar", "feed"}
    arts = [app.db.one("SELECT * FROM artifacts WHERE artifact_id=?", (w["artifact_ids"][0],)) for w in works]
    # 上传那一路走动手那一轮（act_origins 里的裸 upload），成品是 worker 自己写的那一份；另两路照旧走 make
    assert sorted(a["title"] for a in arts) == sorted({**topics, "西藏": "上传材料整理"}.values())
    bodies = {(Path(a["path"]) if Path(a["path"]).is_absolute() else app.cfg.workspace / a["path"]).read_text() for a in arts}
    assert len(bodies) == 3
    n_art = app.db.one("SELECT COUNT(*) AS n FROM artifacts WHERE deleted=0")["n"]
    # 重放：同一个文件再到一次
    fake_llm.calls.clear()
    upload(app, "file_c1_again", "西藏自驾路书.pdf")
    res = await app.proactive.tick()
    assert steps(fake_llm)[:1] == ["proactive/judge"] and [x["outcome"] for x in res["results"]] == ["quiet"]
    assert "同一件事" in res["results"][0]["reason"]
    await app.proactive_work.wait_idle()
    assert app.db.one("SELECT COUNT(*) AS n FROM artifacts WHERE deleted=0")["n"] == n_art and len(work_rows(app)) == 3


async def test_said_no_in_chat_then_replay_stays_quiet_other_triggers_still_work(app, fake_llm):
    """T2-6 的工具部分：买水提醒发出后他在聊天里说「这周不买」，模型记一条 boundary（没说「记住」，是 pending）。
    当场三件：记忆里有这条、来源是他那句话；同一触发重放时 judge 看得到这条、判成不值得、不出工作单；别的触发照常出。
    预览卡上点「不相关」只记在那一单上：同一触发再来照常判（P-09）。"""
    claim(app, "clm_water", "他每一两周在美团订一次桶装水")
    upload(app, "file_w1", "美团桶装水订单.pdf")
    seen: dict = {}

    def decide(task, ids, out):
        trig, body = task.split("信号（", 1)[1].split("他的背景", 1)[0], task.split("他的背景", 1)[1].split("USER.md", 1)[0]
        if "桶装水" in trig and "这周不买桶装水" in body:  # 最近的边界每个触发都看得到，管不管这件事由模型判
            return {**out, "worth": False, "reason": "他说过这周不买桶装水"}
        return {**out, "topic": "桶装水" if "桶装水" in trig else out["topic"]}
    fake_llm.responder = worth_responder(decide, seen=seen)
    tr = app.proactive
    first = await tr.tick()
    assert [x["outcome"] for x in first["results"]] == ["enqueued"]
    with app.db.write() as c:  # 让 7 天去重不挡，只看「说了不要」
        c.execute("UPDATE proactive_work SET created_at=?", (time.time() - 8 * 86400,))
    main = app.session_store.main_session_id()
    fake_llm.push(tool_call("memory.note", kind="boundary", text="这周不买桶装水", quote="这周不买"), "好，这周不提了。")
    await app.agent.run_turn("这周不买", session_id=main)
    said = app.db.one("SELECT message_id FROM messages WHERE session_id=? AND role='user' ORDER BY created_at DESC LIMIT 1", (main,))["message_id"]
    row = app.db.one("SELECT * FROM memory_claims WHERE kind='boundary'")
    assert row and row["text"] == "这周不买桶装水" and row["source_message_id"] == said and row["quote"] == "这周不买"
    seen.clear()
    upload(app, "file_w2", "美团桶装水订单.pdf")  # 重放同一触发
    obs(app, "obs_w1", "mac.eventkit_calendar", "event", "和蓝湖开会 地点：望京 SOHO", time.time() + 3 * 3600, '[{"type": "org", "value": "蓝湖"}]')
    claim(app, "clm_lanhu", "他在和蓝湖谈合作")
    res = await tr.tick()
    by = {app.db.one("SELECT kind FROM proactive_triggers WHERE trigger_id=?", (x["trigger_id"],))["kind"]: x for x in res["results"]}
    assert by["material"]["outcome"] == "quiet" and "这周不买桶装水" in by["material"]["reason"]
    assert any("这周不买桶装水" in w for w in seen["worth"])  # judge 看得到他刚说的话
    assert by["calendar"]["outcome"] == "enqueued"  # 别的触发照常
    assert len(work_rows(app)) == 2
    # 预览卡上点「不相关」：同一触发再来，照常判，不因为标过就静默
    cal = app.proactive.get_work(by["calendar"]["work_id"])
    await Rpc(app, background=lambda c: None).call("proactive.work.feedback", {"work_id": cal["work_id"], "action": "irrelevant"})
    with app.db.write() as c:
        c.execute("UPDATE proactive_work SET created_at=?", (time.time() - 8 * 86400,))
    fake_llm.responder = worth_responder(lambda task, ids, out: {**out, "topic": cal["topic"]})
    obs(app, "obs_w2", "mac.eventkit_calendar", "event", "和蓝湖开会 地点：望京 SOHO（改了时间）", time.time() + 4 * 3600, '[{"type": "org", "value": "蓝湖"}]')
    res = await tr.tick()
    assert [x["outcome"] for x in res["results"]] == ["enqueued"]


# ---------- 图片、录音进主动：有内容才进、详情带内容摘要、读出来的补进同一触发 ----------
SHOT_META = "\n[meta] app=com.tencent.mm; name=Screenshot_1.png; ocr=none; size=1080x2400; type=screenshot"


def test_collect_never_takes_images_they_enter_after_vision_describes_them(app):
    """图是什么要等视觉模型识别：collect 不按图上有没有字、字多字少收图（有字的、没字的、被拦的都一样），识别回来才由 material_from_read 进。"""
    tr = app.proactive
    obs(app, "i_none", "android.screenshots", "image", "image raw:xx" + SHOT_META)  # 风景照 / 没字的截图
    obs(app, "i_text", "android.screenshots", "image", "周五 15:00 蓝湖评审会，带上报价单\n[meta] type=screenshot; name=b.png")
    obs(app, "i_secret", "android.screenshots", "image", "（敏感内容，没有读取）\n[meta] type=screenshot", entities='[{"type": "image_skip", "value": "otp"}]')
    assert tr.collect() == 0 and trigs(app) == []
    o = {"id": "i_none", "source": "android.screenshots", "observed_at": time.time(), "text": "image raw:xx" + SHOT_META}
    assert tr.material_from_read(o, [{"text": "一张傍晚的海边风景照，天空橙红，远处有两艘小船"}]) == 1
    t = trigs(app)[0]
    assert t["refs"] == '["obs:i_none"]' and t["detail"].startswith("- 图片：一张傍晚的海边风景照")
    assert "一张傍晚的海边风景照" in t["detail"] and "[meta]" not in t["detail"] and "Screenshot" not in t["detail"]


def test_image_read_result_joins_the_same_pending_trigger(app):
    tr = app.proactive
    tr.material_from_read({"id": "i_t1", "source": "android.screenshots", "observed_at": time.time()}, [{"text": "周五 15:00 蓝湖评审会的日程截图"}])
    assert len(trigs(app)) == 1
    o = {"id": "i_none", "source": "android.screenshots", "observed_at": time.time(), "text": "image raw:xx" + SHOT_META}
    assert tr.material_from_read(o, []) == 0  # 没读出内容不记
    assert tr.material_from_read(o, [{"text": "用户收到一张蓝湖报价单的截图"}]) == 0  # 并进没判的那个，不另起
    ts = trigs(app)
    assert len(ts) == 1 and "新增 2 条" in ts[0]["title"] and "用户收到一张蓝湖报价单的截图" in ts[0]["detail"]
    assert set(json.loads(ts[0]["refs"])) == {"obs:i_t1", "obs:i_none"}
    old = {**o, "observed_at": time.time() - 7200}
    assert tr.material_from_read(old, [{"text": "两小时前的老图"}]) == 0 and "老图" not in trigs(app)[0]["detail"]  # 不新发生的不触发


def test_image_read_result_starts_a_trigger_when_none_pending(app):
    tr = app.proactive
    o = {"id": "i_n2", "source": "android.pics", "observed_at": time.time(), "text": "image raw:xx" + SHOT_META}
    assert tr.material_from_read(o, [{"text": "用户拍了一张机票行程单"}]) == 1
    t = trigs(app)[0]
    assert t["kind"] == "material" and t["origin"] == "ingest:android.pics" and t["refs"] == '["obs:i_n2"]' and "机票行程单" in t["title"]


def test_audio_and_video_digest_is_the_speech_not_the_filename(app):
    tr = app.proactive
    hdr = "录音「REC_20261114.m4a」，录于 2026-11-14 15:02，时长 1 分 3 秒。\n"
    obs(app, "a_1", "android.recordings", "audio", hdr + "说的话：下周三之前把报价单发给蓝湖，另外周五要订去成都的机票")
    obs(app, "a_2", "android.recordings", "audio", hdr + "没听出说话的内容。")  # 空的拦掉
    obs(app, "v_1", "android.videos", "video", "视频「VID_1.mp4」，拍于 2026-11-14 15:10。\n画面里的字：成都 双流机场 T2")  # 无声但有字
    assert tr.collect() == 2
    by = {t["origin"]: t for t in trigs(app)}
    assert set(by) == {"ingest:android.recordings", "ingest:android.videos"}
    rec = by["ingest:android.recordings"]
    assert "录音：下周三之前把报价单发给蓝湖" in rec["detail"] and "REC_2026" not in rec["detail"] and "新增 1 条" in rec["title"]
    assert rec["refs"] == '["obs:a_1"]'
    assert "视频：成都 双流机场 T2" in by["ingest:android.videos"]["detail"]
    # 同一源又来一段录音：并进还没判的那个触发
    obs(app, "a_3", "android.recordings", "audio", hdr + "说的话：对了报价单要含税", created_at=time.time() + 1)
    assert tr.collect() == 0
    rec = next(t for t in trigs(app) if t["origin"] == "ingest:android.recordings")
    assert "新增 2 条" in rec["title"] and "含税" in rec["detail"] and "发给蓝湖" in rec["detail"]


async def test_background_exit_is_whatever_the_judge_says(app, fake_llm, monkeypatch):
    """新背景的出口由模型定：规则在 KIND_RULES["background"] 里给它看，代码不再把 one_step / done / suggest 改成不出声；它交 quiet 就不出。"""
    at(app, monkeypatch, 10)
    seen: dict = {}
    for i, ex in enumerate(("one_step", "done", "suggest", "quiet")):
        claim(app, f"clm_v2_{i}", f"他让我查周末去杭州的车次候选（{ex}）", run=f"run_v2_{i}", new=True)
    fake_llm.responder = worth_responder(lambda task, ids, out: {"exit": next(x for x in ("one_step", "done", "suggest", "quiet") if f"（{x}）" in task.split("信号（", 1)[1].split("来路（", 1)[0]),
                                                                 "reason": "要不要列候选清单", "topic": "查车次", "seen": "你刚让我查车次", "plan": "列候选清单",
                                                                 "say": "要不要我去列候选清单？", "button": "去查车次", "do": "查去程返程车次", "claim_ids": ids[:1]}, seen=seen)
    r = await app.proactive.tick()
    got = sorted(x["outcome"] for x in r["results"])
    assert got.count("quiet") == 1 and len(got) == 4
    assert all("新背景不是办事的由头" not in x.get("reason", "") for x in r["results"])
    assert "只算关于他这个人的" in seen["worth"][0]


async def test_background_judge_sees_open_cards_and_running_work(app, fake_llm, monkeypatch):
    """新背景的判断也看「还开着的卡 / 正在办的事」和「最近办过的」：刚点了办的那件事不会被当成没人管的新背景。"""
    at(app, monkeypatch, 10)
    tr = app.proactive
    monkeypatch.setattr(tr, "open_items", lambda test=False: [("pwk_demo", "后台在做｜周末去杭州查车次")])
    claim(app, "clm_bg", "他在查周末去杭州的车次", run="run_bg", new=True)
    seen: dict = {}
    fake_llm.responder = worth_responder(lambda task, ids, out: {"exit": "quiet", "reason": "已经在办", "topic": "查车次"}, seen=seen)
    await tr.tick()
    assert "[pwk_demo] 后台在做｜周末去杭州查车次" in seen["worth"][0]


# ---------- 设置里关掉的类别：judge 也要知道（硬约束在投递那一步，这里只是给它判断的事实）----------
def _off_line(text: str) -> str:
    """judge 提示里「他关掉的类别」那一行（没有这一行返回空串）。"""
    return next((ln for ln in text.splitlines() if ln.startswith("- 他关掉的类别：")), "")


async def test_judge_sees_the_categories_he_turned_off(app, fake_llm):
    """设置里关掉「目标进展」：judge 的提示里写明他关掉了这一类（软约束），模型自己据此交 quiet；
    只有还有出口的那几个键会列（没关的不列，没人生产的旧类别也不列）。"""
    from pam.initiative import proactive_settings as ps

    ps.update(app, {"categories": [{"key": "goal", "enabled": False}]})
    claim(app, "clm_tibet", "他在准备十月去西藏自驾")
    upload(app, "file_t1", "西藏自驾路书.pdf")
    seen: dict = {}
    fake_llm.responder = worth_responder(seen=seen)
    await app.proactive.tick()
    line = _off_line(seen["judge"][0])
    assert "目标进展" in line and "（goal）" in line
    assert "目标简报" not in line and "定时任务出错" not in line  # 只列真正关着的
    assert "不出声" in line  # 这一行同时告诉它这类事这次该怎么说
    assert "信号（新材料）" in seen["judge"][0]  # 还在正常判，没有被代码提前掐掉


async def test_judge_prompt_has_no_category_line_when_nothing_is_off(app, fake_llm):
    """一个类别都没关：这一行整个不出现（不写「他关掉的类别：无」，也不留空壳）。"""
    claim(app, "clm_tibet", "他在准备十月去西藏自驾")
    upload(app, "file_t1", "西藏自驾路书.pdf")
    seen: dict = {}
    fake_llm.responder = worth_responder(seen=seen)
    await app.proactive.tick()
    assert _off_line(seen["judge"][0]) == ""
    assert "目标进展" not in seen["judge"][0] and "他关掉的类别" not in seen["judge"][0]


def test_category_line_lists_only_the_four_with_outlets(app):
    """categories_off_text：只认还有出口的四个键，默认全开时是空串；关了几个列几个，顺序固定。"""
    from pam.initiative import proactive_settings as ps
    from pam.initiative.proactive_triggers import GATED_CATEGORIES, categories_off_text

    assert categories_off_text(app) == ""
    ps.update(app, {"categories": [{"key": "studying", "enabled": False}, {"key": "coldstart", "enabled": False}]})
    text = categories_off_text(app)
    assert "目标简报（studying）" in text and "每日两问（coldstart）" in text and "goal" not in text
    assert [k for k in GATED_CATEGORIES if f"（{k}）" in text] == ["studying", "coldstart"]
    # 没出口的旧类别关掉也不进 judge 的提示（没人生产，列了只会让它以为关掉了什么）
    ps.update(app, {"categories": [{"key": "memory", "enabled": False}]})
    assert "memory" not in categories_off_text(app)
