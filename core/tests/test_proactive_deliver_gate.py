# 交付线两条 P0（review/consult/d20-d21-fix.md）：
# D20 成品可达：已经交付的工单（status=succeeded）在判断里渲染成「已交付（有文件：标题 路径）」，没有文件的照实写
#   「已交付但无文件（artifact_ids=[]）」；context.fetch 同一时间窗里能取到那些成品行的标题与路径。
# D21 交付物存在性闸：要交付给他的工单 no_change、而本轮一件能交付的东西都没新增时，先逼一步 make；仍产不出按缺件收尾
#   （failed + reason_code=needs_user + 主聊天一条「要交付的东西没做出来：缺 X」），不许 cancelled / skipped 了事。
# 灰度：proactive.toml [work] deliver_reach / deliver_gate / deliver_gate_force_make；关掉 = 旧行为（⑤ 用 golden 字符串钉住）。
# 跑：cd core && uv run --frozen pytest tests/test_proactive_deliver_gate.py -q
from __future__ import annotations

import json
import os
import time
from datetime import datetime

import pytest
from conftest import finish, prompt_of, step_of

from pam.initiative import proactive_settings as ps
from pam.initiative import proactive_work as pw
from pam.store.db import now

FRAME_MD = "# 发布会八页框架（文字版 v0.9）\n\n第 1 页 封面……第 8 页 结尾。\n"
FRAME_TITLE = "发布会八页框架（v0.9 已发主办方）"
FRAME_PATH = "研究/整理/发布会八页框架.md"
REPORT = "一句话结论：三段录音（2 分 35 秒 / 5 分 / 5 分）都转完了，逐页框架见下。\n正文……"
# 材料兜底的质量闸（fix-d24-gate.md）之后：兜底落盘要过长度（默认 800 字）——这份是 B 实况那种真报告的形状，
# 前 400 字里没有「不值得做 / 不必生成 / 重复，故不」，也没有内部 id 和路径，剥完与原文逐字节相同。
REPORT_LONG = (
    "一句话结论：三段录音（2 分 35 秒 / 5 分 / 5 分）都转完了，八页框架见下，每页给一句话文案、图型、调研信源和待确认点。\n"
    "这篇是给主办方对台本用的文字版框架，不是讲稿；讲稿等页定了再写。\n"
    "\n"
    "## 1 主线\n"
    + "".join(f"第 {i} 页：一句话文案、图型、调研信源、待确认点四段齐全，页与页之间挂上「数据 → AI → 私有化大模型」这条主线。\n" for i in range(1, 9))
    + "\n## 2 对齐要点\n"
    + "".join(f"要点 {i}：名字、数字、案例三样在 12-21 彩排前必须定死，定不下来的先标「需核实」，不编造。\n" for i in range(1, 7))
)
# 剥的粒度是**片段**（用户 12-15 拍板）：只删命中的那一段，同一行其余正文保留。下面几段照两份实测产物
# （review/world/out/RUN-WORLD-B-WITHDUP-GATE、RUN-WORLD-B-GATE2 的 delivered/*.md）抄的形状。
# 混着内部出处和有用正文的一行：删掉「（出处：`研究/整理/案例.md`）」后，整句其余部分必须留着
MIXED_LINE = ("- **事实核对**：星巴克/沃尔玛的具体做法和数字，本轮没能联网核实（出处：`研究/整理/案例.md`），"
              "要用官方新闻稿或年报，数字标来源。")
MIXED_KEPT = "- **事实核对**：星巴克/沃尔玛的具体做法和数字，本轮没能联网核实，要用官方新闻稿或年报，数字标来源。"
# 整行只有内部 id / 路径 / 分段：剥完只剩标点空白 → 整行去掉
JUNK_LINES = ["- `研究/整理/发布会八页框架.md`", "- wmb-seg-00（5:00）", "- pwk_dupfixed00001 / art_8f2c1a9b3d4e"]
# 「这一轮无法联网 / 联网不可用 / 本轮未取得」是产品该说的诚实披露：不剥，原样留着
DISCLOSURE_LINES = [
    "**先说明**：这一轮无法联网核实外部事实（浏览器/网页能力在当前环境里不可用），因此下面的成品全部来自三段录音原文。",
    "### 调研待办（本轮没能联网，需下一次补）",
    "外部数据、政策原文、案例出处：本轮未取得（网页检索能力本轮不可用），文中已逐条标「需核实」。",
]
# B 场景（RUN-WORLD-B-WITHDUP.md:10）里 make 交的那段 why 原文（删节）
SKIP_WHY = "研究结果本身就是一份 15 分钟录音的文字版框架，已经足够完整…不再另做一份重复的文件"
DOCX = {"title": "发布会八页框架", "format": "docx", "summary": "按八页排好了，今天能直接发给主办方。",
        "content": "# 发布会八页框架\n\n第 1 页 封面……"}
