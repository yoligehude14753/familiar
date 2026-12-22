# T4 相册素材链路（G4）：相册新增 → observation（进相册时间算新）→ material 触发（相册类别算强信号、背景退回最近 claim、成品规则）
# → judge done → 工作单走动手做（_act：后台 worker 回合，挑成片交付）→ 主聊天出口卡（proactive_card，做完的）；
# phone.photos 的 upload_status 补工作区路径、save 存回手机；
# 主动产出卡背后的产物进模型上下文（回复卡片时接着做第二版）；工作区版本库不收附件和视频。假模型、假节点。
from __future__ import annotations

from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import json
import time
from pathlib import Path

import pytest
from conftest import internal_events, step_of
from test_proactive_pipeline import _companion_defaults, _restore_design_state, policy  # noqa: F401
from test_proactive_triggers import BASE, claim, obs, worth_responder
from test_proactive_work import local_clock

from pam.tools import phone as mt
from pam.initiative import proactive_work as pw
from pam.ingest.android import parse_time, render
from pam.chat.presentations import card_refs, token
from pam.base.tool_api import ToolContext

VIDEOS = [(f"30{i:02d}", f"VID_20261110_1{i:01d}1300.mp4") for i in range(3)]


@pytest.fixture(autouse=True)
def _setup(app, monkeypatch):
    policy(app, BASE)
    monkeypatch.setattr(pw.ProactiveWork, "foreground", lambda self: False)
    local_clock(monkeypatch, 15)


def photo_obs(app, created: float | None = None) -> None:
    t = created or time.time()
    for pid, name in VIDEOS:
        obs(app, f"o_{pid}", "android.photos", "photo", f"相册新增视频：{name}，拍摄于 2026-11-10T11:13:00+08:00，时长 0 分 22 秒，地点 18.2156, 109.5134",
            observed_at=t, created_at=t, raw_ref=f"row:android.photos:{pid}")


# ---------- 采集：进相册时间 ----------
def test_photo_observed_at_is_added_time_not_taken_time():
    item = {"photo_id": "3001", "media": "video", "name": "VID_1.mp4", "taken_at": "2026-11-10T11:13:00+08:00", "added_at": "2026-11-10T15:03:00+08:00",
            "duration_ms": 22055, "location": {"latitude": 18.2156, "longitude": 109.5134}}
    ob = render("photos", item)
    assert ob["observed_at"] == parse_time("2026-11-10T15:03:00+08:00")
    assert "拍摄于 2026-11-10T11:13:00+08:00" in ob["text"] and ob["raw_ref"] == "row:android.photos:3001"
    old = render("photos", {k: v for k, v in item.items() if k != "added_at"})  # 旧端：没有 added_at 照旧用拍摄时间
    assert old["observed_at"] == parse_time("2026-11-10T11:13:00+08:00")


# ---------- 触发：相册算材料、背景退回最近 claim、成品规则 ----------
async def test_photo_batch_is_strong_media_signal_and_judge_sees_recent_claims(app, fake_llm):
    claim(app, "clm_sea", "他周末常去海边")
    photo_obs(app)
    seen: dict = {}
    fake_llm.responder = worth_responder(seen=seen)
    app.proactive._executor = None
    r = await app.proactive.tick()
    assert r["collected"] == 1 and r["results"][0]["outcome"] == "enqueued" and r["results"][0]["exit"] == "done", r
    t = app.db.one("SELECT * FROM proactive_triggers")
    assert t["origin"] == "ingest:android.photos" and len(json.loads(t["refs"])) == 3
    task = seen["worth"][0]
    assert "[clm_sea]" in task  # 文件名、坐标字面命中不了画像：候选退回最近的有效 claim
    assert "手机相册刚进来" in task and "inspiration_m_beat_cut" not in task and "skill_search" in task and "看不出他会想要的就不出声" in task
    w = app.proactive.get_work(r["results"][0]["work_id"])
    # 相册一批：done 照常承诺（素材在他手里、做成草稿不外发），这一类单算 media
    assert w["commitment"] == "normal" and w["brief"]["exit"] == "done" and w["brief"]["signal"] == "media"


