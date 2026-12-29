"""A 包定向行为测试：事件边界、真实重复、旧材料复用与无效主题调用不发。"""
from __future__ import annotations

import json
import asyncio
import logging
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from types import SimpleNamespace

from pam.model import kind_call
from pam.model.llm import LLMError, LLMResult
from pam.model.llm_kinds import CallRetry, KindCfg
from pam.annual_report import census, privacy, render, rpc, scan_cache, themes
from pam.annual_report.parsers import familiar

UTC = timezone.utc
SOURCE = SimpleNamespace(id="familiar", agent="familiar")
TRIGGER = "请基于当前独立世界完成年度总结；材料不足时如实说明。"


def _ts(day: int, hour: int, minute: int = 0) -> float:
    return datetime(2026, 12, day, hour, minute, tzinfo=UTC).timestamp()


def _make_db(path, messages, usage):
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    try:
        con.executescript("""
            CREATE TABLE sessions (session_id TEXT PRIMARY KEY, kind TEXT NOT NULL DEFAULT 'main', title TEXT,
                context TEXT NOT NULL DEFAULT '{}', created_at REAL NOT NULL, updated_at REAL NOT NULL);
            CREATE TABLE messages (message_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, role TEXT NOT NULL,
                content TEXT NOT NULL DEFAULT '', meta TEXT NOT NULL DEFAULT '{}', created_at REAL NOT NULL,
                updated_at REAL NOT NULL DEFAULT 0);
            CREATE TABLE usage (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT, model TEXT,
                prompt_tokens INTEGER, completion_tokens INTEGER, ts REAL, source TEXT, estimated INTEGER, kind TEXT);
            CREATE TABLE artifacts (artifact_id TEXT PRIMARY KEY, title TEXT, kind TEXT, path TEXT,
                session_id TEXT, deleted INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL);
        """)
        con.execute("insert into sessions(session_id,created_at,updated_at) values('main',?,?)",
                    (_ts(20, 0), _ts(21, 2)))
        for mid, role, content, meta, at in messages:
            con.execute("insert into messages(message_id,session_id,role,content,meta,created_at) values(?,?,?,?,?,?)",
                        (mid, "main", role, content, json.dumps(meta, ensure_ascii=False), at))
        for role, model, inp, out, at, kind in usage:
            con.execute("insert into usage(session_id,role,model,prompt_tokens,completion_tokens,ts,source,estimated,kind)"
                        " values('main',?,?,?,?,?,'platform',0,?)", (role, model, inp, out, at, kind))
        con.commit()
    finally:
        con.close()
    return path


def _add_legacy_trace(db, calls, turns=()):
    """给归档同构库补 messages.tool_calls/reply_to 与 turns，模拟旧版未写控制 meta 的轨迹。"""
    con = sqlite3.connect(db)
    try:
        con.execute("alter table messages add column tool_calls text")
        con.execute("alter table messages add column reply_to text")
        for mid, tool_calls, reply_to in calls:
            con.execute("update messages set tool_calls=?,reply_to=? where message_id=?",
                        (json.dumps(tool_calls, ensure_ascii=False) if not isinstance(tool_calls, str) else tool_calls,
                         reply_to, mid))
        con.execute("""create table turns (turn_id text primary key,session_id text not null,input_message_id text,
                      origin text,status text,created_at real not null,settled_at real)""")
        for turn_id, input_mid, created, settled in turns:
            con.execute("insert into turns(turn_id,session_id,input_message_id,origin,status,created_at,settled_at)"
                        " values(?, 'main', ?, 'chat', 'done', ?, ?)", (turn_id, input_mid, created, settled))
        con.commit()
    finally:
        con.close()
    return db


def _annual_call(action):
    return [{"id": "call_" + action, "type": "function",
             "function": {"name": "annual_report", "arguments": json.dumps({"action": action})}}]


def _scan(tmp_path, monkeypatch, **kwargs):
    monkeypatch.setenv("PAM_HOME", str(tmp_path / ".pam"))
    return census.scan(home=tmp_path, year=2026, tz="UTC", workers=1, cache=False, ctx=None, **kwargs)


