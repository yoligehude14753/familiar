# context.media_list 的翻页与原件合并（CORE-003 / 016 / 218）：
#   ① 解除 50 条硬顶后要报真话：60+ 条素材时 total / has_more 正确，offset 翻页不重不漏，note 不再说
#      「没列出来 = 还没收进来」（那是硬顶 50 条时的谎报——收进来了、也看得见，只是被 limit 截掉）；
#   ② 开了原件分段时一行 = 一份原件：chars 是各段正文之和、duration_s 是原件 total_ms，不是单段的量；
#   ③ 没有 device_id 的单元（上传 / 通用来源，None 或 "-"）也要归并到 origin: 键，与
#      recognition.origin_key_of 的 `device_id or '-'` 同口径——原来那道 `if unit.get("device_id")` 的门
#      会把同一份原件拆成好几条。
# 跑：cd core && PYTHONPATH=src python -m pytest tests/test_context_media_paging.py -q
from __future__ import annotations

import json
import time

import pytest

from test_context_media import REC, add_audio, body, call

DUR_MS = 60_000  # 每段 60 秒（media_parts 的区间按这个排）


def seed_origin(app, key: str, texts: list[str], *, device_id: str | None, total_ms: int, stem: str = "meeting") -> list[str]:
    """登记一份原件和它的各段：每段先走产品路径落一条录音观察（add_audio），再把 media_refs / media_parts 指回去。
    返回各段的 raw_ref（= media_refs.path），上层要按路径造别的情况时用得上。"""
    now = time.time()
    with app.db.write() as c:
        c.execute("INSERT OR REPLACE INTO media_origins(origin_key, source, device_id, total_ms, parts_total, created_at, updated_at)"
                  " VALUES(?,?,?,?,?,?,?)", (key, REC, device_id, total_ms, len(texts), now, now))
    paths: list[str] = []
    for no, text in enumerate(texts, start=1):
        name = f"{stem}.p{no:04d}"
        path = f"raw:{REC}/{name}.pcm"
        sha = f"{key}#{no}"
        add_audio(app, text, name, device_id=device_id, at=now - 3600 + no)  # 每段都有一份转好的正文
        with app.db.write() as c:
            c.execute("INSERT OR REPLACE INTO media_refs(owner, ref_id, sha256, path, device_id, meta, delivered, created_at)"
                      " VALUES('device',?,?,?,?,'{}',0,?)", (path, sha, path, device_id, now))
            c.execute("INSERT OR REPLACE INTO media_parts(origin_key, part_no, start_ms, end_ms, bytes, sha256, status, created_at)"
                      " VALUES(?,?,?,?,?,?,?,?)", (key, no, (no - 1) * DUR_MS, no * DUR_MS, DUR_MS * 32, sha, "done", now))
        paths.append(path)
    return paths


# ---------- ① 60+ 条素材：total / has_more / 翻页 ----------
async def test_pagination_reports_total_and_has_more_without_losing_items(app):
    """默认一页 20 条、本次筛选共 60 条：首页要说 has_more、要说清「仅展示部分条目」和下一页的 offset，
    三段 offset 拼起来正好 60 条、不重不漏（旧代码：count=20 就没了，note 还说剩下的没收到）。"""
    base = time.time()
    names = [f"m{i:02d}" for i in range(60)]
    for i, name in enumerate(names):
        add_audio(app, body(name, f"第 {i} 条"), name, device_id="phone-1", at=base - i)

    first = await call(app, {"action": "media_list"})
    assert first["count"] == 20 and first["total"] == 60 and first["offset"] == 0 and first["has_more"] is True
    assert [x["name"] for x in first["items"]] == names[:20]  # 新的在前
    assert "仅展示部分条目" in first["note"] and "共 60 条" in first["note"] and "offset=20" in first["note"]
    assert "没列出来" not in first["note"] and "还没收进来" not in first["note"]

    seen: list[str] = []
    for offset in (0, 20, 40):
        r = await call(app, {"action": "media_list", "offset": offset})
        assert r["offset"] == offset and r["total"] == 60 and r["has_more"] is (offset + 20 < 60)
        assert [x["name"] for x in r["items"]] == names[offset: offset + 20]
        seen += [x["key"] for x in r["items"]]
    assert len(seen) == 60 and len(set(seen)) == 60  # 不重不漏

    tail = await call(app, {"action": "media_list", "offset": 60})
    assert tail["count"] == 0 and tail["has_more"] is False and tail["total"] == 60
    assert "已经全在这里" in tail["note"]

    assert (await call(app, {"action": "media_list", "offset": -5}))["offset"] == 0  # 负数按 0，不报错
    assert (await call(app, {"action": "media_list", "offset": "x"}))["offset"] == 0
    whole = await call(app, {"action": "media_list", "limit": 999})  # 上限 200：一次就要全 60 条
    assert whole["count"] == 60 and whole["total"] == 60 and whole["has_more"] is False


