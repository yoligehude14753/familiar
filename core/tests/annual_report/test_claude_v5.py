# W01 · Claude Code 解析器单测（CONTRACT-v4.2 §1.1–§1.4 + §7）：逐轮 `UsageSlice` 的不变量回归。
# 纪律：只用 tmp_path 造**真实 Claude Code JSONL 形状**的夹具（type / message.{id,role,model,content,usage} /
#       requestId / uuid / entrypoint / isSidechain / sessionId / cwd / timestamp），绝不读真实 `~/.claude`；
#       期望值全是精确整数，不写「大约」。
# 覆盖（一条用例锁一个契约断言）：
#   I1 `session.usage == usage_of(session.slices)` · I3 单轮 25 万缓存读 → 该片 long_context ·
#   I4 30 轮 × 8K（整场 24 万）→ 0 条 long_context（2,144 场被乘 2× 的复现） · I5 同一 message.id 流式多行只算一份 ·
#   去重降级链 message.id → requestId → uuid · 占位模型（`<synthetic>` / `synthetic` / `unknown` / 空）轮次跳过 ·
#   占位模型不许当会话主模型 · 空用量轮不占切片 · `service_tier` 只留四档 · 无长上下文档的模型永不判长上下文 ·
#   空文件 / 坏行 / 缺文件 / 脏字段 → `[]` 或部分结果、永不抛 · 跨年按本地年过滤 · user_texts ≤8 条且每条 ≤400 字。
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from pam.annual_report import pricing
from pam.annual_report.parsers import claude
from pam.annual_report.types import USER_TEXT_CAP, USER_TEXT_MAX, Session, usage_of

UTC = timezone.utc
# 固定 +08:00：中国没有夏令时，与 Asia/Shanghai 等价，且不依赖远端机器有没有 tzdata。
SHANGHAI = timezone(timedelta(hours=8))
YEAR = 2026
SOURCE = SimpleNamespace(id="claude", agent="claude")
SONNET = "claude-sonnet-4-5-20250929"
OPUS = "claude-opus-4-8"
OLD_SONNET = "claude-3-5-sonnet"  # 3 代：价目表里没有 long_context 段 → 阈值 None


# ---------------------------------------------------------------- 夹具


