# CORE-006 / 037：判官取料丢头 3 小时 + room<=0 静默跳过。
# 材料正文（proactive_triggers.signal_bodies）原来是「按 refs 记的先后（最新在前）先到先拼，装不下就 break」：一场 3 小时的会、
# 一段长录音的开头议题排在预算末尾，永远进不了判官；room <= 0 的 break 和条数超 50 只取前 50 都是静默丢料，模型和用户都不知道漏了什么。
# 这里钉住新算法（triggers.material_budget_v2）：按发生时间正序拼、每条保底、单条留前 70% + 后 30%、装不下的在末尾显式交代 + 给回读入口；
# 预算充足时与旧实现逐字节一致，灰度关掉时旧行为原样。假库、假时钟，不调模型。
# 运行：cd core && PYTHONPATH=src pytest -q tests/test_signal_bodies_budget.py
from __future__ import annotations

import json
import re
import time

import pytest

from test_proactive_triggers import BASE, obs, policy

SRC = "macos.voice_notes"
ORIGIN = f"ingest:{SRC}"


@pytest.fixture(autouse=True)
def _base(app):
    policy(app, BASE)  # 手动 collect，不起去抖后台任务


def trig_of(app, origin: str = ORIGIN) -> dict:
    return app.db.one("SELECT * FROM proactive_triggers WHERE origin=? ORDER BY created_at DESC LIMIT 1", (origin,))


def rec(i: int, head: str, tail: str, size: int = 5000) -> str:
    """一条录音观察（ingest.media_text.compose 的形状：说明行 + 「说的话：」+ 正文），总长正好 size，head 在开头、tail 在结尾。"""
    pre = f"录音「会{i}.m4a」，录于 2026-12-14 10:{i % 60:02d}，时长 62 分 05 秒。\n说的话："
    body, pad = head, "讨论排期、报价和供应商的中转，"
    while len(pre) + len(body) + len(pad) + len(tail) <= size:
        body += pad
    body += "再" * max(0, size - len(pre) - len(body) - len(tail))
    text = pre + body + tail
    assert len(text) == size
    return text


def test_earliest_by_time_opens_and_latest_by_time_closes(app):
    """6 条材料、总字数超 cap：时间最早那条的开头句和最晚那条的结尾句都在，中间的被截并标明省略字数。
    refs 是入库先后（最新在前 = 发生最晚那条打头），照着旧算法拼只进得去后三条。"""
    t = time.time()
    heads = [f"第{i}条一开始说的是：先把报价单的抬头和口径对一遍。" for i in range(6)]
    tails = [f"第{i}条最后定下的结论是：周三之前把供应商定下来。" for i in range(6)]
    for i in range(6):
        # created_at 随 i 递增 → refs = [o5, o4, o3, o2, o1, o0]；observed_at 随 i 递增 → 发生时间正序 = [o0 … o5]
        obs(app, f"o{i}", SRC, "audio", rec(i, heads[i], tails[i]), observed_at=t + i * 60, created_at=t + i)
    assert app.proactive.collect() == 1
    row = trig_of(app)
    assert json.loads(row["refs"])[:2] == ["obs:o5", "obs:o4"], "refs 最新在前（旧算法的拼接顺序）"

    got = app.proactive.signal_bodies(row)
    assert heads[0] in got, "发生时间最早那条的开头议题要进判官（旧算法里它排在预算末尾被 break 掉）"
    assert tails[5] in got, "发生时间最晚那条的结尾结论也要在（单条留后 30%）"
    assert got.count("（中间省略") >= 3, "被配额截短的单条都写明省略了多少字"
    assert "超出这一步的输入预算" not in got, "新算法不在中间截断后收摊"
    assert "没放进来" not in got, "6 条都给了保底额度，没有漏料，不该有缺料尾注"
    # 每条额度之和不超过 cap（分隔符与省略标注都算在各自额度里）
    body = got.split("\n\n（说明：还有")[0]
    assert len(body) <= int(16000) + 6 * 2


