# F38：邮件、日历（accounts / mail_send）还没做完，registry 标 hidden：默认关 + 关着时对用户和模型都不露出（不改代码、不删数据）。
# 用户：modules.list 没有它们、界面和聊天都打不开、服务页没有邮箱日历；模型：没有 mail 工具、「设置 > 服务」没有邮箱、提示里不再点名「邮件、日历」、
# setup.module 列表里没有且打不开（照实说还没做好）；已经开着的老用户照常显示、能关、数据不动。
import pytest

from pam.base.rpc_base import RpcError
from pam.entry.rpc import Rpc
from test_module_switch import Conn, ctx, module

HIDDEN = ("accounts", "mail_send")


def rpc(app):
    return Rpc(app, background=lambda c: None)


def test_registry_marks_mail_modules_hidden(app):
    for m in HIDDEN:
        assert app.modules.specs[m].hidden and not app.modules.enabled(m)


async def test_user_cannot_see_or_open_them(app):
    out = await rpc(app).call("modules.list", {}, Conn())
    # 表里有最小条目（端上按它判关着，r2 S21-F1），但标 hidden、不带说明和分组，管理页过滤掉不显示
    for m in HIDDEN:
        assert out["modules"][m]["hidden"] is True and out["modules"][m]["enabled"] is False
        assert "summary" not in out["modules"][m]
    with pytest.raises(RpcError) as e:
        await rpc(app).call("modules.set", {"id": "accounts", "enabled": True}, Conn())
    assert e.value.code == "forbidden" and not app.modules.enabled("accounts")


async def test_model_cannot_see_or_open_them(app):
    c = ctx(app, "打开邮件模块")
    listed = await app.tools.get("setup.module", {}).handler(app, c, {"action": "module"})
    assert not {m["id"] for m in listed["modules"]} & set(HIDDEN)
    r = await module(app, c, "accounts", True)
    assert "没做好" in r["error"] and "配置" in r["reply"] and not app.modules.enabled("accounts")
    assert not app.db.all("SELECT 1 FROM approvals")  # 不出确认卡


async def test_no_mail_tools_and_no_mail_pointers_for_model(app):
    assert not [t.name for t in app.tools.for_audience("chat") if t.name.startswith(("mail", "calendar"))]
    assert app.connectors.visible() == [] and app.connectors.prompt_list() == "（暂无）"
    assert app.connectors.search("邮件") == []
    caps = app.ideas.capabilities()
    assert "邮箱" not in caps and "日历" not in caps and "邮件" not in caps  # 写手不会被告知「没连上：邮箱、日历」
    from pam import prompts
    assert "邮件" not in prompts.render("blocks/shared/skills_connectors")
    assert "邮件" not in app.tools.get("connector_search").description
    for s in app.tools.openai_schemas(audience="chat"):
        f = s.get("function", s)
        if f["name"] == "connector_search":
            assert "邮件" not in f["description"] and "日历" not in f["description"]


async def test_services_page_and_connector_rpcs_hide_builtin_mail(app):
    r = await rpc(app).call("connectors.list", {}, Conn())
    assert not {c["id"] for c in r["connectors"]} & {"imap_mail", "caldav_calendar"}
    for m in ("connectors.get", "connectors.connect", "connectors.disconnect"):
        with pytest.raises(RpcError) as e:
            await rpc(app).call(m, {"id": "imap_mail"}, Conn())
        assert e.value.code == "module_disabled"


async def test_existing_user_who_enabled_it_keeps_everything(app):
    app.modules.set("accounts", True)  # 老用户：配置里已经开着
    out = await rpc(app).call("modules.list", {}, Conn())
    assert out["modules"]["accounts"]["enabled"] is True
    assert "imap_mail" in {c["id"] for c in (await rpc(app).call("connectors.list", {}, Conn()))["connectors"]}
    assert app.tools.get("mail.use") is not None
    app.modules.set("accounts", False)  # 能关；关了又藏起来（只剩 hidden 最小条目，管理页不显示）；数据不动
    entry = (await rpc(app).call("modules.list", {}, Conn()))["modules"]["accounts"]
    assert entry["hidden"] is True and entry["enabled"] is False