# 交付类工单（触发 kind=material，也就是新材料那一类）；要做什么里写着「发给主办方」
TRIGGER = {"kind": "material", "ref": "file:Downloads/发布会录音-01.m4a", "summary": "三段发布会录音转成了文字",
           "material": [{"ref": "file:Downloads/发布会录音-01.m4a", "title": "发布会录音", "excerpt": "……"}]}
BRIEF = {"ask": "把三段录音整理成一份八页框架，今天下午发给主办方对齐", "reason": "他说今天要发给主办方", "title": "发布会八页框架"}
# 观察 / 记录类（不该被闸拦）：kind=background，话里没有交付语义，也没写要给他看的那句话
OBS_TRIGGER = {"kind": "background", "ref": "claim:c1", "summary": "他最近在关注显卡选型"}
OBS_BRIEF = {"ask": "把这条背景记下来，别当新发现", "reason": "只是一条背景，没要做的东西", "title": "显卡选型背景"}
GOLDEN_OFF = "cancelled|skipped|没做：研究结果本身就是一份 15 分钟录音的文字版框架，已经足够完整…不再另做一份重复的文件|" \
             "研究结果本身就是一份 15 分钟录音的文字版框架，已经足够完整…不再另做一份重复的文件|0|1|1|0|skipped"


def set_work_policy(app, **kv) -> None:
    """运行时覆盖 proactive.toml [work]（只写要改的键，其余按包内默认深合并）；mtime 往后挪，下一次取参数一定重读。"""
    f = app.cfg.data_dir / "design" / "policies" / "proactive.toml"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("[work]\n" + "".join(f"{k} = {json.dumps(v)}\n" for k, v in kv.items()))
    st = f.stat()
    os.utime(f, (st.st_atime, st.st_mtime + 5 + time.time() % 1))


@pytest.fixture(autouse=True)
def quiet_front(monkeypatch):
    """默认没有前台活动（测试里的建库消息不算）。"""
    monkeypatch.setattr(pw.ProactiveWork, "foreground", lambda self: False)


@pytest.fixture(autouse=True)
def daytime(monkeypatch):
    """出口卡要过通知节制，默认 23:00–08:00 的安静时段里先存着；这里固定成白天。"""
    monkeypatch.setattr("pam.initiative.quiet_hours.now_local",
                        lambda app: datetime.now(ps.tz(app)).replace(hour=15, minute=0, second=0, microsecond=0))


def claim(app, text="可能在准备发布会") -> str:
    cid = f"claim_{int(time.time() * 1e6) % 10**12:012d}"
    with app.db.write() as c:
        c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,status,created_at) VALUES(?,?,?,?,?,?)", (cid, "fact", text, "file", "kept", now()))
    return cid


def responder(makes: list, research: str = REPORT):
    """make 步骤依次用 makes 里的回答（用 conftest.finish 造）；研究步回 research（默认那份短报告）。返回 (responder, make 收到的提示词列表)。"""
    seen: list[str] = []

    def r(messages, role, tools):
        if step_of(messages) == "proactive_work/make":
            seen.append(prompt_of(messages))
            return makes[min(len(seen), len(makes)) - 1]
        return research

    return r, seen


async def run(app, trigger=TRIGGER, brief=BRIEF) -> dict:
    r = app.proactive_work.enqueue(trigger, [claim(app)], brief)
    await app.proactive_work.wait_idle()
    return app.proactive_work.get(r["work_id"])


def delivered_work(app, wid="pwk_dupfixed00001", *, topic="发布会八页框架（已交付）", artifact_ids=None) -> str:
    """照 withdup 夹具的样子写一行「已交付」工单（RUN-WORLD-B-WITHDUP.md:5）。artifact_ids=None → 空数组（没文件的已交付）。"""
    with app.db.write() as c:
        c.execute("INSERT INTO proactive_work(work_id,trigger_id,kind,origin,topic,fp,claim_ids,brief,commitment,status,artifact_ids,summary,"
                  "error,attempts,created_at,updated_at,reason_code) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (wid, f"trg_{wid}", "material", "", topic, "", "[]", "{}", "normal", "succeeded",
                   json.dumps(artifact_ids or []), "做完了，八页框架在这儿", "", 1, now() - 3600, now(), None))
    return wid


def judge_line(app, wid: str) -> str:
    """判断拼装那一行（proactive_triggers.judge 里的 recent 行格式）：- [id] 时间 「主题」：后来怎样"""
    x = next(p for p in app.proactive.priors("material") if p["work"] == wid)
    return f"- [{x['id']}] 「{x['topic']}」：{app.proactive._fate(x)}"


