# 节点树引擎别在读不到目标的页上打转：携程待支付页（React Native，节点树只有「取消订单」）第一次就换截图引擎；
# 滚动滚不出新东西第 2 次就换；截图引擎里底栏固定控件不滚动、点高了退回。纯函数，不连手机。
# 跑：uv run pytest tests/test_phone_engine_switch.py
from pam.phone.phone_knowledge import NO_CONSTRAINTS

from pam.phone import app_knowledge as ak
from pam.phone import phone_knowledge as pk

SYSTEM = "操作器提示\n- look：reason（要操作的目标元素表里找不到…）"
PAY_TREE = '第 3 步。前台：ctrip.android.view\n@e1 Text "取消订单"\n@e2 Text "待支付"'
LIST_TREE = '@e1 Text "有票车次"\n@e2 Text "高级筛选"\n@e3 Text "出发最早"\n@e4 Text "耗时最短"\n@e5 Text "价格最低"'


def _kn(screen: str) -> pk.Use:
    kn = pk.Use(constraints=list(NO_CONSTRAINTS))
    e = ak.store().by_name("ctrip")
    kn.page = e.page_of(screen)
    return kn


def test_ctrip_pay_page_is_recognized_from_sparse_tree():
    e = ak.store().by_name("ctrip")
    pg = e.page_of(PAY_TREE)
    assert pg is not None and pg.name == "待支付" and pg.mode == "shot" and "普通支付" in pg.fixed
    assert e.page_of(LIST_TREE).name == "车次列表"


def test_first_scroll_on_pay_page_switches_engine():
    kn = _kn(PAY_TREE)
    why = pk.early_look(kn, {"action": "scroll", "direction": "down"}, PAY_TREE, SYSTEM)
    assert why and "待支付" in why
    assert pk.early_look(_kn(PAY_TREE), {"action": "tap", "ref": "@e1"}, PAY_TREE, SYSTEM)  # 不管模型做什么，认出这一页就换


def test_no_switch_without_look_in_system():
    assert pk.early_look(_kn(PAY_TREE), {"action": "scroll"}, PAY_TREE, "没有截图模式") is None


def test_repeated_scroll_on_unchanged_screen_switches_on_second():
    kn = pk.Use(constraints=list(NO_CONSTRAINTS))  # 页面知识不认识的页：靠「滚了元素表不变」
    scr = '@e1 Text "甲"\n@e2 Text "乙"'
    assert pk.early_look(kn, {"action": "scroll"}, scr, SYSTEM) is None
    assert pk.early_look(kn, {"action": "scroll"}, scr, SYSTEM)
    other = pk.Use(constraints=list(NO_CONSTRAINTS))
    assert pk.early_look(other, {"action": "scroll"}, scr, SYSTEM) is None
    assert pk.early_look(other, {"action": "scroll"}, scr + '\n@e3 Text "丙"', SYSTEM) is None  # 滚出新东西不算


def test_vision_gate_rejects_scroll_and_high_tap_on_fixed_bar():
    kn = _kn(PAY_TREE)
    assert "不用滚动" in pk.vision_gate(kn, {"action": "scroll", "direction": "down"})
    assert pk.vision_gate(kn, {"action": "tap", "x": 800, "y": 900, "label": "普通支付"}) is None
    assert "不在底栏" in pk.vision_gate(kn, {"action": "tap", "x": 800, "y": 400, "label": "普通支付"})
    assert pk.vision_gate(kn, {"action": "tap", "x": 800, "y": 400, "label": "普通支付"}) is None  # 只退一次
    assert pk.vision_gate(_kn(LIST_TREE), {"action": "scroll"}) is None  # 没底栏的页不管
    assert pk.vision_gate(None, {"action": "scroll"}) is None


def test_fixed_bar_rendered_and_parsed(tmp_path):
    d = tmp_path / "apps" / "demo"
    d.mkdir(parents=True)
    (d / "APP.md").write_text('---\nname: demo\ndisplay: 演示\ndescription: 演示用\npackages: a.b\nopen: 演示\npages: ["付款 | shot | 取消 | 底栏：付款、省钱付款"]\n---\n正文', encoding="utf-8")
    entries, errors = ak.build(tmp_path)
    assert errors == [] and entries[0].pages[0].fixed == ("付款", "省钱付款")
    assert "固定在屏幕最下方" in ak.render(entries[0], page=entries[0].pages[0], engine="vision")
