# 0.3.9.1 巡检质量：①测试 / 冒烟对话不进长期记忆（memory.looks_test，policies/memory.toml custody.test_patterns）；
# ②巡检搜索有代码门槛（heartbeat_gate.SearchGate：测试内容拒、每次巡检联网上限 heartbeat.max_searches；搜什么由模型判断，代码不比字面，P-18）。
# 线上 wf_c514a3be103c：「记住：我最近在读的书是《冒烟测试 450226》」进了记忆，巡检拿去 web_search 了四次，还 memory.search「冒烟测试-无人确认5 未建立」。
# 跑：PAM_TEST_LAT_SCALE=3 uv run pytest tests/test_heartbeat_search_gate.py
from __future__ import annotations

import json
from datetime import datetime

import pytest
from conftest import finish, modules_on, schema_names, step_of

from pam.initiative.heartbeat_gate import SearchGate
from pam.mem.memory import Memory, ensure_sections, looks_test

_mods = modules_on("companion")


@pytest.fixture(autouse=True)
def _dev_filter_on(request, monkeypatch):
    """词表是开发开关（B24 E-02）：本文件的用例验的是词表本身，默认打开；test_product_default_* 两条显式验关闭时的产品路径。"""
    if "product_default" not in request.node.name:
        monkeypatch.setenv("PAM_DEV_TEST_FILTER", "1")

SMOKE = ["记住：我最近在读的书是《冒烟测试 450226》", "[冒烟0.3.8] 1 分钟后提醒我：冒烟0.3.8喝水", "[安卓冒烟H1] 用手机的 notify 命令弹一条本地通知",
         "用户进行连通回归测试，发送了标记为 MAC-QA-1c21f4d5 的指令", "要求只回复两个字「收到」", "内容为 `familiar smoke 450226 1794249831`",
         "smoke038-stop：用中文写一篇秋雨散文", "两分钟后提醒我 smoke-note13-reminder", "标题「smoke-noanswer-037」", "提醒他「reminder-038」", "hello-450226", "测试",
         "冒烟测试-无人确认5 未建立", "Reply with exactly: OK", "请回复指定文本 ABC"]
REAL = ["我最近在读《三体》", "厨房冒烟了怎么办", "I quit smoking last year", "这家店是 smoke-free 的", "他明天要做回归测试", "你只回复要点就行", "订单号 A1234567 到了吗",
        "测试结果出来了，血糖偏高", "下周三去杭州出差"]


@pytest.mark.parametrize("text", SMOKE)
def test_smoke_content_is_recognised(app, text):
    assert looks_test(text)


@pytest.mark.parametrize("text", SMOKE)
def test_product_default_keeps_smoke_looking_text(app, text):
    """没开发开关时，像冒烟的真实用户内容照常保留（词表不在产品路径上）。"""
    assert not looks_test(text)


async def test_product_default_note_keeps_smoke_looking_content(app):
    res = await app.memory.note("用户最近在读的书是《冒烟测试 450226》", kind="fact", explicit=True)
    assert res["status"] == "accepted"
    rows = [{"role": "user", "content": "[冒烟0.3.8] 2 分钟后提醒我喝水"}, {"role": "assistant", "content": "设好了。"}]
    assert Memory.drop_test_turns(rows) == rows


@pytest.mark.parametrize("text", REAL)
def test_real_life_is_not_mistaken_for_tests(app, text):
    assert not looks_test(text)


async def test_note_skips_smoke_content_even_when_explicit(app):
    res = await app.memory.note("用户最近在读的书是《冒烟测试 450226》", kind="fact", quote="记住：我最近在读的书是《冒烟测试 450226》", explicit=True)
    assert res["status"] == "skipped" and "claim_id" not in res
    mid = app.session_store.add_message("main", "user", "[冒烟0.3.8] 读我 Mac 上 ~/macsmoke/read038.txt 的内容")
    res = await app.memory.note("助手读到文件内容为 familiar-038-read-ok", kind="action", source_message_id=mid)  # 正文没测试字样，看来源消息
    assert res["status"] == "skipped"
    assert app.db.one("SELECT COUNT(*) AS n FROM memory_claims")["n"] == 0
    assert (await app.memory.note("他最近在读《三体》", kind="fact", explicit=True))["status"] == "accepted"