def test_missing_material_leaves_an_explicit_note_with_a_read_entry(app):
    """预算装不下剩下的条目时：整条不放，末尾写「还有 N 条材料没放进来」并给 media_read 回读入口（不静默跳过）。"""
    policy(app, "[triggers]\ndebounce_seconds = -1\nmaterial_full_chars = 500\n")
    t = time.time()
    for i in range(6):
        obs(app, f"o{i}", SRC, "audio", rec(i, f"第{i}条的开头。", f"第{i}条的结尾。", size=800), observed_at=t + i * 60, created_at=t + i)
    assert app.proactive.collect() == 1
    row = trig_of(app)
    got = app.proactive.signal_bodies(row)
    assert "还有 3 条材料没放进来" in got, "500 字只放得下前三条（各 160 字的可读量），后三条要交代"
    assert "context.media_read" in got and "obs:o3" in got, "交代里要点名是哪几条，并给回读入口"
    assert "context.media_list" in got, "回读入口写清楚怎么拿到 key"
    assert got.index("还有 3 条材料") > got.index("第0条的开头"), "尾注在末尾，不挡正文"


def test_refs_over_the_cap_counts_the_overflow_in_the_note(app):
    """refs 比条数上限长（历史数据）：按发生时间最早的 50 条拼，多出来的 5 条进尾注，不再静默截掉。"""
    t = time.time()
    for i in range(55):
        obs(app, f"f{i:02d}", "mac.fs", "file.meta", f"~/Documents/材料-{i:02d}.md\n正文第 {i} 条：" + "报价单里写的是含税价。" * 8,
            observed_at=t + i * 60, created_at=t + i)
    assert app.proactive.collect() == 1
    row = trig_of(app, "ingest:mac.fs")
    ids = [f"obs:f{i:02d}" for i in range(55)]  # 手工把 refs 拉到 55 条：_record_material 只记 50 条，历史数据里可能更长
    with app.db.write() as c:
        c.execute("UPDATE proactive_triggers SET refs=? WHERE trigger_id=?", (json.dumps(ids), row["trigger_id"]))
    got = app.proactive.signal_bodies(app.db.one("SELECT * FROM proactive_triggers WHERE trigger_id=?", (row["trigger_id"],)))
    assert "还有 5 条材料没放进来" in got
    assert "obs:f54" in got and "context.media_read" in got
    assert "正文第 0 条" in got and "正文第 49 条" in got, "时间最早的 50 条都在"


def test_budget_is_plenty_so_v2_is_byte_identical_to_v1(app):
    """预算充足（正文都装得下）：新算法与旧实现逐字节相同——顺序也相同，因为 refs 的顺序与发生时间同向。"""
    t = time.time()
    a, b = rec(0, "甲的开头。", "甲的结尾。", size=1200), rec(1, "乙的开头。", "乙的结尾。", size=900)
    # refs 按 created_at DESC 记；这里让发生时间顺序与入库顺序同向（甲先发生、后入库），旧算法拼出来就是 [甲, 乙]
    obs(app, "o_a", SRC, "audio", a, observed_at=t, created_at=t + 200)
    obs(app, "o_b", SRC, "audio", b, observed_at=t + 60, created_at=t + 100)
    assert app.proactive.collect() == 1
    row = trig_of(app)
    want = a + "\n\n" + b
    assert app.proactive.signal_bodies(row) == app.proactive._signal_bodies_v1(row) == want


def test_budget_is_plenty_single_body_is_identical_and_uncut(app):
    """单条材料、预算充足：正文整段进来，与旧实现逐字节相同（不截、不加标注、不加尾注）。"""
    body = rec(0, "只有一条录音的开头。", "只有一条录音的结尾。", size=2900)
    obs(app, "o_one", SRC, "audio", body, observed_at=time.time())
    assert app.proactive.collect() == 1
    row = trig_of(app)
    assert app.proactive.signal_bodies(row) == app.proactive._signal_bodies_v1(row) == body


