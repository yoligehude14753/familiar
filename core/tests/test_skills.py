# skills 领域（B:relationships-skills）：policy 读取、种子哈希升级、自带只读与 amends、学到的被改后转非托管、常驻列表预算、检索契约、校验、度量按 proxy、证据聚合、提示拼装。
# 跑：~/Documents/pam-muse-ref/tools/slot.sh pytest 3 env PAM_TEST_LAT_SCALE=3 uv run pytest tests/test_skills.py
import json

import pytest
from conftest import tool_call
from pam.base import design, yamlish
from pam.base.seeding import SEEDS_MANIFEST, seed_tree, tree_hash
from pam.tools.skills.skills import Skills

MD = ("# 订餐厅\n\n## 先问清\n\n- 问人数和时间。\n\n## 再订位\n\n- 跑 `book --a 1; echo ok` 订位。\n\n```sh\nbook --party 2; echo done\n```\n\n"
      "## Available connectors\n\n- 用 `connector_search` 找别的连接器。\n\n## Alternatives for better results\n\n- 换个时段。\n")
DESC = {"name": "restaurant_booking", "title": "订餐厅", "description": "订餐厅时先问清人数", "category": "Travel and local plans", "include_in_prompt": True}


def override(app, text: str):
    p = app.cfg.data_dir / "design" / "policies" / "skills.toml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


def put_skill(app, name: str, desc: str = "d", include: bool = True, extra: dict | None = None, md: str = MD):
    d = app.skills.root / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "skill.yaml").write_text(yamlish.dumps({"name": name, "title": name, "description": desc, "category": "Writing", "include_in_prompt": include, **(extra or {})}))
    (d / "SKILL.md").write_text(md)


def test_policy_defaults():
    p = design.policy("skills")
    assert p.get("search.default_top_k", 0) == 5 and p.get("search.max_top_k", 0) == 20 and p.get("authoring.max_skill_bytes", 0) == 40000
    assert p.get("seeds.auto_upgrade", False) is True and p.get("audit.consolidate_at", 0) == 0  # I-10：不再按个数定合并


def test_validate_ignores_code_and_checks_shape():
    assert Skills.validate(DESC, MD) == []
    one = MD.replace("## 再订位\n\n- 跑 `book --a 1; echo ok` 订位。\n\n```sh\nbook --party 2; echo done\n```\n\n", "")
    assert Skills.validate(DESC, one) == []  # I-10：方法分几节不再硬查
    assert any("标签" in p for p in Skills.validate(DESC, MD.replace("- 问人数和时间。", "- 人数：问清楚")))
    assert any("表格" in p for p in Skills.validate(DESC, MD.replace("- 换个时段。", "| a | b |\n|---|---|")))
    assert any("密钥" in p for p in Skills.validate(DESC, MD.replace("- 换个时段。", "- 用 sk-abcdefghijklmnopqrstuvwxyz123456 调用。")))
    assert any("最后一节" in p for p in Skills.validate(DESC, MD + "\n## 附录\n\n- x\n"))
    assert any("description" in p for p in Skills.validate({**DESC, "description": "长" * 200}, MD))
    assert any("禁用" in p for p in Skills.validate(DESC, MD.replace("- 换个时段。", "- 换个时段；或者换家店。")))


def test_seed_upgrade_replaces_and_keeps_local_copy(tmp_path):
    dest = tmp_path / "skills"
    assert "skill_authoring" in seed_tree("skills", dest, upgrade=True)
    man = json.loads((dest / SEEDS_MANIFEST).read_text())
    assert man["skill_authoring"] == tree_hash(dest / "skill_authoring")
    assert seed_tree("skills", dest, upgrade=True) == []  # 种子没变：不动
    # 模拟旧版本（清单记的是旧哈希，工作区是旧版本内容）：升级替换，不留副本
    (dest / "skill_authoring" / "SKILL.md").write_text("# 旧版\n")
    man["skill_authoring"] = tree_hash(dest / "skill_authoring")
    (dest / SEEDS_MANIFEST).write_text(json.dumps(man))
    assert seed_tree("skills", dest, upgrade=True) == ["skill_authoring"] and "旧版" not in (dest / "skill_authoring" / "SKILL.md").read_text()
    assert not (dest / "_local").exists()
    # 清单之前就存在的工作区（被人改过、没有清单）：先挪到 _local 再替换
    (dest / "mail_calendar_digest" / "SKILL.md").write_text("# 用户改的\n")
    (dest / SEEDS_MANIFEST).unlink()
    assert "mail_calendar_digest" in seed_tree("skills", dest, upgrade=True)
    kept = list((dest / "_local").glob("mail_calendar_digest-*"))
    assert kept and "用户改的" in (kept[0] / "SKILL.md").read_text()


