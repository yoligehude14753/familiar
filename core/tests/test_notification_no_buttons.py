"""Core 审批通知载荷不带 aps.category，通知只提醒、点开卡再审批。"""
from __future__ import annotations

import pytest

CARDS = {
    "send": {"kind": "send", "recipient": "a@example.com", "body": "周五见"},
    "payment": {"kind": "payment", "merchant": "某店", "rows": [{"key": "amount", "value": "¥25.80"}]},
    "danger": {"kind": "danger", "command": "rm -rf x", "device_display": "书房的电脑"},
    "connector": {"kind": "connector", "title": "写入日历"},
    "device": {"kind": "device.unpair", "title": "解绑设备"},
    "module": {"kind": "module_switch", "title": "打开模块"},
    "other": {},
}


@pytest.mark.parametrize("name", CARDS)
def test_core_never_attaches_notification_category(name):
    """Core 给 iOS 的每一种审批通知都不带 aps.category（iOS 注册的类别 = 允许 / 拒绝按钮）。"""
    from pam.initiative.apns import Apns

    a = Apns.__new__(Apns)
    a.cfg = type("C", (), {"language": "zh"})()
    a._outstanding = {}
    a.app = None
    pay = name == "payment"
    out = a.build("approval.requested", {"approval_id": "apr_1", "payment": pay, "card": CARDS[name], "push": {"alert": True}})
    assert out is not None and out["push_type"] == "alert"
    assert "category" not in out["body"]["aps"], out["body"]["aps"]