# ---------- ① D20：SUCCEEDED 渲染成可达行（含「无文件」那种事实写法） ----------
async def test_succeeded_renders_delivered_file_and_the_empty_fact(app):
    app.ws.write(FRAME_PATH, FRAME_MD)
    art = app.artifacts.register(FRAME_PATH, title=FRAME_TITLE)
    with_file = delivered_work(app, artifact_ids=[art["artifact_id"]])
    no_file = delivered_work(app, wid="pwk_dupemptydone01", topic="发布会八页框架（说交付了但没有文件）", artifact_ids=[])
    line = judge_line(app, with_file)
    assert "已交付（有文件：「" in line and FRAME_TITLE in line and FRAME_PATH in line, line
    assert "查过，没提" not in line
    fact = judge_line(app, no_file)
    assert "已交付但无文件（artifact_ids=[]）" in fact and FRAME_PATH not in fact, fact
    # D20 的另一半：maker 侧 context.fetch 在同一时间窗里也能取到标题与路径
    from pam.tools.context import context_fetch

    got = await context_fetch(app, None, {"since_hours": 720})
    by_work = {d["work"]: d for d in got["deliveries"]}
    assert by_work[with_file]["files"][0]["path"] == FRAME_PATH and by_work[with_file]["files"][0]["title"] == FRAME_TITLE
    assert by_work[no_file]["note"] == "已交付但无文件（artifact_ids=[]" + "）" and by_work[no_file]["files"] == []
    # 关键词过滤也照常作用在这批成品上
    hit = await context_fetch(app, None, {"since_hours": 720, "queries": ["八页"]})
    assert {d["work"] for d in hit["deliveries"]} == {with_file, no_file}


# ---------- ② 有产物件的工单正常收尾：闸不碰，make 只跑一次 ----------
async def test_work_with_artifact_finishes_normally_and_gate_stays_out(app, fake_llm):
    fake_llm.responder, seen = responder([finish(**DOCX)])
    w = await run(app)
    assert w["status"] == "succeeded" and w["reason_code"] is None and w["artifact_id"] and not w["error"]
    assert len(seen) == 1, "交付成功了不该再多跑一次 make"
    assert app.db.one("SELECT COUNT(*) AS n FROM proactive_exits WHERE kind='deliver_blocked'")["n"] == 0
    assert app.db.one("SELECT title FROM artifacts WHERE artifact_id=?", (w["artifact_id"],))["title"] == DOCX["title"]


# ---------- ③ 无产物 + 交付类：先逼一步 make；还产不出就 needs_user（不许 cancelled / skipped） ----------
async def test_deliverable_without_artifact_forces_make_then_needs_user(app, fake_llm):
    set_work_policy(app, deliver_gate_material_fallback=False)  # 只要闸（D24 的兜底关掉）：逼一次仍没有 → needs_user
    fake_llm.responder, seen = responder([finish(outcome="no_change", reason=SKIP_WHY), finish(outcome="no_change", reason=SKIP_WHY)])
    w = await run(app)
    assert len(seen) == 2, "闸要先逼一步 make"
    assert "不许再交 no_change" in seen[1] and SKIP_WHY in seen[1]  # 逼的那一步带着上一轮的理由
    assert w["status"] == "failed" and w["reason_code"] == "needs_user" and w["artifact_ids"] == []
    assert w["error"].startswith("要交付的东西没做出来：缺") and SKIP_WHY in w["error"]
    assert app.db.one("SELECT outcome FROM proactive_log WHERE item_key=?", (f"work:{w['work_id']}",))["outcome"] == "needs_user"
    notices = app.db.all("SELECT * FROM proactive_exits WHERE kind='deliver_blocked'")
    assert len(notices) == 1 and notices[0]["button_action"] == "retry" and "要交付的东西没做出来：缺" in notices[0]["seen"]
    # 判断那一轮看到的是「没做完，等你补一句（缺什么）」，不是「查过，没提」、也不是「取消了」
    line = judge_line(app, w["work_id"])
    assert "没做完，等你补一句" in line and "缺一份能打开的文件" in line, line


async def test_gate_forced_make_writes_the_file(app, fake_llm):
    """逼的这一下真能出文件：第二次 make 交完整内容 → 正常写完、正常出 done 卡。"""
    fake_llm.responder, seen = responder([finish(outcome="no_change", reason=SKIP_WHY), finish(**DOCX)])
    w = await run(app)
    assert len(seen) == 2 and w["status"] == "succeeded" and w["artifact_id"]
    assert app.db.one("SELECT COUNT(*) AS n FROM proactive_work WHERE reason_code='needs_user'")["n"] == 0