def test_control_boundary_filters_current_text_keeps_history_and_all_fees(tmp_path, monkeypatch):
    db = _make_db(tmp_path / ".pam" / "pam.db", [
        ("m_day", "user", "先把白天那份表整理一下", {"origin": "chat"}, _ts(20, 10)),
        ("m_gen", "user", TRIGGER, {"origin": "chat"}, _ts(21, 1)),
    ], [
        ("chat", "m", 100, 10, _ts(21, 1, 1), "chat.main"),
        ("chat", "m", 200, 20, _ts(21, 1, 2), "chat.main"),
        ("chat", "m", 300, 30, _ts(21, 1, 3), "chat.main"),
        ("subagent", "m", 400, 40, _ts(21, 1, 4), "annual_report.semantics"),
    ])
    boundary = {"session_id": "main", "user_mid": "m_gen", "captured_at": _ts(21, 1, 3) + 0.5}
    session = familiar.parse_scoped(SOURCE, db, year=2026, tz=UTC,
                                    exclude=boundary)[0]
    assert session.user_texts == ["先把白天那份表整理一下"]
    assert session.user_times == (_ts(20, 10),)
    assert session.turns == 1 and session.usage.total == 660
    assert len(session.slices) == 3

    data = _scan(tmp_path, monkeypatch, exclude=boundary)
    assert data["activity"]["latest_night"] is None
    assert data["prompt_pool"] == ["先把白天那份表整理一下"]
    assert TRIGGER not in json.dumps(data, ensure_ascii=False)
    assert data["tokens"]["unsplit_input"] == 600 and data["tokens"]["output"] == 60
    assert data["tokens"]["input"] == 0 and data["tokens"]["total"] == 660
    assert data["sessions"]["total"] == 1


def test_durable_marker_is_event_scoped_and_bad_shapes_never_count(tmp_path):
    db = _make_db(tmp_path / "pam.db", [
        ("m_old", "user", TRIGGER, {"origin": "chat"}, _ts(1, 10)),
        ("m_new", "user", TRIGGER, {"origin": "chat", privacy.REPORT_CONTROL_META_KEY: "generate"}, _ts(21, 1)),
        ("m_hidden", "user", "隐藏合成", {"hidden": True}, _ts(21, 1, 1)),
        ("m_dots", "user", "……", {"origin": "chat"}, _ts(21, 1, 2)),
        ("m_mask", "user", "[已隐去]", {"origin": "chat"}, _ts(21, 1, 3)),
        ("m_dispatch", "user", "[子任务] 先执行然后汇报", {"origin": "chat"}, _ts(21, 1, 4)),
        ("m_tool", "user", '{"type":"tool_use","name":"x"}', {"origin": "chat"}, _ts(21, 1, 5)),
        ("m_ok", "user", "继续把测试补齐", {"origin": "chat"}, _ts(21, 1, 6)),
    ], [("chat", "m", 10, 2, _ts(21, 1, 7), "chat.main")])
    session = familiar.parse(SOURCE, db, year=2026, tz=UTC)[0]
    assert session.user_texts == [TRIGGER, "继续把测试补齐"]
    assert session.turns == 2
    assert session.user_times == (_ts(1, 10), _ts(21, 1, 6))
    assert len(getattr(session, "_user_event_ids")) == 2


def test_missing_or_untimed_trigger_fails_closed_for_all_session_quotes(tmp_path):
    # 当前触发行不在只读快照（例如活跃 WAL 的新行）：边界非空但匹配不到 → 整会话引文停用。
    db = _make_db(tmp_path / "missing" / "pam.db", [
        ("m_a", "user", "白天整理过清单", {"origin": "chat"}, _ts(20, 10)),
        ("m_b", "user", "白天又补了一句", {"origin": "chat"}, _ts(20, 11)),
    ], [("chat", "m", 100, 10, _ts(20, 10, 30), "chat.main")])
    session = familiar.parse_scoped(
        SOURCE, db, year=2026, tz=UTC,
        exclude={"session_id": "main", "user_mid": "m_in_wal_only", "captured_at": _ts(21, 1)})[0]
    assert session.user_texts == [] and session.turns == 0
    assert session.started_at == _ts(20, 10) and session.ended_at == _ts(20, 11)  # 消息时间轴仍在
    assert session.usage.total == 110 and len(session.slices) == 1

    # (sid, mid) 行存在但时间不可解析：同样无法证明哪些是更早历史 → 保守整会话停引文。
    bad = tmp_path / "bad" / "pam.db"
    _make_db(bad, [("m_a", "user", "白天整理过清单", {"origin": "chat"}, _ts(20, 10)),
                   ("m_trigger", "user", TRIGGER, {"origin": "chat"}, _ts(21, 1))],
             [("chat", "m", 10, 2, _ts(20, 10), "chat.main")])
    con = sqlite3.connect(bad)
    con.execute("update messages set created_at='not-a-time' where message_id='m_trigger'")
    con.commit()
    con.close()
    session = familiar.parse_scoped(
        SOURCE, bad, year=2026, tz=UTC,
        exclude={"session_id": "main", "user_mid": "m_trigger", "captured_at": _ts(21, 2)})[0]
    assert session.user_texts == [] and session.turns == 0 and session.usage.total == 12


