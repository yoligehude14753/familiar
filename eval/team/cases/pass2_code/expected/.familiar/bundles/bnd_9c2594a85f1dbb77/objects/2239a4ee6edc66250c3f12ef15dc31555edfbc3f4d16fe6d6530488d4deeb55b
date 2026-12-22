"""时间戳归一：把带偏移的 ISO8601 文本统一成 UTC。v0.3（根因修复）"""

from __future__ import annotations

import datetime as dt


def normalize_text(raw):
    """去掉全角空格与不可见字符，再 strip。"""
    text = str(raw or "").replace("\u3000", " ").replace("\u00a0", " ")
    return text.replace("\u200b", "").replace("\ufeff", "").strip()


def parse_moment(raw):
    """严格解析 ISO8601 时间戳；非法输入抛 ValueError，绝不返回 None 静默跳过。"""
    text = normalize_text(raw)
    if not text:
        raise ValueError(f"空时间戳: {raw!r}")
    value = text.replace("Z", "+00:00")
    try:
        parsed = dt.datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"非法时间戳: {raw!r}") from exc
    if parsed.tzinfo is None:
        raise ValueError(f"时间戳缺时区: {raw!r}")
    return parsed


def to_utc(raw):
    return parse_moment(raw).astimezone(dt.timezone.utc)


def iter_stamps(path):
    """逐行解析；坏行累积后统一抛出，报错里带行号与前几条原因。"""
    stamps, bad = [], []
    with open(path, encoding="utf-8") as handle:
        for index, line in enumerate(handle):
            text = normalize_text(line)
            if not text or text.startswith("#"):
                continue
            try:
                stamps.append(parse_moment(text))
            except ValueError as exc:
                bad.append((index + 1, str(exc)))
    if bad:
        raise ValueError(f"{path} 有 {len(bad)} 行无法解析: {bad[:3]}")
    return stamps