# ---------- ④ 非交付类（观察 / 记录类）不受影响：照旧 skipped ----------
async def test_observation_work_still_skips(app, fake_llm):
    fake_llm.responder, seen = responder([finish(outcome="no_change", reason="就是一条背景，没要做的东西")])
    w = await run(app, trigger=OBS_TRIGGER, brief=OBS_BRIEF)
    assert len(seen) == 1, "不该被闸逼第二次"
    assert w["status"] == "cancelled" and w["reason_code"] == "skipped" and w["artifact_ids"] == []
    assert app.db.one("SELECT COUNT(*) AS n FROM proactive_exits WHERE kind='deliver_blocked'")["n"] == 0


# ---------- ⑤ 灰度关 → 与旧行为逐字节相同（golden 字符串钉住） ----------
async def test_gate_off_is_byte_identical_to_old_behaviour(app, fake_llm):
    set_work_policy(app, deliver_gate=False, deliver_reach=False)
    fake_llm.responder, seen = responder([finish(outcome="no_change", reason=SKIP_WHY), finish(outcome="no_change", reason=SKIP_WHY)])
    w = await run(app)
    sig = "|".join(str(x) for x in (
        w["status"], w["reason_code"], w["summary"], w["error"], len(w["artifact_ids"]), w["attempts"], len(seen),
        app.db.one("SELECT COUNT(*) AS n FROM proactive_exits")["n"],
        app.db.one("SELECT outcome FROM proactive_log WHERE item_key=?", (f"work:{w['work_id']}",))["outcome"]))
    assert sig == GOLDEN_OFF, sig
    # D20 同一把灰度键关着：判断里照旧只有「查过，没提」，context.fetch 的返回里没有 deliveries 这个键
    app.ws.write(FRAME_PATH, FRAME_MD)
    art = app.artifacts.register(FRAME_PATH, title=FRAME_TITLE)
    wid = delivered_work(app, artifact_ids=[art["artifact_id"]])
    assert judge_line(app, wid).endswith("：查过，没提")
    from pam.tools.context import context_fetch

    assert "deliveries" not in await context_fetch(app, None, {"since_hours": 720})


# ---------- ⑥ 材料兜底落盘（D24，review/consult/d24-fallback.md）：make 始终交不出正文 → 把研究材料原文原样落成文件 ----------
FALLBACK_HEAD = "<!-- 来源：研究材料（未排版） · "


def no_content_makes(n: int = 2):
    """make 每次都按 B 跑批里的实况：交 no_change，reason 里说「研究结果已经够完整、不再另做一份重复的文件」。"""
    return [finish(outcome="no_change", reason=SKIP_WHY) for _ in range(n)]


def files_under_goals(app) -> list[str]:
    d = app.ws.path("goals")
    return sorted(str(p.relative_to(app.ws.path(""))) for p in d.rglob("files/*") if p.is_file()) if d.is_dir() else []


async def test_material_fallback_saves_research_text_and_makes_done_card(app, fake_llm):
    """材料非空 + make 两次都不给 content → 落一份真文件 + 登记产物 + done 卡（终态 done，不是 needs_user）。
    过了质量闸的正文与原文逐字节相同（这份没有内部痕迹可剥）：一个字不加、不编事实。"""
    fake_llm.responder, seen = responder(no_content_makes(), research=REPORT_LONG)
    w = await run(app)
    assert len(seen) == 2, "闸照旧先逼一次 make（兜底是逼完之后那一步）"
    assert w["status"] == "succeeded" and w["reason_code"] is None and len(w["artifact_ids"]) == 1, w
    art = app.db.one("SELECT * FROM artifacts WHERE artifact_id=?", (w["artifact_id"],))
    assert art["path"].startswith("goals/") and "/files/" in art["path"] and art["path"].endswith(".md"), art["path"]
    body = app.ws.read(art["path"])
    head, rest = body.split("\n\n", 1)
    assert head.startswith(FALLBACK_HEAD) and head.endswith(" -->"), head  # provenance 一行
    assert rest.strip() == REPORT_LONG.strip(), "只落已有材料原文：一个字不加、不编事实"
    cards = app.db.all("SELECT * FROM proactive_exits WHERE exit='done' AND artifact_id=?", (art["artifact_id"],))
    assert len(cards) == 1 and BRIEF["title"] in cards[0]["did"], cards  # done 卡
    assert app.db.one("SELECT COUNT(*) AS n FROM proactive_exits WHERE kind='deliver_blocked'")["n"] == 0
    line = judge_line(app, w["work_id"])
    assert "做完给他了" in line and "查过，没提" not in line, line  # 有 done 卡：判断那轮看到的是「做完给他了」，不是「查过，没提」