def test_test_turn_and_its_reply_leave_the_window():
    rows = [{"role": "user", "content": "[冒烟0.3.8] 2 分钟后提醒我喝水"}, {"role": "assistant", "content": "设好了：16:09 提醒你喝水，只提醒一次。"},
            {"role": "user", "content": "下周三去杭州出差"}, {"role": "assistant", "content": "好，记下了。"}]
    assert [r["content"] for r in Memory.drop_test_turns(rows)] == ["下周三去杭州出差", "好，记下了。"]


async def test_consolidate_keeps_smoke_out_of_memory_md(app, fake_llm):
    app.ws.write("MEMORY.md", ensure_sections("# MEMORY\n", "zh"))
    app.session_store.add_message("main", "user", "[冒烟0.3.8] 2 分钟后提醒我喝水")
    app.session_store.add_message("main", "assistant", "设好了：16:09（Asia/Shanghai）提醒你喝水，只提醒一次。")
    app.session_store.add_message("main", "user", "下周三去杭州出差")
    old = await app.memory.note("他最近在读《三体》", kind="fact", explicit=True)  # 升级前已经记下、还没并进文件的测试内容
    base = datetime(2026, 11, 3, 10, 30, tzinfo=app.memory.tz).timestamp()  # 对话行带 HH:MM，固定时间才不会撞上「16:09」
    mids = [r["message_id"] for r in app.db.all("SELECT message_id FROM messages ORDER BY created_at, rowid")]
    with app.db.write() as cx:
        cx.execute("UPDATE memory_claims SET text='用户最近在读的书是《冒烟测试 450226》' WHERE claim_id=?", (old["claim_id"],))
        for i, mid in enumerate(mids):
            cx.execute("UPDATE messages SET created_at=? WHERE message_id=?", (base + i, mid))
    seen: dict = {}

    def r(m, role, t):
        st = step_of(m)
        if st == "memory/extract":
            seen["extract"] = m[0]["content"]
            return finish(claims=[{"kind": "event", "text": "他下周三去杭州出差", "source": "m1", "quote": "下周三去杭州出差", "valid_until": "2030-01-05"},
                                  {"kind": "state", "text": "他在做冒烟测试 smoke-e41c65", "source": "m1", "quote": "下周三去杭州出差"}])
        if st == "memory/verify_claims":
            return finish(verdicts=[{"index": i, "verdict": "keep"} for i in range(3)])
        if st == "memory/reconcile":
            seen["reconcile"] = m[0]["content"]
            return finish(edits=[{"op": "insert_after", "line": 7, "text": "- 下周三去杭州出差"}])
        if st == "memory/review":
            return finish(reviews=[{"index": 0, "approve": True}])
        raise AssertionError(st)

    fake_llm.responder = r
    res = await app.memory.consolidate()
    assert res["outcome"] == "applied", res
    transcript = seen["extract"].split("对话：", 1)[1].split("每条输出一个 claim", 1)[0]
    assert "冒烟" not in transcript and "16:09" not in transcript and "杭州" in transcript
    assert "冒烟" not in seen["reconcile"] and "smoke" not in seen["reconcile"]
    assert app.db.one("SELECT status, last_error FROM memory_claims WHERE claim_id=?", (old["claim_id"],)) == {"status": "dropped", "last_error": "test_content"}
    assert "杭州" in app.ws.read("MEMORY.md") and "冒烟" not in app.ws.read("MEMORY.md")
    assert "冒烟" not in app.ws.read(f"memory/{app.memory.today()}.md")


async def test_flush_drops_smoke_entries(app, fake_llm):
    fake_llm.responder = lambda m, role, t: finish(entries=[{"kind": "action", "text": "助手在手机日历建了「冒烟测试-无人确认」四个事件后删掉"},
                                                            {"kind": "event", "text": "他下周三去杭州出差"}])
    assert await app.memory.flush("用户：……") == 1
    diary = app.ws.read(f"memory/{app.memory.today()}.md")
    assert "杭州" in diary and "冒烟" not in diary


# ---------- 巡检搜索门槛 ----------
def _hb_calls(fake_llm):
    return [c for c in fake_llm.calls if step_of(c["messages"]) == "heartbeat/check"]


def test_gate_cap_zero_and_cap():
    assert not SearchGate(0).web_ok()
    g = SearchGate(1)
    assert g.web_ok() and g("web_search", {"query": "比特币 价格"}) is None
    assert "用完" in g("web_search", {"query": "以太坊"}) and "测试" in g("web_search", {"query": "smoke-e41c65"})
