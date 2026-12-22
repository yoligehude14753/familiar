# 数据源页「删除读到的内容」（sources.forget）：游标不清，端上不会重读；记时间水位 deleted_at，删除前发生的再报上来不入库（不留指纹表）；不算用户纠正（撤销导入也不算）；
# 只由它撑着的记忆删、别的来源也印证过的只降一档；由它推出的人物页、画像、从这个 AI 工具拉进来的目标跟着改。不调模型，不依赖钟点。
from __future__ import annotations

import json

from pam.mem import history_loop
from pam.store.db import now
from pam.entry.rpc import Rpc

SRC = "mac.safari_history"
ORG = "browser:mac.safari_history"


def rpc(app) -> Rpc:
    return Rpc(app, background=lambda c: None)


def claim(c, cid, text, origin, conf=0.6, quote=""):
    c.execute("INSERT INTO memory_claims(claim_id, kind, text, status, created_at, origin, source_ref, quote, confidence, hypothesis)"
              " VALUES(?,?,?,?,?,?,?,?,?,1)", (cid, "fact", text, "kept", now(), origin, f"obs:{cid}", quote, conf))


def evidence(c, cid, ref, origin):
    c.execute("INSERT INTO memory_evidence(claim_id, source_ref, origin, observed_at, stance, created_at) VALUES(?,?,?,?,?,?)",
              (cid, ref, origin, now(), "support", now()))


async def test_forget_source_keeps_claims_other_sources_back(app):
    app.ingest.register_source(SRC, platform="macos", origin_kind="browser")
    app.ingest.register_source("mac.mail", platform="macos", origin_kind="mail")
    app.ingest.put_observations(SRC, [{"kind": "visit", "text": "西藏自驾路书", "observed_at": 1_762_700_000}], cursor={"rowid": 3})
    md = app.ws.read("MEMORY.md").rstrip("\n")
    app.ws.write("MEMORY.md", md + "\n- 最近在看西藏自驾的路线攻略\n- 每周三晚上去游泳馆游泳\n- 常用邮箱订阅科技周报\n", commit_msg="t")
    app.ws.write("memory/people/li-ming.md", "---\ndisplay_name: 李明\nsummary: 室友\nrank: 1\n---\n# 李明\n\n## Facts\n- 关系：朋友\n- 和你一起看西藏自驾的路线攻略\n")
    app.ws.write("memory/portrait.md", "你最近在规划一次西藏自驾。\n")
    with app.db.write() as c:
        claim(c, "clm_one", "最近在看西藏自驾的路线攻略", ORG)
        evidence(c, "clm_one", "obs:clm_one", ORG)
        claim(c, "clm_two", "每周三晚上去游泳馆游泳", ORG, quote="游泳馆周三晚场")
        evidence(c, "clm_two", "obs:clm_two", ORG)
        evidence(c, "clm_two", "obs:f1", "file:mac.fs")
        claim(c, "clm_mail", "常用邮箱订阅科技周报", "mail:mac.mail", conf=0.7)
        evidence(c, "clm_mail", "obs:clm_mail", "mail:mac.mail")
        evidence(c, "clm_mail", "obs:x9", ORG)
    out = await rpc(app).call("sources.forget", {"source": SRC})
    assert out["claims"] == 1 and out["kept_claims"] == 2 and out["people_lines"] == 1
    rows = {r["claim_id"]: r for r in app.db.all("SELECT * FROM memory_claims")}
    assert rows["clm_one"]["status"] == "forgotten" and rows["clm_one"]["text"] == ""
    two = rows["clm_two"]
    assert two["status"] == "kept" and two["origin"] == "file:mac.fs" and two["source_ref"] == "obs:f1" and two["quote"] == "" and two["confidence"] == 0.4
    assert rows["clm_mail"]["status"] == "kept" and rows["clm_mail"]["confidence"] == 0.5 and rows["clm_mail"]["origin"] == "mail:mac.mail"
    assert not app.db.one("SELECT 1 AS x FROM memory_evidence WHERE origin=?", (ORG,))
    assert {r["claim_id"] for r in app.db.all("SELECT claim_id FROM memory_changes WHERE action='demoted'")} == {"clm_two", "clm_mail"}
    mem = app.ws.read("MEMORY.md")
    assert "西藏自驾" not in mem and "游泳馆" in mem and "科技周报" in mem
    page = app.ws.read("memory/people/li-ming.md")
    assert "西藏" not in page and "关系：朋友" in page
    assert not app.db.one("SELECT 1 AS x FROM memory_corrections")  # 整源删除不算用户纠正
    # 端上不会清游标重读：游标还在。删除前发生的再报上来不入库（时间水位 deleted_at），没带发生时间的按收到时间算、照常收
    assert app.ingest.get_cursor(SRC) == {"rowid": 3}
    assert app.ingest.put_observations(SRC, [{"kind": "visit", "text": "西藏自驾路书", "observed_at": 1_762_700_000}]) == 0
    assert app.ingest.put_observations(SRC, [{"kind": "visit", "text": "新看的网页"}]) == 1


