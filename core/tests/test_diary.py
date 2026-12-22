# 日记接入：心跳任务登记、run() 写今天 + 补漏、diaries.* RPC、/v1/diaries 要令牌、名字取 IDENTITY.md
import time
from datetime import datetime, timedelta

import pytest

from test_gateway import client, connect, login  # noqa: F401  client 是 fixture

pytestmark = pytest.mark.cfg(modules={"diaries": True})  # 日记默认关闭（[modules] diaries = false）


def add_msg(app, role, content, ts):
    with app.db.write() as c:
        c.execute("INSERT INTO messages(message_id, session_id, role, content, created_at) VALUES(?,?,?,?,?)",
                  (f"m{ts}{role}", "main", role, content, ts))


DIARY_JSON = '{"title": "排查 relay", "diary": "今天陪用户查了 relay 502。"}'


async def test_run_writes_today_and_backfills(app, fake_llm):
    app.tasks.ensure_builtin()
    assert app.db.one("SELECT kind FROM tasks WHERE job_id='heartbeat-diary'")["kind"] == "diary"
    tz = app.diary.gen.tz
    today = datetime.now(tz)
    add_msg(app, "user", "relay 又 502", today.timestamp() - 1)
    add_msg(app, "user", "前天的事", (today - timedelta(days=2)).timestamp())
    fake_llm.responder = lambda m, r, t: DIARY_JSON
    r = await app.diary.run()
    days = [today.date().isoformat(), (today - timedelta(days=2)).date().isoformat()]
    assert sorted(r["written"]) == sorted(days) and r["failed"] == []
    assert {c["role"] for c in fake_llm.calls} == {"diary_writer"}
    assert fake_llm.calls[0]["messages"][0]["content"].startswith("你是 mili。")  # 名字取 IDENTITY.md
    n = len(fake_llm.calls)
    r = await app.diary.run()
    assert r["written"] == [] and len(fake_llm.calls) == n  # D-PRO-31：已有的（含今天的）不覆盖重写，只补没写的


def _iso_utc(ts: float) -> str:
    from datetime import timezone

    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


async def test_run_rewrites_yesterday_auto_diary_after_late_talk(app, fake_llm):
    """schedule-F4（推荐方案 a）：昨天 22:00 自动写的那篇之后又聊了，次日重写一次；手动生成的、之后没聊的都不动。"""
    from agent_diary import Diary as DiaryRow

    app.diary.gen.refresh_names()
    tz = app.diary.gen.tz
    yesterday = (datetime.now(tz) - timedelta(days=1)).replace(hour=22, minute=0, second=0, microsecond=0)
    day = yesterday.date().isoformat()
    add_msg(app, "user", "晚上八点的事", yesterday.timestamp() - 7200)
    app.diary.store.upsert("owner", DiaryRow(date=day, diary="22 点写的", generated_at=_iso_utc(yesterday.timestamp())), auto=True)
    fake_llm.responder = lambda m, r, t: DIARY_JSON

    r = await app.diary.run()
    assert day not in r["written"]  # 写完之后没有新对话：不重写
    add_msg(app, "user", "十一点又聊了", yesterday.timestamp() + 3600)
    r = await app.diary.run()
    assert day in r["written"] and app.diary.store.get("owner", day).diary.startswith("今天陪用户")
    n = len(fake_llm.calls)
    r = await app.diary.run()
    assert day not in r["written"] and len(fake_llm.calls) == n  # 重写后 generated_at 在第二天，不再重写

    app.diary.store.upsert("owner", DiaryRow(date=day, diary="我手动生成的", generated_at=_iso_utc(yesterday.timestamp())), auto=False)
    r = await app.diary.run()
    assert day not in r["written"] and app.diary.store.get("owner", day).diary == "我手动生成的"


async def test_rpc_and_http(client, app, fake_llm):  # noqa: F811
    fake_llm.responder = lambda m, r, t: DIARY_JSON
    add_msg(app, "user", "hi", time.time() - 1)
    tok = await login(client, app)
    w, _ = await connect(client, tok["access_token"])
    r = await w.req("diaries.generate", {})
    assert r["ok"] and r["result"]["diary"]["title"] == "排查 relay"
    day = r["result"]["diary"]["date"]
    r = await w.req("diaries.list", {"limit": 30})
    assert r["result"]["total"] == 1 and r["result"]["diaries"][0]["date"] == day and r["result"]["has_more"] is False
    r = await w.req("diaries.get", {"date": "2000-01-01"})
    assert not r["ok"] and r["error"]["code"] == "not_found"
    r = await w.req("diaries.list", {"limit": 0})
    assert not r["ok"] and r["error"]["code"] == "bad_request"
    r = await w.req("diaries.generate", {"date": "2000-01-01"})
    assert r["ok"] and r["result"]["diary"] is None

    assert (await client.get("/v1/diaries")).status == 401
    h = {"Authorization": "Bearer " + tok["access_token"]}
    j = await (await client.get("/v1/diaries", headers=h)).json()
    assert j["object"] == "list" and j["data"][0]["date"] == day
    j = await (await client.get(f"/v1/diaries/{day}", headers=h)).json()
    assert j["success"] and j["data"]["diary"]


async def test_generate_event_and_invalid_date(client, app, fake_llm):
    fake_llm.responder = lambda m, r, t: DIARY_JSON
    add_msg(app, "user", "日记刷新回归", time.time() - 1)
    tok = await login(client, app)
    w, _ = await connect(client, tok["access_token"])
    res = await w.req("diaries.generate", {})
    assert res["ok"]
    day = res["result"]["diary"]["date"]
    event = await w.until(lambda f: f.get("event") == "diaries.updated")
    assert event["payload"]["date"] == day
    for bad in ("not-a-date", "2026-02-30", "20261104"):
        res = await w.req("diaries.generate", {"date": bad})
        assert not res["ok"] and res["error"]["code"] == "bad_request"
        assert "date" in res["error"]["message"] and "YYYY-MM-DD" in res["error"]["message"]
