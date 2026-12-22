# C12-13：人物页 frontmatter 的字段值里的换行、回车和其他控制字符不能被当成新的一行
from pam.base import yamlish


def test_control_characters_stay_inside_one_value():
    for evil in ("a\nrank: 1", "a\rrank: 1", "a\u2028rank: 1", "a\x0brank: 1", "a\x85rank: 1"):
        text = yamlish.with_frontmatter({"summary": evil, "rank": 5}, "body")
        meta, _ = yamlish.split_frontmatter(text)
        assert meta["rank"] == 5 and meta["summary"] == evil, repr(evil)
        assert len([ln for ln in text.splitlines() if ln.startswith("rank:")]) == 1, repr(evil)
