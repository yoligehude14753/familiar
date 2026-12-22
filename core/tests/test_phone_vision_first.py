# B 类拍板批次 5 第 4 件：App 知识里 pages 写了「shot + 底栏」（付款按钮固定在屏幕底部、节点树读不到）的 App，进了这个 App 的第一步就换截图，
# 不先用节点树走几步到那一页才换。声明在页面特征上，代码里没有任何 App 名。
# 跑：uv run pytest tests/test_phone_vision_first.py
from __future__ import annotations

from pam.phone.phone_knowledge import NO_CONSTRAINTS

from pam.phone import app_knowledge as ak
from pam.phone import phone_knowledge as pk

SYSTEM = "操作器提示\n- look：reason（要操作的目标元素表里找不到…）"
LIST_TREE = '@e1 Text "有票车次"\n@e2 Text "高级筛选"\n@e3 Text "出发最早"'  # 节点树读得到的页


def _use(target: str, package: str | None) -> pk.Use:
    kn = pk.Use(constraints=list(NO_CONSTRAINTS))
    kn.target, kn.package = target, package
    return kn


def test_vision_first_comes_from_page_declarations_not_app_names():
    store = ak.store()
    firsts = {e.name for e in store.apps if e.vision_first}
    assert "ctrip" in firsts
    assert all(any(p.mode == "shot" and p.fixed for p in e.pages) for e in store.apps if e.name in firsts)
    assert not any(e.vision_first for e in store.apps if not any(p.fixed for p in e.pages))  # 没有底栏声明的 App（含只有 shot 页没写底栏的）不受影响
    plain = ak.Entry(kind=ak.APP, name="x", display="X", description="d", pages=(ak.Page("甲", "shot", ()), ak.Page("乙", "node", ("丙",), ("确认",))))
    bar = ak.Entry(kind=ak.APP, name="y", display="Y", description="d", pages=(ak.Page("甲", "shot", (), ("支付",)),))
    assert not plain.vision_first and bar.vision_first


def test_first_step_inside_a_vision_first_app_switches_to_screenshot():
    kn = _use("ctrip", "ctrip.android.view")
    why = pk.early_look(kn, {"action": "tap", "ref": "@e1"}, LIST_TREE, SYSTEM)
    assert why and "截图" in why  # 去掉修复：在车次列表页用节点树走几步，到待支付页才换
    kn.looked = True  # 调用方换过一次就不再换
    assert pk.early_look(kn, {"action": "tap", "ref": "@e1"}, LIST_TREE, SYSTEM) is None


def test_no_early_switch_on_launcher_other_apps_or_without_screenshot_mode():
    assert pk.early_look(_use("ctrip", "com.miui.home"), {"action": "tap", "ref": "@e1"}, LIST_TREE, SYSTEM) is None  # 还在桌面：先得把 App 打开
    assert pk.early_look(_use("ctrip", None), {"action": "open_app"}, LIST_TREE, SYSTEM) is None
    assert pk.early_look(_use("meituan", "com.sankuai.meituan"), {"action": "tap", "ref": "@e1"}, LIST_TREE, SYSTEM) is None  # 没有声明底栏不在节点树的页
    assert pk.early_look(_use("ctrip", "ctrip.android.view"), {"action": "tap", "ref": "@e1"}, LIST_TREE, "没有截图模式") is None