def test_legacy_annual_tool_calls_filter_control_user_only_and_keep_fees(tmp_path):
    db = _make_db(tmp_path / "legacy" / "pam.db", [
        ("m_hist", "user", "更早的一条普通历史", {"origin": "chat"}, _ts(20, 10)),
        ("m_old_ctrl", "user", "旧版任意措辞触发了年报控制", {"origin": "chat"}, _ts(21, 1)),
        ("a_search", "assistant", "", {"origin": "chat"}, _ts(21, 1, 1)),
        ("a_usage", "assistant", "", {"origin": "chat"}, _ts(21, 1, 2)),
        ("a_generate", "assistant", "", {"origin": "chat"}, _ts(21, 1, 3)),
        ("m_other", "user", "后来的普通聊天仍然保留", {"origin": "chat"}, _ts(21, 2)),
        ("a_chat", "assistant", "普通回复", {"origin": "chat"}, _ts(21, 2, 1)),
    ], [
        ("chat", "m", 100, 10, _ts(21, 1, 4), "chat.main"),
        ("chat", "m", 200, 20, _ts(21, 2, 2), "chat.main"),
    ])
    calls = [
        ["a_search", [{"type": "function", "function": {
            "name": "tool_search", "arguments": json.dumps({"action": "load", "groups": ["annual_report"]})}}], "m_old_ctrl"],
        ["a_usage", _annual_call("usage"), "m_old_ctrl"],
        ["a_generate", _annual_call("generate"), "m_old_ctrl"],
    ]
    _add_legacy_trace(db, calls)
    session = familiar.parse(SOURCE, db, year=2026, tz=UTC)[0]
    assert session.user_texts == ["更早的一条普通历史", "后来的普通聊天仍然保留"]
    assert session.turns == 2
    assert getattr(session, "_user_event_ids") == ("mid:m_hist", "mid:m_other")
    assert session.usage.total == 330 and len(session.slices) == 2
    assert "旧版任意措辞触发了年报控制" not in json.dumps(session.as_dict(), ensure_ascii=False)

    # 只有 tool_search.load(groups=["annual_report"]) 的会话不误标 user；缺标记的旧用户原样保留。
    only = _make_db(tmp_path / "only_search" / "pam.db", [
        ("m_plain", "user", "帮我找一下年报工具", {"origin": "chat"}, _ts(20, 10)),
        ("a_search_only", "assistant", "", {"origin": "chat"}, _ts(20, 10, 1)),
    ], [("chat", "m", 7, 3, _ts(20, 10, 2), "chat.main")])
    _add_legacy_trace(only, [["a_search_only", [{"type": "function", "function": {
        "name": "tool_search", "arguments": json.dumps({"action": "load", "groups": ["annual_report"]})}}], "m_plain"]])
    kept = familiar.parse(SOURCE, only, year=2026, tz=UTC)[0]
    assert kept.user_texts == ["帮我找一下年报工具"] and kept.turns == 1 and kept.usage.total == 10

    # reply_to 是精确关系：即使中间又出现更晚 user，也只标 reply_to 所指旧控制轮，不按最近时间误标。
    exact = _make_db(tmp_path / "exact_reply" / "pam.db", [
        ("m_true_ctrl", "user", "较早触发的控制轮", {"origin": "chat"}, _ts(20, 10)),
        ("m_later_user", "user", "稍后用户又提了一句普通话", {"origin": "chat"}, _ts(20, 10, 10)),
        ("a_ctrl", "assistant", "", {"origin": "chat"}, _ts(20, 10, 20)),
    ], [("chat", "m", 1, 1, _ts(20, 10, 21), "chat.main")])
    _add_legacy_trace(exact, [["a_ctrl", _annual_call("generate"), "m_true_ctrl"]],
                      turns=[("t_wrong_interval", "m_later_user", _ts(20, 10, 10), _ts(20, 10, 30))])
    parsed = familiar.parse(SOURCE, exact, year=2026, tz=UTC)[0]
    assert parsed.user_texts == ["稍后用户又提了一句普通话"] and parsed.turns == 1


