"""T-009：打开连接器详情只看状态不放行；点「检查连接」才记指纹；自建程序只拿到自己那段配置。T-010：剪贴板读到的密钥先打码。"""
import json

from pam.entry.muse_rpc import routes as muse_routes

from rpc_util import fns


class _R:
    pass


def _mine(app, body: str):
    d = app.ws.root / "connectors" / "mine"
    (d / "bin").mkdir(parents=True, exist_ok=True)
    (d / "connector.yaml").write_text("id: mine\ntitle: 我的\nrequire_auth: false\n")
    (d / "CONNECTOR.md").write_text("# mine\n")
    p = d / "bin" / "mine"
    p.write_text(body)
    p.chmod(0o755)
    return p


async def test_detail_check_does_not_pin(app):
    rpc = _R()
    rpc.app = app
    ms = fns(muse_routes(rpc.app, None))
    out = app.cfg.data_dir / "seen_cfg"
    _mine(app, f'#!/bin/sh\ncat "$PAM_CONNECTORS_CONFIG" > {out}\necho \'{{"status": "connected"}}\'\n')
    app.connectors.config_path.write_text('[mine]\nhost = "h"\n\n[imap_mail]\npassword_file = "/x/other_pw"\n')
    got = (await ms["connectors.get"]({"id": "mine", "check": True}, None))["connector"]["check"]
    assert got["status"] == "unconfirmed" and not out.exists()  # 自动检查不跑没确认过的程序（W2 起回包带结构化 fail，不只一个 status）
    assert app.connectors.program(app.connectors.get("mine"), "connectors/mine/bin/mine")[0] is None
    got = (await ms["connectors.get"]({"id": "mine", "check": True, "pin": True}, None))["connector"]["check"]
    assert got["status"] == "connected"
    seen = out.read_text()
    assert '"host" = "h"' in seen and "other_pw" not in seen and "imap_mail" not in seen
    # 模型改了程序：再自动查也不放行
    _mine(app, '#!/bin/sh\necho \'{"status": "connected"}\'\n')
    assert (await ms["connectors.get"]({"id": "mine", "check": True}, None))["connector"]["check"]["status"] == "unconfirmed"
    # 点「连接」也放行
    app.connectors.connect("mine")
    assert (await ms["connectors.get"]({"id": "mine", "check": True}, None))["connector"]["check"]["status"] == "connected"


async def test_clipboard_masks_secrets(app, monkeypatch):
    from pam.tools.computer import clipboard as clipboard_tool
    from pam.mesh import nodes

    async def invoke(node, cmd, params):
        return {"text": "token sk-proj-abcdefghijklmnopqrstuv 和 AKIAABCDEFGHIJKLMNOP，密码是 Abc12345"}

    monkeypatch.setattr(clipboard_tool.nodes, "pick", lambda *a, **k: nodes.Pick({"node_id": "m", "platform": "macos"}))
    monkeypatch.setattr(app.nodes, "invoke", invoke)
    r = await clipboard_tool._clipboard(app, None, {"action": "read"})
    assert "sk-proj-abc" not in r["text"] and "AKIA" not in r["text"] and "Abc12345" not in r["text"]
    json.dumps(r)
