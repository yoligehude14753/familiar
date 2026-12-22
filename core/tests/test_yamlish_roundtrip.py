# G10-F3 / F4 / F5 / F8 的回归：yamlish 换成 PyYAML 后读写往返成立、坏文件只跳过自己；日历 ICS 换成 icalendar 后反转义与提醒取整正确。
# 怎么跑：uv run pytest tests/test_yamlish_roundtrip.py -q；不连网。
import pytest

from pam.base import yamlish
from pam.tools import calendar as ct

ROUNDTRIP = [
    {"a": "~"},
    {"a": 1.5},
    {"a": [[1, 2], ["x"]]},
    {"d": "2026-10-28"},
    {"s": "a\u2028b", "t": "x\x85y", "u": "tab\tin"},
    {"yes_word": "yes", "on_word": "on", "null_word": "null", "num_word": "12"},
    {"nested": {"k": [{"x": 1}, {"y": "z: w"}]}},
    {"colon": "Lets Familiar work: find mail", "hash": "a # b"},
]


@pytest.mark.parametrize("value", ROUNDTRIP)
def test_yamlish_roundtrip(value):
    assert yamlish.loads(yamlish.dumps(value)) == value


def test_frontmatter_roundtrip_keeps_body():
    text = yamlish.with_frontmatter({"summary": "a\nrank: 1", "rank": 5}, "正文")
    meta, body = yamlish.split_frontmatter(text)
    assert meta == {"summary": "a\nrank: 1", "rank": 5} and body == "正文"


def test_load_file_skips_bad_file(tmp_path):
    bad = tmp_path / "bad.yaml"
    bad.write_text("a: [unclosed\n", encoding="utf-8")
    good = tmp_path / "good.yaml"
    good.write_text("a: 1\n", encoding="utf-8")
    assert yamlish.load_file(bad) is None
    assert yamlish.load_file(good) == {"a": 1}
    assert yamlish.load_file(tmp_path / "missing.yaml") is None


def test_connectors_skip_bad_yaml(app):
    root = app.connectors.root
    for name, yaml_text in (("zz_bad", "id: zz_bad\ntitle: [unclosed\n"), ("zz_good", "id: zz_good\ntitle: 好的\n")):
        d = root / name
        d.mkdir(parents=True, exist_ok=True)
        (d / "connector.yaml").write_text(yaml_text, encoding="utf-8")
        (d / "CONNECTOR.md").write_text("# x\n", encoding="utf-8")
    ids = {c["id"] for c in app.connectors.list()}
    assert "zz_good" in ids and "zz_bad" not in ids


def _ics(extra_event_lines: str) -> str:
    return ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:u1\r\nDTSTART:20300101T010000Z\r\n"
            + extra_event_lines + "END:VEVENT\r\nEND:VCALENDAR\r\n")


def test_ics_backslash_n_roundtrip():
    original = "a\\nb"  # 字面反斜杠 + n，不是换行
    ev = ct.parse_events(_ics(f"DESCRIPTION:{ct.ics_escape(original)}\r\n"))[0]
    assert ev["description"] == original
    real_newline = ct.parse_events(_ics(f"DESCRIPTION:{ct.ics_escape('a' + chr(10) + 'b')}\r\n"))[0]
    assert real_newline["description"] == "a\nb"


def test_trigger_seconds_not_zero():
    ev = ct.parse_events(_ics("BEGIN:VALARM\r\nACTION:DISPLAY\r\nTRIGGER:-PT30S\r\nEND:VALARM\r\n"
                              "BEGIN:VALARM\r\nACTION:DISPLAY\r\nTRIGGER:-P1DT2H\r\nEND:VALARM\r\n"
                              "BEGIN:VALARM\r\nACTION:DISPLAY\r\nTRIGGER;VALUE=DATE-TIME:20300101T000000Z\r\nEND:VALARM\r\n"))[0]
    minutes = [a.get("minutes") for a in ev["alarms"]]
    assert minutes == [1, 26 * 60, None]
