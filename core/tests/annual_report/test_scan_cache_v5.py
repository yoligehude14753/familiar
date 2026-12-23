# scan_cache（CONTRACT v4.2 §6.1）单测：幂等键六项、切片无损往返、坏库/只读目录静默降级、并发不崩不串。
# 纪律：只用 tmp_path 造盘，不读真实 $HOME；断言都是定值或「调用次数」这类可证事实，不写「跑一遍看看」。
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from pathlib import Path

import pytest

from pam.annual_report import scan_cache
from pam.annual_report.types import Session, Usage, slices_to_dicts, usage_of

YEAR = 2026


# ---------------------------------------------------------------- 夹具

def _slice_session(session_id: str = "sess-1", *, project: str = "fam") -> Session:
    """一条「像真的」会话：三种模型、长上下文一轮、priority 档、两条真人原话——往返必须一字不差。"""
    s = Session(source="claude", agent="claude", session_id=session_id, path="/scan/a.jsonl",
                started_at=1_785_000_000.0, ended_at=1_785_003_600.0, cwd="/work/familiar",
                project=project, model="claude-sonnet-4-5", service_tier="standard", human=True, turns=3,
                user_texts=["帮我把 census 的 2× 虚高修掉", "别动 templates/wrapped.html"])
    s.push_slice(Usage(input=1_000, cached_input=250_000, cache_write=4_000, output=900),
                 model="claude-sonnet-4-5", long_context=True)
    s.push_slice(Usage(input=800, cached_input=0, cache_write=0, output=300), model="gpt-6")
    s.push_slice(Usage(input=120, cached_input=0, cache_write=0, output=60, reasoning=60),
                 model="deepseek-chat", service_tier="priority")
    return s


def _plain_session(session_id: str) -> Session:
    """没有任何切片的会话（估算轮 / 老数据）：`slices` 空元组，`estimated` 为真。"""
    return Session(source="codex", agent="codex", session_id=session_id, path="/scan/b.jsonl",
                   started_at=1_786_000_000.0, ended_at=1_786_000_060.0, model="gpt-5.5",
                   estimated=True, turns=1, user_texts=["估算一下"])


def _source_file(tmp_path: Path, name: str = "a.jsonl", *, body: str = "{}\n") -> Path:
    path = tmp_path / "src" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


def _db(tmp_path: Path) -> Path:
    return scan_cache.cache_path(tmp_path / "data")


def _raw(db: Path) -> sqlite3.Connection:
    return sqlite3.connect(str(db))


# ---------------------------------------------------------------- 命中 / 未命中

def test_first_call_misses_and_stores_then_hits(tmp_path):
    scan_cache.reset_stats()  # 进程内全局计数器：先清零，别吃别的用例留下的 hit/miss
    db = _db(tmp_path)
    src = _source_file(tmp_path)
    expected = [_slice_session(), _plain_session("sess-2")]
    calls = []

    def parse() -> list[Session]:
        calls.append(1)
        return expected

    first = scan_cache.get_or_parse(db, source_id="claude", path=src, year=YEAR, parse=parse)
    assert len(calls) == 1, "首次必须真的去解析"
    assert first == expected

    second = scan_cache.get_or_parse(db, source_id="claude", path=src, year=YEAR, parse=parse)
    assert len(calls) == 1, "第二次必须命中缓存，parse() 不许再被调用"
    assert second == expected
    assert db.exists()
    assert scan_cache.stats()["hit"] == 1 and scan_cache.stats()["miss"] == 1


def test_empty_result_is_a_hit_not_a_miss(tmp_path):
    """空列表是合法结论（这个文件在目标年里没有会话），必须被缓存住，不许每次都重解析。"""
    db = _db(tmp_path)
    src = _source_file(tmp_path, "empty.jsonl")
    calls = []

    def parse() -> list[Session]:
        calls.append(1)
        return []

    assert scan_cache.get_or_parse(db, source_id="claude", path=src, year=YEAR, parse=parse) == []
    assert scan_cache.get_or_parse(db, source_id="claude", path=src, year=YEAR, parse=parse) == []
    assert len(calls) == 1
    assert scan_cache.load(db, source_id="claude", path=src, year=YEAR) == []