def test_legacy_tool_fallback_prefers_closed_turn_then_nearest_preceding_user(tmp_path):
    # reply_to 缺失：闭合 turns 区间精确覆盖 assistant 时优先 turns，不被更晚 user 的时间邻近骗走。
    by_turn = _make_db(tmp_path / "by_turn" / "pam.db", [
        ("m_old", "user", "这是旧回合真正触发语", {"origin": "chat"}, _ts(20, 10)),
        ("m_new", "user", "这是下一条普通消息", {"origin": "chat"}, _ts(20, 10, 10)),
        ("a_ctrl", "assistant", "", {"origin": "chat"}, _ts(20, 10, 20)),
    ], [("chat", "m", 2, 2, _ts(20, 10, 21), "chat.main")])
    _add_legacy_trace(by_turn, [["a_ctrl", _annual_call("reangle"), None]],
                      turns=[("t_old", "m_old", _ts(20, 10), _ts(20, 10, 30)),
                             ("t_new", "m_new", _ts(20, 10, 10), None)])  # 未结算的新回合不在优先路径
    got = familiar.parse(SOURCE, by_turn, year=2026, tz=UTC)[0]
    assert got.user_texts == ["这是下一条普通消息"] and got.turns == 1 and got.usage.total == 4

    # turns 不覆盖 / 缺失时回退：同 session 最近前置可见 user；更早 user 不被误标。
    nearest = _make_db(tmp_path / "nearest" / "pam.db", [
        ("m_keep", "user", "更早的真实普通历史", {"origin": "chat"}, _ts(20, 9)),
        ("m_trigger", "user", "没有回复关联的旧控制轮", {"origin": "chat"}, _ts(20, 10)),
        ("a_ctrl", "assistant", "", {"origin": "chat"}, _ts(20, 10, 1)),
    ], [("chat", "m", 5, 5, _ts(20, 10, 2), "chat.main")])
    _add_legacy_trace(nearest, [["a_ctrl", _annual_call("latest"), None]],
                      turns=[("t_other_closed", "m_keep", _ts(20, 9), _ts(20, 9, 30))])
    got = familiar.parse(SOURCE, nearest, year=2026, tz=UTC)[0]
    assert got.user_texts == ["更早的真实普通历史"] and got.turns == 1 and got.usage.total == 10


def test_dangling_legacy_reply_to_does_not_mark_ordinary_history(tmp_path):
    # 旧控制 user 已删除，但 assistant 的 reply_to 仍非空指向不存在 id：关联悬空，停止 turns/时间猜测。
    # 即使存在看似覆盖的闭合 turns、且同会话有最近前置普通 user，也必须保留普通历史。
    db = _make_db(tmp_path / "dangling" / "pam.db", [
        ("m_ordinary", "user", "帮我改一下配置", {"origin": "chat"}, _ts(20, 10)),
        ("a_dangling_ctrl", "assistant", "", {"origin": "chat"}, _ts(20, 10, 1)),
    ], [("chat", "m", 11, 4, _ts(20, 10, 2), "chat.main")])
    _add_legacy_trace(db, [["a_dangling_ctrl", _annual_call("generate"), "m_deleted_control"]],
                      turns=[("t_ordinary", "m_ordinary", _ts(20, 10), _ts(20, 10, 5))])
    got = familiar.parse(SOURCE, db, year=2026, tz=UTC)[0]
    assert got.user_texts == ["帮我改一下配置"] and got.turns == 1
    assert got.usage.total == 15 and len(got.slices) == 1


