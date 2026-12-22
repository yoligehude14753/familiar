# bugs-0.3.9.3 Mac 第四轮：MC1 记忆写入证据链（依据 / 出处 / 按来源撤回）、MC2 记忆页不露内部 id 与路径、
# MC17 动态卡不露审稿流程且同题只出一张、MC18 产物同内容只登记一次且标题本地化、MC25 定时任务时间不带时区名。全部假模型。
from __future__ import annotations

import json
from datetime import datetime

from conftest import finish, step_of, tool_call

from pam.mem import memory_source
from pam.guard import safety
from pam.store.db import dumps, now
from pam.feeds.feed import dedupe_sources
from pam.mem.memory import ensure_sections, strip_markers
from pam.mem.memory_files import display_text
from pam.entry.rpc import Rpc

BG = "~/Documents/pamsmoke/bg-done.txt"  # 设备读路径要在节点白名单里（policies/tools.toml [file] node_roots）
FAKE = "Tue Nov 10 22:04:36 CST 2026"


def _mac(app, files: dict):
    app.nodes.register("mac1", "admin的MacBook Air", "macos", [{"name": "fs.read"}, {"name": "fs.write"}, {"name": "system.run"}])

    async def send(frame):
        p = frame.get("params") or {}
        if frame["command"] == "fs.write":
            files[p["path"]] = p["content"]
            out = {"ok": True}
        elif frame["command"] == "fs.read":
            out = {"text": files.get(p["path"], "")}
        else:
            out = {"stdout": "", "exit_code": 0}
        app.nodes.resolve(frame["id"], True, out)

    app.nodes.attach("mac1", send)


def _claims(app):
    return app.db.all("SELECT * FROM memory_claims ORDER BY created_at")


def _note_result(res, i):
    return json.loads(res["tool_calls"][i]["content"])


# ---------- MC1：写入时判依据 ----------
async def test_mc1_fabricated_result_is_not_noted(app, fake_llm):
    """线上那一轮回放：文件里写的是字面量 $(date)，读回 $(date)；模型却把编出来的时间戳当事实记下。"""
    _mac(app, {})
    fake_llm.push(tool_call("file.write", path=BG, content="$(date)", device_id="mac1"),
                  tool_call("file.read", path=BG, device_id="mac1"),
                  tool_call("memory.note", text=f"bg-done.txt 里写入的时间是 {FAKE}", kind="fact"),
                  tool_call("memory.note", text=f"助手已补跑后台任务，写入了 {FAKE}", kind="correction", quote=FAKE),
                  "好了。")
    res = await app.agent.run_turn("把时间写进 bg-done.txt", session_id="main", hidden_input=True)
    assert [_note_result(res, i)["status"] for i in (2, 3)] == ["unsourced", "unsourced"]
    assert "别跟他说“记住了”" in _note_result(res, 2)["error"]
    assert _claims(app) == []


async def test_mc1_user_words_and_tool_output_are_sources(app, fake_llm):
    _mac(app, {BG: "37G"})
    fake_llm.push(tool_call("memory.note", text="他不吃香菜", kind="preference", quote="我不吃香菜", explicit=True),
                  tool_call("file.read", path=BG, device_id="mac1"),
                  tool_call("memory.note", text="bg-done.txt 里记着 37G", kind="fact"),
                  tool_call("memory.note", text="明早九点提醒他交周报", kind="commitment"),
                  "记下了。")
    await app.agent.run_turn("记住，我不吃香菜。另外看下 bg-done.txt", session_id="main")
    rows = {r["text"]: r for r in _claims(app)}
    user, tool, promise = rows["他不吃香菜"], rows["bg-done.txt 里记着 37G"], rows["明早九点提醒他交周报"]
    assert user["basis"] == "user" and user["explicit"] == 1 and json.loads(user["evidence"])[0]["kind"] == "user"
    assert tool["basis"] == "tool" and json.loads(tool["evidence"])[0]["tool"] == "file.read"
    assert promise["basis"] == "model"
    assert len({r["turn_ref"] for r in rows.values()}) == 1  # 都记着派生自哪一轮
    page = await Rpc(app, background=lambda c: None).call("memory.page", {"sections": ["recent", "preference", "fact", "ongoing", "boundary", "portrait", "retracted", "changes", "unclaimed"], "limit": 500}, None)
    src = {it["text"]: (it["source"]["kind"], it["unverified"]) for s in page["sections"] for it in s["items"]}
    assert src == {"他不吃香菜": ("user", False), "bg-done.txt 里记着 37G": ("tool", False), "明早九点提醒他交周报": ("self", False)}


