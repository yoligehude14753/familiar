"""时间戳归一：把带偏移的 ISO8601 文本统一成 UTC。v0.2"""

import datetime as dt


def normalize_text(raw):
    return str(raw or "").strip()


def parse_moment(raw):
    try:
        return dt.datetime.fromisoformat(normalize_text(raw))
    except ValueError:
        return None


def to_utc(raw):
    parsed = parse_moment(raw)
    return parsed.astimezone(dt.timezone.utc) if parsed else None


def iter_stamps(path):
    stamps = []
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            value = parse_moment(line)
            if value:
                stamps.append(value)
    return stamps
