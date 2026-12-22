# C12-04：url_seen 原来是子串匹配——会话里出现过 https://a.com/x-evil，就能让 https://a.com/x 过「见过」检查。现在要整条 URL 边界匹配。
import json
import time
from types import SimpleNamespace

import pytest

from pam.tools._common import url_seen


def say(app, sid, role, content):
    with app.db.write() as c:
        c.execute("INSERT INTO messages(message_id,session_id,role,content,tool_calls,created_at) VALUES(?,?,?,?,?,?)",
                  (f"m_{time.time_ns()}", sid, role, content, None, time.time()))


@pytest.fixture
def ctx(app):
    sid = app.session_store.new_session("chat", title="t")
    return SimpleNamespace(session_id=sid), sid


@pytest.mark.parametrize("seen,asked,want", [
    ("来源 https://a.com/x 很好", "https://a.com/x", True),
    ("来源 https://a.com/x/ 很好", "https://a.com/x", True),
    ("见 https://a.com/x。", "https://a.com/x", True),
    ('{"url": "https://a.com/x"}', "https://a.com/x", True),
    ("(https://a.com/x)", "https://a.com/x", True),
    ("https://a.com/x-evil", "https://a.com/x", False),
    ("https://a.com/x?token=1", "https://a.com/x", False),
    ("https://a.com.evil.net/x", "https://a.com", False),
    ("https://a.com/xyz", "https://a.com/x", False),
    ("https://a.com:8080/x", "https://a.com", False),
])
def test_boundary(app, ctx, seen, asked, want):
    c, sid = ctx
    say(app, sid, "tool", seen)
    assert url_seen(app, c, asked) is want
