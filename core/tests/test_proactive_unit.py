# 主动单元收口（M34）：旧管线下线后 app.proactive 就是触发 / 工作单这一条；清单和记账函数在 proactive_ledger。
from __future__ import annotations

import json

import pytest

from pam.initiative import proactive_ledger as ledger
from pam.initiative import proactive_settings as ps
from pam.initiative.proactive_triggers import Triggers, _goal_brief


def test_app_proactive_is_the_trigger_pipeline_and_old_names_are_gone(app):
    assert type(app.proactive) is Triggers
    assert not hasattr(app, "heartbeat")
    for old in ("run", "deliver", "kick_scan", "producers", "sweep_due", "vet_delivery"):
        assert not hasattr(app.proactive, old)


async def test_scheduled_proactive_task_reaches_the_new_scan(app, monkeypatch):
    calls = []

    async def tick(self):
        calls.append("tick")
        return {"collected": 0}

    monkeypatch.setattr(Triggers, "tick", tick)
    app.tasks.ensure_builtin()
    task = app.tasks.get("heartbeat-proactive")
    out, _ = await app.tasks._execute(task, "manual")
    assert calls == ["tick"] and json.loads(out) == {"collected": 0}


def test_goal_brief_keeps_tracking_items_as_their_own_section(app):
    app.goals.create("跑完半马")
    app.goals.create("周五晚上 4 人位", source="assistant_tracking")
    b = _goal_brief(app, False)
    assert b.index("跑完半马") < b.index("正在追踪的事") < b.index("4 人位")


def test_new_workspace_has_default_checklist(app):
    assert len(ledger.checklist(app)) >= 2
    assert not any(w in "".join(ledger.checklist(app)) for w in ("节点", "降价", "包裹"))  # 默认清单只放巡检查得了的
    assert ledger.checklist(app)[1] == "留意你最近在意的事，只有发生直接影响你的重大变化时才提醒你。"


def test_heartbeat_legacy_checklist_keeps_custom_entries_and_original_file(app):
    text = ("- USER.md 里写着他在意的事，有没有直接影响他的大变化（只看对他有影响的，不是每天的新闻）。\n"
            "- [ ] 看一下我的快递\n- 看 HEARTBEAT.md 的变更\n")
    app.ws.write("HEARTBEAT.md", text)
    assert ledger.checklist(app) == ["留意你最近在意的事，只有发生直接影响你的重大变化时才提醒你。", "看一下我的快递", "看 留意清单 的变更"]
    assert app.ws.read("HEARTBEAT.md") == text
    custom = "跟进客户，看看他是不是还想续约，参照 SUPERUSER.md"
    assert ledger.checklist(app, "- " + custom) == [custom]
    old = "- For things USER.md says they care about: has anything changed in a way that directly affects them (only what affects them, not daily news)."
    assert ledger.checklist(app, old) == ["Watch the things you care about and only flag major changes that affect you directly."]


def test_seed_replaces_old_empty_template_once(app):
    app.db.kv_set(ledger.SEEDED, None)
    app.ws.write("HEARTBEAT.md", "# HEARTBEAT\n<!-- 旧模板：只有注释 -->\n")
    assert ledger.seed_default(app) and len(ledger.checklist(app)) >= 2
    app.ws.write("HEARTBEAT.md", "# HEARTBEAT\n")  # 换过之后用户自己清空：不再补回来
    assert not ledger.seed_default(app) and ledger.checklist(app) == []


def test_seed_keeps_user_checklist(app):
    app.db.kv_set(ledger.SEEDED, None)
    app.ws.write("HEARTBEAT.md", "# HEARTBEAT\n- 看快递\n")
    assert not ledger.seed_default(app) and ledger.checklist(app) == ["看快递"]


def test_seed_replaces_untouched_old_default_but_not_an_edited_one(app):
    old = ledger.OLD_DEFAULT_ITEMS[2]
    app.ws.write("HEARTBEAT.md", "# HEARTBEAT\n<!-- 旧 -->\n" + "".join(f"- {x}\n" for x in sorted(old)))
    assert ledger.seed_default(app) and len(ledger.checklist(app)) == 2
    items = sorted(old)[:2] + ["看一下我的快递"]
    app.ws.write("HEARTBEAT.md", "# HEARTBEAT\n" + "".join(f"- {x}\n" for x in items))
    app.db.kv_set(ledger.SEEDED, "1")
    assert not ledger.seed_default(app) and "看一下我的快递" in ledger.checklist(app)


async def test_heartbeat_task_refreshes_the_settings_block(app):
    ps.update(app, {"speak_up": "urgent"})
    assert (await ledger.heartbeat(app))["outcome"] in ("patrolled", "snoozed", "disabled")
