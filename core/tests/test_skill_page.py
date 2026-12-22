# 技能页的停用与删除（T-411，DEC-112/DEC-53）。
# 用 test_inspiration 的临时灵感包夹具，真实 SQLite 与工作区，不连网。
import pytest
from pam.base import yamlish
from pam.feeds.inspiration_catalog import STATE_BLOCKED
from pam.entry.rpc import Rpc
from pam.base.rpc_base import RpcError
from test_inspiration import inspiration, update  # noqa: F401  夹具


def put_skill(root, name, learned=False):
    d = root / name
    d.mkdir(parents=True, exist_ok=True)
    meta = {"name": name, "title": "订餐厅", "description": "订餐厅时先问清人数", "category": "Writing"}
    if learned:
        meta["skill_improvement"] = {"managed": True, "status": "active"}
    (d / "skill.yaml").write_text(yamlish.dumps(meta))
    (d / "SKILL.md").write_text("# 订餐厅\n\n- 先问人数。\n")
    return d


def visible(app):
    return {s["dir"] for s in app.skills.list()}


async def test_disable_and_delete_from_skill_page(app):
    rpc = Rpc(app, background=lambda c: None)
    builtin = sorted(app.skills.builtin_names())[0]
    put_skill(app.skills.root, "restaurant_booking")
    put_skill(app.skills.root, "tea_ritual", learned=True)
    rows = {s["name"]: s for s in (await rpc.call("skills.list", {}))["skills"]}
    assert rows[builtin]["source"] == "builtin" and rows[builtin]["enabled"] and not rows[builtin]["deletable"]
    assert rows["restaurant_booking"]["source"] == "yours" and rows["tea_ritual"]["source"] == "learned"
    # 自带的也能停：模型看不到（列表、常驻提示、搜索都没有），技能页照样列出、标停用
    await rpc.call("skills.set_enabled", {"name": builtin, "enabled": False})
    assert builtin not in visible(app) and f"- {builtin} " not in app.skills.prompt_list()
    assert all(h["name"] != builtin for h in app.skills.find(builtin)["skills"])
    rows = {s["name"]: s for s in (await rpc.call("skills.list", {}))["skills"]}
    assert rows[builtin]["enabled"] is False
    await rpc.call("skills.set_enabled", {"name": builtin, "enabled": True})
    assert builtin in visible(app)
    # 自带的不能删；学到的、你的删前不确认，删了目录也没了
    with pytest.raises(RpcError) as e:
        await rpc.call("skills.delete", {"name": builtin})
    assert e.value.code == "forbidden" and (app.skills.root / builtin).is_dir()
    for name in ("restaurant_booking", "tea_ritual"):
        assert (await rpc.call("skills.delete", {"name": name}))["deleted"] is True
        assert not (app.skills.root / name).exists()
    with pytest.raises(RpcError) as e:
        await rpc.call("skills.delete", {"name": "restaurant_booking"})
    assert e.value.code == "not_found"


async def test_inspiration_skills_managed_on_skill_page(app, inspiration):  # noqa: F811
    service, doc, package = inspiration
    ref = doc["entry"]["skill_ref"]
    service.add("sample", by={"by": "agent", "session_id": "main"})
    rpc = Rpc(app, background=lambda c: None)

    async def row():
        return next(s for s in (await rpc.call("skills.list", {}))["skills"] if s["name"] == ref)

    r = await row()
    assert (r["source"], r["catalog_id"], r["added_by"], r["delisted"], r["enabled"], r["deletable"]) == ("inspiration", "sample", "agent", False, True, True)
    # 在技能页停用：就是灵感的停用，模型看不到（Web / Mac 也能关掉模型装的）
    await rpc.call("skills.set_enabled", {"name": ref, "enabled": False})
    assert service.adoption("sample")["enabled"] is False and ref not in visible(app) and (await row())["enabled"] is False
    await rpc.call("skills.set_enabled", {"name": ref, "enabled": True})
    # 关掉灵感库：显示停用、开关不能动；重新打开回到原来的状态（DEC-53）
    app.modules.set("inspiration", False)
    r = await row()
    assert r["enabled"] is False and r["module_off"] is True and ref not in visible(app)
    with pytest.raises(RpcError) as e:
        await rpc.call("skills.set_enabled", {"name": ref, "enabled": True})
    assert e.value.code == "module_off"
    app.modules.set("inspiration", True)
    assert (await row())["enabled"] is True and ref in visible(app)
    # 灵感库下架：标「已下架」
    doc["entry"]["publish_state"] = STATE_BLOCKED
    update(package, doc)
    assert (await row())["delisted"] is True
    # 删除：连同添加记录，改过的文件也删
    skill = app.skills.root / ref / "SKILL.md"
    skill.write_text(skill.read_text() + "\n用户修改\n")
    await rpc.call("skills.delete", {"name": ref})
    assert service.adoption("sample") is None and not (app.skills.root / ref).exists()
    assert all(s["name"] != ref for s in (await rpc.call("skills.list", {}))["skills"])


def test_demo_only_install_not_listed(app, inspiration):  # noqa: F811
    service, doc, _ = inspiration
    service.install("sample", for_run=True)  # 旧版「运行演示」装上、没添加的包：模型看不到，技能页也不列
    assert (app.skills.root / doc["entry"]["skill_ref"]).is_dir()
    assert all(s["name"] != doc["entry"]["skill_ref"] for s in app.skills.page())