async def test_material_fallback_also_covers_make_that_returns_shape_without_body(app, fake_llm):
    """模型交了「有结构没正文」的结果（format 有、content 空）也算没内容可落：同样兜底，不是写坏文件报错。"""
    fake_llm.responder, seen = responder([finish(outcome="no_change", reason=SKIP_WHY),
                                          finish(title=BRIEF["title"], format="md", summary="")], research=REPORT_LONG)
    w = await run(app)
    assert len(seen) == 2 and w["status"] == "succeeded" and len(w["artifact_ids"]) == 1, w
    assert app.ws.read(app.db.one("SELECT path FROM artifacts WHERE artifact_id=?", (w["artifact_id"],))["path"]).split("\n\n", 1)[0].startswith(FALLBACK_HEAD)


async def test_material_fallback_with_empty_material_still_needs_user(app, fake_llm, monkeypatch):
    """研究材料为空 → 不落文件（没有原文可落，不编），照旧 failed / needs_user，并写清是什么空了。
    注意：真空的研究步会被子 agent 判 failed（「没有交回任何结果」），走不到 make，所以这里把研究步钉成「跑成了、但一个字没写」。"""
    seen: list[str] = []

    async def blank_research(self, wf, w):  # noqa: ANN001
        return ""

    monkeypatch.setattr(pw.ProactiveWork, "_research", blank_research)
    fake_llm.responder, _ = responder([])

    def r(messages, role, tools):
        if step_of(messages) == "proactive_work/make":
            seen.append(prompt_of(messages))
            return finish(outcome="no_change", reason=SKIP_WHY)
        return ""

    fake_llm.responder = r
    w = await run(app)
    assert len(seen) == 2
    assert w["status"] == "failed" and w["reason_code"] == "needs_user" and w["artifact_ids"] == []
    assert w["error"].startswith("要交付的东西没做出来：缺") and "研究材料为空，无内容可落" in w["error"], w["error"]
    assert app.db.one("SELECT COUNT(*) AS n FROM artifacts")["n"] == 0 and files_under_goals(app) == []


GOLDEN_FALLBACK_OFF = "failed|needs_user|要交付的东西没做出来：缺一份能打开的文件|2|0|1|needs_user|0"


async def test_material_fallback_off_is_byte_identical_to_gate_only(app, fake_llm):
    """灰度关着（只有闸、没有兜底）：与 D21 现状逐字节相同——needs_user、0 产物、0 文件、一条 deliver_blocked 卡。"""
    set_work_policy(app, deliver_gate_material_fallback=False)
    fake_llm.responder, seen = responder(no_content_makes())
    w = await run(app)
    sig = "|".join(str(x) for x in (
        w["status"], w["reason_code"], w["error"].split("（")[0], len(seen), len(w["artifact_ids"]),
        app.db.one("SELECT COUNT(*) AS n FROM proactive_exits")["n"],
        app.db.one("SELECT outcome FROM proactive_log WHERE item_key=?", (f"work:{w['work_id']}",))["outcome"],
        len(files_under_goals(app))))
    assert sig == GOLDEN_FALLBACK_OFF, sig
    assert app.db.one("SELECT COUNT(*) AS n FROM artifacts")["n"] == 0, "关掉兜底：一个产物都不许多"
    assert app.db.one("SELECT COUNT(*) AS n FROM proactive_exits WHERE exit='done'")["n"] == 0


async def test_material_fallback_is_idempotent_on_replay(app, fake_llm):
    """同一张单重放（上一轮已落过文件、工单行被退回队列）：复用那份产物，不落第二份。"""
    fake_llm.responder, seen = responder(no_content_makes(), research=REPORT_LONG)
    w = await run(app)
    assert w["status"] == "succeeded" and len(w["artifact_ids"]) == 1
    first = w["artifact_id"]
    assert len(files_under_goals(app)) == 1
    with app.db.write() as c:  # 模拟「文件落好了、工单行没记上」之后的重放
        c.execute("UPDATE proactive_work SET status='queued', artifact_ids='[]', attempts=1 WHERE work_id=?", (w["work_id"],))
    app.proactive_work.pump()
    await app.proactive_work.wait_idle()
    w2 = app.proactive_work.get(w["work_id"])
    assert w2["status"] == "succeeded" and w2["artifact_ids"] == [first], w2["artifact_ids"]
    assert len(files_under_goals(app)) == 1, files_under_goals(app)
    assert app.db.one("SELECT COUNT(*) AS n FROM artifacts WHERE json_extract(meta,'$.work_id')=?", (w["work_id"],))["n"] == 1