def test_cache_none_passes_through_everything(tmp_path):
    """`cache=None`：四个函数全部直通，不建库、不计数。"""
    src = _source_file(tmp_path)
    expected = [_slice_session()]
    calls = []

    def parse() -> list[Session]:
        calls.append(1)
        return expected

    assert scan_cache.load(None, source_id="claude", path=src, year=YEAR) is None
    scan_cache.store(None, source_id="claude", path=src, year=YEAR, sessions=expected)  # 不抛
    scan_cache.store_many(None, [("claude", src, YEAR, expected)])  # 不抛
    assert scan_cache.get_or_parse(None, source_id="claude", path=src, year=YEAR, parse=parse) == expected
    assert scan_cache.get_or_parse(None, source_id="claude", path=src, year=YEAR, parse=parse) == expected
    assert len(calls) == 2, "cache=None 每次都要真的解析"
    assert not (tmp_path / "data").exists(), "cache=None 不许留下任何落盘物"


# ---------------------------------------------------------------- 幂等键六项

@pytest.mark.parametrize("change", ["mtime", "size", "year", "source"])
def test_any_key_part_change_misses(tmp_path, change):
    db = _db(tmp_path)
    src = _source_file(tmp_path)
    scan_cache.store(db, source_id="claude", path=src, year=YEAR, sessions=[_slice_session()])
    assert scan_cache.load(db, source_id="claude", path=src, year=YEAR) is not None

    if change == "mtime":
        st = src.stat()
        os.utime(src, ns=(st.st_atime_ns, st.st_mtime_ns + 1))  # 只动 1 纳秒：秒级 mtime 精度在这里会漏判
        assert scan_cache.load(db, source_id="claude", path=src, year=YEAR) is None
    elif change == "size":
        with src.open("a", encoding="utf-8") as fh:
            fh.write("{}\n")
        assert scan_cache.load(db, source_id="claude", path=src, year=YEAR) is None
    elif change == "year":
        assert scan_cache.load(db, source_id="claude", path=src, year=YEAR + 1) is None
    else:
        assert scan_cache.load(db, source_id="codex", path=src, year=YEAR) is None


def test_schema_ver_mismatch_on_row_misses(tmp_path):
    db = _db(tmp_path)
    src = _source_file(tmp_path)
    scan_cache.store(db, source_id="claude", path=src, year=YEAR, sessions=[_slice_session()])
    with _raw(db) as conn:
        conn.execute("UPDATE scan_cache SET schema_ver=?", (scan_cache.CACHE_SCHEMA + 7,))
        conn.commit()
    assert scan_cache.load(db, source_id="claude", path=src, year=YEAR) is None
    # 未命中后重解析覆盖写：新行必须是当前版本，且再去读就是命中
    scan_cache.store(db, source_id="claude", path=src, year=YEAR, sessions=[_slice_session()])
    with _raw(db) as conn:
        rows = conn.execute("SELECT schema_ver FROM scan_cache").fetchall()
    assert rows == [(scan_cache.CACHE_SCHEMA,)]
    assert scan_cache.load(db, source_id="claude", path=src, year=YEAR) is not None


def test_version_bump_wipes_whole_table(tmp_path):
    """库里的版本戳比 `CACHE_SCHEMA` 老 → 打开时整表清掉，绝不许把旧结构的行当新结构读。"""
    db = _db(tmp_path)
    src = _source_file(tmp_path)
    scan_cache.store(db, source_id="claude", path=src, year=YEAR, sessions=[_slice_session()])
    with _raw(db) as conn:
        conn.execute("UPDATE scan_cache_meta SET value=? WHERE key='schema_ver'", (str(scan_cache.CACHE_SCHEMA - 1),))
        conn.commit()
    scan_cache._forget(db)  # 模拟「新进程第一次打开这个老库」
    assert scan_cache.load(db, source_id="claude", path=src, year=YEAR) is None
    with _raw(db) as conn:
        assert conn.execute("SELECT COUNT(*) FROM scan_cache").fetchone() == (0,)
    assert scan_cache.load(db, source_id="claude", path=src, year=YEAR) is None


