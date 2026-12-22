# 技能归属与升级（T-419、T-420、T-418）：shell 改了学到的技能也转成「你的」、审计发现被改过不覆盖；自带技能升级不挪走同名的用户技能、
# 另存到 _local 的看得到能找回、新版去掉的自带技能下线、名字跟目录名；会话写技能查密钥和长度；技能页「最近变化」列 7 天内的。
from pam.base.tool_api import ALLOW_ALL, NO_TURN, Origin

import json

import pytest
from conftest import tool_call
from pam.base import yamlish
from pam.store.db import new_id
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError
from pam.base.seeding import SEEDS_MANIFEST, seed_tree, tree_hash
from pam.base.tool_api import ToolContext

MD = ("# 订餐厅\n\n## 先问清\n\n- 问人数和时间。\n\n## 再订位\n\n- 打电话订位。\n\n"
      "## Available connectors\n\n- 用 `connector_search` 找别的连接器。\n\n## Alternatives for better results\n\n- 换个时段。\n")
DESC = {"name": "restaurant_booking", "title": "订餐厅", "description": "订餐厅时先问清人数", "category": "Travel and local plans"}
DAY = 86400


def put_skill(root, name: str, extra: dict | None = None, md: str = MD, yaml_name: str | None = None):
    d = root / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "skill.yaml").write_text(yamlish.dumps({"name": yaml_name or name, "title": "订餐厅", "description": "d", "category": "Writing", **(extra or {})}))
    (d / "SKILL.md").write_text(md)
    return d


def test_upgrade_keeps_same_name_user_skill_and_retires_dropped_builtins(tmp_path):
    dest = tmp_path / "skills"
    seed_tree("skills", dest, upgrade=True, own=True)
    man = json.loads((dest / SEEDS_MANIFEST).read_text())
    # 用户先有了一个名字和「新版新加的自带技能」相同的技能：清单里没有它
    user = dest / "skill_authoring"
    (user / "SKILL.md").write_text("# 我自己的写法\n")
    man.pop("skill_authoring")
    # 新版去掉了两个自带技能：一个没改过，一个被改过
    put_skill(dest, "old_plain")
    put_skill(dest, "old_edited")
    man["old_plain"] = tree_hash(dest / "old_plain")
    man["old_edited"] = "0" * 64
    (dest / SEEDS_MANIFEST).write_text(json.dumps(man))
    rep: dict = {}
    seed_tree("skills", dest, upgrade=True, report=rep, own=True)
    assert "我自己的写法" in (user / "SKILL.md").read_text() and rep["skipped"] == ["skill_authoring"]
    after = json.loads((dest / SEEDS_MANIFEST).read_text())
    assert "skill_authoring" not in after and "old_plain" not in after and "old_edited" not in after
    assert not (dest / "old_plain").exists() and not (dest / "old_edited").exists()
    assert sorted(rep["removed"]) == ["old_edited", "old_plain"]
    assert [n for n, _ in rep["kept_local"]] == ["old_edited"] and (dest / "_local" / rep["kept_local"][0][1] / "SKILL.md").exists()
    # 不传 own（连接器的用法）：行为照旧，不跳过同名目录
    rep2: dict = {}
    seed_tree("skills", dest, upgrade=True, report=rep2)
    assert rep2["skipped"] == []


async def test_kept_copy_listed_in_recent_changes_and_restorable(app):
    root = app.skills.root
    man = json.loads((root / SEEDS_MANIFEST).read_text())
    name = sorted(man)[0]
    (root / name / "SKILL.md").write_text("# 我改过的\n")
    man[name] = "0" * 64  # 种子「变了」，而工作区那份又不是上次装的：要另存
    (root / SEEDS_MANIFEST).write_text(json.dumps(man))
    app.skills.init()
    rpc = Rpc(app, background=lambda c: None)
    got = await rpc.call("skills.changes", {})
    assert [c["kind"] for c in got["changes"]] == ["kept_local"] and got["changes"][0]["name"] == name
    kept = got["kept"]
    assert len(kept) == 1 and kept[0]["name"] == name
    r = await rpc.call("skills.restore_local", {"local": kept[0]["local"]})
    assert r["name"] == f"{name}_mine"
    s = app.skills.get(r["name"])
    assert s and not s["builtin"] and not s["learned"] and "我改过的" in s["body"]
    assert (await rpc.call("skills.changes", {}))["kept"] == []
    with pytest.raises(RpcError) as e:
        await rpc.call("skills.restore_local", {"local": kept[0]["local"]})
    assert e.value.code == "not_found"


