# 每轮固定开销与写库次数（claude/fix-perf-turn）：工具归属索引、技能列表按文件指纹缓存（文件变了会刷新）、空事务不开、没变的人格快照不重写、选项卡一次落库。
import os
import time
from dataclasses import replace

from pam.base import yamlish
from pam.modules import Modules, _match_tool


def put_skill(app, name: str, desc: str = "d", body: str = "# x\n", **extra):
    d = app.skills.root / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "skill.yaml").write_text(yamlish.dumps({"name": name, "title": name, "description": desc, "category": "Writing", "include_in_prompt": True, **extra}))
    (d / "SKILL.md").write_text(body)
    return d


def age(d, secs: float = 60):
    """把时间戳拨回去：新写的文件 mtime 离现在不到 1 秒时缓存按「可能同刻再改」处理、不记，测缓存命中要先拨旧。"""
    t = time.time() - secs
    for f in ("skill.yaml", "SKILL.md"):
        os.utime(d / f, (t, t))


def count_writes(db):
    """数 DB.write 开的独立事务（嵌套并进外层的不算）。"""
    box = {"n": 0}
    orig = db.write

    def counting():
        if not db.conn.in_transaction:
            box["n"] += 1
        return orig()

    db.write = counting
    return box, lambda: setattr(db, "write", orig)


# ---------- 工具归属索引 ----------
def test_owner_memo_matches_linear_scan_and_resets_on_new_specs(app):
    m: Modules = app.modules
    names = ["file.read", "exec", "browser.open", "feed", "feed.list", "nope.nothing", "message.use"]
    ref = {n: next((s.id for s in m.specs.values() if _match_tool(s.owns.get("tools", ()), n)), None) for n in names}
    for _ in range(2):  # 第二遍走缓存，结果不变
        assert {n: m.owner_of_tool(n) for n in names} == ref
    assert m._owner_memo  # 确实记下了
    victim = next(s for s in m.specs.values() if s.owns.get("tools"))
    pat = victim.owns["tools"][0]
    probe = pat + "zz" if pat.endswith(".") else pat
    assert m.owner_of_tool(probe) == victim.id
    specs = dict(m.specs)
    specs[victim.id] = replace(victim, owns={**victim.owns, "tools": ()})
    m.specs = specs  # 换注册表：旧结果不能留着
    assert m.owner_of_tool(probe) != victim.id


def test_owner_memo_is_bounded(app):
    m = app.modules
    for i in range(9000):
        m.owner_of_rpc(f"x.method{i}")
    assert len(m._owner_memo) <= 8192


# ---------- 技能列表缓存 ----------
def test_skill_list_cache_hit_then_refresh_on_change(app, monkeypatch):
    d = put_skill(app, "perf_skill", desc="旧描述")
    age(d)
    loads = []
    real = yamlish.loads
    monkeypatch.setattr(yamlish, "loads", lambda t: (loads.append(1) if "perf_skill" in t else None) or real(t))
    first = next(s for s in app.skills.list(include_retired=True) if s["name"] == "perf_skill")
    assert first["description"] == "旧描述" and len(loads) == 1
    again = next(s for s in app.skills.list(include_retired=True) if s["name"] == "perf_skill")
    assert again["description"] == "旧描述" and len(loads) == 1  # 没变：没再解析
    # 内容变了（长度也变）：刷新，revision 跟着变
    put_skill(app, "perf_skill", desc="新描述，长一些", body="# y\n更多正文\n")
    third = next(s for s in app.skills.list(include_retired=True) if s["name"] == "perf_skill")
    assert third["description"] == "新描述，长一些" and third["revision"] != first["revision"] and len(loads) == 2


def test_skill_list_cache_same_size_edit_with_new_mtime_refreshes(app):
    d = put_skill(app, "perf_same", desc="aaaa")
    age(d)
    assert next(s for s in app.skills.list(include_retired=True) if s["name"] == "perf_same")["description"] == "aaaa"
    put_skill(app, "perf_same", desc="bbbb")  # 同样长度
    age(d, 30)  # 时间戳不同（真实编辑 mtime 一定走）
    assert next(s for s in app.skills.list(include_retired=True) if s["name"] == "perf_same")["description"] == "bbbb"