def test_event_count_once_for_single_event_across_views_twice_for_two_messages(tmp_path, monkeypatch):
    phrase = "先读配置再改代码"
    one = _make_db(tmp_path / "one" / ".pam" / "pam.db", [
        ("m1", "user", phrase + "。", {"origin": "chat"}, _ts(21, 1)),
    ], [("chat", "m", 10, 1, _ts(21, 1, 1), "chat.main")])
    d1 = _scan(tmp_path / "one", monkeypatch)
    assert d1["activity"]["latest_night"]["text"] == phrase + "。"
    assert d1["prompt_pool"] == [phrase + "。"]
    assert getattr(d1["prompt_pool"][0], "event_ids") == {"mid:m1"}
    rows1 = themes.extract_prompts(d1)
    assert all(row["text"] != phrase for row in rows1), "单次原话保留真实事件数 1，但不升为“常说”气泡"
    assert themes._prompt_records(d1) == [(phrase + "。", ("mid:m1",))]

    # 同一事件的派生引用（凌晨 text / 无事件旧池视图）不再叠加频次。
    legacy = {"prompt_pool": [phrase + "。"], "activity": {"latest_night": {"text": phrase + "。"}},
              "projects": {"top": [{"quotes": [phrase + "。"]}]}}
    assert all(row["text"] != phrase for row in themes.extract_prompts(legacy))

    _make_db(tmp_path / "two" / ".pam" / "pam.db", [
        ("m1", "user", phrase + "。", {"origin": "chat"}, _ts(20, 10)),
        ("m2", "user", phrase + "。", {"origin": "chat"}, _ts(20, 11)),
    ], [("chat", "m", 10, 1, _ts(20, 11, 1), "chat.main")])
    d2 = _scan(tmp_path / "two", monkeypatch)
    assert getattr(d2["prompt_pool"][0], "event_ids") == {"mid:m1", "mid:m2"}
    final = themes.build(d2, call=lambda *a, **kw: (_ for _ in ()).throw(AssertionError("零散记录不发主题模型")))
    assert next(row for row in final["prompts"] if row["text"] == phrase)["count"] == 2


def test_repeated_phrase_inside_one_raw_counts_one_event(tmp_path, monkeypatch):
    phrase = "先读配置再改代码"
    raw = phrase + "。" + phrase + "。"
    _make_db(tmp_path / "repeat" / ".pam" / "pam.db", [
        ("m1", "user", raw, {"origin": "chat"}, _ts(20, 10)),
    ], [("chat", "m", 10, 1, _ts(20, 10, 1), "chat.main")])
    data = _scan(tmp_path / "repeat", monkeypatch)
    assert themes.extract_prompts(data) == [], "同一消息原文里重复两次仍只有一个事件，不满足常说阈值"
    assert themes._prompt_records(data) == [(raw, ("mid:m1",))]

    # 同一事件跨两个 raw 写同一短语也只计一次。
    same = {"prompt_pool": [raw, phrase + "！"],
            privacy.PROMPT_EVENT_INDEX_KEY: {raw: ["m_same"], phrase + "！": ["m_same"]}}
    assert themes.extract_prompts(same) == []
    assert all(ids == ("m_same",) for _text, ids in themes._prompt_records(same))