async def test_builtin_read_only_and_learned_becomes_unmanaged(app, fake_llm):
    fake_llm.push(tool_call("file.write", path="skills/skill_authoring/SKILL.md", content="# x"), "好")
    r = await app.agent.run_turn("改一下写 skill 的方法", session_id="main")
    assert r["tool_calls"][0]["status"] == "error" and "amends" in r["tool_calls"][0]["content"]
    put_skill(app, "restaurant_booking", extra={"skill_improvement": {"managed": True, "status": "active"}})
    assert app.skills.get("restaurant_booking")["learned"]
    fake_llm.push(tool_call("file.read", path="skills/restaurant_booking/SKILL.md"),
                  tool_call("file.edit", path="skills/restaurant_booking/SKILL.md", old_string="换个时段。", new_string="换个时段再订。"), "好")
    await app.agent.run_turn("订餐 skill 里改一句", session_id="main")
    s = app.skills.get("restaurant_booking")
    assert not s["learned"] and s["edited_by_user"]
    with pytest.raises(PermissionError):
        app.skills.publish(DESC, MD, s["revision"], None, "wf")


def test_prompt_list_budget_and_tags(app):
    for i in range(12):
        put_skill(app, f"learned_{i:02d}", desc="很长的描述" * 10, extra={"skill_improvement": {"managed": True}})
    put_skill(app, "hidden_one", include=False)
    put_skill(app, "fix_authoring", extra={"amends": {"skill": "skill_authoring", "reviewed_revision": "x"}})
    full = app.skills.prompt_list()
    assert "（自带）" in full and "（学到的）" in full and "（修订 skill_authoring）" in full and "hidden_one" not in full
    override(app, "[prompt_list]\nbudget_chars = 900\n")
    mid = app.skills.prompt_list()
    assert len(mid) <= 900 and "learned_11" in mid and "很长的描述很长的描述很长的描述很长的描述很长的描述很长的描述" not in mid.split("learned_11")[1]
    override(app, "[prompt_list]\nbudget_chars = 200\n")
    tiny = app.skills.prompt_list()
    assert "用 skill_search 搜" in tiny and "pam.skill_search" not in tiny and "还有" in tiny


def test_one_non_utf8_skill_is_skipped_not_fatal(app):
    """T-421：一个技能文件不是 UTF-8（或 yaml 坏了）只跳过它，别的技能、常驻列表照常。"""
    put_skill(app, "good_one", desc="好的那个")
    put_skill(app, "bad_md")
    (app.skills.root / "bad_md" / "SKILL.md").write_bytes("# 坏编码\n".encode("gbk") + b"\xff\xfe\x80")
    put_skill(app, "bad_yaml")
    (app.skills.root / "bad_yaml" / "skill.yaml").write_bytes(b"name: bad_yaml\ntitle: \xc0\xc1\n")
    names = {s["dir"] for s in app.skills.list()}
    assert "good_one" in names and not names & {"bad_md", "bad_yaml"}
    assert "good_one" in app.skills.prompt_list() and app.skills.get("bad_md") is None


def test_find_exact_first_cap_and_amends(app):
    put_skill(app, "restaurant_booking", desc="订餐厅时先问清人数")
    put_skill(app, "booking_notes", desc="订餐厅 订餐厅 记录")
    put_skill(app, "booking_fix", desc="改进", extra={"amends": {"skill": "restaurant_booking", "reviewed_revision": "x"}})
    r = app.skills.find("restaurant_booking")
    assert r["skills"][0]["name"] == "restaurant_booking" and any(h["name"] == "booking_fix" and h["amends"] == "restaurant_booking" for h in r["skills"])
    assert "score" not in r["skills"][0] and r["skills"][0]["source"] == "workspace"
    for i in range(25):
        put_skill(app, f"menu_{i:02d}", desc="订餐厅 菜单")
    big = app.skills.find("订餐厅", top_k=99)
    assert len([h for h in big["skills"] if not h["amends"]]) == 20 and big["has_more"] is True
    assert app.skills.find("skill_authoring")["skills"][0]["source"] == "builtin"