def test_skill_list_cache_racy_fresh_write_is_never_stale(app):
    """刚写的文件（mtime 离现在不到 1 秒）不进缓存：同大小紧接着改写、时间戳不变也读得到新内容。"""
    d = put_skill(app, "perf_racy", desc="aaaa")
    app.skills.list(include_retired=True)
    st = (d / "skill.yaml").stat()
    put_skill(app, "perf_racy", desc="bbbb")
    os.utime(d / "skill.yaml", ns=(st.st_atime_ns, st.st_mtime_ns))  # 极端：mtime 回到上一次
    os.utime(d / "SKILL.md", ns=(st.st_atime_ns, st.st_mtime_ns))
    assert next(s for s in app.skills.list(include_retired=True) if s["name"] == "perf_racy")["description"] == "bbbb"


def test_skill_list_cache_drops_deleted_and_broken(app):
    d = put_skill(app, "perf_gone")
    age(d)
    assert any(s["name"] == "perf_gone" for s in app.skills.list(include_retired=True))
    (d / "SKILL.md").unlink()
    assert not any(s["name"] == "perf_gone" for s in app.skills.list(include_retired=True))
    (d / "SKILL.md").write_text("# back\n")
    assert any(s["name"] == "perf_gone" for s in app.skills.list(include_retired=True))
    (d / "skill.yaml").write_bytes(b"name: perf_gone\ntitle: \xc0\xc1\n")  # 坏了：只跳过这一个，缓存不能还给旧的
    assert not any(s["name"] == "perf_gone" for s in app.skills.list(include_retired=True))


def test_catalog_line_skips_directory_when_not_resident(app, monkeypatch):
    called = []
    monkeypatch.setattr(app.inspiration, "directory", lambda: called.append(1) or [("a", "A")])
    assert app.skills.catalog_line() == ""  # 默认 prompt_list.catalog_chars=0：不常驻
    assert not called


# ---------- 写库次数 ----------
def test_kv_del_missing_key_opens_no_write(app):
    box, undo = count_writes(app.db)
    try:
        app.db.kv_del("perf:absent")
        app.db.kv_set("perf:absent", None)
        assert box["n"] == 0
        app.db.kv_set("perf:k", "1")
        assert box["n"] == 1
        app.db.kv_del("perf:k")
        assert box["n"] == 2 and app.db.kv_get("perf:k") is None
    finally:
        undo()


def test_persona_changes_unchanged_writes_nothing_and_changed_writes_once(app):
    sid = "perf-sess"
    app.persona.changes(sid)  # 第一轮：记基线
    box, undo = count_writes(app.db)
    try:
        assert app.persona.changes(sid) == []
        assert box["n"] == 0  # 没变且本会话已在索引最后：什么都不写
        app.persona.changes("perf-other")
        n_other = box["n"]
        assert n_other == 1  # 新会话：快照和索引同一个事务
        app.persona.changes(sid)
        assert box["n"] == n_other + 1  # 没变但顺序要挪到最后：只写索引
    finally:
        undo()
    idx = app.db.kv_get("persona_snap_index")
    assert idx.index("perf-other") < idx.index(sid)


def test_hybrid_turn_finished_opens_no_write_when_off(app, monkeypatch):
    app.modules.set("desk_hybrid", False)
    monkeypatch.setattr(app.hybrid.options, "runtime", "cloud")
    assert not app.hybrid.enabled and not app.hybrid.local
    box, undo = count_writes(app.db)
    try:
        app.hybrid.turn_finished("main", "done")
        assert box["n"] == 0
    finally:
        undo()


def test_option_card_is_one_insert_and_one_event(app):
    sid = app.session_store.new_session("main") if hasattr(app.session_store, "new_session") else "main"
    mid = app.session_store.add_message(sid, "assistant", "你想选哪个？")
    events = []
    app.bus.observe(lambda ev: events.append(ev["event"]))
    box, undo = count_writes(app.db)
    try:
        ev = app.presentations.create_attached("option", {"prompt": "", "options": [{"text": "甲"}, {"text": "乙"}]}, sid, mid)
    finally:
        undo()
    assert box["n"] == 2  # 一次插卡 + 一条 delta.presentation 事件（原来是插卡、补会话、挂消息、发事件四次）
    assert events.count("delta.presentation") == 1
    assert ev["host_message_id"] == mid and ev["inline"] is True
    rows = app.presentations.for_message(mid)
    assert len(rows) == 1 and rows[0]["session_id"] == sid
    box, undo = count_writes(app.db)
    try:
        assert app.presentations.attach_ids([rows[0]["presentation_id"]], sid, mid) == []  # 已挂好：不重复挂、不开写事务
    finally:
        undo()
    assert box["n"] == 0