# ---------- ⑦ 材料兜底的质量闸（P0「B 交付假成功」，review/consult/fix-d24-gate.md）：原文照存不算成功 ----------
# 实测产物（RUN-WORLD-B-WITHDUP-GATE / RUN-WORLD-B-GATE2 的 delivered/*.md）把 module_hidden、wmb-seg-*、工作区路径
# 当成成品交给了用户。加闸三条：最小长度（默认 800 字）/ 内部痕迹按**片段**剥（剥完不够就不落）/ 「不值得做」不落；
# 「这一轮无法联网」这类诚实披露不剥。不落盘走 failed + needs_user（写清缺什么），不许 cancelled，也不许伪造成功。
def test_fallback_ok_three_rules_and_their_reasons(app):
    """_fallback_ok 的三条规则直接钉住：够长干净 → (True, "")；太短 / 只剩内部痕迹 / 自述不值得做 → (False, 一句话原因)。"""
    assert app.proactive_work._fallback_ok(REPORT_LONG) == (True, "")
    ok, why = app.proactive_work._fallback_ok(REPORT)
    assert ok is False and "研究材料太短" in why and str(len(REPORT.strip())) in why, why
    ok, why = app.proactive_work._fallback_ok("\n".join(JUNK_LINES))
    assert ok is False and "只有内部记录" in why and "3 行" in why, why
    ok, why = app.proactive_work._fallback_ok("这件事不值得做：上一轮已经交过一份框架了。\n\n" + REPORT_LONG)
    assert ok is False and "不值得做" in why, why
    assert app.proactive_work._fallback_ok("")[0] is False


def test_fallback_gate_does_not_block_on_bu_zuo_jia_she(app):
    """「不做」单用不再当判据：正文开头写「不做假设」不该被当成「自己说不值得做」拦下来（用户 12-15 收窄）。"""
    ok, why = app.proactive_work._fallback_ok("不做假设：先把八页定下来，再逐页填。\n\n" + REPORT_LONG)
    assert ok is True and why == "", why
    ok, why = app.proactive_work._fallback_ok("这件事不必生成文件，材料已经够了。\n\n" + REPORT_LONG)
    assert ok is False and "不必生成" in why, why


def test_fallback_gate_keeps_honest_disclosure_lines(app):
    """「这一轮无法联网 / 联网不可用 / 本轮未取得」这类诚实披露是产品该说的话，不剥（用户 12-15 定）。"""
    body, dropped = app.proactive_work._fallback_clean("\n\n".join(DISCLOSURE_LINES))
    assert dropped == 0 and body.strip() == "\n\n".join(DISCLOSURE_LINES).strip(), "披露一行都不许动"


def test_fallback_gate_drops_hollow_label_plus_stamp_line(app):
    """剥完成「标签 + 版本 / 时间」空壳的整行丢（例：实测产物里那句「工作区文件：（v0.9，2026-12-15 01:30 交付）」）——
    没主语、读者拿不到东西；同一行只要还剩一句正文就照旧留着。"""
    hollow = "- 工作区文件：`研究/整理/发布会八页框架.md`（v0.9，2026-12-15 01:30 交付）。"
    body, dropped = app.proactive_work._fallback_clean(hollow)
    assert (body, dropped) == ("", 1), (body, dropped)
    kept_line = "- **事实核对**：要用官方新闻稿核实（出处：`研究/整理/案例.md`，2026-12-15 交付）。"
    body, dropped = app.proactive_work._fallback_clean(kept_line)
    assert body == "- **事实核对**：要用官方新闻稿核实（2026-12-15 交付）。" and dropped == 0, (body, dropped)


def test_fallback_gate_drops_traceback_and_urlerror_lines(app):
    """Traceback / URLError 是日志尾巴不是正文：整行丢（同行的 ASCII 尾巴一起走），不做片段级缝补。"""
    log_line = "- 抓取时抛了 Traceback (most recent call last): URLError: <urlopen error timed out>"
    assert app.proactive_work._fallback_clean(log_line) == ("", 1)
    body, dropped = app.proactive_work._fallback_clean("\n".join(["第一段正文。", log_line, "第二段正文。"]))
    assert (body, dropped) == ("第一段正文。\n第二段正文。", 1), (body, dropped)


async def test_fallback_gate_strips_fragments_and_keeps_the_rest_of_the_line(app, fake_llm):
    """片段级剥：混着内部出处的那一行留住了其余正文；整行只有内部 id / 路径的才整行去掉；其余正文逐字不变。"""
    research = "\n\n".join([MIXED_LINE, *JUNK_LINES, *DISCLOSURE_LINES, REPORT_LONG])
    fake_llm.responder, seen = responder(no_content_makes(), research=research)
    w = await run(app)
    assert len(seen) == 2 and w["status"] == "succeeded" and len(w["artifact_ids"]) == 1, w
    body = app.ws.read(app.db.one("SELECT path FROM artifacts WHERE artifact_id=?", (w["artifact_id"],))["path"])
    head, rest = body.split("\n\n", 1)
    assert head.startswith(FALLBACK_HEAD), head
    assert MIXED_KEPT in rest, "同一行里删掉内部出处后，剩下的话必须留着"
    for line in DISCLOSURE_LINES:
        assert line in rest, ("诚实披露被剥了", line)
    for bad in ("module_hidden", "wmb-seg-", "研究/整理", "pwk_", "art_8f2c", "/home/", "goals/"):
        assert bad not in rest, (bad, rest[:300])
    for line in JUNK_LINES:
        assert line not in rest, ("整行只有内部 id / 路径的该去掉", line)
    want = "\n\n".join([MIXED_KEPT, *DISCLOSURE_LINES, REPORT_LONG.strip()])
    assert rest.strip() == want, "差异只在被剥的片段：其余正文一字不差、顺序不变"