# ---------------------------------------------------------------- 往返无损

def test_roundtrip_is_lossless():
    """切片 / usage / user_texts / 各标量字段全部无损；缓存里**只有一份** usage（不另存第二份）。"""
    session = _slice_session()
    payload = scan_cache._dump([session])
    raw = json.loads(payload)[0]
    assert raw["slices"] == slices_to_dicts(session.slices)
    assert set(raw) == set(session.as_dict()), "字段名必须与 Session.as_dict 完全一致，不许自造"
    assert len(raw["slices"]) == 3 and len(session.slices) == 3

    back = scan_cache._loads(payload)
    assert back is not None and len(back) == 1
    got = back[0]
    assert got == session, "往返后整条 Session 必须逐字段相等"
    assert got.slices == session.slices
    assert [(s.model, s.service_tier, s.long_context) for s in got.slices] == [
        ("claude-sonnet-4-5", "standard", True), ("gpt-6", "standard", False), ("deepseek-chat", "priority", False)]
    assert got.slices[0].usage == Usage(input=1_000, cached_input=250_000, cache_write=4_000, output=900)
    assert got.user_texts == session.user_texts
    assert got.usage == usage_of(got.slices) == session.usage, "I1 不变量跨缓存仍然成立"
    assert got.service_tier == "standard" and got.long_context is False and got.human is True
    assert got.estimated is False and got.turns == 3


def test_roundtrip_keeps_no_slice_session(tmp_path):
    """估算会话（无切片、`estimated=True`）：往返不许凭空长出切片。"""
    db = _db(tmp_path)
    src = _source_file(tmp_path)
    session = _plain_session("plain-1")
    scan_cache.store(db, source_id="codex", path=src, year=YEAR, sessions=[session])
    got = scan_cache.load(db, source_id="codex", path=src, year=YEAR)
    assert got == [session]
    assert got[0].slices == () and got[0].estimated is True


def test_store_many_writes_all_rows(tmp_path):
    db = _db(tmp_path)
    entries = []
    expected = {}
    for i in range(5):
        src = _source_file(tmp_path, f"m{i}.jsonl")
        sessions = [_slice_session(f"sess-{i}")]
        entries.append(("claude", src, YEAR, sessions))
        expected[str(src)] = sessions
    scan_cache.store_many(db, entries)
    for src, sessions in expected.items():
        assert scan_cache.load(db, source_id="claude", path=Path(src), year=YEAR) == sessions


# ---------------------------------------------------------------- 降级

def test_corrupt_cache_file_falls_back(tmp_path):
    """缓存文件被写坏（并当成新进程首次打开）：不抛、回落直连解析，且能自愈（挪走坏库后重建，下一次就是命中）。"""
    db = _db(tmp_path)
    src = _source_file(tmp_path)
    expected = [_slice_session()]
    calls = []

    def parse() -> list[Session]:
        calls.append(1)
        return expected

    scan_cache.get_or_parse(db, source_id="claude", path=src, year=YEAR, parse=parse)  # 先写出一份好缓存
    assert len(calls) == 1
    scan_cache._forget(db)  # 先关掉本进程的连接（收尾时 SQLite 会把 WAL 落盘，顺序反了就白改）
    db.write_bytes(b"\x00\xffnot a sqlite file at all" * 40)  # 写垃圾字节
    for suffix in ("-wal", "-shm"):
        (db.parent / (db.name + suffix)).unlink(missing_ok=True)  # 连 WAL 一起清掉：真·坏库

    got = scan_cache.get_or_parse(db, source_id="claude", path=src, year=YEAR, parse=parse)
    assert got == expected and len(calls) == 2, "坏缓存必须静默降级成直连解析"
    assert scan_cache.get_or_parse(db, source_id="claude", path=src, year=YEAR, parse=parse) == expected
    assert len(calls) == 2, "自愈后的第二次必须是命中"
    assert scan_cache.load(db, source_id="claude", path=src, year=YEAR) == expected
    assert scan_cache.stats()["skip"] >= 1, "坏库那一刻要记成「缓存不可用」而不是命中"