def _at(year: int = YEAR, month: int = 6, day: int = 15, hour: int = 12, minute: int = 0) -> str:
    """真实 Claude Code 写的时间戳形状（UTC、毫秒三位、Z 结尾）。"""
    return datetime(year, month, day, hour, minute, tzinfo=UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _write(path: Path, rows: list) -> Path:
    """写 JSONL：dict 走 json，str 原样落（造坏行 / 截断行用）；父目录按需建。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [row if isinstance(row, str) else json.dumps(row, ensure_ascii=False) for row in rows]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _session_file(tmp_path: Path, rows: list, name: str = "8f2c1d0a-1b2c-4d5e-8f90-1234567890ab.jsonl") -> Path:
    """`<home>/.claude/projects/<slug>/<uuid>.jsonl` 的真实目录形状。"""
    return _write(tmp_path / ".claude" / "projects" / "-Users-dev-proj" / name, rows)


def _round(mid: str | None, ts: str, *, model: str = SONNET, inp: int = 0, cached: int = 0, write: int = 0,
           out: int = 0, tier: str = "standard", rid: str | None = None, uuid: str | None = None,
           session: str = "sess-claude-1", side: bool = False) -> dict:
    """一条 assistant 回包行：字段名与实盘一致（身份三级 `message.id` → `requestId` → `uuid`）。"""
    return {
        "parentUuid": None, "isSidechain": side, "userType": "external", "cwd": "/Users/dev/proj",
        "sessionId": session, "version": "2.0.14", "gitBranch": "main", "type": "assistant",
        "message": {"id": mid, "type": "message", "role": "assistant", "model": model,
                    "content": [{"type": "text", "text": "好的，已经处理完。"}], "stop_reason": "end_turn",
                    "usage": {"input_tokens": inp, "cache_creation_input_tokens": write,
                              "cache_read_input_tokens": cached, "output_tokens": out,
                              "service_tier": tier}},
        "requestId": rid, "uuid": uuid if uuid is not None else f"uuid-{mid}",
        "timestamp": ts,
    }


def _user(ts: str, text: str, *, uuid: str = "uuid-user-1", session: str = "sess-claude-1",
          side: bool = False) -> dict:
    """一条真人消息行（Claude Code 的 user 行没有 message.id，身份落在 uuid 上）。"""
    return {
        "parentUuid": None, "isSidechain": side, "userType": "external", "cwd": "/Users/dev/proj",
        "sessionId": session, "version": "2.0.14", "gitBranch": "main", "type": "user",
        "message": {"role": "user", "content": text}, "uuid": uuid, "timestamp": ts,
    }


def _one(tmp_path: Path, rows: list) -> Session:
    """解析一个文件并断言 §1.2 的形状（list[Session]，恰好一条），返回那一条。"""
    got = claude.parse(SOURCE, _session_file(tmp_path, rows), year=YEAR, tz=UTC)
    assert isinstance(got, list), "§1.2：解析器必须返回 list[Session]，不许再返回单条 Session"
    assert len(got) == 1
    return got[0]


# ---------------------------------------------------------------- I1 / §1.2 形状


def test_I1_会话用量恒等于切片累加(tmp_path):
    rows = [
        _round("msg_a", _at(hour=9), inp=10, cached=1_000, write=200, out=300),
        _user(_at(hour=9, minute=1), "帮我看下这个报错"),
        _round("msg_b", _at(hour=9, minute=2), model=OPUS, inp=20, cached=2_000, write=0, out=400),
        _round("msg_c", _at(hour=9, minute=3), inp=5, cached=0, write=0, out=50),
    ]
    session = _one(tmp_path, rows)
    assert len(session.slices) == 3  # 三轮回包 → 三片，一片不多
    assert session.usage == usage_of(session.slices)  # I1
    assert session.usage.as_dict() == {"input": 35, "cached_input": 3_000, "cache_write": 200,
                                       "output": 750, "reasoning": 0, "total": 3_985}
    assert session.long_context is False  # §1.6：会话级不再由累计 token 反推
    assert all(item.long_context is False for item in session.slices)  # 三轮都没过 20 万
    assert session.estimated is False  # 有真 usage 的会话不该被标估算
    assert session.turns == 1 and session.user_texts == ["帮我看下这个报错"]
    assert session.source == "claude" and session.agent == "claude"
    assert session.session_id == "sess-claude-1" and session.project == ""
    assert getattr(session, "project_identity", None) is None
    assert getattr(session, "project_identity_provenance", None) is None


def test_逐轮模型落到各自切片(tmp_path):
    """一轮 opus 一轮 sonnet：切片各自带自己的模型，会话主模型取多数票。"""
    rows = [
        _round("msg_a", _at(hour=9), model=OPUS, inp=10, out=10),
        _round("msg_b", _at(hour=9, minute=1), model=SONNET, inp=20, out=20),
        _round("msg_c", _at(hour=9, minute=2), model=SONNET, inp=30, out=30),
    ]
    session = _one(tmp_path, rows)
    assert [item.model for item in session.slices] == [OPUS, SONNET, SONNET]
    assert session.model == SONNET
    assert session.usage == usage_of(session.slices)


# ---------------------------------------------------------------- I3 单轮长上下文


def test_I3_单轮25万缓存读判长上下文(tmp_path):
    rows = [
        _round("msg_big", _at(hour=10), inp=50_000, cached=200_000, out=1_200),
        _round("msg_small", _at(hour=10, minute=1), inp=8_000, cached=0, out=100),
    ]
    session = _one(tmp_path, rows)
    assert pricing.long_threshold(SONNET) == 200_000  # 阈值来自价目表，解析层不自己写数字
    big, small = session.slices
    used = big.usage.input + big.usage.cached_input
    assert used == 250_000 and used > 200_000
    assert big.long_context is True  # I3
    assert small.long_context is False
    assert pricing.is_long_context(SONNET, big.usage) is True
    assert big.usage.as_dict() == {"input": 50_000, "cached_input": 200_000, "cache_write": 0,
                                   "output": 1_200, "reasoning": 0, "total": 251_200}
    assert session.usage == usage_of(session.slices)


def test_无长上下文档的模型永不判长上下文(tmp_path):
    """claude-3-5-sonnet 在价目表里没有 long_context 段 → 阈值 None，50 万 token 也不算长上下文。"""
    rows = [_round("msg_old", _at(hour=10), model=OLD_SONNET, inp=300_000, cached=200_000, out=10)]
    assert pricing.long_threshold(OLD_SONNET) is None
    session = _one(tmp_path, rows)
    assert session.slices[0].long_context is False
    assert session.slices[0].usage.total == 500_010
    assert session.usage == usage_of(session.slices)


# ---------------------------------------------------------------- I4 整场大但逐轮不超


def test_I4_三十轮各8K整场24万零条长上下文(tmp_path):
    """2,144 场被整体乘 2× 的复现夹具：整场 24 万 > 阈值，但每一轮只有 8K。"""
    rows = [_round(f"msg_{i:02d}", _at(hour=10, minute=i), inp=2_000, cached=6_000, out=500) for i in range(30)]
    session = _one(tmp_path, rows)
    assert len(session.slices) == 30
    assert session.usage.input + session.usage.cached_input == 240_000  # 整场确实过了 20 万
    assert session.usage.input + session.usage.cached_input > pricing.long_threshold(SONNET)
    assert sum(1 for item in session.slices if item.long_context) == 0  # I4：一片都不许是长上下文
    assert session.long_context is False
    assert session.usage == usage_of(session.slices)
    assert session.usage.total == 30 * (2_000 + 6_000 + 500)


# ---------------------------------------------------------------- I5 流式重复去重


def test_I5_同一message_id流式多行只计一份usage且turns不虚增(tmp_path):
    """1.84×–2.13× 的复现：同一条回包被流式写 3 行（中间态越写越大），用户消息也被写了 2 行。"""
    rows = [
        _user(_at(hour=11), "把这个函数改成异步的", uuid="uuid-user-1"),
        _round("msg_stream", _at(hour=11, minute=1), inp=400, cached=500, out=100),
        _round("msg_stream", _at(hour=11, minute=1), inp=700, cached=900, out=200),
        _round("msg_stream", _at(hour=11, minute=1), inp=1_000, cached=1_200, out=200),
        _user(_at(hour=11), "把这个函数改成异步的", uuid="uuid-user-1"),
    ]
    session = _one(tmp_path, rows)
    assert len(session.slices) == 1  # 一份 usage，不是一个中间态一片
    assert session.slices[0].usage.as_dict() == {"input": 1_000, "cached_input": 1_200, "cache_write": 0,
                                                 "output": 200, "reasoning": 0, "total": 2_400}
    assert session.usage.total == 2_400
    assert session.usage.total < 1_000 + 1_800 + 2_400  # 未去重会把这 5,200 全记上（1.84× 就在这里）
    assert session.turns == 1  # 流式重复行不许虚增轮次
    assert session.user_texts == ["把这个函数改成异步的"]


def test_去重降级链_requestId与uuid(tmp_path):
    """`message.id` 缺失时退 `requestId`，两者都缺退 `uuid`；不同身份绝不误合并（宁可漏合并）。"""
    rows = [
        _round(None, _at(hour=12), inp=100, out=10, rid="req_1", uuid="uuid-a"),
        _round(None, _at(hour=12), inp=300, out=30, rid="req_1", uuid="uuid-b"),  # 同一 requestId → 合并
        _round(None, _at(hour=12, minute=1), inp=7, out=7, uuid="u-9"),  # 无 id 无 requestId → 看 uuid
        _round(None, _at(hour=12, minute=1), inp=9, out=9, uuid="u-9"),  # 同 uuid → 合并
        _round(None, _at(hour=12, minute=2), inp=1, out=1, uuid="u-10"),  # 另一个 uuid → 独立一片
    ]
    session = _one(tmp_path, rows)
    assert len(session.slices) == 3
    assert [(item.usage.input, item.usage.output) for item in session.slices] == [(300, 30), (9, 9), (1, 1)]
    assert session.usage == usage_of(session.slices)


def test_并列用量取最后出现的一行(tmp_path):
    """§1.3.1：total 最大者胜，并列取**最后**出现的一行（后出现的更接近最终态）。"""
    rows = [
        _round("msg_tie", _at(hour=8), inp=10, cached=0, out=5, tier="flex"),
        _round("msg_tie", _at(hour=8), inp=10, cached=0, out=5, tier="priority"),
    ]
    session = _one(tmp_path, rows)
    assert len(session.slices) == 1
    assert session.slices[0].service_tier == "priority"
    assert session.usage.total == 15


# ---------------------------------------------------------------- §1.3.3 占位模型


def test_占位模型轮次跳过不进切片也不进usage(tmp_path):
    rows = [
        _round("msg_syn", _at(hour=13), model="<synthetic>", inp=9_999, out=999),
        _round("msg_syn2", _at(hour=13, minute=1), model="synthetic", inp=8_888, out=888),
        _round("msg_unk", _at(hour=13, minute=2), model="unknown", inp=7_777, out=777),
        _round("msg_empty", _at(hour=13, minute=3), model="", inp=6_666, out=666),
        _round("msg_real", _at(hour=13, minute=4), inp=10, cached=20, out=30),
    ]
    session = _one(tmp_path, rows)
    # §1.3.3（修订）：显式占位整轮跳过；**空模型名不跳过** —— msg_empty 回落会话主模型照记账（6_666 + 666）。
    assert len(session.slices) == 2
    assert session.slices[0].usage.as_dict()["total"] == 6_666 + 666  # 空名轮，model 回落 SONNET
    assert session.slices[1].usage.as_dict()["total"] == 60  # 真模型轮（10 + 20 + 30）
    assert session.usage.total == 6_666 + 666 + 60
    assert session.usage == usage_of(session.slices)
    assert session.model == SONNET  # 占位名不许当主模型
    assert all(item.model == SONNET for item in session.slices)


def test_全是占位模型的会话主模型留空串(tmp_path):
    """一个真模型都没有 → `session.model == ""`（census 归 unknown、0 价），绝不把占位名交出去。"""
    rows = [
        _round("msg_syn", _at(hour=14), model="<synthetic>", inp=500, out=50),
        _round("msg_unk", _at(hour=14, minute=1), model="unknown", inp=500, out=50),
    ]
    session = _one(tmp_path, rows)
    assert session.model == ""
    assert session.slices == () and session.usage.total == 0
    assert session.usage == usage_of(session.slices)  # I1 在空切片下同样成立
    assert session.turns == 0


def test_全零用量的轮次不占切片但I1不动(tmp_path):
    """纯工具回包（usage 全 0）不生成幽灵切片，也不许让 usage 与切片脱钩。"""
    rows = [
        _round("msg_zero", _at(hour=15), inp=0, cached=0, write=0, out=0),
        _round("msg_real", _at(hour=15, minute=1), inp=10, out=20),
    ]
    session = _one(tmp_path, rows)
    assert len(session.slices) == 1
    assert session.usage.as_dict()["total"] == 30
    assert session.usage == usage_of(session.slices)


# ---------------------------------------------------------------- service_tier


def test_标准档落字面量_优先档保留(tmp_path):
    """四档：standard / priority / ultrafast / flex。

    standard 必须落**字面量** "standard"，不能落空串：空串在 `Session.push_slice` 里是「沿用会话档位」，
    于是一个会话里只要有一轮 priority，剩下的 standard 轮次也会被按 priority ×2 计价（v4.2 §1.3 的坑）。
    单轮夹具下会话级 service_tier 就是这一轮的档，所以两处都断 standard。
    """
    standard = _one(tmp_path, [_round("msg_s", _at(hour=16), inp=10, out=5, tier="standard")])
    assert standard.service_tier == "standard"
    assert standard.slices[0].service_tier == "standard"
    priority = _one(tmp_path, [_round("msg_p", _at(hour=16), inp=10, out=5, tier="priority")])
    assert priority.service_tier == "priority"
    assert priority.slices[0].service_tier == "priority"
    # 混合档位：standard 轮绝不许被前一轮的 priority 顶替
    mixed = _one(tmp_path, [_round("msg_a", _at(hour=16), inp=10, out=5, tier="priority"),
                            _round("msg_b", _at(hour=17), inp=10, out=5, tier="standard")])
    assert [s.service_tier for s in mixed.slices] == ["priority", "standard"]


# ---------------------------------------------------------------- I6 脏输入永不抛


def test_空文件与坏行返回空列表(tmp_path):
    empty = _write(tmp_path / "empty.jsonl", [])
    assert claude.parse(SOURCE, empty, year=YEAR, tz=UTC) == []
    broken = tmp_path / "broken.jsonl"
    broken.write_text('{"type":"user","timest\n{"type":"assistant","message":{"us\n', encoding="utf-8")
    assert claude.parse(SOURCE, broken, year=YEAR, tz=UTC) == []
    assert claude.parse(SOURCE, tmp_path / "nope.jsonl", year=YEAR, tz=UTC) == []
    assert claude.parse(SOURCE, None, year=YEAR, tz=UTC) == []  # path 为 None 也不许抛


def test_脏字段不抛且不污染用量(tmp_path):
    """usage 是字符串 / 列表、message 是列表、timestamp 认不出：吞掉并留部分结果，不许抛。"""
    rows = [
        {"type": "assistant", "timestamp": _at(hour=17), "sessionId": "sess-dirty",
         "message": {"role": "assistant", "model": SONNET, "content": [], "usage": "not-a-dict"}},
        {"type": "assistant", "timestamp": _at(hour=17, minute=1), "sessionId": "sess-dirty",
         "message": {"role": "assistant", "model": SONNET, "content": [], "usage": [1, 2, 3]}},
        {"type": "assistant", "timestamp": "不是时间", "sessionId": "sess-dirty", "message": ["坏", "形状"]},
        {"type": "assistant", "timestamp": _at(hour=17, minute=2), "sessionId": "sess-dirty",
         "message": {"role": "assistant", "model": SONNET, "content": [],
                     "usage": {"input_tokens": "1e3", "output_tokens": -5}}},
    ]
    got = claude.parse(SOURCE, _session_file(tmp_path, rows), year=YEAR, tz=UTC)
    assert isinstance(got, list)
    assert len(got) == 1
    session = got[0]
    assert session.usage.as_dict()["input"] == 1_000 and session.usage.as_dict()["output"] == 0
    assert session.usage == usage_of(session.slices)


def test_没有目标年的行返回空列表(tmp_path):
    rows = [_round("msg_2025", _at(year=2025, hour=10), inp=100, out=10),
            _user(_at(year=2025, hour=10, minute=1), "去年的问题")]
    assert claude.parse(SOURCE, _session_file(tmp_path, rows), year=YEAR, tz=UTC) == []


# ---------------------------------------------------------------- 跨年与文本上限


def test_跨年行按本地年过滤(tmp_path):
    """UTC 的 2025-12-31T16:00Z 在 +08:00 已是 2026-01-01 00:00；2026-12-31T20:00Z 在 +08:00 已是 2027。

    口径与 `common.year_window` 一致：tz 下 [1-1 00:00, 次年 1-1 00:00)；越年行既不进四维、不产生切片，也不进 turns。
    """
    rows = [
        _round("msg_prev_year_utc", _at(year=2025, month=12, day=31, hour=16), inp=1_000, out=100),
        _user(_at(year=2025, month=12, day=31, hour=16, minute=1), "跨年那晚的活儿", uuid="u-cross-1"),
        _round("msg_summer", _at(month=7, day=1, hour=10), inp=10, out=5),
        _user(_at(month=7, day=1, hour=10, minute=1), "夏天的问题", uuid="u-cross-2"),
        _round("msg_next_year_utc", _at(year=YEAR, month=12, day=31, hour=20), inp=2_000, out=200),
        _user(_at(year=YEAR, month=12, day=31, hour=20, minute=1), "明年才算是今年", uuid="u-cross-3"),
    ]
    path = _session_file(tmp_path, rows)

    cn = claude.parse(SOURCE, path, year=YEAR, tz=SHANGHAI)
    assert isinstance(cn, list) and len(cn) == 1
    sh = cn[0]
    assert [(item.usage.input, item.usage.output) for item in sh.slices] == [(1_000, 100), (10, 5)]
    assert sh.usage.input == 1_010 and sh.usage.output == 105
    assert sh.usage == usage_of(sh.slices)
    assert sh.turns == 2 and sh.user_texts == ["跨年那晚的活儿", "夏天的问题"]

    utc = claude.parse(SOURCE, path, year=YEAR, tz=UTC)[0]
    assert [(item.usage.input, item.usage.output) for item in utc.slices] == [(10, 5), (2_000, 200)]
    assert utc.usage.input == 2_010 and utc.usage.output == 205
    assert utc.turns == 2 and utc.user_texts == ["夏天的问题", "明年才算是今年"]


def test_user_texts最多八条每条最多四百字(tmp_path):
    rows = [_user(_at(hour=9, minute=i), f"第{i}条：" + "长" * 600, uuid=f"u-{i:02d}") for i in range(12)]
    session = _one(tmp_path, rows)
    assert session.turns == 12  # 轮次照实记
    assert len(session.user_texts) == USER_TEXT_MAX == 8  # 原话只留 8 条
    assert all(len(text) == USER_TEXT_CAP for text in session.user_texts)  # 每条截断到 400 字
    assert session.user_texts[0].startswith("第0条：")


def test_子agent行不算用户原话也不进turns(tmp_path):
    rows = [
        _user(_at(hour=9), "真人说的第一句"),
        _user(_at(hour=9, minute=30), "子 Agent 的提示词", uuid="u-side", side=True),
        _round("msg_a", _at(hour=9, minute=1), inp=10, out=5, side=True),  # 子 Agent 的回包也要计账
    ]
    session = _one(tmp_path, rows)
    assert session.turns == 1 and session.user_texts == ["真人说的第一句"]
    assert session.usage.total == 15
    assert session.usage == usage_of(session.slices)
