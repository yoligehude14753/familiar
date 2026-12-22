# context 的「材料面」（D 冒烟 RUN-WORLD-D-SMOKE 的产品缺陷）：三段真转写 4075 字全在 observation_bodies，模型却只能 ls、
# 装识别组件、curl（都被挡），最后回「录音读不了」。修法是给 context 加两个只读动作：media_list（列已收进来的材料）/
# media_read（读其中一条的正文）。这里测六件事：
#   ① list 列出本批 3 条材料、字数与正文一致；② read 给正文，超上限截断并写明总字数；③ 还没转完的回 pending + done/total；
#   ④ 跨设备 / 跨工作区 / 别的会话的材料不可见（也读不到）；⑤ 灰度关掉 = 这两个动作不在工具表里、也执行不了；
#   ⑥ 工具说明里点到的工具名都在注册表里（照 test_tools_prompts 的写法）。
# 跑：cd core && uv run --frozen python -m pytest tests/test_context_media.py -q
from __future__ import annotations

import json
import re
import time

import pytest

from pam.base import design
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin, ToolContext, action_desc, action_names, bind
from pam.store.db import new_id
from pam.tools import authorize

REC = "android.recordings"


def ctx_of(session_id: str = "main") -> ToolContext:
    return ToolContext(session_id, audience="chat", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)


async def call(app, a: dict, ctx: ToolContext | None = None) -> dict:
    return await app.tools.get("context", a).handler(app, ctx or ctx_of(), a)


def body(name: str, said: str, *, dur: str = "3 分 12 秒", part: tuple[int, int] | None = None) -> str:
    """照 media_text.compose 的形状写一条录音观察正文（头一行说明 + 说的话），字数就是正文长度。"""
    bits = [f"录音「{name}」，录于 2026-12-15 13:02，时长 {dur}"]
    if part:
        bits.append(f"第 {part[0]}/{part[1]} 段")
    return "，".join(bits) + "。\n说的话：" + said


def source_of(app, src: str = REC) -> None:
    if not app.ingest.get_source(src):
        app.ingest.register_source(src, platform="android", origin_kind="device")


def add_audio(app, text: str, name: str, *, device_id: str | None = None, at: float | None = None,
              src: str = REC, dedup: bool = True) -> str:
    """收一段录音（走产品路径：put_observations → observations + observation_bodies）。返回观察 id。"""
    source_of(app, src)
    item = {"kind": "audio", "text": text, "raw_ref": f"raw:{src}/{name}.pcm", "observed_at": at or time.time()}
    if dedup:
        item["dedup_key"] = f"audio:{src}:{name}"
    assert app.ingest.put_observations(src, [item], device_id=device_id) == 1
    return app.db.one("SELECT id FROM observations WHERE raw_ref=? ORDER BY created_at DESC LIMIT 1", (item["raw_ref"],))["id"]


def add_upload(app, file_id: str, path: str, *, status: str, text: str = "", session_id: str = "main", attach: bool = True) -> None:
    """聊天附件：media_refs(owner=upload) + media_results；attach 时在某条消息的 meta.attachments 里登记它（= 这个会话带过）。"""
    sha = f"sha-{file_id}"
    with app.db.write() as c:
        c.execute("INSERT OR REPLACE INTO media_refs(owner, ref_id, sha256, path, device_id, meta, delivered, created_at)"
                  " VALUES('upload',?,?,?,NULL,'{}',0,?)", (file_id, sha, path, time.time()))
        c.execute("INSERT OR REPLACE INTO media_results(sha256, kind, status, urgent, text, created_at) VALUES(?,'audio',?,0,?,?)",
                  (sha, status, text, time.time()))
        if attach:
            c.execute("INSERT INTO messages(message_id, session_id, role, content, meta, created_at) VALUES(?,?,?,?,?,?)",
                      (new_id("msg"), session_id, "user", "给你一段音频", json.dumps({"attachments": [{"file_id": file_id}]}), time.time()))