def test_switch_off_restores_the_old_byte_for_byte_behaviour(app):
    """灰度关掉：走旧分支，逐字节等于改动前的输出（到先拼、在边界处截短并写「超出这一步的输入预算」、后面的条不再拼）。"""
    policy(app, "[triggers]\ndebounce_seconds = -1\nmaterial_budget_v2 = false\n")
    t = time.time()
    for i in range(6):
        obs(app, f"o{i}", SRC, "audio", rec(i, f"第{i}条的开头。", f"第{i}条的结尾。"), observed_at=t + i * 60, created_at=t + i)
    assert app.proactive.collect() == 1
    row = trig_of(app)
    got = app.proactive.signal_bodies(row)
    assert got == app.proactive._signal_bodies_v1(row)
    assert got.startswith("录音「会5.m4a」"), "旧算法从 refs 第一条（发生最晚那条）拼起"
    assert "超出这一步的输入预算" in got and "没放进来" not in got


def test_single_body_over_quota_keeps_head_and_tail_with_a_marker(app):
    """单条正文超配额：留前 70% + 后 30%，中间写明省略多少字，开头议题和结尾结论都在。"""
    policy(app, "[triggers]\ndebounce_seconds = -1\nmaterial_full_chars = 1000\n")
    text = rec(0, "一开始就说的：周一之前把报价单发出去。", "最后说的：这周三定供应商。", size=3000)
    obs(app, "o_long", SRC, "audio", text, observed_at=time.time())
    assert app.proactive.collect() == 1
    got = app.proactive.signal_bodies(trig_of(app))
    note = "\n（中间省略 3000 字）\n"  # 按最长情况（全篇都省）估的标注宽度，实现据此留位
    room = 1000 - len(note)
    head, tail = int(room * 0.7), room - int(room * 0.7)
    assert got.startswith(text[:head]), "前 70% 原样在前"
    assert got.endswith(text[-tail:]), "后 30% 原样在后"
    m = re.search(r"（中间省略 (\d+) 字）", got)
    assert m and int(m.group(1)) == 3000 - head - tail, "省略处标明省了多少字"
    assert "一开始就说的" in got and "这周三定供应商" in got
    assert len(got) <= 1000, "标注也算在额度里，拼完不超 cap"


def test_forgotten_and_vanished_bodies_are_still_skipped(app):
    """越权 / 撤销 / 遗忘的二次校验照旧：正文换成过期留痕的不拼，整行删掉的 JOIN 不上，都不补造。"""
    from pam.ingest import expired_stub

    t = time.time()
    keep = rec(0, "留着的开头。", "留着的结尾。", size=800)
    obs(app, "o_keep", SRC, "audio", keep, observed_at=t)
    obs(app, "o_gone", SRC, "audio", rec(1, "撤掉的开头。", "撤掉的结尾。", size=800), observed_at=t + 60, created_at=t + 60)
    assert app.proactive.collect() == 1
    row = trig_of(app)
    with app.db.write() as c:
        c.execute("UPDATE observation_bodies SET text=? WHERE obs_id=?", (expired_stub(SRC, t), "o_keep"))
    got = app.proactive.signal_bodies(row)
    assert "留着的开头" not in got and "撤掉的开头" in got, "正文换成过期留痕的不拼"
    with app.db.write() as c:
        c.execute("UPDATE observation_bodies SET text=? WHERE obs_id=?", (keep, "o_keep"))
        c.execute("DELETE FROM observations WHERE id=?", ("o_gone",))
    got = app.proactive.signal_bodies(row)
    assert "留着的开头" in got and "撤掉的开头" not in got, "整行删掉的 JOIN 不上"
    with app.db.write() as c:
        c.execute("UPDATE observation_bodies SET text=? WHERE obs_id=?", (expired_stub(SRC, t), "o_keep"))
    assert app.proactive.signal_bodies(row) == "", "全被遗忘：如实空着，不写缺料尾注（没东西可回读）"
