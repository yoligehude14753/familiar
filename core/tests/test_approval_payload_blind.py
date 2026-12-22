# B6 → B2 收口（A1）：approvals.list 回给端上的 payload 递归脱敏。
# 验证：1 明文密钥 / 口令 / 卡号 / 收款账号 / 金额不再回明文（键名点名的整值遮、命令串里的内联密钥由 Redactor 认出来遮）
#       2 结构字段（tool / card / status / options）与 payload 的键一份不差，sec_digest 与 SECRET_ 引用原样留着
#       3 approval.decide 仍拿库里的原文（决定 / 执行不受脱敏影响）
from __future__ import annotations

import asyncio
import json

from approval_helpers import click
from pam.base import locale as i18n
from pam.guard import safety
from pam.store.db import dumps, now
from pam.tasking import approval_decide as ad

from pam.entry.rpc import Rpc

GH = "ghp_0123456789012345678901234567890abc"  # 形状像 GitHub token（credentials.SECRET_PATTERNS 认得出）
DIGEST = "9f2c4a1b" * 8  # sec_digest：规范哈希，决定路径拿它核对参数没被改过
SLOT = "${PAM_SECRET_abc12345}"  # 结构化 Secret 的密文槽：执行那一下才换回真值

EXEC_ARGS = {
    "run": "rid_1",
    "command": f"curl -H 'X-Api-Key: {GH}' 'https://example.test/hook?k={SLOT}'",  # shell 命令里有内联密钥和密文槽
    "password": "hunter2",  # 键名点名：短口令也遮（不像密钥也遮）
    "params": {"access_token": "tok_abcdef123456", "note": "普通说明", "nested": {"api_key": "k-999999"}},
    "sec_digest": DIGEST,
    "binding": SLOT,
    "card_number": "4242 4242 4242 4242",
    "payee_account": "6222021234567890123",
    "amount_minor": 987654,
}

PAY = {"kind": "payment", "merchant": "示例水到家", "domain": "", "url": "", "amount_minor": 987654, "currency": "CNY",
       "items": ["景田饮用水18.9L"], "summary": "付款", "stage": "pay", "editable": False,
       "option_labels": {"allow_once": "允许这一次", "deny": "不允许"}}  # 模型写在卡上的按钮文字（sentinel.options 只下发写了文字的）

SEND_ARGS = {"action": "send", "to": "a@b.com", "subject": "周报", "body": "正文", "password": "hunter2", "api_token": "tok_abcdef123456"}
SEND_CARD = {"kind": "send", "channel": "email", "recipient": "a@b.com", "recipient_display": "a", "subject": "周报",
             "body": "正文", "attachments": [], "editable": True}


def rpc(app):
    return Rpc(app, lambda coro: asyncio.ensure_future(coro))


def add(app, aid, tool, payload, card, status="pending", sid="main"):
    with app.db.write() as c:
        c.execute("INSERT INTO approvals(approval_id,tool,payload,scope,origin,session_id,status,reason,created_at,card)"
                  " VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (aid, tool, dumps(payload), "{}", "chat", sid, "pending", "x", now() - 5, dumps(card)))
    if status != "pending":
        app.sentinel.decide(aid, {"approved": "allow_once", "denied": "deny"}[status])
    return aid


async def listed(app, aid, sid="main"):
    rows = (await rpc(app).call("approvals.list", {"session_id": sid}))["approvals"]
    return next(x for x in rows if x["approval_id"] == aid)


async def test_list_blinds_secrets_and_keeps_shape(app):
    """payload 里的 password / token / 卡号 / 收款账号 / 金额不回明文；键、tool、card、status、options 一份不差。"""
    aid = add(app, "apr_blind_exec", "exec.run", EXEC_ARGS, dict(PAY), sid="main")
    a = await listed(app, aid)
    p, blob = a["payload"], json.dumps(a, ensure_ascii=False)
    mask = safety.mask(i18n.effective(app))

    # 1) 明文一个都不在（整个回包里都没有，不只 payload；金额在卡上本来就显示，只在 payload 里断）
    for plain in ("hunter2", "tok_abcdef123456", "k-999999", "4242 4242 4242 4242", "6222021234567890123", GH):
        assert plain not in blob, plain
    assert "987654" not in json.dumps(p, ensure_ascii=False)

    # 2) 键名点名的整值遮（口令 / token 嵌两层也遮）
    assert p["password"] == mask and p["params"]["access_token"] == mask and p["params"]["nested"]["api_key"] == mask
    assert p["card_number"] == mask and p["payee_account"] == mask and p["amount_minor"] == mask
    # 命令串里的内联密钥被认出来遮掉，密文槽留着（执行时才换真值）；不认识就当普通文字留着
    assert GH not in p["command"] and SLOT in p["command"] and p["params"]["note"] == "普通说明"

    # 3) sec_digest 与密文引用原样留着：决定路径要用规范哈希核对参数
    assert p["sec_digest"] == DIGEST and p["binding"] == SLOT

    # 4) 结构不变：payload 的键（含嵌套）与原来一致；tool / card / status / options 是原样
    assert set(p) == set(EXEC_ARGS) and set(p["params"]) == set(EXEC_ARGS["params"])
    assert a["tool"] == "exec.run" and a["status"] == "pending"
    assert a["card"] == {**a["card"], **PAY}  # 卡是原样（付款卡另有 rows / amount_text 这类展示字段，是 sentinel.view 本来就补的）
    assert a["card"]["amount_minor"] == 987654 and a["card"]["amount_text"] == "¥9,876.54"
    assert [o["id"] for o in a["options"]] == ["allow_once", "deny"]  # 按钮没动
    assert a["payment"] is True and a["menu"] == []  # 付款卡、待批没菜单，全是 sentinel.view 的原样


async def test_decide_still_gets_the_real_arguments(app, fake_llm):
    """读接口脱敏、写接口不动：approval.decide 读的是库里原文（ad.row_of），点完卡仍按真参数执行。"""
    aid = add(app, "apr_blind_send", "message.use", SEND_ARGS, SEND_CARD)
    a = await listed(app, aid)
    assert a["payload"]["password"] == safety.mask(i18n.effective(app)) and "hunter2" not in json.dumps(a, ensure_ascii=False)
    # 库里原文一个字节没动
    real = json.loads(ad.row_of(app, aid)["payload"])
    assert real == SEND_ARGS and real["password"] == "hunter2" and real["api_token"] == "tok_abcdef123456"
    out = await click(app, fake_llm, {"approval_id": aid, "decision": "allow_once"})
    assert out["approval"]["status"] == "approved"
    assert json.loads(ad.row_of(app, aid)["payload"])["password"] == "hunter2"  # 决定之后还是原文，脱敏没回写库
