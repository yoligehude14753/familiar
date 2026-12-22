# 手机断 Wi-Fi 时「手机助手没连上」的修复说明：要说清回到 Wi-Fi 自动恢复、可以开「USB 调试」（不用插线），中英文都有，不出现内部词。
from pam.ingest.source_health import HOW


def test_phone_helper_fix_mentions_off_wifi_case():
    zh, en = HOW["phone_helper"]
    assert "没连 Wi-Fi" in zh and "回到 Wi-Fi" in zh and "USB 调试" in zh and "不用插线" in zh
    assert "off Wi-Fi" in en and "USB debugging" in en and "no cable" in en
    assert "无线调试配对" in zh and "Wireless debugging pairing" in en  # 原来的重连办法还在
    for bad in ("Core", "中继", "同步"):
        assert bad not in zh