def add_parts(app, key: str, *, device_id: str, done: int, total: int) -> None:
    """登记一份原件和它的 total 段（前 done 段 done，其余 queued）。第 done+1 段带一处 queued 的引用，用来当「还在转」。"""
    now = time.time()
    with app.db.write() as c:
        c.execute("INSERT OR REPLACE INTO media_origins(origin_key, source, device_id, total_ms, parts_total, created_at, updated_at)"
                  " VALUES(?,?,?,?,?,?,?)", (key, REC, device_id, total * 60_000, total, now, now))
        for no in range(1, total + 1):
            sha = f"{key}#{no}"
            state = "done" if no <= done else "queued"
            c.execute("INSERT OR REPLACE INTO media_parts(origin_key, part_no, start_ms, end_ms, bytes, sha256, status, created_at)"
                      " VALUES(?,?,?,?,?,?,?,?)", (key, no, (no - 1) * 60_000, no * 60_000, 60_000 * 32, sha, state, now))
            if no == done + 1:  # 下一段还没转完：media_refs + media_results 都还在排
                path = f"raw:{REC}/a1481.p{no:04d}.pcm"
                c.execute("INSERT OR REPLACE INTO media_refs(owner, ref_id, sha256, path, device_id, meta, delivered, created_at)"
                          " VALUES('device',?,?,?,?,'{}',0,?)", (path, sha, path, device_id, now))
                c.execute("INSERT OR REPLACE INTO media_results(sha256, kind, status, urgent, created_at) VALUES(?,'audio','queued',0,?)", (sha, now))


# ---------- ① list ----------
async def test_list_shows_this_batch_of_three_with_char_counts(app):
    """D 那批：三段真转写，list 要把三条都列出来，字数之和等于正文之和（4075 字那三段的形状）。"""
    texts = [body(f"a1481-{i}", "说" * (900 + 100 * i), part=(i, 3)) for i in (1, 2, 3)]
    ids = [add_audio(app, t, f"a1481-{i}", device_id="phone-1") for i, t in zip((1, 2, 3), texts)]
    r = await call(app, {"action": "media_list"})
    assert r["category"] == "media" and r["count"] == 3
    assert {x["key"] for x in r["items"]} == {f"obs:{i}" for i in ids}
    assert sum(x["chars"] for x in r["items"]) == sum(len(t) for t in texts)
    assert all(x["status"] == "done" and x["device"] == "phone-1" and x["source"] == REC for x in r["items"])
    assert all(x["duration"] == "3 分 12 秒" and x["name"].startswith("a1481-") for x in r["items"])
    assert all(x["at"] for x in r["items"])


async def test_list_respects_limit_source_and_window(app):
    for i, src in enumerate((REC, "android.videos")):
        add_audio(app, body(f"v{i}", "嗯" * 20), f"v{i}", src=src, at=time.time() - 600 - i * 60)
    r = await call(app, {"action": "media_list", "limit": 1})
    assert r["count"] == 1  # 只要一条
    r = await call(app, {"action": "media_list", "source": "videos"})
    assert r["count"] == 1 and r["items"][0]["source"] == "android.videos"
    r = await call(app, {"action": "media_list", "since_hours": 0.1})
    assert r["count"] == 0  # 时间窗之外的一条也不给


# ---------- ② read ----------
async def test_read_returns_the_transcript_and_says_how_much_it_truncated(app):
    text = body("会议 12-15", "下周把结算页的地址校验接上。" * 30)
    oid = add_audio(app, text, "meeting", device_id="phone-1")
    r = await call(app, {"action": "media_read", "key": f"obs:{oid}"})
    assert r["found"] and r["text"] == text and r["chars"] == len(text) and r["truncated"] is False
    assert "下周把结算页的地址校验接上" in r["text"] and r["name"] == "meeting"

    r = await call(app, {"action": "media_read", "key": str(oid), "max_chars": 300})
    assert r["truncated"] is True and r["text"] == text[:300] and r["chars"] == len(text)
    assert f"已截断：共 {len(text)} 字，只给前 300 字" in r["note"]

    miss = await call(app, {"action": "media_read", "key": "obs:nope"})
    assert miss["found"] is False and "context.media_list" in miss["note"]