async def test_list_limit_default_is_still_twenty_and_cap_is_two_hundred(app):
    from pam.tools.context import media as m

    assert (m.LIST_DEFAULT, m.LIST_MAX) == (20, 200)
    assert m.list_default() == 20
    # read 的口径没被顺手改掉
    assert (m.READ_DEFAULT, m.READ_MAX) == (8000, 20000)


# ---------- ② 多段同原件：chars / duration_s 是累加总量 ----------
async def test_origin_row_reports_chars_and_duration_of_the_whole_original(app):
    """三段同原件：list 只列一条，chars 是各段正文之和、duration_s 是原件 total_ms（180 秒），
    不是单段的字数与正文头一行那句「3 分 12 秒」。"""
    key = f"{REC}/phone-1/multi#1"
    texts = [body("multi", "说" * 300, part=(1, 3)), body("multi", "讲" * 200, part=(2, 3)), body("multi", "念" * 250, part=(3, 3))]
    seed_origin(app, key, texts, device_id="phone-1", total_ms=3 * DUR_MS, stem="multi")

    r = await call(app, {"action": "media_list"})
    assert r["count"] == 1 and r["total"] == 1
    item = r["items"][0]
    assert item["key"] == f"origin:{key}" and item["name"] == "multi"
    assert item["status"] == "done" and item["done"] == 3 and item["total"] == 3
    assert item["chars"] == sum(len(t) for t in texts)  # 累加总量
    assert item["chars"] > max(len(t) for t in texts)  # 不是单段
    assert item["duration_s"] == 180 and item["duration"] == "3 分 0 秒"  # 原件全长，不是单段正文里的 3 分 12 秒

    got = await call(app, {"action": "media_read", "key": item["key"]})
    # read 照旧：各段正文按空行拼全文（list 的 chars 是各段长度之和，不含拼接的空行，两边口径分开）
    assert got["found"] and got["text"] == "\n\n".join(texts) and got["chars"] == len(got["text"]) and got["status"] == "done"


async def test_origin_without_total_ms_falls_back_to_part_end(app):
    """端漏报 dur_ms：duration_s 退回各段覆盖到的最大 end_ms（两段 90 秒 = 90 秒），不退回单段正文的时长。"""
    key = f"{REC}/phone-1/nototal#1"
    texts = [body("nototal", "甲" * 40, part=(1, 2)), body("nototal", "乙" * 40, part=(2, 2))]
    seed_origin(app, key, texts, device_id="phone-1", total_ms=0)
    with app.db.write() as c:  # 段区间改成各 45 秒，最大 end_ms=90_000
        for no in (1, 2):
            c.execute("UPDATE media_parts SET start_ms=?, end_ms=? WHERE origin_key=? AND part_no=?", ((no - 1) * 45_000, no * 45_000, key, no))
    item = (await call(app, {"action": "media_list"}))["items"][0]
    assert item["duration_s"] == 90 and item["duration"] == "1 分 30 秒"


# ---------- ③ 没有 device_id 的单元也归并到 origin: ----------
@pytest.mark.parametrize("device_id", [None, "-"])
async def test_origin_merges_without_device_id(app, device_id):
    """上传 / 通用来源没有 device（None 或 "-"）：同一份原件照样合成一条，key 是 origin:…。
    旧代码 `_origin_of(...) if unit.get("device_id") else ""` 直接跳过归并，同一份原件被列成两条 obs:。"""
    key = f"{REC}/-/memo#1"  # 与 recognition.origin_key_of 的 `device_id or '-'` 同口径
    texts = [body("memo", "第一段", part=(1, 2)), body("memo", "第二段", part=(2, 2))]
    seed_origin(app, key, texts, device_id=device_id, total_ms=2 * DUR_MS, stem="memo")

    r = await call(app, {"action": "media_list"})
    assert r["count"] == 1 and r["total"] == 1
    item = r["items"][0]
    assert item["key"] == f"origin:{key}" and not [x for x in r["items"] if x["key"].startswith("obs:")]
    assert item["chars"] == sum(len(t) for t in texts) and item["done"] == 2 and item["total"] == 2
    assert item["device"] == (device_id or "")


