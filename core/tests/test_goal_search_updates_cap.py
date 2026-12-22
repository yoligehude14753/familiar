# B25 I-21：goals.search 只读候选目标的时间线，每个目标最多看最近 SEARCH_UPDATES_PER_GOAL 条，不再整张 goal_updates 读进内存。
# 跑：uv run pytest tests/test_goal_search_updates_cap.py
from pam.store.db import new_id, now
from pam.tasking import goals as goals_mod


def _add(app, gid, title, age_s):
    with app.db.write() as cx:
        cx.execute("INSERT INTO goal_updates (update_id, goal_id, title, summary, effective_at) VALUES (?,?,?,?,?)", (new_id("gu"), gid, title, "", now() - age_s))


def test_search_finds_recent_update_words_and_ignores_other_goals(app):
    a = app.goals.create("目标甲")["goal_id"]
    b = app.goals.create("目标乙")["goal_id"]
    app.goals.add_update(a, "背完五十音")
    app.goals.add_update(b, "买了菜")
    assert [g["goal_id"] for g in app.goals.search("五十音")] == [a]


def test_search_only_looks_at_most_recent_updates(app, monkeypatch):
    monkeypatch.setattr(goals_mod, "SEARCH_UPDATES_PER_GOAL", 3)
    gid = app.goals.create("目标丙")["goal_id"]
    _add(app, gid, "很久以前的冷门词汇咕噜", 1000)
    for i in range(3):
        _add(app, gid, f"近况{i}", 10 - i)
    assert app.goals.search("咕噜") == []  # 第 4 新的那条已不在窗口里
    assert [g["goal_id"] for g in app.goals.search("近况1")] == [gid]