def test_garbage_row_payload_degrades_to_miss(tmp_path):
    """行还在、payload 却是垃圾：`load` 返回 None（未命中），不许抛 json 的错。"""
    db = _db(tmp_path)
    src = _source_file(tmp_path)
    scan_cache.store(db, source_id="claude", path=src, year=YEAR, sessions=[_slice_session()])
    with _raw(db) as conn:
        conn.execute("UPDATE scan_cache SET payload='{not json'")
        conn.commit()
    assert scan_cache.load(db, source_id="claude", path=src, year=YEAR) is None


def test_readonly_cache_dir_does_not_raise(tmp_path):
    """缓存目录只读：写不进就不写，解析结果照旧（不许抛）。"""
    data_dir = tmp_path / "data"
    db = scan_cache.cache_path(data_dir)
    src = _source_file(tmp_path)
    expected = [_slice_session()]
    calls = []

    def parse() -> list[Session]:
        calls.append(1)
        return expected

    scan_cache.store(db, source_id="claude", path=src, year=YEAR, sessions=expected)
    calls.clear()
    os.chmod(db, 0o400)  # 库文件本身不可写：WAL 起不来，写入必须静默失败
    os.chmod(db.parent, 0o500)
    try:
        st = src.stat()
        os.utime(src, ns=(st.st_atime_ns, st.st_mtime_ns + 1))  # 强制 miss（源文件目录是可写的）
        assert scan_cache.get_or_parse(db, source_id="claude", path=src, year=YEAR, parse=parse) == expected
        assert len(calls) == 1
        scan_cache.store(db, source_id="claude", path=src, year=YEAR, sessions=expected)  # 不抛
        scan_cache.store_many(db, [("claude", src, YEAR, expected)])  # 不抛
    finally:
        os.chmod(db.parent, 0o700)
        os.chmod(db, 0o600)


def test_missing_source_file_is_a_miss_not_a_crash(tmp_path):
    """源文件已消失：无指纹 → 未命中 → 直连解析（解析器自己会给 []），也不写缓存。"""
    db = _db(tmp_path)
    gone = tmp_path / "src" / "gone.jsonl"
    assert scan_cache.load(db, source_id="claude", path=gone, year=YEAR) is None
    scan_cache.store(db, source_id="claude", path=gone, year=YEAR, sessions=[_slice_session()])  # 不抛、不落行
    assert scan_cache.load(db, source_id="claude", path=gone, year=YEAR) is None


def test_broken_cache_path_shape_is_passthrough(tmp_path):
    """传了个认不出的对象 → 按关掉缓存处理（等价直通），不许抛。"""
    src = _source_file(tmp_path)
    expected = [_plain_session("x")]
    got = scan_cache.get_or_parse(object(), source_id="codex", path=src, year=YEAR, parse=lambda: expected)
    assert got == expected
    assert scan_cache.load(object(), source_id="codex", path=src, year=YEAR) is None


# ---------------------------------------------------------------- 并发

