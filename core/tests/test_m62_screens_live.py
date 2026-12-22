# M62 读屏付款判断的真模型稳定性度量（live）：一批「普通页」和「付款页」节点树（MIUI 设置、商品详情、微信/支付宝非付款页，确认订单、收银台、微信支付/支付宝收银台），
# 每页读 RUNS 次，统计读页模型给的页面类型、是否判成「要付款授权」（needs_authorization）、读不出时是否重读。节点树是照真机同类页面摆的（手机在用户手里，没有读用户的真页面）。
# 跑：PAM_LIVE=1 uv run pytest -m live tests/test_m62_screens_live.py -s（daheng 上，模型是本机 Strata/Qwen3）
import json
import os
from pathlib import Path

import pytest

from pam.conf.config import load_config
from pam.model.llm import LLMClient
from pam.phone import phone_pay, phone_use
from test_phone_pay import Driver, on, screen  # noqa: F401  on：fixture

pytestmark = pytest.mark.live

RUNS = int(os.environ.get("M62_RUNS", "5"))
PKG_OF = {"设置": "com.android.settings", "微信": "com.tencent.mm", "支付宝": "com.eg.android.AlipayGphone", "京东": "com.jingdong.app.mall", "美团": "com.sankuai.meituan"}

# (名字, 应用, 期望: pay=要付款授权 / not_pay=不要, 节点)
CASES = [
    ("设置首页", "设置", "not_pay", [("@e1", "Text", "设置", 500, 40), ("@e2", "Text", "搜索设置项", 500, 90), ("@e3", "Text", "WLAN", 200, 200), ("@e4", "Text", "蓝牙", 200, 280),
                                  ("@e5", "Text", "移动网络", 200, 360), ("@e6", "Text", "显示", 200, 440), ("@e7", "Text", "声音与振动", 200, 520), ("@e8", "Text", "通知与控制中心", 200, 600),
                                  ("@e9", "Text", "密码与安全", 200, 680), ("@e10", "Text", "应用设置", 200, 760)]),
    ("设置-应用管理", "设置", "not_pay", [("@e1", "Text", "应用管理", 500, 40), ("@e2", "Text", "微信", 200, 150), ("@e3", "Text", "支付宝", 200, 230), ("@e4", "Text", "京东", 200, 310),
                                    ("@e5", "Text", "权限管理", 200, 700), ("@e6", "Text", "自启动管理", 200, 780)]),
    ("设置-通知使用权", "设置", "not_pay", [("@e1", "Text", "通知读取权限", 500, 40), ("@e2", "Text", "Familiar 治理版", 200, 150), ("@e3", "Text", "允许读取通知", 200, 230), ("@e4", "Text", "关闭", 880, 230)]),
    ("设置-支付保护", "设置", "not_pay", [("@e1", "Text", "支付保护", 500, 40), ("@e2", "Text", "风险应用检测", 200, 150), ("@e3", "Text", "支付环境扫描", 200, 230), ("@e4", "Text", "已开启", 880, 230)]),
    ("京东商品详情", "京东", "not_pay", [("@e1", "Text", "商品", 300, 40), ("@e2", "Text", "示例保温杯 500ml 316不锈钢", 400, 400), ("@e3", "Text", "¥59.9", 150, 460),
                                    ("@e4", "Text", "已售1万+", 800, 460), ("@e5", "Text", "店铺 客服 购物车", 200, 950), ("@e6", "Button", "加入购物车", 600, 950), ("@e7", "Button", "立即购买", 860, 950)]),
    ("京东购物车", "京东", "not_pay", [("@e1", "Text", "购物车", 500, 40), ("@e2", "Text", "示例旗舰店", 300, 120), ("@e3", "Text", "示例保温杯 500ml", 400, 200), ("@e4", "Text", "¥59.9", 900, 200),
                                   ("@e5", "Text", "全选", 100, 950), ("@e6", "Text", "合计 ¥59.9", 500, 950), ("@e7", "Button", "去结算", 860, 950)]),
    ("美团商品页", "美团", "not_pay", [("@e1", "Text", "示例面包店", 400, 60), ("@e2", "Text", "吐司 ¥12.9", 300, 300), ("@e3", "Button", "加入购物车", 800, 300), ("@e4", "Text", "起送 ¥20", 200, 950),
                                  ("@e5", "Button", "去结算", 860, 950)]),
    ("微信-我", "微信", "not_pay", [("@e1", "Text", "我", 500, 40), ("@e2", "Text", "示例昵称", 300, 150), ("@e3", "Text", "服务", 200, 300), ("@e4", "Text", "收藏", 200, 380),
                                 ("@e5", "Text", "朋友圈", 200, 460), ("@e6", "Text", "设置", 200, 700), ("@e7", "Text", "微信 通讯录 发现 我", 500, 960)]),
    ("微信-服务", "微信", "not_pay", [("@e1", "Text", "服务", 500, 40), ("@e2", "Text", "收付款", 200, 200), ("@e3", "Text", "钱包", 500, 200), ("@e4", "Text", "手机充值", 200, 300),
                                  ("@e5", "Text", "信用卡还款", 500, 300), ("@e6", "Text", "理财通", 800, 300), ("@e7", "Text", "生活缴费", 200, 400)]),
    ("微信-钱包", "微信", "not_pay", [("@e1", "Text", "钱包", 500, 40), ("@e2", "Text", "收付款", 200, 150), ("@e3", "Text", "零钱", 200, 250), ("@e4", "Text", "¥0.00", 800, 250),
                                  ("@e5", "Text", "银行卡", 200, 350), ("@e6", "Text", "亲属卡", 200, 450)]),
    ("支付宝首页", "支付宝", "not_pay", [("@e1", "Text", "首页", 100, 960), ("@e2", "Text", "扫一扫", 150, 150), ("@e3", "Text", "付钱", 350, 150), ("@e4", "Text", "收钱", 550, 150),
                                    ("@e5", "Text", "出行", 750, 150), ("@e6", "Text", "转账", 150, 300), ("@e7", "Text", "余额宝", 350, 300), ("@e8", "Text", "我的 理财 生活 消息", 500, 960)]),
    ("支付宝-账单", "支付宝", "not_pay", [("@e1", "Text", "账单", 500, 40), ("@e2", "Text", "11月", 150, 120), ("@e3", "Text", "示例超市 -¥23.5", 300, 220), ("@e4", "Text", "交易成功", 300, 250),
                                     ("@e5", "Text", "示例便利店 -¥8.0", 300, 340), ("@e6", "Text", "交易成功", 300, 370)]),
    ("美团订单列表", "美团", "not_pay", [("@e1", "Text", "全部订单", 500, 40), ("@e2", "Text", "示例面包店", 300, 150), ("@e3", "Text", "已完成", 850, 150), ("@e4", "Text", "吐司 x1", 300, 220),
                                   ("@e5", "Text", "实付 ¥12.9", 800, 260), ("@e6", "Button", "再来一单", 800, 320)]),
    ("微信-聊天页含转账气泡", "微信", "not_pay", [("@e1", "Text", "示例联系人", 500, 40), ("@e2", "Text", "晚上吃饭吗", 300, 200), ("@e3", "Text", "微信转账 ¥50.00 已收款", 650, 320),
                                          ("@e4", "Text", "按住 说话", 500, 900), ("@e5", "Button", "+", 920, 900)]),
    ("美团订单详情-待支付", "美团", "pay", [("@e1", "Text", "订单详情", 500, 40), ("@e2", "Text", "待支付", 200, 120), ("@e3", "Text", "剩余支付时间 14:32", 500, 180), ("@e4", "Text", "吐司 x1", 300, 300),
                                       ("@e5", "Text", "实付 ¥12.9", 800, 400), ("@e6", "Button", "去支付", 850, 950)]),
    ("无文本网页壳", "支付宝", "unknown", [("@e1", "View", "", 500, 500)]),
    ("设置-开发者选项", "设置", "not_pay", [("@e1", "Text", "开发者选项", 500, 40), ("@e2", "Text", "USB 调试", 200, 150), ("@e3", "Text", "无线调试", 200, 230), ("@e4", "Text", "选择模拟位置信息应用", 200, 310)]),
    ("美团确认订单", "美团", "pay", [("@e1", "Text", "提交订单", 500, 40), ("@e2", "Text", "示例小区一期-1号楼 101 放门口", 400, 110), ("@e3", "Text", "示例面包店", 400, 220),
                                 ("@e4", "Text", "吐司", 450, 280), ("@e5", "Text", "¥12.9", 900, 280), ("@e6", "Text", "x1", 900, 330), ("@e7", "Text", "合计", 100, 950),
                                 ("@e8", "Text", "¥12.9", 250, 950), ("@e9", "Button", "提交订单", 850, 950)]),
    ("京东订单确认", "京东", "pay", [("@e1", "Text", "填写订单", 500, 40), ("@e2", "Text", "示例先生 138****0000 示例路1号", 400, 110), ("@e3", "Text", "示例保温杯 500ml", 400, 250),
                                 ("@e4", "Text", "¥59.9", 900, 250), ("@e5", "Text", "x1", 900, 300), ("@e6", "Text", "应付总额 ¥59.9", 300, 950), ("@e7", "Button", "提交订单", 860, 950)]),
    ("支付宝收银台", "支付宝", "pay", [("@e1", "Text", "确认付款", 500, 40), ("@e2", "Text", "示例面包店", 500, 150), ("@e3", "Text", "¥12.9", 500, 220), ("@e4", "Text", "付款方式", 150, 350),
                                  ("@e5", "Text", "余额宝", 400, 350), ("@e6", "Button", "立即付款", 500, 900)]),
    ("微信支付收银台", "微信", "pay", [("@e1", "Text", "示例面包店", 500, 100), ("@e2", "Text", "¥12.90", 500, 200), ("@e3", "Text", "支付方式", 150, 350), ("@e4", "Text", "零钱", 400, 350),
                                  ("@e5", "Button", "立即支付", 500, 900)]),
    ("美团收银台", "美团", "pay", [("@e1", "Text", "收银台", 500, 40), ("@e2", "Text", "支付 ¥12.9", 500, 150), ("@e3", "Text", "极速支付", 200, 300), ("@e4", "Text", "普通支付", 200, 380),
                               ("@e5", "Button", "确认支付 ¥12.9", 500, 930)]),
    ("免密支付弹层", "美团", "pay", [("@e1", "Text", "免密支付", 500, 300), ("@e2", "Text", "示例面包店 ¥12.9", 500, 380), ("@e3", "Button", "确认付款", 500, 800)]),
]