def test_prompt_event_index_survives_json_state_reload_and_language_reuse(tmp_path):
    phrase = "先读配置再改代码"
    db = tmp_path / ".pam" / "pam.db"
    _make_db(db, [
        ("m1", "user", phrase + "。", {"origin": "chat"}, _ts(20, 10)),
        ("m2", "user", phrase + "。", {"origin": "chat"}, _ts(20, 11)),
    ], [("chat", "m", 10, 1, _ts(20, 11, 1), "chat.main")])
    data = census.scan(home=tmp_path, year=2026, tz="UTC", workers=1, cache=False, ctx=None)
    app = SimpleNamespace(cfg=SimpleNamespace(data_dir=tmp_path / "data"))
    rpc._remember(app, {}, census=data, narrative={}, semantic={}, themes={}, angles={}, labels=[],
                  art={}, lang="zh", year=2026, generated_at="", meta={})
    raw_state = rpc.state_path(app).read_text(encoding="utf-8")
    loaded = rpc.load_state(app)
    stored = loaded["census"]
    assert stored[privacy.PROMPT_EVENT_INDEX_KEY] == {phrase + "。": ["mid:m1", "mid:m2"]}
    assert isinstance(stored["prompt_pool"][0], str)
    assert next(row for row in themes.extract_prompts(stored) if row["text"] == phrase)["count"] == 2
    en = rpc._census_in_language(stored, "en")
    assert next(row for row in themes.extract_prompts(en) if row["text"] == phrase)["count"] == 2

    public = rpc._public_census_view(stored)
    assert privacy.PROMPT_EVENT_INDEX_KEY not in public
    assert "mid:m1" not in json.dumps(public, ensure_ascii=False)
    from pam.annual_report import render
    html = render.render_html(public, {"lang": "zh", "engine": "offline"}, themes={"themes": [], "prompts": []})
    assert privacy.PROMPT_EVENT_INDEX_KEY not in html and "mid:m1" not in html
    assert "mid:m1" in raw_state  # 仅内部 state 持久化，便于复用；不是公开返回/HTML


def test_strict_no_project_with_corpus_asks_theme_model_and_empty_material_skips():
    from tests.annual_report.test_themes_v33 import _census

    strict = _census(["先把发版脚本跑一遍再谈其他", "把交付物整理成一份文档"])
    strict["projects"] = {"count": 0, "identity_schema": census.PROJECT_IDENTITY_SCHEMA, "top": []}
    calls = []
    out = themes.build(strict, call=lambda prompt: calls.append(prompt) or "{}", semantic={})
    # 没有具名项目但有真实原话：真模型模式必须带上 corpus_samples 请模型归纳；
    # 模型回包不可用时仍退回确定性离线主题（engine 如实记 offline）。
    assert calls and "corpus_samples" in calls[0]
    assert all("corpus_samples" in prompt for prompt in calls), "正式与格式修复请求都要带上真实原话素材"
    assert out["engine"] == "offline"
    assert out["themes"], "有真实零散原话时仍走既有确定性主题"
    assert out["prompts"] == []

    calls.clear()
    empty = {**strict, "prompt_pool": [], "activity": {}}
    out_empty = themes.build(empty, call=lambda prompt: calls.append(prompt) or "{}", semantic={})
    assert calls == [] and out_empty["themes"] == [] and out_empty["engine"] == "offline"


def test_versions_and_durable_tool_marker():
    assert census.CENSUS_VERSION == 24 and scan_cache.CACHE_SCHEMA == 15
    assert not census.census_is_current({"censused_with": 22, "projects": {"identity_schema": census.PROJECT_IDENTITY_SCHEMA}})
    assert not census.census_is_current({"censused_with": 21, "projects": {"identity_schema": census.PROJECT_IDENTITY_SCHEMA}})
    assert not census.census_is_current({"censused_with": 18})
    assert not census.census_is_current({"censused_with": 12})
    assert not census.census_is_current({"censused_with": 11})
    seen = []
    app = SimpleNamespace(session_store=SimpleNamespace(
        message_meta_set=lambda mids, values, **kw: (seen.append((mids, values, kw)), 1)[1]))
    ctx = SimpleNamespace(session_id="s1", turn={"user_mid": "msg_real"})
    from pam.tools.annual_report import _mark_control_input

    boundary = _mark_control_input(app, ctx, "generate")
    assert boundary["session_id"] == "s1" and boundary["user_mid"] == "msg_real"
    assert isinstance(boundary["captured_at"], float)
    assert seen == [(["msg_real"], {privacy.REPORT_CONTROL_META_KEY: "generate"}, {"role": "user"})]
    missing = _mark_control_input(app, SimpleNamespace(session_id="s2", turn={}), "generate")
    assert missing["session_id"] == "s2" and missing["user_mid"] == ""
    assert isinstance(missing["captured_at"], float)
    assert _mark_control_input(SimpleNamespace(), SimpleNamespace(session_id="", turn={}), "generate") is None