async def test_upload_without_device_id_also_merges_into_origin(app):
    """聊天附件（owner=upload、device_id 为 NULL）同样归并：正文取识别结果那一份，字数照样算整份原件。"""
    key = f"{REC}/-/att#1"
    now = time.time()
    text = "录音「att」，说的话：附件里的整段内容"
    with app.db.write() as c:
        c.execute("INSERT OR REPLACE INTO media_origins(origin_key, source, device_id, total_ms, parts_total, created_at, updated_at)"
                  " VALUES(?,?,?,?,?,?,?)", (key, REC, None, DUR_MS, 1, now, now))
        c.execute("INSERT OR REPLACE INTO media_refs(owner, ref_id, sha256, path, device_id, meta, delivered, created_at)"
                  " VALUES('upload',?,?,?,NULL,'{}',0,?)", ("file-att", "sha-att", "uploads/att.m4a", now))
        c.execute("INSERT OR REPLACE INTO media_results(sha256, kind, status, urgent, text, created_at) VALUES(?,'audio','done',0,?,?)",
                  ("sha-att", text, now))
        c.execute("INSERT INTO messages(message_id, session_id, role, content, meta, created_at) VALUES(?,?,?,?,?,?)",
                  ("msg-att", "main", "user", "给你一段音频", json.dumps({"attachments": [{"file_id": "file-att"}]}), now))
        c.execute("INSERT OR REPLACE INTO media_parts(origin_key, part_no, start_ms, end_ms, bytes, sha256, status, created_at)"
                  " VALUES(?,?,?,?,?,?,?,?)", (key, 1, 0, DUR_MS, DUR_MS * 32, "sha-att", "done", now))

    r = await call(app, {"action": "media_list"})
    assert r["count"] == 1 and r["items"][0]["key"] == f"origin:{key}"
    assert r["items"][0]["chars"] == len(text) and r["items"][0]["name"] == "att"


async def test_main_turn_larger_read_delivers_every_transcribed_part(app, fake_llm):
    """扩大同一份原件的读取范围，模型应收到新正文。完全相同的读取仍回放。"""
    from conftest import tool_call

    key = f"{REC}/phone-1/long#1"
    texts = [body("meeting", f"发言{i}" + "讲" * 1260 + f"结束{i}", part=(i, 8)) for i in range(1, 9)]
    seed_origin(app, key, texts, device_id="phone-1", total_ms=8 * DUR_MS)
    args = {"action": "media_read", "key": f"origin:{key}"}
    fake_llm.push(*(tool_call("context", **args, max_chars=n) for n in (9000, 20000, 12500, 12500)), "整理完了。")
    await app.agent.run_turn("帮我整理这份录音。", session_id="main")
    replies = [m["content"] for m in fake_llm.calls[-1]["messages"] if m["role"] == "tool"]
    assert len(replies) == 4
    assert "结束6" in replies[0] and "结束7" not in replies[0]
    for reply in replies[1:3]:
        assert "结束8" in reply
        page = json.loads(reply)
        assert page["text"] == "\n\n".join(texts) and not page["truncated"]
        assert page["done"] == page["total"] == 8
        assert "会议时间" in page["time_note"]
    assert "重复" in replies[3] and "结束8" in replies[3]


async def test_read_pages_preserve_whole_parts_and_fit_the_tool_limit(app):
    from pam.base.textclip import tool_result_limits

    key = f"{REC}/phone-1/pages#1"
    texts = [body("meeting", f"第{i}位" + '发言"😄' * 700, part=(i, 9)) for i in range(1, 10)]
    seed_origin(app, key, texts, device_id="phone-1", total_ms=9 * DUR_MS)
    args = {"action": "media_read", "key": f"origin:{key}", "max_chars": 20000}
    first = await call(app, args)
    assert first["truncated"] and first["has_more"]
    assert len(json.dumps(first, ensure_ascii=False).encode()) <= tool_result_limits()["max_bytes"]
    assert first["next_offset"] == len(first["text"]) and f"offset={first['next_offset']}" in first["note"]
    last = await call(app, {**args, "offset": first["next_offset"]})
    assert not last["has_more"] and last["offset"] == first["next_offset"]
    assert first["text"] + last["text"] == "\n\n".join(texts)
    assert all(t in first["text"] or t in last["text"] for t in texts)


async def test_read_continues_inside_a_single_oversized_part(app):
    text = body("meeting", "语音" * 330)
    key = "obs:" + add_audio(app, text, "long", device_id="phone-1")
    args = {"action": "media_read", "key": key, "max_chars": 400}
    page = await call(app, args)
    assert page["next_offset"] == 400 and page["text"] == text[:400]
    tail = await call(app, {**args, "offset": page["next_offset"]})
    assert not tail["has_more"] and tail["text"] == text[400:]


async def test_origin_waits_for_all_planned_parts_in_both_list_and_read(app):
    key = f"{REC}/phone-1/incomplete#1"
    seed_origin(app, key, [body("meeting", "开场", part=(1, 2))], device_id="phone-1", total_ms=2 * DUR_MS)
    with app.db.write() as c:
        c.execute("UPDATE media_origins SET parts_total=2 WHERE origin_key=?", (key,))
    item, = (await call(app, {"action": "media_list"}))["items"]
    page = await call(app, {"action": "media_read", "key": item["key"]})
    for result in (item, page):
        assert (result["status"], result["done"], result["total"]) == ("pending", 1, 2)
    assert page["text"] == ""