def test_name_is_directory_name(app):
    put_skill(app.skills.root, "restaurant_booking", yaml_name="mail_calendar_digest")
    names = [s["name"] for s in app.skills.list(include_retired=True)]
    assert names.count("mail_calendar_digest") == 1 and "restaurant_booking" in names


async def test_shell_edit_makes_learned_skill_yours(app):
    put_skill(app.skills.root, "restaurant_booking", extra={"skill_improvement": {"managed": True, "status": "active"}})
    assert app.skills.get("restaurant_booking")["learned"]
    await app.tool_executor.exec_tool(new_id("call"), "exec", {"action": "run", "command": "echo '- 提前一天订。' >> skills/restaurant_booking/SKILL.md"},
                              ToolContext(session_id="main", origin=Origin.CHAT, turn_id=NO_TURN, allow=ALLOW_ALL), "m")
    s = app.skills.get("restaurant_booking")
    assert not s["learned"] and s["edited_by_user"] and "提前一天" in s["body"]


def test_audit_does_not_overwrite_skill_changed_behind_its_back(app):
    app.skills.publish(DESC, MD, None, None, "wf1")
    s = app.skills.get("restaurant_booking")
    (app.skills.root / "restaurant_booking" / "SKILL.md").write_text(MD.replace("换个时段。", "换家店。"))
    with pytest.raises(PermissionError):
        app.skills.publish(DESC, MD, app.skills.get("restaurant_booking")["revision"], None, "wf2")
    s = app.skills.get("restaurant_booking")
    assert not s["learned"] and "换家店" in s["body"]


async def test_session_skill_write_checks_secret_and_length(app, fake_llm):
    fake_llm.push(tool_call("file.write", path="skills/my_way/SKILL.md", content="# 我的\n\n- 用 sk-abcdefghijklmnopqrstuvwxyz123456 调接口。\n"),
                  tool_call("file.write", path="skills/my_way/SKILL.md", content="# 我的\n\n" + "长" * 20000), "好")
    r = await app.agent.run_turn("记一个做法", session_id="main")
    assert [c["status"] for c in r["tool_calls"]] == ["error", "error"]
    assert "密钥" in r["tool_calls"][0]["content"] and "字节" in r["tool_calls"][1]["content"]
    assert not (app.skills.root / "my_way" / "SKILL.md").exists()


def test_recent_changes_last_seven_days_from_audit(app):
    now = 1_800_000_000.0
    app.skills.record_change("added", "old_one", "旧的", "audit", at=now - 8 * DAY)
    app.skills.record_change("added", "tea_ritual", "泡茶", "audit", at=now - 2 * DAY)
    app.skills.record_change("rewritten", "tea_ritual", "泡茶", "audit", at=now - DAY)
    app.skills.record_change("retired", "tea_ritual", "泡茶", "audit", at=now)
    got = app.skills.changes(now=now)
    assert [c["kind"] for c in got] == ["retired", "rewritten", "added"] and all(c["name"] == "tea_ritual" for c in got)
    # 审计真写的时候记下：新增、改写、淘汰
    app.skills.publish(DESC, MD, None, None, "wf1")
    rev = app.skills.get("restaurant_booking")["revision"]
    app.skills.publish(DESC, MD.replace("换个时段。", "换个时段再订。"), rev, None, "wf2")
    rev = app.skills.get("restaurant_booking")["revision"]
    app.skills.publish({**DESC, "skill_improvement": {"status": "retired"}}, MD, rev, None, "wf3")
    kinds = [c["kind"] for c in app.skills.changes() if c["name"] == "restaurant_booking"]
    assert kinds == ["retired", "rewritten", "added"]


def test_changes_in_the_same_millisecond_do_not_overwrite_each_other(app, monkeypatch):
    """键是毫秒 + 技能名：技能写得快（同一毫秒里新增、改写、淘汰）时，后一条不能把前一条覆盖掉，顺序仍是发生顺序。"""
    from pam.tools.skills import skills as skills_mod

    frozen = 1_800_000_000.0
    import time as real

    class Frozen:  # 只冻住 skills 模块看到的 time.time，别处（数据库、日志）不受影响
        def __getattr__(self, k):
            return getattr(real, k)

        @staticmethod
        def time():
            return frozen

    monkeypatch.setattr(skills_mod, "time", Frozen())
    for kind in ("added", "rewritten", "retired"):
        app.skills.record_change(kind, "tea_ritual", "泡茶", "audit")
    got = app.skills.changes(now=frozen)
    assert [c["kind"] for c in got] == ["retired", "rewritten", "added"]