async def test_fallback_gate_make_reason_saying_not_worth_is_needs_user(app, fake_llm):
    """make 自己交回的 reason 说「不值得做 / 重复，故不」→ 也算它自己说不值得做：不落盘，按缺件收尾（用户 12-15 加）。"""
    why = "这一版不值得做：和上一轮交过的那份完全重复，故不再出一份。"
    fake_llm.responder, seen = responder([finish(outcome="no_change", reason=why) for _ in range(2)], research=REPORT_LONG)
    w = await run(app)
    assert len(seen) == 2 and w["status"] == "failed" and w["reason_code"] == "needs_user", w
    assert w["artifact_ids"] == [] and "不值得做" in w["error"], w["error"]
    assert app.db.one("SELECT COUNT(*) AS n FROM artifacts")["n"] == 0 and files_under_goals(app) == []
    assert app.db.one("SELECT COUNT(*) AS n FROM proactive_exits WHERE exit='done'")["n"] == 0


async def test_fallback_gate_short_material_goes_needs_user_not_fake_success(app, fake_llm):
    """研究材料太短（默认 800 字）→ 不落盘：failed + needs_user + 一句话写清缺什么；不出 done 卡、不写 cancelled。"""
    fake_llm.responder, seen = responder(no_content_makes(), research=REPORT)
    w = await run(app)
    assert len(seen) == 2, "闸照旧先逼一次 make，兜底这一步才判质量"
    assert w["status"] == "failed" and w["reason_code"] == "needs_user" and w["artifact_ids"] == [], w
    assert w["error"].startswith("要交付的东西没做出来：缺一份能打开的文件") and "研究材料太短" in w["error"], w["error"]
    assert app.db.one("SELECT COUNT(*) AS n FROM artifacts")["n"] == 0 and files_under_goals(app) == []
    assert app.db.one("SELECT COUNT(*) AS n FROM proactive_exits WHERE exit='done'")["n"] == 0
    notices = app.db.all("SELECT * FROM proactive_exits WHERE kind='deliver_blocked'")
    assert len(notices) == 1 and notices[0]["button_action"] == "retry" and "研究材料太短" in notices[0]["seen"], notices
    assert app.db.one("SELECT status FROM proactive_work WHERE work_id=?", (w["work_id"],))["status"] == "failed"


async def test_fallback_gate_research_that_says_not_worth_doing_is_not_saved(app, fake_llm):
    """研究自己说「不值得做」（前 400 字）→ 哪怕正文够长也不落盘；按缺件收尾，缺的那句把它自述的话写出来。"""
    research = "这件事不值得做：上一轮已经交过一份框架，这次的正文只是同一份的重复。\n\n" + REPORT_LONG
    fake_llm.responder, seen = responder(no_content_makes(), research=research)
    w = await run(app)
    assert w["status"] == "failed" and w["reason_code"] == "needs_user" and w["artifact_ids"] == [], w
    assert "不值得做" in w["error"] and "缺一份能打开的文件（研究材料自己说" in w["error"], w["error"]
    assert app.db.one("SELECT COUNT(*) AS n FROM artifacts")["n"] == 0 and files_under_goals(app) == []
    assert app.db.one("SELECT COUNT(*) AS n FROM proactive_exits WHERE exit='done'")["n"] == 0


async def test_fallback_gate_off_is_byte_identical_to_old_fallback(app, fake_llm):
    """灰度关（deliver_fallback_strip=false、deliver_fallback_min_chars=0）→ 材料照旧原样落盘，与加闸前逐字节相同。"""
    set_work_policy(app, deliver_fallback_strip=False, deliver_fallback_min_chars=0)
    research = "\n\n".join([MIXED_LINE, *JUNK_LINES, REPORT])
    fake_llm.responder, seen = responder(no_content_makes(), research=research)
    w = await run(app)
    assert w["status"] == "succeeded" and len(w["artifact_ids"]) == 1, w
    body = app.ws.read(app.db.one("SELECT path FROM artifacts WHERE artifact_id=?", (w["artifact_id"],))["path"])
    head, rest = body.split("\n\n", 1)
    assert head.startswith(FALLBACK_HEAD) and rest.strip() == research.strip(), "关掉灰度：原文照存，一个字节都不改"
    assert "研究/整理" in rest and "pwk_dupfixed00001" in rest