async def test_non_media_material_without_matching_claim_is_still_judged(app, fake_llm):
    """不再要求先有相关 claim：普通文件照样交给 judge，背景写「（无）」；做到哪一步由它定，代码不按来源压。"""
    claim(app, "clm_sea", "他周末常去海边")
    obs(app, "o_f1", "mac.fs", "file.meta", "~/Documents/季度报表.xlsx")
    seen: dict = {}
    fake_llm.responder = worth_responder(seen=seen)
    app.proactive._executor = None
    r = await app.proactive.tick()
    task = seen["worth"][0]
    assert "[clm_sea]" not in task and "信号强度" not in task and "手机相册刚进来" not in task
    assert r["results"][0]["outcome"] == "enqueued" and r["results"][0]["commitment"] == "normal" and r["results"][0]["claim_ids"] == []


# ---------- 执行：动手做 ----------
def fake_turn(app, calls: list, text: str = "剪了一条 30 秒的海边火舞短片，用了 3 段素材，已存进手机相册 Movies/Familiar。", files=True):
    async def run_turn(prompt, *, session_id=None, origin="chat", role="chat", **kw):
        calls.append({"prompt": prompt, "session_id": session_id, "origin": origin, "role": role,
                      "kind": app.db.one("SELECT kind FROM sessions WHERE session_id=?", (session_id,))["kind"]})
        if files:
            d = app.ws.path("outputs/海边火舞")
            d.mkdir(parents=True, exist_ok=True)
            (d / "timeline.json").write_text('{"clips": 3}')
            app.artifacts.register("outputs/海边火舞/timeline.json", session_id=session_id)
            (d / "海边火舞.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64)
            app.artifacts.register("outputs/海边火舞/海边火舞.mp4", session_id=session_id)
        return {"status": "done", "text": text}
    return run_turn


async def test_media_work_is_done_by_a_worker_turn_and_delivers_the_video(app, fake_llm, monkeypatch):
    app.proactive_work.attach()
    claim(app, "clm_sea", "他周末常去海边")
    photo_obs(app)
    calls: list = []
    monkeypatch.setattr(app.agent, "run_turn", fake_turn(app, calls))
    fake_llm.responder = worth_responder()
    res = await app.proactive.tick()
    wid = res["results"][0]["work_id"]
    await app.proactive_work.wait_idle()
    w = app.proactive.get_work(wid)
    assert w["status"] == "succeeded", w["error"]
    assert "proactive_work/research" not in [step_of(c["messages"]) for c in fake_llm.calls]  # 不走只读研究 + 文档
    assert len(calls) == 1 and calls[0]["kind"] == "task" and calls[0]["origin"] == "proactive_work"  # 主动产出用自己的来源（bg-auth T-043）
    p = calls[0]["prompt"]
    assert all(f"photo_id={pid}" in p for pid, _ in VIDEOS) and "skill_search" in p and 'phone__photos{action: "save"' in p and "不发布" in p
    run = app.proactive_work.get(wid)
    art = app.db.one("SELECT * FROM artifacts WHERE artifact_id=?", (run["artifact_id"],))
    assert art["path"] == "outputs/海边火舞/海边火舞.mp4"  # worker 没标成品 = 这一轮最新登记的（不再按文件类型「视频优先」）
    assert json.loads(art["meta"])["source_context"]["trigger"]["origin"] == "ingest:android.photos"
    done = internal_events(app, pw.PROACTIVE_WORK_DONE)
    assert done and done[0]["artifact_id"] == art["artifact_id"] and done[0]["format"] == "mp4"
    # 做完的出口：主聊天一张 proactive_card，条目带成片（打开）；不再发旧的 proactive_work 卡
    it = app.db.one("SELECT * FROM proactive_exits WHERE artifact_id=?", (art["artifact_id"],))
    assert it and it["exit"] == "done" and it["button_action"] == "open" and it["work_id"] == wid and it["kind"] == "media"
    assert it["presentation_id"] and it["held_reason"] is None
    pres = app.presentations.get(it["presentation_id"])
    assert pres["kind"] == "proactive_card" and pres["data"]["items"][0]["file"]["path"] == art["path"]
    meta = json.loads(app.db.one("SELECT meta FROM messages WHERE message_id=?", (it["message_id"],))["meta"])
    assert meta["source"] == "proactive" and meta["category"] == "proactive_card" and meta["item_ids"] == [it["item_id"]]
    assert app.proactive.get_work(wid)["message_id"] == it["message_id"]
    assert not app.db.one("SELECT 1 AS x FROM presentations WHERE kind='proactive_work'")


@pytest.mark.parametrize("text,status,err", [("不值得做：素材都是黑屏", "cancelled", "黑屏"), ("剪好了", "failed", "没做出文件")])
async def test_media_work_not_worth_or_no_file(app, fake_llm, monkeypatch, text, status, err):
    app.proactive_work.attach()
    claim(app, "clm_sea", "他周末常去海边")
    photo_obs(app)
    monkeypatch.setattr(app.agent, "run_turn", fake_turn(app, [], text=text, files=False))
    fake_llm.responder = worth_responder()
    wid = (await app.proactive.tick())["results"][0]["work_id"]
    await app.proactive_work.wait_idle()
    run = app.proactive_work.get(wid)
    assert run["status"] == status and err in (run["error"] or ""), run


# ---------- phone.photos：upload_status 补路径、save 存回手机 ----------
class Nodes:
    def __init__(self, result=None):
        self.calls, self.result = [], result or {"ok": True}

    def list(self):
        cmds = ["photos.upload", "photos.upload_status", "photos.save", "photos.save_status"]
        return [{"node_id": "phone-1", "platform": "android", "online": True, "commands": [{"name": c} for c in cmds]}]

    async def invoke(self, node_id, command, params):
        self.calls.append((command, params))
        return self.result


async def test_upload_status_adds_workspace_path(app, monkeypatch):
    with app.db.write() as c:
        c.execute("INSERT INTO uploads(file_id,session_id,name,mime,size,path,created_at) VALUES(?,?,?,?,?,?,?)",
                  ("upl_v1", None, "VID_1.mp4", "video/mp4", 181450190, "uploads/2026-11-10/upl_v1-VID_1.mp4", time.time()))
    st = {"status": "done", "files": [{"photo_id": "3001", "file_id": "upl_v1", "name": "VID_1.mp4"}, {"photo_id": "3002", "file_id": "upl_gone"}]}
    for res, inner in (({"ok": True, "result": st}, lambda r: r["result"]), (st, lambda r: r)):  # 真节点包一层 {ok, result}
        nodes = Nodes(res)
        monkeypatch.setattr(app, "nodes", nodes)
        r = await mt._photos(app, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "upload_status", "upload_id": "pu_1"})
        files = inner(r)["files"]
        assert files[0]["path"] == "uploads/2026-11-10/upl_v1-VID_1.mp4" and files[0]["size"] == 181450190
        assert "path" not in files[1]
        assert nodes.calls == [("photos.upload_status", {"upload_id": "pu_1"})]


