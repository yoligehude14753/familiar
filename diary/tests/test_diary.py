# 存储分页、生成规则（无对话不写 / 不覆盖 / 按时区切日）、HTTP 响应形状。LLM 用假实现，不联网。
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from aiohttp import web

from agent_diary import Diary, DiaryGenerator, DiaryStore, ListSource, add_routes
from agent_diary.generator import parse_output

TZ = ZoneInfo("Asia/Shanghai")


def ts(s: str) -> float:
    return datetime.fromisoformat(s).replace(tzinfo=TZ).timestamp()


class FakeGen(DiaryGenerator):
    calls = 0

    async def complete(self, messages):
        FakeGen.calls += 1
        self.last = messages
        return '好的：{"title": "调试 relay", "diary": "今天陪用户排查了 relay 502。"}'


@pytest.fixture
def store(tmp_path):
    return DiaryStore(tmp_path / "d.db")


def test_list_pagination(store):
    for i in range(1, 6):
        store.upsert("u", Diary(date=f"2026-10-0{i}", diary=f"d{i}", generated_at="2026-10-01T14:00:00.000Z"))
    store.upsert("other", Diary(date="2026-10-09", diary="x", generated_at="z"))
    p1, cur, more, total = store.list("u", 2)
    assert [d.date for d in p1] == ["2026-10-05", "2026-10-04"] and more and cur == "2026-10-04" and total == 5
    p3, cur, more, _ = store.list("u", 2, "2026-10-02")
    assert [d.date for d in p3] == ["2026-10-01"] and not more and cur == ""


async def test_generate_rules(store):
    src = ListSource([
        {"role": "user", "content": "relay 又 502 了", "ts": ts("2026-10-28T23:50:00")},
        {"role": "assistant", "content": "我看下日志", "ts": ts("2026-10-29T00:10:00")},
    ])
    gen = FakeGen(store, src, tz="Asia/Shanghai")
    FakeGen.calls = 0
    assert await gen.generate("u", "2026-10-27") is None  # 无对话
    d = await gen.generate("u", "2026-10-28")
    assert d.title == "调试 relay" and "502" in d.diary
    transcript = gen.last[1]["content"]
    assert "23:50" in transcript and "我看下日志" not in transcript  # 次日 00:10 不算进 28 号
    await gen.generate("u", "2026-10-28")
    assert FakeGen.calls == 1  # 已有不重写
    await gen.generate("u", "2026-10-28", force=True)
    assert FakeGen.calls == 2


def test_parse_output_fallback():
    assert parse_output('```json\n{"title":"a","diary":"b"}\n```') == ("a", "b")
    assert parse_output("今天没按格式写。") == ("", "今天没按格式写。")


def test_parse_output_truncated_json_is_not_a_diary():
    """输出被截断的 JSON 不当正文：当没写成（调用方不写库，今天已有的那篇留着）。正常的话含花括号不受影响。"""
    assert parse_output('{"title":"a","diary":"写到一半被截') == ("", "")
    assert parse_output('```json\n{"title": "a", "diary": "没有收尾') == ("", "")
    assert parse_output("今天写了 {a, b} 两个集合。") == ("", "今天写了 {a, b} 两个集合。")


async def test_http_shapes(aiohttp_client, store):
    store.upsert("u", Diary(date="2026-10-28", diary="内容", title="标题", generated_at="2026-10-28T14:00:00.000Z"))
    app = web.Application()
    gen = FakeGen(store, ListSource([]))
    add_routes(app, store, owner_of=lambda r: "u", generator=gen)
    c = await aiohttp_client(app)

    j = await (await c.get("/v1/diaries?limit=30")).json()
    assert j == {"object": "list", "data": [{"date": "2026-10-28", "diary": "内容", "generatedAt": "2026-10-28T14:00:00.000Z", "title": "标题"}],
                 "nextCursor": "", "hasMore": False, "total": 1}
    r = await c.get("/v1/diaries/2026-10-28")
    assert (await r.json())["data"]["title"] == "标题"
    r = await c.get("/v1/diaries/2026-10-01")
    assert r.status == 404 and (await r.json())["success"] is False
    assert (await c.get("/v1/diaries?limit=91")).status == 400
    r = await c.post("/v1/diaries/2026-10-01/generate")
    assert r.status == 404 and (await r.json())["code"] == "diaries.no_conversation"


