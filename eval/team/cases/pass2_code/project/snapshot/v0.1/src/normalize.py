"""时间戳归一：把带偏移的 ISO8601 文本统一成 UTC。v0.1"""

import datetime as dt


def normalize_text(raw):
    return str(raw or "").strip()


def parse_moment(raw):
    return dt.datetime.fromisoformat(normalize_text(raw))


def to_utc(raw):
    return parse_moment(raw).astimezone(dt.timezone.utc)


def iter_stamps(path):
    stamps = []
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            if line.strip() and not line.strip().startswith("#"):
                stamps.append(parse_moment(line))
    return stamps