async def test_save_sends_artifact_url_to_phone(app, monkeypatch):
    nodes = Nodes({"save_id": "ps_1", "status": "running", "relative_path": "Movies/Familiar/"})
    monkeypatch.setattr(app, "nodes", nodes)
    d = app.ws.path("outputs/海边火舞")
    d.mkdir(parents=True, exist_ok=True)
    (d / "v1.mp4").write_bytes(b"\x00" * 100)
    ctx = ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)
    r = await mt._photos(app, ctx, {"action": "save", "path": "outputs/海边火舞/v1.mp4"})  # 还没登记：先登记成产物
    aid = r["artifact_id"]
    cmd, params = nodes.calls[-1]
    assert cmd == "photos.save" and params == {"url": f"/v1/artifacts/{aid}/file", "name": "v1.mp4", "mime": "video/mp4", "size": 100, "target": "album"}
    r2 = await mt._photos(app, ctx, {"action": "save", "artifact_id": aid})
    assert r2["save_id"] == "ps_1" and nodes.calls[-1][1]["url"] == f"/v1/artifacts/{aid}/file"
    assert "error" in await mt._photos(app, ctx, {"action": "save", "path": "outputs/没有.mp4"})
    assert "error" in await mt._photos(app, ctx, {"action": "save", "artifact_id": "art_000000000000"})
    assert "error" in await mt._photos(app, ctx, {"action": "save"})
    await mt._photos(app, ctx, {"action": "save_status", "save_id": "ps_1"})
    assert nodes.calls[-1] == ("photos.save_status", {"save_id": "ps_1"})