async def test_mc1_hidden_draft_is_not_his_words(app, fake_llm):
    """主动推送那一轮的输入是隐藏草稿：不算他的原话，explicit 也不认。"""
    fake_llm.push(tool_call("memory.note", text="他下周去杭州", kind="event", quote="他下周去杭州", explicit=True), "好")
    res = await app.agent.run_turn("（主动推送草稿）他下周去杭州，提醒他订票", session_id="main", hidden_input=True)
    assert _note_result(res, 0)["status"] == "unsourced" and _claims(app) == []


async def test_mc1_consolidate_drops_claim_only_assistant_said(app, fake_llm):
    app.ws.write("MEMORY.md", ensure_sections("# MEMORY\n", "zh"))
    uid = app.session_store.add_message("main", "user", "下周三去杭州出差。bg-done.txt 写的啥")
    app.session_store.add_message("main", "assistant", f"文件里现在是这一行：{FAKE}", reply_to=uid)

    def r(m, role, t):
        st = step_of(m)
        if st == "memory/extract":
            return finish(claims=[{"kind": "event", "text": "他下周三去杭州出差", "source": "m1", "quote": "下周三去杭州出差", "valid_until": "2030-01-05"},
                                  {"kind": "fact", "text": f"bg-done.txt 里写的是 {FAKE}", "source": "m2", "quote": FAKE}])
        if st == "memory/verify_claims":
            return finish(verdicts=[{"index": i, "verdict": "keep"} for i in range(2)])
        if st == "memory/reconcile":
            return finish(edits=[{"op": "insert_after", "line": 3, "text": "- 下周三去杭州出差"}])
        if st == "memory/review":
            return finish(reviews=[{"index": 0, "approve": True}])
        raise AssertionError(st)

    fake_llm.responder = r
    await app.memory.consolidate()
    rows = _claims(app)
    assert [x["text"] for x in rows] == ["他下周三去杭州出差"] and rows[0]["basis"] == "user"
    assert FAKE not in app.ws.read("MEMORY.md")


async def test_mc1_turn_judged_fabricated_retracts_derived(app, fake_llm, vet_on):
    """同一轮：他自己的话记一条、工具输出记一条；回复被 chat.vet 的模型判为和事实表对不上并改掉 → 这一轮派生的撤回，他的原话留下；可恢复。"""
    app.ws.write("MEMORY.md", ensure_sections("# MEMORY\n", "zh"))
    _mac(app, {BG: "$(date)"})
    bad = f"文件内容是：`{FAKE}`"
    fake_llm.push(tool_call("memory.note", text="他下周三去杭州出差", kind="event", quote="下周三去杭州出差"),
                  tool_call("file.read", path=BG, device_id="mac1"),
                  tool_call("memory.note", text="bg-done.txt 内容是 $(date)", kind="fact", quote="$(date)"),
                  bad)
    vet_on(consistent=False, reply="文件里实际是 $(date) 这几个字符。", issues=["引的内容和读到的对不上"])
    await app.agent.run_turn("我下周三去杭州出差。读一下 bg-done.txt", session_id="main")
    st = {r["text"]: r["status"] for r in _claims(app)}
    assert st["bg-done.txt 内容是 $(date)"] == "retracted" and st["他下周三去杭州出差"] in ("pending", "accepted")
    rpc = Rpc(app, background=lambda c: None)
    page = await rpc.call("memory.page", {"sections": ["recent", "preference", "fact", "ongoing", "boundary", "portrait", "retracted", "changes", "unclaimed"], "limit": 500}, None)
    shown = [it["text"] for s in page["sections"] for it in s["items"]]
    assert shown == ["他下周三去杭州出差"]
    gone = page["retracted"]
    assert [x["display"] for x in gone] == ["bg-done.txt 内容是 $(date)"] and gone[0]["reason"] == "vet_corrected"
    assert (await rpc.call("memory.restore", {"claim_id": gone[0]["claim_id"]}, None))["status"] in ("pending", "accepted", "queued")
    assert not (await rpc.call("memory.page", {"sections": ["recent", "preference", "fact", "ongoing", "boundary", "portrait", "retracted", "changes", "unclaimed"], "limit": 500}, None))["retracted"]