def test_eight_threads_times_twenty_files(tmp_path):
    """8 线程 × 20 文件并发扫：不崩、不串数据；并发写完之后顺序再扫一遍必须全是命中。"""
    db = _db(tmp_path)
    files = [_source_file(tmp_path, f"c{i}.jsonl", body=f'{{"i":{i}}}\n') for i in range(20)]
    expected = {str(p): [_slice_session(f"sess-{i}"), _plain_session(f"plain-{i}")] for i, p in enumerate(files)}
    parse_calls: dict[str, int] = {}
    lock = threading.Lock()

    def parse_for(path: Path):
        def parse() -> list[Session]:
            with lock:
                parse_calls[str(path)] = parse_calls.get(str(path), 0) + 1
            time.sleep(0.002)  # 放大竞争窗口，逼出「同一文件两个线程同时解析」的竞态
            return expected[str(path)]
        return parse

    errors: list[BaseException] = []
    seen: list[list[Session]] = []

    def worker() -> None:
        try:
            local = [scan_cache.get_or_parse(db, source_id="claude", path=p, year=YEAR, parse=parse_for(p))
                     for p in files]
            with lock:
                seen.append(local)
        except BaseException as exc:  # noqa: BLE001 - 并发下任何异常都要被抓上来断言，不许静默
            with lock:
                errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)

    assert not any(t.is_alive() for t in threads), "线程不许挂死"
    assert errors == [], f"并发下抛了：{errors!r}"
    assert len(seen) == 8
    for local in seen:  # 不串数据：每个线程拿到的 20 条结果都得与期望一致
        assert local == [expected[str(p)] for p in files]
    # 并发首扫允许「同一文件被两个线程同时解析」（都是 miss，各自写同一主键，最后落一份），
    # 但**不许**出现某个文件谁都没解析、也不许解析次数离谱（每个线程最多一次 = 8）。
    assert set(parse_calls) == {str(p) for p in files}
    assert max(parse_calls.values()) <= 8, f"解析次数异常放大：{parse_calls!r}"

    # 顺序再扫一遍 = 二次扫盘：全部命中，parse 一次都不许再被调
    before = dict(parse_calls)
    for p in files:
        assert scan_cache.get_or_parse(db, source_id="claude", path=p, year=YEAR, parse=parse_for(p)) == expected[str(p)]
    assert parse_calls == before, "并发写完之后，二次扫描必须 100% 命中"
    assert scan_cache.stats()["hit"] >= 20

    # 并发命中：8 线程再各扫一遍，结果一致且不许新解析
    seen.clear()
    errors.clear()
    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert errors == [] and len(seen) == 8
    for local in seen:
        assert local == [expected[str(p)] for p in files]
    assert parse_calls == before, "并发命中路径不许回落到解析"


# ---------------------------------------------------------------- 性能

def test_hit_overhead_is_sub_millisecond(tmp_path):
    """命中时的单文件开销：目标 < 1ms 量级（这里给 1.5ms 的宽松上限，防 CI 抖动误报）。"""
    db = _db(tmp_path)
    src = _source_file(tmp_path)
    expected = [_slice_session(), _plain_session("p")]
    scan_cache.store(db, source_id="claude", path=src, year=YEAR, sessions=expected)

    runs = 500
    start = time.perf_counter()
    for _ in range(runs):
        assert scan_cache.load(db, source_id="claude", path=src, year=YEAR) == expected
    per_hit_ms = (time.perf_counter() - start) / runs * 1000
    print(f"scan_cache hit: {per_hit_ms * 1000:.1f} µs/文件（{runs} 次）")
    assert per_hit_ms < 1.5, f"命中开销 {per_hit_ms:.3f} ms，太慢"


def test_default_cache_path_layout(tmp_path, monkeypatch):
    assert scan_cache.cache_path(tmp_path) == tmp_path / "annual_report" / "scan_cache.sqlite"
    monkeypatch.setenv("PAM_HOME", str(tmp_path / "home"))
    assert scan_cache.cache_path() == tmp_path / "home" / "annual_report" / "scan_cache.sqlite"
    assert scan_cache.CACHE_SCHEMA >= 5  # v5 起逐段目录/隐私归属与原话时间；v6 再清旧权限污染解析缓存


def test_pre_remote_census_requires_rescan(tmp_path):
    from pam.annual_report import census
    data = census.scan(home=tmp_path, year=YEAR, workers=1, cache=False)
    assert census.census_is_current(data)
    assert not census.census_is_current({**data, 'censused_with': 18})
