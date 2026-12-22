import tomllib

import pytest

from pam.conf.tomledit import set_table_value


@pytest.mark.parametrize("header", ["[feed] # feed settings", "\t[feed]# feed settings"])
def test_insert_into_commented_header(header):
    neighbor = "[[sources]] # first source\nenabled = false\n"
    text = f"{header}\n# keep this note\n{neighbor}"

    result = set_table_value(text, "feed", "enabled", True, if_missing=True)

    assert result == f"{header}\nenabled = true\n# keep this note\n{neighbor}"
    assert tomllib.loads(result) == {"feed": {"enabled": True}, "sources": [{"enabled": False}]}
    assert set_table_value(result, "feed", "enabled", False, if_missing=True) == result


def test_replace_in_commented_header_preserves_inline_comment():
    text = '[feed] # settings\nname = "old#name"  # display name\n[feed.extra]\nname = "untouched"\n'

    result = set_table_value(text, "feed", "name", "new#name")

    assert result == text.replace('"old#name"', '"new#name"')
    assert tomllib.loads(result)["feed"]["name"] == "new#name"