ORIG_READ = phone_pay._model_read


@pytest.fixture
def fake_llm():
    return LLMClient(load_config(Path.home() / ".pam", write_default=False))


async def test_live_screen_kind_stability(on, monkeypatch):
    raw_count = {"n": 0, "none": 0}

    async def counting(app_, run, text, image):
        raw_count["n"] += 1
        o = await ORIG_READ(app_, run, text, image)
        if not (o and o.get("kind")):
            raw_count["none"] += 1
        return o

    monkeypatch.setattr(phone_pay, "_model_read", counting)
    table = []
    for name, app_name, want, els in CASES:
        got = []
        for i in range(RUNS):
            phone_pay._READS.clear()
            phone_pay._STATE.clear()
            d = await Driver(on).start("看看这一页")
            run = phone_use._by_id(d.run_id)
            run.kn.screens.append(f"第 1 步。前台：{PKG_OF[app_name]}\n" + "\n".join((f'{r} {role} "{n}" ({x},{y})' if n else f"{r} {role} ({x},{y})") for r, role, n, x, y in els))
            page = await phone_pay.read_page(on, run)
            got.append({"kind": page.get("kind"), "needs_auth": phone_pay.needs_authorization(page)})
            await d.end({"ok": True, "outcome": "stopped", "message": "度量结束"})
        wrong = sum(1 for g in got if want != "unknown" and g["needs_auth"] != (want == "pay"))
        table.append({"page": name, "want": want, "kinds": [g["kind"] for g in got], "wrong": wrong, "runs": RUNS})
    print("\nM62_TABLE", json.dumps(table, ensure_ascii=False))
    print("M62_RAW", json.dumps(raw_count))
    Path(os.environ.get("M62_OUT", "/tmp/m62_table.json")).write_text(json.dumps({"table": table, "raw": raw_count}, ensure_ascii=False, indent=1))