@pytest.mark.parametrize("ids", ['["1008", "1014"]', "1008,1014", "1008 1014", ["1008", "1014"]])
async def test_upload_photo_ids_string_restored_to_list(app, monkeypatch, ids):
    nodes = Nodes({"ok": True, "result": {"upload_id": "pu_1"}})
    monkeypatch.setattr(app, "nodes", nodes)
    await mt._photos(app, ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), {"action": "upload", "photo_ids": ids})
    assert nodes.calls == [("photos.upload", {"photo_ids": ["1008", "1014"]})]


def test_photos_tool_schema_has_save(app):
    t = app.tools.get("phone.photos")
    acts = t.parameters["properties"]["action"]["enum"]
    assert {"save", "save_status"} <= set(acts) and "artifact_id" in t.parameters["properties"]


# ---------- D2：卡片背后的产物进模型上下文 ----------
def _card(app) -> tuple[dict, str]:
    d = app.ws.path("outputs/海边火舞")
    d.mkdir(parents=True, exist_ok=True)
    (d / "v1.mp4").write_bytes(b"\x00" * 10)
    art = app.artifacts.register("outputs/海边火舞/v1.mp4")
    item = {"item_id": "pci_1", "exit": "done", "topic": "海边火舞短片", "seen": "海边火舞短片", "did": "30 秒", "artifact_id": art["artifact_id"], "file": app.artifacts.card(art)}
    p = app.presentations.create("proactive_card", {"day": "2026-11-10", "items": [item]}, app.session_store.main_session_id())
    return art, p["presentation_id"]


def test_card_refs_only_for_proactive_cards(app):
    art, pid = _card(app)
    s = card_refs("proactive_card", app.presentations.get(pid)["data"])
    assert art["artifact_id"] in s and "outputs/海边火舞/v1.mp4" in s  # 主动卡只带产物引用（旧主动结果卡才带标题）
    new = {"items": [{"item_id": "pci_1", "exit": "done", "topic": "海边火舞", "artifact_id": art["artifact_id"], "file": app.artifacts.card(art)}]}
    assert art["artifact_id"] in card_refs("proactive_card", new) and "outputs/海边火舞/v1.mp4" in card_refs("proactive_card", new)
    assert card_refs("file", {"artifact_id": art["artifact_id"]}) == ""
    assert card_refs("proactive_card", {"items": []}) == ""
    assert card_refs("proactive_work", app.presentations.get(pid)["data"]) == ""  # 旧卡种 M61 已删：历史旧卡按普通文本，不带产物引用


def test_history_and_quote_show_card_artifact(app):
    art, pid = _card(app)
    sid = app.session_store.main_session_id()
    mid = app.session_store.post_agent_message(sid, f"给你做了一份「海边火舞短片」。\n\n{token(pid)}", meta={"source": "proactive"})
    rows = app.agent.prompt.decorate(app.session_store.history(sid), "user_chat")
    host = next(r for r in rows if r["message_id"] == mid)
    assert art["artifact_id"] in host["content"] and "outputs/海边火舞/v1.mp4" in host["content"]
    plain = next(r for r in app.session_store.history(sid) if r["message_id"] == mid)
    assert art["artifact_id"] not in plain["content"]  # 只改发给模型的副本
    line = app.reactions.quote_line(pid)
    assert art["artifact_id"] in line and "主动卡" in line


def test_card_text_keeps_dated_file_names():
    from pam.chat import user_text

    s = user_text.clean("成片：montage_20261110.mp4，放在 Movies/Familiar/montage_20261110.mp4，产物 art_3a8168047c39")
    assert "Movies/Familiar/montage_20261110.mp4" in s and s.count("montage_20261110.mp4") == 2
    assert "art_3a8168047c39" not in s


# ---------- 工作区版本库不收附件和视频 ----------
def test_workspace_git_excludes_uploads_and_video(app):
    if not app.ws.has_git():
        pytest.skip("没有 git")
    up = app.ws.path("uploads/2026-11-10")
    up.mkdir(parents=True, exist_ok=True)
    (up / "upl_1-VID.mp4").write_bytes(b"\x00" * 10)
    (up / "upl_2-note.txt").write_text("hi")
    out = app.ws.path("outputs/海边火舞")
    out.mkdir(parents=True, exist_ok=True)
    (out / "v1.mp4").write_bytes(b"\x00" * 10)
    (out / "timeline.json").write_text("{}")
    app.ws.commit("t4").result()
    tracked = app.ws._git("-c", "core.quotePath=false", "ls-files").stdout.splitlines()
    assert "outputs/海边火舞/timeline.json" in tracked
    assert not any(x.startswith("uploads/") or x.endswith(".mp4") for x in tracked)
    app.ws.init()  # 再 init 不重复写
    app.ws.flush()
    ex = (app.ws.git_dir / "info/exclude").read_text().splitlines()
    assert ex.count("/uploads/") == 1