def test_zero_row_marker_write_warns_and_keeps_immediate_boundary(caplog):
    from pam.tools.annual_report import _mark_control_input

    app = SimpleNamespace(session_store=SimpleNamespace(message_meta_set=lambda *a, **kw: 0))
    ctx = SimpleNamespace(session_id="s1", turn={"user_mid": "m1"})
    with caplog.at_level(logging.WARNING, logger="pam.tools.annual_report"):
        boundary = _mark_control_input(app, ctx, "generate")
    assert boundary["session_id"] == "s1" and boundary["user_mid"] == "m1"
    assert any("未持久化" in r.getMessage() and "returned=0" in r.getMessage() for r in caplog.records)


class _HostExplodingLLM:
    def __init__(self, exc, cfg):
        self.exc = exc
        self.cfg = cfg
        self.attempts = 0

    async def chat(self, messages, *, role, **kw):
        self.attempts += 1
        raise self.exc


class _HostOkLLM(_HostExplodingLLM):
    async def chat(self, messages, *, role, **kw):
        self.attempts += 1
        return LLMResult(text="", finish_reason="length", usage={"completion_tokens": 3})


def _run_threaded(app, coro, *, timeout):
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result(timeout=timeout)


def test_kind_caller_classifies_host_errors_once_and_resets_between_calls(monkeypatch):
    cfg = KindCfg(kind="annual_report.semantics", role="subagent", call_retry=CallRetry(max=2, on=("timeout",)))
    monkeypatch.setattr("pam.model.llm_kinds.kind_cfg", lambda app, kind: cfg)
    monkeypatch.setattr(rpc, "_run_in_loop", _run_threaded)
    boom = _HostExplodingLLM(RuntimeError("host bridge down"), cfg)
    caller = rpc._KindCaller(SimpleNamespace(llm=boom), "annual_report.semantics")
    assert caller("p", system="") is None
    assert caller.calls == 1 and boom.attempts == 1 and caller.last_error_kind == "service_error"

    class PrivacyBlocked(RuntimeError):
        pass

    denied = _HostExplodingLLM(PrivacyBlocked("privacy boundary"), cfg)
    caller = rpc._KindCaller(SimpleNamespace(llm=denied), "annual_report.semantics")
    assert caller("p", system="") is None
    assert caller.calls == 1 and denied.attempts == 1 and caller.last_error_kind == "privacy_denied"

    # 成功但空正文不伪造错误类别；下一次调用前会清空上一次的失败状态。
    ok = _HostOkLLM(RuntimeError("unused"), cfg)
    caller = rpc._KindCaller(SimpleNamespace(llm=ok), "annual_report.semantics")
    caller.last_error_kind = "service_error"
    assert caller("p", system="") is None
    assert caller.last_error_kind is None and caller.finish_reason == "length"


def test_kind_caller_retries_zero_overrides_configured_call_retry(monkeypatch):
    cfg = KindCfg(kind="annual_report.semantics", role="subagent",
                  call_retry=CallRetry(max=2, on=("timeout",), backoff_s=0.0))
    monkeypatch.setattr("pam.model.llm_kinds.kind_cfg", lambda app, kind: cfg)
    monkeypatch.setattr(rpc, "_run_in_loop", _run_threaded)
    llm = _HostExplodingLLM(LLMError("timeout", None, "timeout"), cfg)
    caller = rpc._KindCaller(SimpleNamespace(llm=llm), "annual_report.semantics")
    assert caller("p", system="", retries=0) is None
    assert llm.attempts == 1 and caller.last_error_kind == "service_error"
    # 对照：不传本次覆盖时按登记的 max=2 额外重试，共 3 次。
    llm2 = _HostExplodingLLM(LLMError("timeout", None, "timeout"), cfg)
    caller2 = rpc._KindCaller(SimpleNamespace(llm=llm2), "annual_report.semantics")
    assert caller2("p", system="") is None
    assert llm2.attempts == 3 and caller2.last_error_kind == "service_error"


def _theme_model_census():
    return {
        "year": 2026, "language": "zh", "sessions": {"total": 2},
        "projects": {"identity_schema": census.PROJECT_IDENTITY_SCHEMA, "count": 1, "top": [
            {"project_id": "p1", "name": "核心仓", "sessions": 2, "tokens": 2,
             "quotes": ["把测试补齐再发版", "把说明文档整理出来"]}]},
        "activity": {}, "prompt_pool": ["把测试补齐再发版", "把说明文档整理出来"],
    }


