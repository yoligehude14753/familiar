"""N04：消息频道不再包 approval.decide 与 connectors.list / get / disconnect，三者直接是各自模块的实现；connectors 返回里没有 mail 字段。"""
from pam.entry.rpc import Rpc


async def test_methods_are_original_implementations(app):
    rpc = Rpc(app, background=lambda c: None)
    assert rpc.handler("approval.decide").__module__ == "pam.entry.approvals_rpc"
    for name in ("connectors.list", "connectors.get", "connectors.disconnect"):
        assert rpc.handler(name).__module__ == "pam.entry.muse_rpc", name


async def test_connectors_list_has_no_mail_field(app):
    app.modules.set("accounts", True)  # 邮箱连接器归「邮件、日历和联系人」模块，关着时 get 回 module_disabled
    rpc = Rpc(app, background=lambda c: None)
    r = await rpc.handler("connectors.list")({}, None)
    assert r["connectors"]
    assert all("mail" not in c for c in r["connectors"])
    one = await rpc.handler("connectors.get")({"id": "imap_mail"}, None)
    assert "mail" not in one["connector"]
    out = await rpc.handler("connectors.disconnect")({"id": "imap_mail"}, None)
    assert "mail" not in out["connector"]