async def test_http_rejects_impossible_calendar_days(aiohttp_client, store):
    """形状对但没有这一天（2026-02-30、2026-13-01）：生成接口原来抛 ValueError 回 500，现在和别的坏参数一样回 400。"""
    app = web.Application()
    add_routes(app, store, owner_of=lambda r: "u", generator=FakeGen(store, ListSource([])))
    c = await aiohttp_client(app)
    for bad in ("2026-02-30", "2026-13-01", "2026-00-10"):
        r = await c.post(f"/v1/diaries/{bad}/generate")
        assert r.status == 400 and (await r.json())["code"] == "common.invalid_request", bad
        assert (await c.get(f"/v1/diaries/{bad}")).status == 400, bad
    assert (await c.get("/v1/diaries/2026-02-28")).status == 404  # 真有这一天，只是没写过


async def test_http_valid_leap_day_still_generates(aiohttp_client, store):
    app = web.Application()
    gen = FakeGen(store, ListSource([]))
    add_routes(app, store, owner_of=lambda r: "u", generator=gen)
    c = await aiohttp_client(app)
    r = await c.post("/v1/diaries/2028-02-29/generate")
    assert r.status == 404 and (await r.json())["code"] == "diaries.no_conversation"


def _llm_returns(monkeypatch, message: dict):
    """让 DiaryGenerator.complete 的 httpx 请求拿到指定的 message（不联网）。"""
    import httpx

    from agent_diary import generator as g

    real = httpx.AsyncClient

    def client(*a, **kw):
        kw["transport"] = httpx.MockTransport(lambda req: httpx.Response(200, json={"choices": [{"message": message}]}))
        return real(*a, **kw)

    monkeypatch.setattr(g.httpx, "AsyncClient", client)


async def test_reasoning_never_becomes_the_diary(store, monkeypatch):
    """模型没给正文、只有推理内容：当这天没写成，不落库，也不盖掉已有的那篇。"""
    src = ListSource([{"role": "user", "content": "relay 又 502 了", "ts": ts("2026-10-28T23:50:00")}])
    _llm_returns(monkeypatch, {"content": None, "reasoning_content": "Okay, the user said relay 502, let me think about how to write..."})
    gen = DiaryGenerator(store, src, tz="Asia/Shanghai")
    assert await gen.generate("u", "2026-10-28") is None
    assert store.get("u", "2026-10-28") is None
    store.upsert("u", Diary(date="2026-10-28", diary="旧的那篇", generated_at="2026-10-29T01:00:00.000Z"))
    assert await gen.generate("u", "2026-10-28", force=True) is None
    assert store.get("u", "2026-10-28").diary == "旧的那篇"


async def test_content_still_wins_over_reasoning(store, monkeypatch):
    src = ListSource([{"role": "user", "content": "relay 又 502 了", "ts": ts("2026-10-28T23:50:00")}])
    _llm_returns(monkeypatch, {"content": '{"title": "t", "diary": "正文"}', "reasoning_content": "思考过程"})
    d = await DiaryGenerator(store, src, tz="Asia/Shanghai").generate("u", "2026-10-28")
    assert d.diary == "正文"


def test_auto_flag_roundtrip_and_old_db_migrates(tmp_path):
    import sqlite3

    path = tmp_path / "old.db"
    with sqlite3.connect(path) as c:  # 旧库：没有 auto 列
        c.execute("CREATE TABLE diaries (owner TEXT NOT NULL, date TEXT NOT NULL, title TEXT NOT NULL DEFAULT '', diary TEXT NOT NULL, generated_at TEXT NOT NULL, PRIMARY KEY (owner, date))")
        c.execute("INSERT INTO diaries VALUES('u','2026-10-27','','旧','z')")
    s = DiaryStore(path)
    assert s.is_auto("u", "2026-10-27") is False and s.get("u", "2026-10-27").diary == "旧"
    s.upsert("u", Diary(date="2026-10-28", diary="d", generated_at="z"), auto=True)
    assert s.is_auto("u", "2026-10-28") is True
    s.upsert("u", Diary(date="2026-10-28", diary="d2", generated_at="z"))
    assert s.is_auto("u", "2026-10-28") is False


async def test_scheduled_run_does_not_overwrite_an_existing_diary(store):
    """D-PRO-31：到点生成不再 force 覆盖当天已有的日记（手动生成、手动改过的留着）；显式 overwrite 才重写。"""
    from agent_diary.schedule import write_scheduled

    src = ListSource([{"role": "user", "content": "relay 又 502 了", "ts": ts("2026-10-28T23:50:00")}])
    gen = FakeGen(store, src, tz="Asia/Shanghai")
    store.upsert("u", Diary(date="2026-10-28", diary="我自己改过的", generated_at="2026-10-28T15:00:00.000Z"))
    FakeGen.calls = 0
    d = await write_scheduled(gen, "u", "2026-10-28")
    assert d.diary == "我自己改过的" and FakeGen.calls == 0
    d = await write_scheduled(gen, "u", "2026-10-28", overwrite=True)
    assert "502" in d.diary and FakeGen.calls == 1
