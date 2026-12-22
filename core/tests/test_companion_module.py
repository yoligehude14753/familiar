# 陪伴与成长模块（modules/REGISTRY.toml companion）：关掉回到普通助理人设、旋钮按默认、不拼认识的情况、夜间不跑成长；人设数据不动，打开原样回来。
from __future__ import annotations


IDENT = "---\npreset: default\ndials:\n  warmth: 0.6\n  playfulness: 0.4\n  directness: 0.7\n  verbosity: 0.15\n  initiative: 1.0\n---\n\n# IDENTITY\n名字：mili\n"


async def test_companion_off_falls_back_and_on_restores(app):
    app.modules.set("companion", True)  # companion 默认关（MVP V0.1）；这里从开着测起
    app.ws.write("IDENTITY.md", IDENT)
    app.session_store.add_message("main", "user", "在吗")
    assert app.persona.dials()["verbosity"] < 0.3
    known = app.persona.acquaintance_line()
    assert known and known in app.persona.directives("main", "user_chat")
    app.modules.set("companion", False)
    assert app.persona.dials()["verbosity"] == 0.3  # 默认旋钮
    assert not [x for x in app.persona.directives("main", "user_chat") if x and (x == known or "旋钮" in x)]
    assert "verbosity: 0.15" in app.ws.read("IDENTITY.md")  # 人设数据不动
    assert app.alignment.acquaintance()["user_messages"] == 1  # 认识的情况是现取的事实：模块关着别处也能用
    app.modules.set("companion", True)
    assert app.persona.dials()["verbosity"] < 0.3