@pytest.mark.parametrize("forced", [False, True])
async def test_existing_artifact_correction_reaches_chat_without_new_file(app, fake_llm, forced):
    quote = "到期日定在 **2027-01-16**（一个月）"
    art = app.artifacts.create("持仓方案", f"本轮判断的{quote}", session_id="main")
    aid = art["artifact_id"]
    before = app.db.one("SELECT * FROM artifacts WHERE artifact_id=?", (aid,))
    answer = finish(correction={"artifact_id": aid, "quote": quote, "date": "2027-01-16", "calendar": "trading"})
    makes = [finish(outcome="no_change", reason="原稿已经交付"), answer] if forced else [answer]
    fake_llm.responder, seen = responder(makes, f"不值得做：已交付，等截图。\n{quote}是周六，改成 2027-01-15？内部记录 pwk_private")
    w = await run(app, {"kind": "material", "origin": "artifact", "ref": f"artifact:{aid}", "summary": "新产物：持仓方案"})
    assert w["status"] == pw.SUCCEEDED, w["error"]
    assert len(seen) == len(makes) and all(aid in prompt for prompt in seen)
    assert not w["artifact_ids"] and app.artifacts.list() == [before]
    card = app.db.one("SELECT * FROM proactive_exits WHERE work_id=?", (w["work_id"],))
    assert card["exit"] == "notice" and card["button_action"] == "open" and card["artifact_id"] == aid
    assert json.loads(card["payload"])["sha256"] == before["sha256"]
    msg = app.db.one("SELECT content FROM messages WHERE session_id='main' AND message_id=?", (card["message_id"],))["content"]
    assert "2027-01-16" in msg and "周六" in msg and "交易日历和执行规则" in msg and "原稿未改" in msg
    assert all(s not in msg for s in ("2027-01-15", "不值得做", "pwk_private", "缺一份"))


@pytest.mark.parametrize("change", ["edited", "deleted", "wrong_id", "wrong_quote", "wrong_date"])
async def test_correction_rejects_stale_or_unsupported_evidence(app, fake_llm, change):
    quote = "到期日 2027-01-16"
    art = app.artifacts.create("持仓方案", quote, session_id="main")
    aid = art["artifact_id"]
    result = {"artifact_id": aid, "quote": quote, "date": "2027-01-16"}

    def respond(messages, role, tools):
        if step_of(messages) != "proactive_work/make":
            return f"{quote} 为周六，需核对交易日历。"
        if change == "edited":
            app.ws.write(art["path"], f"{quote}，此日只复核，不交易。")
        elif change == "deleted":
            app.artifacts.remove(aid)
        elif change == "wrong_id":
            result["artifact_id"] = "art_other"
        elif change == "wrong_quote":
            result["quote"] = "卖出 2027-01-16"
        else:
            result["date"] = "2027-01-15"
        return finish(correction=result)

    fake_llm.responder = respond
    w = await run(app, {"kind": "material", "refs": [f"artifact:{aid}"], "summary": "持仓方案"})
    assert w["status"] == (pw.CANCELLED if change in ("edited", "deleted") else pw.FAILED)
    assert not w["artifact_ids"] and not app.db.one("SELECT 1 FROM proactive_exits WHERE work_id=?", (w["work_id"],))


async def test_delayed_correction_expires_if_original_changes(app, fake_llm, monkeypatch):
    art = app.artifacts.create("日程", "周会十点，表格里周会九点。", session_id="main")
    aid = art["artifact_id"]
    answer = finish(correction={"artifact_id": aid, "quote": "周会十点", "other_quote": "周会九点"})
    fake_llm.responder, _ = responder([answer], "两处周会时间不一致。")
    monkeypatch.setattr("pam.initiative.quiet_hours.now_local", lambda app: datetime.now(ps.tz(app)).replace(hour=23))
    w = await run(app, {"kind": "material", "ref": f"artifact:{aid}", "summary": "日程"})
    card = app.db.one("SELECT * FROM proactive_exits WHERE work_id=?", (w["work_id"],))
    assert card["held_reason"] and "周会十点" in card["did"] and "周会九点" in card["did"]
    app.ws.write(art["path"], "周会十点。")
    monkeypatch.setattr("pam.initiative.quiet_hours.now_local", lambda app: datetime.now(ps.tz(app)).replace(hour=15))
    assert app.proactive_exits.flush() == 0
    assert app.db.one("SELECT status, message_id FROM proactive_exits WHERE item_id=?", (card["item_id"],)) == {"status": "expired", "message_id": None}