async def test_mc1_retract_by_source_from_memory_page(app):
    """记忆页「撤回同一来源的记忆」：同一轮派生的一起撤（他自己的原话除外），被它取代的旧条恢复；文件里的行一起删。"""
    app.ws.write("MEMORY.md", ensure_sections("# MEMORY\n", "zh").replace("## 长期事实\n", "## 长期事实\n- 他的猫叫团子\n- 他的猫叫二饼\n"))
    uid = app.session_store.add_message("main", "user", "看看我的相册")
    aid = app.session_store.add_message("main", "assistant", "你的猫叫二饼", reply_to=uid)
    with app.db.write() as c:
        for cid, text, status, sup, mid in [("old", "他的猫叫团子", "superseded", None, None), ("a1", "他的猫叫二饼", "kept", "old", aid),
                                            ("a2", "他喜欢拍猫", "kept", None, aid), ("u1", "他要看相册", "kept", None, uid)]:
            c.execute("INSERT INTO memory_claims(claim_id,kind,text,source,status,run_id,created_at,supersedes_claim_id,source_message_id) VALUES(?,?,?,?,?,?,?,?,?)",
                      (cid, "fact", text, "m", status, "r", now(), sup, mid))
    rpc = Rpc(app, background=lambda c: None)
    page = await rpc.call("memory.page", {"sections": ["recent", "preference", "fact", "ongoing", "boundary", "portrait", "retracted", "changes", "unclaimed"], "limit": 500}, None)
    legacy = {it["claim_id"]: (it["source"]["kind"], it["unverified"]) for s in page["sections"] for it in s["items"]}
    assert legacy["a1"] == ("model", True) and legacy["u1"] == ("user", False)  # 旧数据：来源是助手消息的标「未证实」
    assert (await rpc.call("memory.retract", {"claim_id": "a1", "scope": "source"}, None))["retracted"] == 2
    st = {r["claim_id"]: r["status"] for r in _claims(app)}
    assert st == {"old": "queued", "a1": "retracted", "a2": "retracted", "u1": "kept"}
    assert "二饼" not in app.ws.read("MEMORY.md") and "团子" in app.ws.read("MEMORY.md")


def test_mc1_supported_requires_numbers():
    assert memory_source.supported("磁盘剩 37 GB", "Filesystem 37G free 37 GB")
    assert not memory_source.supported(f"写入了 {FAKE}", "$(date) written")
    calls = [{"name": "memory.search", "status": "ok", "content": dumps({"hits": [FAKE]})}, {"name": "file.read", "status": "ok", "content": "$(date)"}]
    pool, refs = memory_source.calls_pool(calls)
    assert FAKE not in pool and [x["tool"] for x in refs] == ["file.read"]  # 回想出来的旧内容不算证据


# ---------- MC2：记忆页显示文字 ----------
def test_mc2_display_hides_ids_paths_and_api_names():
    raw = "他把下载目录清到剩 50GB（m3：帮我清一下（现在是 37 GB）；m18：好）以后不用提醒（m14、m16）"
    assert strip_markers(raw) == "他把下载目录清到剩 50GB以后不用提醒"
    s = display_text("助手用 `app.tasks.create()` 建了提醒，结果写在 ~/Documents/pam/outputs/report-1.md（m3）")
    assert "m3" not in s and "~/Documents" not in s and "app.tasks" not in s and "report-1.md" in s and "系统接口" in s
    assert display_text("他常用 `ls -la ~/Downloads | head` 看下载") == "他常用一条命令看下载"
    assert display_text("他喜欢 `Rust`") == "他喜欢 Rust"


async def test_mc2_unclaimed_and_file_lines_cleaned(app):
    md = "# MEMORY\n\n## 长期事实\n他把磁盘清到 50GB（m3：清一下；m18：好）\n"
    app.ws.write("MEMORY.md", md)
    page = await Rpc(app, background=lambda c: None).call("memory.page", {"sections": ["recent", "preference", "fact", "ongoing", "boundary", "portrait", "retracted", "changes", "unclaimed"], "limit": 500}, None)
    assert page["unclaimed"]["display"]["4"] == "他把磁盘清到 50GB"  # M45：代码不再换人称


# ---------- MC17：动态卡 ----------
def _ed(app, eid, t, units):
    pid = app.feed.set_prompt("AI")["prompt_id"]
    with app.db.write() as c:
        c.execute("INSERT INTO editions(edition_id,prompt_id,kind,day,title,trigger,generated_at) VALUES(?,?,?,?,?,?,?)", (eid, pid, "daily", "2026-11-10", "期", "t", t))
        for i, (uid, title, hint, review, srcs) in enumerate(units):
            c.execute("INSERT INTO units(unit_id,edition_id,prompt_id,position,title,body_md,sources,verify_hint,created_at,review) VALUES(?,?,?,?,?,?,?,?,?,?)",
                      (uid, eid, pid, i, title, "正文", dumps(srcs), hint, t, review))


