# 无时效点子的 expires_at：明确哨兵 NO_EXPIRY（2100-01-01，可格式化），不再是 9e12（公元 287168 年，`pam ideas list` 整页崩）。
from datetime import datetime

from pam.feeds.ideas import NO_EXPIRY, expiry_text, has_expiry


def test_sentinel_is_formattable_and_means_no_expiry():
    datetime.fromtimestamp(NO_EXPIRY)  # 不抛 year out of range
    assert not has_expiry(NO_EXPIRY) and not has_expiry(9e12) and not has_expiry(None) and not has_expiry(0)
    assert has_expiry(1_800_000_000)
    assert expiry_text(NO_EXPIRY) == "无时效" and expiry_text(9e12) == "无时效"  # 迁移前的旧值也不崩
    assert expiry_text(1_800_000_000) != "无时效"


def _row(app, i, exp):
    with app.db.write() as c:
        c.execute("INSERT INTO ideas(idea_id,title,dedup_key,expires_at,created_at) VALUES(?,?,?,?,?)", (i, "t" + i, "k" + i, exp, 1.0))


def test_legacy_9e12_rows_migrated_and_still_active(app):
    _row(app, "old", 9e12)
    _row(app, "dated", 4_000_000_000.0)
    app.db._migrate()
    assert app.db.one("SELECT expires_at FROM ideas WHERE idea_id='old'")["expires_at"] == NO_EXPIRY
    assert app.db.one("SELECT expires_at FROM ideas WHERE idea_id='dated'")["expires_at"] == 4_000_000_000.0
    assert {r["idea_id"] for r in app.ideas.active()} >= {"old", "dated"}
    assert app.ideas.brief(app.ideas.get("old"))["status"] == "active"
    app.db._migrate()  # 幂等