# ---------- ③ pending ----------
async def test_pending_material_reports_done_over_total(app):
    """还在转：list 一条 status=pending，read 回 done/total（1/3），不假装读到了正文。"""
    add_parts(app, f"{REC}/phone-1/a1481#1", device_id="phone-1", done=1, total=3)
    r = await call(app, {"action": "media_list", "since_hours": 24})
    item = next(x for x in r["items"] if x["status"] == "pending")
    assert item["done"] == 1 and item["total"] == 3 and item["key"].startswith("origin:") and item["chars"] == 0

    got = await call(app, {"action": "media_read", "key": item["key"]})
    assert got["found"] and got["status"] == "pending" and got["done"] == 1 and got["total"] == 3
    assert got["text"] == "" and "3 段里好了 1 段" in got["note"]


# ---------- ④ 跨设备 / 跨工作区 / 别的会话 ----------
async def test_other_device_and_other_workspace_materials_are_invisible(app):
    a = add_audio(app, body("a1481", "[[A机]] 明天的会改到三点"), "a1481", device_id="phone-a", dedup=False)
    b = add_audio(app, body("a1481", "[[B机]] 别的内容"), "a1481", device_id="phone-b", dedup=False)
    r = await call(app, {"action": "media_list", "device": "phone-a"})
    assert [x["key"] for x in r["items"]] == [f"obs:{a}"] and "B机" not in json.dumps(r, ensure_ascii=False)

    # 拿另一台的 key 也读不出来
    assert (await call(app, {"action": "media_read", "key": f"obs:{b}", "device": "phone-a"}))["found"] is False
    assert (await call(app, {"action": "media_read", "key": f"obs:{a}", "device": "phone-b"}))["found"] is False

    # 工作区：越出工作区的路径不算本工作区的材料
    add_upload(app, "file-out", "../../etc/passwd", status="done", text="外部文件")
    r = await call(app, {"action": "media_list", "since_hours": 24})
    assert not [x for x in r["items"] if "passwd" in x["name"]]

    # 会话：本会话带过的附件算材料，别的会话看不到
    add_upload(app, "file-in", "uploads/a.m4a", status="done", text="录音「a」，说的话：本会话的附件")
    mine = await call(app, {"action": "media_list", "since_hours": 24})
    assert [x for x in mine["items"] if x["name"] == "a"]
    other = await call(app, {"action": "media_list", "since_hours": 24}, ctx_of("side"))
    assert not [x for x in other["items"] if x["name"] == "a"]


# ---------- ⑤ 灰度 ----------
@pytest.fixture
def off(tmp_path):
    saved = dict(design._state)
    d = tmp_path / "design"
    (d / "policies").mkdir(parents=True)
    (d / "policies" / "context.toml").write_text("media_face = false\n")
    design.configure(d)
    yield d
    design._state.update(saved)


def test_media_face_is_on_by_default(app):
    reg = app.tools
    acts = reg.actions_for(reg.get("context"), "chat", 0, app, ctx_of())
    assert {"media_list", "media_read"} <= set(acts)


def test_gray_switch_off_means_the_actions_do_not_exist(app, off):
    reg, t = app.tools, app.tools.get("context")
    acts = reg.actions_for(t, "chat", 0, app, ctx_of())
    assert "notifications" in acts and not ({"media_list", "media_read"} & set(acts))
    enum = next(s for s in reg.openai_schemas(audience="chat", app=app, ctx=ctx_of())
                if s["function"]["name"] == "context")["function"]["parameters"]["properties"]["action"]["enum"]
    assert "media_list" not in enum and "media_read" not in enum and "notifications" in enum
    for name in ("context.media_list", "context.media_read"):
        assert authorize(app, ctx_of(), bind(t, name.split(".")[1]), name)  # 关着 = 执行不了