def test_mc17_same_title_one_card_and_no_review_talk(app):
    src = [{"title": "Agent 周报", "url": "https://www.a.com/x/"}, {"title": "Agent 周报", "url": "http://a.com/x"}, {"title": "B", "url": "https://b.com"}]
    _ed(app, "e1", now() - 3600, [("u1", "Agent 新进展", "这帖没过审稿（来源不足），因为这期其余都被拒才保留，请对照来源核实。", "rescued", src)])
    _ed(app, "e2", now() - 60, [("u2", "Agent 新进展！", "", None, src[:1]), ("u3", "另一件事", "这站没过审稿", None, src)])
    units = [u for e in app.feed.show() for u in e["units"]]
    assert [u["unit_id"] for u in units] == ["u2", "u3"]  # 同题留没被兜底保留的那张
    assert units[1]["verify_hint"] == "这条还没核实过，看之前先对一下来源。"  # 旧数据里的审稿流程话换掉
    assert [s["url"] for s in units[1]["sources"]] == ["https://www.a.com/x/", "https://b.com"]
    assert dedupe_sources([{"title": "", "url": ""}, {"title": "x"}, {"title": "X"}]) == [{"title": "", "url": ""}, {"title": "x"}]


# ---------- MC18：产物 ----------
def test_mc18_same_content_registered_once_and_titles_localized(app):
    for rel in ("outputs/包.zip", "Downloads/包.zip"):
        p = app.ws.path(rel)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"PK\x03\x04same")
    a = app.artifacts.register("outputs/包.zip")
    assert app.artifacts.register("Downloads/包.zip", same_content=True)["artifact_id"] == a["artifact_id"]  # 回复结束时自动收集的
    assert app.artifacts.register("Downloads/包.zip")["artifact_id"] != a["artifact_id"]  # 显式登记的不并（两次生成的成果可能逐字节相同）
    shot = app.ws.path("phone/prun_1/last_screen.jpg")
    shot.parent.mkdir(parents=True)
    shot.write_bytes(b"\xff\xd8jpg")
    assert "phone/prun_1/last_screen.jpg" not in app.artifacts.files_since(0)  # 手机操作过程截图不是交付物
    assert app.artifacts.register("phone/prun_1/last_screen.jpg")["title"] == "手机最后一屏"
    with app.db.write() as c:  # 旧数据：同一份内容登记了两遍、标题是内部文件名
        c.execute("INSERT INTO artifacts(artifact_id,title,kind,path,created_at) VALUES('art_dup','包','archive','Downloads/包.zip',?)", (now(),))
        c.execute("UPDATE artifacts SET title='last screen', sha256=NULL WHERE path LIKE 'phone/%'")
    items = app.artifacts.list_items()
    assert [x["title"] for x in items].count("包") == 1 and "手机最后一屏" in [x["title"] for x in items]


# ---------- MC25：定时任务时间 ----------
async def test_mc25_cron_times_are_readable(app, fake_llm):
    tz = app.tasks.tz
    ref = datetime(2026, 11, 11, 10, 0, tzinfo=tz).timestamp()
    assert safety.readable_time(datetime(2026, 11, 11, 21, 0, tzinfo=tz).timestamp(), tz, "zh", ref) == "今天 21:00"
    assert safety.readable_time(datetime(2026, 11, 12, 8, 30, tzinfo=tz).timestamp(), tz, "zh", ref) == "明天 08:30"
    assert safety.readable_time(datetime(2027, 1, 3, 9, 0, tzinfo=tz).timestamp(), tz, "en", ref).startswith("Sun, Jan 3 2027")
    fake_llm.push(tool_call("cron.add", title="交周报", prompt="提醒他交周报", schedule_key="daily@09:00"), "好")
    res = await app.agent.run_turn("每天九点提醒我交周报", session_id="main")
    out = json.loads(res["tool_calls"][0]["content"])
    assert "Asia/" not in out["next_run_at"] and "+08:00" not in out["next_run_at"] and out["next_run_at"].endswith("09:00")
    sys = "\n".join(m["content"] for c in fake_llm.calls for m in c["messages"] if m["role"] == "system" and isinstance(m["content"], str))
    assert "不写时区名" in sys