async def test_calibration_uses_declared_proxy(app, fake_llm):
    job = app.tasks.create("订餐", "订餐厅", "daily@09:00")
    other = app.tasks.create("别的", "无关", "daily@09:00")
    put_skill(app, "restaurant_booking", extra={"skill_improvement": {"managed": True, "measurement": {
        "proxy": "订餐失败", "proxy_kind": "task_failures", "match": "订餐", "window_days": 1, "installed_at": 1000.0}}})
    put_skill(app, "old_one", extra={"skill_improvement": {"managed": True, "measurement": {"proxy": "随便", "window_days": 1, "installed_at": 1000.0}}})
    with app.db.write() as c:
        for i, (jid, t) in enumerate([(job, 500), (job, 600), (other, 1500), (other, 1600), (job, 2000)]):
            c.execute("INSERT INTO task_runs(run_id,job_id,trigger,status,started_at,finished_at,error) VALUES(?,?,'scheduled','failed',1,?,'x')", (f"r{i}", jid["job_id"], t))
    cal = {r["skill"]: r for r in app.skill_audit.calibration()}
    assert cal["restaurant_booking"]["before"] == 2 and cal["restaurant_booking"]["after"] == 1 and cal["restaurant_booking"]["verdict"] == "ended"  # 有没有改善由审计看这两个数判断
    assert cal["old_one"]["verdict"] == "undeclared" and cal["old_one"]["comparable"] is False


def test_evidence_shapes_reads_stale(app):
    job = app.tasks.create("简报", "写简报", "daily@09:00")
    with app.db.write() as c:
        for i in range(3):
            c.execute("INSERT INTO task_runs(run_id,job_id,trigger,status,started_at,finished_at,error) VALUES(?,?,'scheduled','failed',1,9e9,?)",
                      (f"r{i}", job["job_id"], f"达到 {12 + i} 步上限"))
    app.session_store.add_message("main", "assistant", "", tool_calls=[{"id": "c1", "type": "function", "function": {"name": "pam__read", "arguments": json.dumps({"path": "skills/skill_authoring/SKILL.md"})}}])
    put_skill(app, "uses_gone", extra={"skill_improvement": {"managed": True}}, md=MD.replace("`connector_search`", "`file.no_such_tool`"))
    ev = app.skill_audit.evidence(0)
    assert ev["failure_shapes"][0] == {"shape": "达到 N 步上限", "count": 3}
    assert ev["skill_reads"] == {"skill_authoring": 1}
    assert ev["stale_refs"] == [{"skill": "uses_gone", "missing": ["file.no_such_tool"]}]


async def test_skills_rpc(app):
    from pam.entry.muse_rpc import routes as muse_routes
    from rpc_util import fns

    class R:
        pass

    rpc = R()
    rpc.app = app
    ms = fns(muse_routes(rpc.app, None))
    rows = {s["name"]: s for s in (await ms["skills.list"]({}, None))["skills"]}
    assert rows["skill_authoring"]["builtin"] is True and rows["skill_authoring"]["amends"] is None
    assert rows["goals"]["ui_title"] == "目标" and rows["goals"]["ui_summary"].startswith("帮你")  # 技能页文案（memory-ui），不是 description
    put_skill(app, "weekly_report")  # 学到的 skill 没写 ui_title：不露目录名（memory-ui 审查 #11）
    put_skill(app, "zh_named", extra={"title": "周报"})
    rows = {s["name"]: s for s in (await ms["skills.list"]({}, None))["skills"]}
    assert rows["weekly_report"]["ui_title"] == "学到的做法" and rows["zh_named"]["ui_title"] == "周报"
    app.cfg.language = "en"
    rows = {s["name"]: s for s in (await ms["skills.list"]({}, None))["skills"]}
    assert rows["zh_named"]["ui_title"] == "A way of working I learned" and rows["goals"]["ui_title"] == "Goals"
    app.cfg.language = "zh"


def test_prompt_list_tags_follow_language(app):
    app.cfg.language = "en"
    s = app.skills.prompt_list()
    assert "(built-in)" in s and "自带" not in s
    app.cfg.language = "zh"
    assert "（自带）" in app.skills.prompt_list()