def test_act_prompt_has_no_default_product():
    from pam import prompts

    text = (Path(prompts.__file__).parent / "steps/proactive_work_act.md").read_text()
    assert "剪" not in text and "拼" not in text and "没写就不存" in text


# ---------- 交付哪一份由 worker 标，代码不带「视频优先」的默认成品 ----------
def _register(app, sid, names):
    d = app.ws.path("outputs/x")
    d.mkdir(parents=True, exist_ok=True)
    for n in names:
        (d / n).write_bytes(b"\x00" * 8)
        app.artifacts.register(f"outputs/x/{n}", session_id=sid)
        time.sleep(0.01)


def _sid(app):
    return app.session_store.new_session("task", title="act", context={})


def test_act_output_follows_the_worker_declared_deliverable_not_the_file_type(app):
    sid = _sid(app)
    t0 = time.time()
    _register(app, sid, ["clip.mp4", "plan.md"])
    art = app.proactive_work._act_output(sid, t0, "outputs/x/clip.mp4")
    assert art["path"] == "outputs/x/clip.mp4"
    art = app.proactive_work._act_output(sid, t0, "outputs/x/plan.md")  # 标了文档就交文档，哪怕同轮有视频（旧代码视频优先 → 红）
    assert art["path"] == "outputs/x/plan.md"


def test_act_output_without_declaration_is_the_newest_registered(app):
    sid = _sid(app)
    t0 = time.time()
    _register(app, sid, ["clip.mp4", "notes.md"])
    assert app.proactive_work._act_output(sid, t0)["path"] == "outputs/x/notes.md"  # 旧代码：视频优先 → 红
    assert app.proactive_work._act_output(sid, t0, "不存在的路径.png")["path"] == "outputs/x/notes.md"  # 标错路径：回到最新的


def test_split_deliverable_line_is_not_part_of_the_note():
    note, path = pw.ProactiveWork._split_deliverable("我整理好了，放在 outputs/x。\n成品：outputs/x/plan.md")
    assert note == "我整理好了，放在 outputs/x。" and path == "outputs/x/plan.md"
    assert pw.ProactiveWork._split_deliverable("只有一份") == ("只有一份", "")


async def test_media_trigger_can_deliver_a_model_chosen_document(app, fake_llm):
    """相册输入不强制视频成品：模型选择 Markdown，真实 worker 写出并交付同一份文档。"""
    from conftest import tool_call

    app.proactive_work.attach()
    photo_obs(app)
    judge = worth_responder(lambda task, ids, out: {**out, "deliverable": "整理一份素材索引 Markdown"})
    worker_calls = []

    def respond(messages, role, tools):
        if role != "tasks":
            return judge(messages, role, tools)
        worker_calls.append(messages)
        if len(worker_calls) == 1:
            return tool_call("file.write", path="outputs/album-index.md", content="# 素材索引\n\n三段海边视频，供后续挑选。")
        return "整理了一份素材索引。\n成品：outputs/album-index.md"

    fake_llm.responder = respond
    result = await app.proactive.tick()
    wid = result["results"][0]["work_id"]
    await app.proactive_work.wait_idle()
    work = app.proactive_work.get(wid)
    assert work["status"] == "succeeded", work
    assert len(worker_calls) >= 2
    artifact = app.db.one("SELECT path FROM artifacts WHERE artifact_id=?", (work["artifact_id"],))
    assert artifact == {"path": "outputs/album-index.md"}
    assert internal_events(app, pw.PROACTIVE_WORK_DONE)[-1]["format"] == "md"
    item = app.db.one("SELECT item_id FROM proactive_exits WHERE work_id=?", (wid,))
    assert app.proactive_exits.get(item["item_id"])["file"]["path"] == artifact["path"]
