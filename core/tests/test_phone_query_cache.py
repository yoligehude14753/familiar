# 会话级重复抑制里「动态进度」那一类（CORE-076）：phone.audio 的 list、phone.photos 的 upload_status / save_status。
# 病灶：这三个 action 原来也挂在 query_cache.QUERY_ACTIONS 里当「静态查询」缓存——同一会话第 2 次起不真跑、回上一次的快照 + HINT
# 「这一条本会话已经查过…别重复查」。可后台转写 / 上传 / 保存还在变：用户和模型看到的是「已经转好了 / 还在传」被钉死在旧快照上。
# 口径：动态进度每次都真跑、不许出现 cached / repeat / hint；静态内容查询（phone.photos 的 search / meta_summary、sms / call_log
# 的 search…）与现在逐字节一样，仍然命中缓存。phone.photos 只摘这两个 action，不整条删。
# 跑：cd core && PYTHONPATH=src python -m pytest -q tests/test_phone_query_cache.py
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import pytest

from pam.base.tool_api import ToolContext
from pam.ingest import media_text
from pam.phone import query_cache
from pam.phone import session_state as nav_state
from test_phone_use import FakeNodes, phone  # 同一族用例互相借用是本仓的写法

REC = "android.recordings"  # 手机录音这个源（media_audio.precheck 要它登记过、读开着）


def ctx(sid: str = "main") -> ToolContext:
    return ToolContext(session_id=sid, origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL)


def audio_result(transcribed: bool = False) -> dict:
    """media.list 的回包：一条录音。covered_s / chars 是「已经转出来多少」——后台还在转，所以第二次问会是另一个值
    （item 上的 transcribed 由 Core 按 media_parts 行回填，不走手机回包，这里只认 covered_s / chars）。"""
    item = {"media_id": "101", "name": "会议.m4a", "origin": "a101-1a2b3c4d", "duration_ms": 640_000,
            "size": 20_480_000, "at": 1_700_000_000_000, "mime": "audio/mp4", "is_recording": True,
            "covered_s": 640 if transcribed else 0, "total_s": 640, "chars": 8000 if transcribed else 0}
    return {"ok": True, "result": {"items": [item], "total": 1}}


@pytest.fixture(autouse=True)
def _clean():
    query_cache.reset()
    nav_state.reset()
    yield
    query_cache.reset()
    nav_state.reset()


@pytest.fixture
def on(app):
    app.modules.set("phone", True)
    app.modules.set("ingest", True)  # 录音要 Core 侧的「数据来源」开着，否则 precheck 直接回 source_off，根本走不到缓存这一层
    if app.ingest.get_source(REC) is None:
        app.ingest.register_source(REC, platform="android", origin_kind="device", permission="granted")
    media_text.set_on(app, True)
    return app


def audio(app):
    t = app.tools.get("phone.audio")
    assert t is not None
    return t.handler


def photos(app):
    t = app.tools.get("phone.photos")
    assert t is not None
    return t.handler


def cmds(app):
    return [c[1] for c in app.nodes.calls]  # 假手机记下的是 (node_id, command, params)


# ---------- ① phone.audio list：同一会话两次都真跑 ----------
async def test_audio_list_twice_runs_for_real(on, monkeypatch):
    """同一会话、同一个参数、同一屏，两次 phone.audio list 都要下发到手机：第二次拿到的是**现在**的转写进度。"""
    fake = FakeNodes([phone(cmds=("media.list",))], result=audio_result(transcribed=False))
    monkeypatch.setattr(on, "nodes", fake)
    h = audio(on)
    a = {"action": "list", "max": 20}
    first = await h(on, ctx(), a)
    assert first["ok"] is True and "cached" not in first
    fake.result = audio_result(transcribed=True)  # 手机那头的转写在这两次之间做完了
    second = await h(on, ctx(), a)
    assert "cached" not in second and "hint" not in second and "repeat" not in second
    assert cmds(on) == ["media.list", "media.list"]  # 两次都真下发，第二次不是回上一次的快照
    item = second["result"]["items"][0]
    assert item["covered_s"] == 640 and item["chars"] == 8000  # 第二次拿到的是转完之后的进度
    assert query_cache.stats("main")["keys"] == 0  # 动态进度一条键都没记进缓存


async def test_audio_list_is_not_a_query(on, monkeypatch):
    """判据直接看一眼：phone.audio 整条不在抑制表里（它只有 list 一个 action，而 list 就是动态进度）。"""
    fake = FakeNodes([phone(cmds=("media.list",))], result=audio_result())
    monkeypatch.setattr(on, "nodes", fake)
    assert "phone.audio" not in query_cache.QUERY_ACTIONS
    assert query_cache.is_query("phone.audio", {"action": "list"}) is False
    h = audio(on)
    for _ in range(3):
        out = await h(on, ctx(), {"action": "list"})
        assert "cached" not in out
    assert cmds(on) == ["media.list"] * 3


# ---------- ② phone.photos 的 upload_status / save_status：同样不缓存 ----------
async def test_photos_upload_status_runs_every_time(on, monkeypatch):
    """上传进度在变：第二次要真问手机，不能拿第一次那个 running 当这一会话的答案。"""
    fake = FakeNodes([phone(cmds=("photos.upload_status",))],
                     result={"ok": True, "result": {"upload_id": "up_1", "status": "running", "done": 2, "total": 10}})
    monkeypatch.setattr(on, "nodes", fake)
    h = photos(on)
    a = {"action": "upload_status", "upload_id": "up_1"}
    first = await h(on, ctx(), a)
    assert first["ok"] is True and "cached" not in first
    fake.result = {"ok": True, "result": {"upload_id": "up_1", "status": "done", "done": 10, "total": 10}}
    second = await h(on, ctx(), a)
    assert "cached" not in second and "hint" not in second
    assert cmds(on) == ["photos.upload_status", "photos.upload_status"]
    assert second["result"]["status"] == "done" and second["result"]["done"] == 10