# ---------- ⑥ 说明里点到的工具名都在注册表 ----------
def test_description_names_only_registered_tools(app):
    """工具说明教模型「先 context.media_list 再 context.media_read」——点到的每个名字都必须真的注册了（照 test_tools_prompts 的写法）。"""
    t = app.tools.get("context")
    d = action_desc(t, action_names(t))
    named = set(re.findall(r"\b[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*\b", d))
    assert {"context.media_list", "context.media_read"} <= named
    for name in named:
        tool, act = app.tools.resolve(name)
        assert tool is not None, name
        assert not act or act in (tool.actions or {}), name
    # 注册表里也确实有这两个动作（聊天受众看得到）
    assert {"context.media_list", "context.media_read"} <= app.tools.display_names("chat")
    # 什么时候用、不要做什么，都要写在说明里（D 那轮模型去 ls、装 whisper，就是没这句话）
    assert "先调这个列出材料" in d and "context.media_read" in d
    for bad in ("ls", "file.read", "exec", "whisper", "ffmpeg"):
        assert bad in d


# ---------- ⑦ D 那个回合该怎么走：先 list 再 read，不等沙箱 ----------
async def test_d_turn_walks_list_then_read(app, fake_llm):
    """D 冒烟里模型去 ls 目录、装识别组件、curl（都被挡）。有这两个动作时同一轮应该只走 list → read → 直接回答。"""
    from conftest import tool_call

    text = body("a1481", "下周把结算页的地址校验接上，周三前给结论。")
    oid = add_audio(app, text, "a1481", device_id="phone-1")
    fake_llm.push(tool_call("context", action="media_list"), tool_call("context", action="media_read", key=f"obs:{oid}"),
                 "你那段录音里说的是：下周把结算页的地址校验接上，周三前给结论。")
    r = await app.agent.run_turn("我那段录音说了什么", session_id="main")
    assert [c["name"] for c in r["tool_calls"]] == ["context.media_list", "context.media_read"]
    assert [c["status"] for c in r["tool_calls"]] == ["ok", "ok"]
    listed = json.loads(r["tool_calls"][0]["content"])
    assert listed["count"] == 1 and listed["items"][0]["key"] == f"obs:{oid}" and listed["items"][0]["chars"] == len(text)
    assert "周三前给结论" in r["tool_calls"][1]["content"]
    assert "周三前给结论" in r["text"]


# ---------- ⑧ 主聊天回合的动作表里必须看得到（D 那轮的回归防护）----------
async def test_main_chat_turn_schema_exposes_the_media_actions(app, fake_llm):
    """D 冒烟第 6 次请求里 context 的 enum 只有 notifications/agent_sessions/explain_run（fetch 只给 subagent/worker/delivery）。
    材料面不能跟 fetch 共用受众：主聊天回合真实发给模型的动作表里必须有 media_list / media_read。"""
    from conftest import schema_names

    add_audio(app, body("a1481", "周三前给结论。"), "a1481", device_id="phone-1")
    fake_llm.push("好")
    await app.agent.run_turn("我那段录音说了什么", session_id="main")
    enums = [f.get("parameters", {}).get("properties", {}).get("action", {}).get("enum") for f in
             (t.get("function", {}) for c in fake_llm.calls for t in (c.get("tools") or [])) if f.get("name") == "context"]
    assert enums, "主聊天回合的请求里没有 context 工具"
    enum = enums[0]
    assert "media_list" in enum and "media_read" in enum
    assert "notifications" in enum and "fetch" not in enum  # fetch 仍然只给子 agent / 后台（现状，不动）
    assert {"context.media_list", "context.media_read"} <= schema_names(
        [t for c in fake_llm.calls for t in (c.get("tools") or [])])