async def test_undo_import_is_not_a_correction(app):
    from pam.ingest import imports

    r = await rpc(app).call("data.imports.paste", {"text": "我养了一只叫团子的猫\n我在学大提琴"}, None)
    src = r["source"]
    with app.db.write() as c:
        c.execute("INSERT INTO memory_claims(claim_id, kind, text, status, created_at, origin, source_ref, topic) VALUES(?,?,?,?,?,?,?,?)",
                  ("clm_imp", "fact", "养了一只叫团子的猫", "kept", now(), f"import:{src}", "obs:x", "宠物"))
    await imports.undo(app, r["import_id"])
    assert app.db.one("SELECT status FROM memory_claims WHERE claim_id='clm_imp'")["status"] == "forgotten"
    assert not app.db.one("SELECT 1 AS x FROM memory_corrections")


def _goal_from(app, title, tool, origin=None):
    g = app.goals.create(title)
    app.goals.add_update(g["goal_id"], f"从 {tool} 的会话里接过来", f"{tool} · /p/app · 2026-11-01 · 会话 s1", source="proactive")
    if origin:
        with app.db.write() as c:
            c.execute("UPDATE goals SET loop_cfg=? WHERE goal_id=?", (json.dumps({"origin": origin}), g["goal_id"]))
    return g["goal_id"]


async def test_forget_tool_drops_goals_pulled_only_from_it(app):
    only = _goal_from(app, "补上登录页的测试", "Claude Code", history_loop.ORIGIN)
    both = _goal_from(app, "迁移数据库", "Claude Code", history_loop.ORIGIN)
    app.goals.add_update(both, "又在 Codex 的会话里看到这件事", "还差回滚脚本\nCodex · /p/app · 2026-11-03", source="proactive")
    user = app.goals.create("写 README")["goal_id"]
    app.goals.add_update(user, "又在 Claude Code 的会话里看到这件事", "安装说明\nClaude Code · /p/app · 2026-11-02", source="proactive")
    app.goals.add_update(user, "我自己记的进展", "Claude Code · 这行是用户写的", source="")
    with app.db.write() as c:
        c.execute("INSERT INTO history_projects(project, tools, open, updated_at) VALUES('/p/app', ?, ?, ?)",
                  (json.dumps(["Claude Code", "Codex"]), json.dumps([{"title": "a", "tool": "Claude Code"}, {"title": "b", "tool": "Codex"}]), now()))
        c.execute("INSERT INTO history_projects(project, tools, updated_at) VALUES('/p/old', ?, ?)", (json.dumps(["Claude Code"]), now()))
    out = history_loop.forget_tool(app, "Claude Code")
    assert out == {"goals_removed": 1, "goal_updates_removed": 2, "projects_kept": 1}
    ids = {r["goal_id"] for r in app.db.all("SELECT goal_id FROM goals")}
    assert only not in ids and both in ids and user in ids
    left = [r["summary"] for r in app.db.all("SELECT summary FROM goal_updates WHERE goal_id IN (?, ?)", (both, user))]
    assert all("Claude Code · /p/app" not in s for s in left) and any("Codex" in s for s in left) and any("用户写的" in s for s in left)
    p = {r["project"]: r for r in app.db.all("SELECT * FROM history_projects")}
    assert set(p) == {"/p/app"} and json.loads(p["/p/app"]["tools"]) == ["Codex"] and [x["title"] for x in json.loads(p["/p/app"]["open"])] == ["b"]