async def test_photos_save_status_runs_every_time(on, monkeypatch):
    """保存回手机也一样：第二次问到的必须是现在的状态（done 之后才有手机上的位置）。"""
    fake = FakeNodes([phone(cmds=("photos.save_status",))],
                     result={"ok": True, "result": {"save_id": "sv_1", "status": "running", "done": 0, "total": 3}})
    monkeypatch.setattr(on, "nodes", fake)
    h = photos(on)
    a = {"action": "save_status", "save_id": "sv_1"}
    await h(on, ctx(), a)
    fake.result = {"ok": True, "result": {"save_id": "sv_1", "status": "done", "done": 3, "total": 3,
                                          "relative_path": "Pictures/Familiar/a.jpg", "name": "a.jpg"}}
    second = await h(on, ctx(), a)
    assert "cached" not in second
    assert cmds(on) == ["photos.save_status", "photos.save_status"]
    assert second["result"]["relative_path"] == "Pictures/Familiar/a.jpg"
    assert query_cache.stats("main")["keys"] == 0


# ---------- ③ 静态内容查询回归：phone.photos search 仍然命中缓存 ----------
async def test_photos_search_still_hits_the_cache(on, monkeypatch):
    """这一刀只摘动态进度：search 查的是「相册里有什么」，同一屏同一个条件下第二次照旧回上次摘要 + cached / repeat / hint。"""
    fake = FakeNodes([phone(cmds=("photos.search",))],
                     result={"ok": True, "result": {"photos": [{"photo_id": "1008", "media": "image"}], "count": 1}})
    monkeypatch.setattr(on, "nodes", fake)
    h = photos(on)
    a = {"action": "search", "media": "image", "limit": 50}
    first = await h(on, ctx(), a)
    assert first["ok"] is True and "cached" not in first
    second = await h(on, ctx(), a)
    assert second["cached"] is True and second["repeat"] == 2 and "hint" in second
    assert cmds(on) == ["photos.search"]  # 第二次没下发到手机
    assert second["result"]["count"] == 1  # 摘要留的是关键事实


async def test_photos_meta_summary_still_hits_the_cache(on, monkeypatch):
    """meta_summary 是聚合概况（按时间段算的静态内容），也留在表里。"""
    fake = FakeNodes([phone(cmds=("photos.meta_summary",))],
                     result={"ok": True, "result": {"total": 88, "videos": 12, "by_month": [{"month": "2026-12", "count": 88}]}})
    monkeypatch.setattr(on, "nodes", fake)
    h = photos(on)
    a = {"action": "meta_summary", "start_date": "2026-11-16"}
    await h(on, ctx(), a)
    assert (await h(on, ctx(), a))["cached"] is True
    assert cmds(on) == ["photos.meta_summary"]


# ---------- ④ 抑制表本身：动态进度出去、别的工具一条没动 ----------
def test_query_actions_table_after_core_076():
    """把表锁成现在这样：动态进度三个不在里面，其余工具的 action 与改之前逐字一样（这一刀没顺手删别的）。"""
    assert query_cache.QUERY_ACTIONS["phone.photos"] == frozenset({"search", "meta_summary"})
    assert "phone.audio" not in query_cache.QUERY_ACTIONS
    for name in ("phone.photos:upload_status", "phone.photos:save_status", "phone.audio:list"):
        assert name in query_cache.DYNAMIC_PROGRESS, name
    for name in ("phone.photos:upload", "phone.photos:upload_cancel", "phone.photos:save"):
        tool, action = name.split(":")
        assert query_cache.is_query(tool, {"action": action}) is False, name  # 写操作本来就不进来
    assert query_cache.QUERY_ACTIONS["phone.sms"] == frozenset({"search", "get_attachment"})
    assert query_cache.QUERY_ACTIONS["phone.call_log"] == frozenset({"search"})
    assert query_cache.QUERY_ACTIONS["phone.location"] == frozenset({"get", "geofence_list"})
    assert query_cache.QUERY_ACTIONS["phone.alarm"] == frozenset({"list"})
    assert query_cache.QUERY_ACTIONS["phone.notifications"] == frozenset({"list"})
    assert query_cache.QUERY_ACTIONS["phone.health"] == frozenset({"read"})
    assert query_cache.QUERY_ACTIONS["phone.use"] == frozenset({"run"})


async def test_sms_search_still_cached(on, monkeypatch):
    """再钉一条静态查询（短信）：同一会话同一个查询第二次回摘要 + HINT，不下发手机。"""
    fake = FakeNodes([phone(cmds=("message.search",))],
                     result={"ok": True, "result": {"messages": [{"id": "m1", "text": "复诊改到下午"}], "count": 1}})
    monkeypatch.setattr(on, "nodes", fake)
    h = on.tools.get("phone.sms").handler
    a = {"action": "search", "query": "复诊"}
    await h(on, ctx(), a)
    out = await h(on, ctx(), a)
    assert out["cached"] is True and out["repeat"] == 2
    assert cmds(on) == ["message.search"]
