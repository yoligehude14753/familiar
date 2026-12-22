# 原件 + 分段（recognition.py 的 media_origins / media_parts，[media_text] origin_parts 默认开）：
# 一份 12 分钟的录音分几段传上来仍算一份原件——覆盖按区间并集算（不是把各段时长相加），缺哪段能列出来，
# 同一段重投因为内容 sha256 / content_hash 相同写 0 行，part 行按主键 upsert。
# 另外两条是兼容底线：旧端（不带 meta.origin / meta.part）行为照旧；显式配成 origin_parts = false 时，同一输入的全部产物与今天逐字节相同。
# 测：三段对齐成一份原件（含采样守恒与区间无缝两条验收）、缺中间一段、同段重投、旧端、关着时全等、区间并集算法本身。
from __future__ import annotations

import json
import re
import struct

from pam.ingest import media_text, recognition
from test_media_text import REC, asr, obs, over  # noqa: F401  （asr 是夹具）

ORIGIN = {"id": "rec-2026-12-13-a", "content_ver": 3, "dur_ms": 6000}  # 6 秒的原件，分三段、每段 2 秒
SPANS = {1: (0, 2000), 2: (2000, 4000), 3: (4000, 6000)}


def pcm(seconds: float, level: int = 3000) -> bytes:
    """一段 16 kHz 单声道 PCM；level 不一样内容就不一样（不同段本来就该是不同的音频）。"""
    n = int(media_text.RATE * seconds)
    return struct.pack(f"<{n}h", *(([level, -level] * (n // 2)) + [level] * (n % 2)))


def push(app, name: str, *, seconds: float = 2, origin: dict | None = None, part: dict | None = None, lv: int = 0,
         at_ms: float = 1_766_000_000_000, duration_ms: int | None = None) -> None:
    """设备采集的一段：名字、时长、可选的原件 / 段说明。时间给死（非 fresh），正文里那行就与时钟无关，好逐字节比对。"""
    meta = {"kind": "audio", "name": f"{name}.m4a", "observed_at": at_ms, "fresh": False,
            "duration_ms": int(seconds * 1000) if duration_ms is None else duration_ms}
    if origin is not None:
        meta["origin"] = origin
    if part is not None:
        meta["part"] = part
    media_text.save(app, REC, name, meta, pcm(seconds, 3000 + lv))


def part(no: int, total: int = 3, origin: dict = ORIGIN) -> dict:
    start, end = SPANS[no]
    return {"no": no, "total": total, "start_ms": start, "end_ms": end}


def on(monkeypatch_on: bool = True) -> None:
    over("ingest", f"[media_text]\norigin_parts = {'true' if monkeypatch_on else 'false'}\n")


def raw_names(app) -> list[str]:
    return sorted(p.name for p in app.ingest.raw_dir(REC).glob("*.pcm"))


def only(app, sql: str, args: tuple = ()):
    return app.db.all(sql, args)


def seed(app, key: str, total: int, rows: list[tuple[int, int, int, bytes | int, str]]) -> None:
    """直接写两表（不走 save）：rows 是 (段号, start_ms, end_ms, bytes, status)。"""
    with app.db.write() as c:
        c.execute("INSERT INTO media_origins(origin_key, source, device_id, total_ms, parts_total, created_at, updated_at) VALUES(?,?,?,?,?,?,?)",
                  (key, REC, None, total, len(rows), 1.0, 1.0))
        for no, start, end, nbytes, status in rows:
            c.execute("INSERT INTO media_parts(origin_key, part_no, start_ms, end_ms, bytes, sha256, status, created_at) VALUES(?,?,?,?,?,?,?,?)",
                      (key, no, start, end, nbytes or 0, f"sha-{no}", status, 1.0))


async def test_three_parts_are_one_origin(app, asr):  # noqa: F811
    on()
    key = recognition.origin_key_of(REC, None, ORIGIN)
    for no in (1, 2, 3):
        push(app, "meeting", origin=ORIGIN, part=part(no), lv=no)
    # 三段各落一个文件：同名不同段不再互相覆盖，media_refs 也不再两段争一个格
    assert raw_names(app) == ["meeting.p0001.pcm", "meeting.p0002.pcm", "meeting.p0003.pcm"]
    assert media_text.status(app)["origins"] == [{"id": ORIGIN["id"], "parts": 3, "done": 0, "missing": [1, 2, 3]}]
    assert (await recognition.run(app))["done"] == 3
    assert media_text.status(app)["origins"] == [{"id": ORIGIN["id"], "parts": 3, "done": 3, "missing": []}]
    assert recognition.coverage(app.db, key) == {"origin_ms": 6000, "covered_ms": 6000, "missing_parts": []}
    # 三条观察：时长写原件全长（6 秒，不是这一段的 2 秒），各自标明是第几段；不再说「只转了开头 2 秒」
    texts = [o["text"] for o in obs(app)]
    assert len(texts) == 3
    for no, text in enumerate(texts, start=1):
        assert f"时长 6 秒，第 {no}/3 段。" in text and "只转了开头" not in text
    assert not list(app.ingest.raw_dir(REC).iterdir())  # 每段转完都删掉自己的音频


async def test_alignment_and_sampling_conservation(app, asr):  # noqa: F811
    """验收（不要求真跑核）：采样守恒 |SUM(bytes) - 原件毫秒/1000*32000| <= 段数*2048；区间首尾相接 start_ms-LAG(end_ms) 全 0；
    且 MAX(end_ms) = 原件全长。"""
    on()
    for no in (1, 2, 3):
        push(app, "meeting", origin=ORIGIN, part=part(no), lv=no)
    await recognition.run(app)
    key = recognition.origin_key_of(REC, None, ORIGIN)
    row = app.db.one("SELECT COUNT(*) AS n, ABS(SUM(bytes) - (? / 1000.0) * 32000) AS diff FROM media_parts WHERE origin_key=?", (ORIGIN["dur_ms"], key))
    assert row["n"] == 3 and row["diff"] <= 3 * 2048
    gaps = app.db.all("SELECT part_no, start_ms - LAG(end_ms) OVER (PARTITION BY origin_key ORDER BY part_no) AS gap "
                      "FROM media_parts WHERE origin_key=? ORDER BY part_no", (key,))
    assert [g["gap"] for g in gaps[1:]] == [0, 0]
    assert app.db.one("SELECT MAX(end_ms) AS m FROM media_parts WHERE origin_key=?", (key,))["m"] == ORIGIN["dur_ms"]


async def test_missing_middle_part_shows_up(app, asr):  # noqa: F811
    on()
    push(app, "meeting", origin=ORIGIN, part=part(1), lv=1)
    push(app, "meeting", origin=ORIGIN, part=part(3), lv=3)
    assert (await recognition.run(app))["done"] == 2
    assert media_text.status(app)["origins"] == [{"id": ORIGIN["id"], "parts": 3, "done": 2, "missing": [2]}]
    cov = recognition.coverage(app.db, recognition.origin_key_of(REC, None, ORIGIN))
    assert cov["covered_ms"] == 4000 and cov["origin_ms"] == 6000 and cov["missing_parts"] == [2]
    # 缺哪段在 status.origins（上面那条）和数据源页看得见；正文里只写这是第几段，不把缺的段硬说成「只转了开头」
    texts = sorted(o["text"] for o in obs(app))
    assert "第 1/3 段" in texts[0] and "第 3/3 段" in texts[1] and all("只转了开头" not in t for t in texts)


async def test_republishing_a_part_writes_zero_rows(app, asr):  # noqa: F811
    on()
    push(app, "meeting", origin=ORIGIN, part=part(1))
    push(app, "meeting", origin=ORIGIN, part=part(1))  # 同一段重投：内容 sha256 一样
    assert len(only(app, "SELECT 1 AS x FROM media_refs WHERE owner=?", (recognition.DEVICE,))) == 1
    assert len(only(app, "SELECT 1 AS x FROM media_results")) == 1
    assert len(only(app, "SELECT 1 AS x FROM media_parts")) == 1
    assert (await recognition.run(app))["done"] == 1
    before = [o["text"] for o in obs(app)]
    assert len(before) == 1 and before[0].count("喵") > 0
    push(app, "meeting", origin=ORIGIN, part=part(1))  # 转完再重投：content_hash 撞上已有观察，写 0 行
    assert (await recognition.run(app))["done"] == 0
    assert [o["text"] for o in obs(app)] == before
    assert len(only(app, "SELECT 1 AS x FROM media_results")) == 1
    [p] = only(app, "SELECT part_no, status, bytes FROM media_parts")
    assert p["part_no"] == 1 and p["status"] == "done" and p["bytes"] == 2 * 32000  # 重投不把已转完的段退回 queued


async def test_archive_timestamp_is_not_a_recording_date(app, asr):  # noqa: F811
    on()
    stamp = 1_797_298_200_000
    meta = {"kind": "audio", "name": "会议20260615.mp3", "observed_at": stamp, "added_at": stamp,
            "modified_at": stamp, "duration_ms": 6000, "origin": ORIGIN, "part": part(1), "fresh": False}
    media_text.save(app, REC, "archive", meta, pcm(2))
    await recognition.run(app)
    [row] = obs(app)
    assert row["observed_at"] == stamp / 1000
    assert row["text"].startswith("录音「会议20260615.mp3」，设备文件时间 2026-12-15 09:30，时长 6 秒，第 1/3 段。")
    assert "录于" not in row["text"]


async def test_old_device_without_origin_meta_unchanged(app, asr):  # noqa: F811
    """灰度键开着、但端上没带 meta.origin / meta.part（旧端）：一个段行都不写，落盘名、正文照旧。"""
    on()
    push(app, "old")
    assert raw_names(app) == ["old.pcm"] and media_text.status(app)["origins"] == []
    assert not only(app, "SELECT 1 AS x FROM media_origins") and not only(app, "SELECT 1 AS x FROM media_parts")
    assert (await recognition.run(app))["done"] == 1
    [o] = obs(app)
    assert o["text"].startswith("录音「old.m4a」，设备文件时间 ") and "只转了开头" not in o["text"]


async def test_off_is_byte_identical(app, asr):  # noqa: F811
    """显式配成 origin_parts = false（旧端 / 回滚）：同一输入的全部产物与今天逐字节相同——meta 的键集合与顺序、落盘名、观察正文，
    新端多带上来的 origin / part 被当作不认识而丢掉。"""
    on(False)
    assert media_text.origin_parts() is False
    push(app, "a", lv=0)
    push(app, "b", origin=ORIGIN, part=part(2), lv=1)  # 同一场景，只多了两个字段（内容不同，免得撞同一份结果）
    assert raw_names(app) == ["a.pcm", "b.pcm"]  # 没有 .p0002：关着时不认分段
    meta = {r["ref_id"]: json.loads(r["meta"]) for r in app.db.all("SELECT ref_id, meta FROM media_refs")}
    assert list(meta[f"raw:{REC}/a.pcm"]) == ["kind", "name", "observed_at", "duration_ms", "fresh", "frames_text",
                                              "added_at", "modified_at", "mime", "size", "id", "source"]
    assert {k: v for k, v in meta[f"raw:{REC}/a.pcm"].items() if k not in ("name", "id")} == \
           {k: v for k, v in meta[f"raw:{REC}/b.pcm"].items() if k not in ("name", "id")}
    assert "origins" not in media_text.status(app) and not only(app, "SELECT 1 AS x FROM media_origins")
    assert (await recognition.run(app))["done"] == 2
    texts = {t.split("「")[1].split("」")[0]: t for t in (o["text"] for o in obs(app))}
    assert texts["b.m4a"] == texts["a.m4a"].replace("a.m4a", "b.m4a")  # 正文逐字节相同（只差名字）
    # 两种端的文件时间都按用户时区格式化。归一化时间后比对整份观察及原始 meta。
    plain = re.sub(r"设备文件时间 [^，]+，", "设备文件时间 T，", texts["a.m4a"])
    assert plain == ("录音「a.m4a」，设备文件时间 T，时长 2 秒。\n说的话：" + "喵" * 20 + "。"
                     "\n[meta] created=1766000000; duration=2")
    assert app.db.one("SELECT meta FROM media_refs WHERE ref_id=?", (f"raw:{REC}/a.pcm",))["meta"] == (
        '{"kind": "audio", "name": "a.m4a", "observed_at": 1766000000000, "duration_ms": 2000, "fresh": false, '
        '"frames_text": null, "added_at": null, "modified_at": null, "mime": null, "size": null, "id": "a", '
        '"source": "android.recordings"}')


def test_coverage_is_interval_union_not_sum(app):
    """覆盖核算按区间并集：两段重叠只算一次；bytes 只到一半的段按真正送去转写的那一截算；缺段按段号列。"""
    key = "android.recordings/-/x#0"
    seed(app, key, 6000, [(1, 0, 2000, 2000 * 32, recognition.DONE), (2, 1000, 3000, 2000 * 32, recognition.DONE),
                          (3, 4000, 6000, 1000 * 32, recognition.QUEUED)])
    cov = recognition.coverage(app.db, key)
    assert cov == {"origin_ms": 6000, "covered_ms": 3000, "missing_parts": [3]}  # 0–3000 并集，不是 2000+2000
    assert recognition.union_ms([(0, 2000), (1000, 3000)], 6000) == 3000
    assert recognition.union_ms([(0, 2000), (2000, 4000)], 6000) == 4000  # 首尾相接不算重叠
    assert recognition.union_ms([(0, 9000)], 6000) == 6000  # 超出原件长度的截掉
    assert recognition.union_ms([], 6000) == 0


async def test_origin_total_survives_device_not_reporting_duration(app, asr):  # noqa: F811
    """端漏报 duration_ms：全长按原件 dur_ms / 各段最大 end_ms 算，不再自己报「全转完」。"""
    on()
    for no in (1, 2, 3):
        push(app, "meeting", origin=ORIGIN, part=part(no), lv=no, duration_ms=0)  # 端一个时长都没报
    await recognition.run(app)
    [first, *_] = obs(app)
    assert "时长 6 秒" in first["text"]  # 6 秒来自原件，不是 2 秒的段、也不是 0
    row = app.db.one("SELECT covered_s, total_s FROM media_results ORDER BY created_at LIMIT 1")
    assert row["total_s"] == 6.0


def test_policy_default_is_on(app):
    """原件的分段总开关 2026-12 起默认开（CORE-015 / 158 / 226）：12 分钟的录音要靠它按段聚合，
    所以默认行为就是「收 meta.origin / meta.part、写两张表、status 多一列 origins」；关只作为旧端 / 回滚的显式选择。"""
    from pam.base import design

    assert design.policy("ingest").get("media_text.origin_parts") is True
    assert media_text.origin_parts() is True


async def test_clipped_part_says_only_this_part_was_cut(app, asr):  # noqa: F811
    """这一段自己被截短（只传上来半秒、声明 2 秒）：说「这一段只转了开头」，覆盖只算真正转写的那一截。"""
    on()
    push(app, "meeting", origin=ORIGIN, part={"no": 1, "total": 3, "start_ms": 0, "end_ms": 3000}, seconds=1, lv=1)
    assert (await recognition.run(app))["done"] == 1
    [o] = obs(app)
    assert "时长 6 秒，第 1/3 段，这一段只转了开头 1 秒。" in o["text"]
    assert recognition.coverage(app.db, recognition.origin_key_of(REC, None, ORIGIN))["covered_ms"] == 1000


def test_origin_key_ignores_bad_content_ver(app):
    """origin_key 是 <源>/<设备>/<原件 id>#<内容版本>：版本号只并入、不校验就会把 / # 带进 key，原件 id 就切不回来。
    不合规（带分隔符 / 超长）当没报版本。"""
    assert recognition.origin_key_of(REC, None, {"id": "a12-3f9a1c2b", "content_ver": "s8123m1766000d755832.h9f3ac1b2"}) == \
           f"{REC}/-/a12-3f9a1c2b#s8123m1766000d755832.h9f3ac1b2"
    assert recognition.origin_key_of(REC, None, {"id": "a12-3f9a1c2b", "content_ver": "a/b#c"}) == f"{REC}/-/a12-3f9a1c2b#"
    assert recognition.origin_key_of(REC, None, {"id": "a12-3f9a1c2b", "content_ver": "x" * 200}) == f"{REC}/-/a12-3f9a1c2b#"
    assert recognition.origin_key_of(REC, "DEV", {"id": "a12-3f9a1c2b"}) == f"{REC}/DEV/a12-3f9a1c2b#"
    assert recognition.origin_key_of(REC, None, {"id": "a/../b"}) is None  # id 不合规：当旧端，什么都不记
    assert recognition.origin_key_of(REC, None, {}) is None and recognition.origin_key_of(REC, None, "x") is None