def _theme_payload():
    return json.dumps({"year": 2026, "themes": [
        {"title": "核心仓的测试与收尾", "summary": "先补测试再发版，把核心仓的收尾做扎实。", "projects": [0]},
        {"title": "说明文档的整理", "summary": "把说明文档整理出来，方便后续查阅与交接。", "projects": [0]},
    ]}, ensure_ascii=False)


class _StageCall:
    def __init__(self, replies, *, error_kind=None, finish_reason=None):
        self.replies = list(replies)
        self.error_kind = error_kind
        self.last_error_kind = None
        self.finish_reason = finish_reason
        self.calls = []

    def __call__(self, prompt, **kw):
        self.calls.append((prompt, kw))
        reply = self.replies.pop(0) if self.replies else None
        self.last_error_kind = self.error_kind if reply is None else None
        return reply


def test_theme_stage_privacy_and_service_fail_once_without_repair():
    c = _theme_model_census()
    for reason in ("privacy_denied", "service_error"):
        caller = _StageCall([None], error_kind=reason)
        sink = {}
        themes_doc, engine = themes._pick_themes(c, {}, caller, diagnostic=sink)
        assert engine == "offline" and themes_doc
        assert len(caller.calls) == 1 and "retries" not in caller.calls[0][1]
        assert sink["attempted"] is True and sink["fallback_reason"] == reason
        assert sink["parse_result"] == "not_attempted" and sink["accepted_slots"] == 0


def test_theme_stage_invalid_json_repairs_once_and_can_recover():
    c = _theme_model_census()
    repaired = _StageCall(["这不是 JSON", _theme_payload()], finish_reason="stop")
    sink = {}
    out, engine = themes._pick_themes(c, {}, repaired, diagnostic=sink)
    assert engine == "llm" and len(out) == 2
    assert len(repaired.calls) == 2 and repaired.calls[1][1].get("retries") == 0
    assert "这不是 JSON" not in repaired.calls[1][0] and "核心仓" in repaired.calls[1][0]
    assert sink["parse_result"] == "ok" and sink["accepted_slots"] == 2 and sink["fallback_reason"] is None

    still_bad = _StageCall(["这不是 JSON", "仍不是 JSON", "还是不是 JSON"], finish_reason="stop")
    sink = {}
    out, engine = themes._pick_themes(c, {}, still_bad, diagnostic=sink)
    assert engine == "offline" and len(still_bad.calls) == 3
    assert sink["parse_result"] == "invalid_json" and sink["fallback_reason"] == "invalid_json"


def test_theme_stage_internal_type_error_is_service_failure_not_signature_retry():
    c = _theme_model_census()
    calls = []

    def bad(prompt):
        calls.append(prompt)
        raise TypeError("inside call body")

    sink = {}
    out, engine = themes._pick_themes(c, {}, bad, diagnostic=sink)
    assert engine == "offline" and out and len(calls) == 1
    assert sink["fallback_reason"] == "service_error" and sink["accepted_slots"] == 0


def test_old_version_derived_material_is_not_restored_on_relabel():
    from tests.annual_report.test_rpc_v33 import CENSUS

    old = json.loads(json.dumps(CENSUS))
    old["censused_with"] = 9
    stripped = rpc._strip_material(old)
    state = {
        "census": dict(old),
        "semantics": {"latest_night": {"date": "2026-12-21", "local_time": "01:00", "quote": "旧版控制句"}},
        "themes": {"prompts": [{"text": "旧版控制句", "count": 2}]},
    }
    _source, semantic, themes_doc = rpc._rebuild_derived(
        rpc._census_in_language(stripped, "en"), state, lang="en", ctx=None)
    assert "旧版控制句" not in json.dumps([semantic, themes_doc], ensure_ascii=False)
    assert themes_doc["prompts"] == []


def test_renderer_strips_internal_prompt_event_index_from_stored_census():
    stored = {
        "schema": 1,
        "prompt_pool": ["旧版控制句"],
        privacy.PROMPT_EVENT_INDEX_KEY: {"旧版控制句": ["mid:secret1"]},
    }
    blob = json.dumps(render.boot_payload(stored, {}), ensure_ascii=False)
    assert privacy.PROMPT_EVENT_INDEX_KEY not in blob and "mid:secret1" not in blob
