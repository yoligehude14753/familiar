# 「主动发现」窗口相关的 Core 部分（FAMILIAR-主动性设计 §7）：系统目标「主动发现」只当产物落脚目录，不进目标页（旧库只迁一次）；
# 目标时间线带 source=proactive（Familiar 主动做的）。三栏数据本身是 proactive.discover.list（proactive_exits，另一分支）。
from __future__ import annotations

from pam.initiative.proactive_work import DISCOVERY_KV, DISCOVERY_RETIRED_KV


def test_old_system_goal_retired_once(app):
    app.db.kv_set(DISCOVERY_RETIRED_KV, None)
    g = app.goals.create("主动发现", "", source="assistant_tracking")
    app.db.kv_set(DISCOVERY_KV, g["goal_id"])
    app.proactive_work._retire_discovery_goal()
    assert app.goals.get(g["goal_id"])["status"] == "retired"
    assert g["goal_id"] not in [x["goal_id"] for x in app.goals.list("active")]
    # 只跑一次：用户自己改回进行中就不再动
    app.goals.update(g["goal_id"], status="active")
    app.proactive_work._retire_discovery_goal()
    assert app.goals.get(g["goal_id"])["status"] == "active"


def test_new_system_goal_starts_retired(app):
    app.db.kv_set(DISCOVERY_KV, None)
    assert app.proactive_work.discovery_goal()["status"] == "retired"


def test_goal_update_source(app):
    g = app.goals.create("去西藏")
    app.goals.add_update(g["goal_id"], "做了一份路书", source="proactive")
    app.goals.add_update(g["goal_id"], "聊天里定了日期")
    ups = {u["title"]: u["source"] for u in app.goals.get(g["goal_id"])["updates"]}
    assert ups["做了一份路书"] == "proactive" and ups["聊天里定了日期"] == ""
