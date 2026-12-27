"""规矩《审批卡》§2-2、《付款确认》、《主动提醒》：卡片和选项上的按钮字只来自模型 / Core 下发，端上不得写死。

干什么：扫各端「卡」文件里按钮上的字面文案——web 的 `<button>…tr('字')…</button>`、Android 的 Pill / TextButton / clickable 旁的 `R.string.xxx`、
        macOS 的 NSAlert `addButton(withTitle: L("字"))`——和下面的「固定文案登记表」对：不在表里的新字面文案一律红。
        登记表里每条写明为什么它是固定的（界面操作控件 / 处理中状态 / 系统级确认框 / 用户指定固定字），不是「允许 / 拒绝 / 付款 / 全部允许 / 不用了」这类决定字。
怎么加：新按钮的字应当来自 Core 的 options[].label（见 sentinel.slots / option_agent.label_approval）；确实是固定词的，在登记表加一行并写理由，同时登记到 docs/design/glossary.md「固定文案」。
iOS：审批 / 付款推送按钮已去掉，且 iOS 本期 pending 不改，这里只断言没有决定类按钮文案。
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

WEB_FILES = ["ApprovalCard", "DangerApprovalCard", "WorkflowCards", "ModuleSwitchCards", "ProactiveCard", "PhoneCard", "BrowserFileCard", "ForgetCard"]
ANDROID_FILES = ["ApprovalCards", "DangerCard", "PayCardView", "PayLines", "PhoneCard", "ForgetCard", "ProactiveDiscovery", "BrowserFileCard", "Workflows"]
MAC_ALERT = re.compile(r'addButton\(withTitle:[^\n]*')

# ---------- 固定文案登记表：(文件, 字或资源名) -> 理由类别 ----------
BUSY = "处理中状态词（不是决定按钮）"
CTRL = "界面操作控件（展开 / 收起 / 改写 / 放大 / 查看），不是决定"
SYS = "系统级确认框，不经过 Core 出卡，固定词"
USER_FIXED = "用户指定的固定字（B 11-17 15:56 ②：卡上「不再提醒」）"
PEND = "遗忘预览卡：非审批 / 付款 / 主动卡，规矩页未覆盖，待用户裁定是否也由模型出字（见 plan/tasks/写死按钮字-清单.md）"

WEB_FIXED: dict[tuple[str, str], str] = {
    ("ApprovalCard", "收起@@approval"): CTRL, ("ApprovalCard", "展开"): CTRL, ("ApprovalCard", "「{0}」少一件"): CTRL, ("ApprovalCard", "「{0}」多一件"): CTRL,
    ("ApprovalCard", "查看大图"): CTRL, ("ApprovalCard", "商户页面截图"): CTRL, ("ApprovalCard", "完成"): CTRL, ("ApprovalCard", "改写"): CTRL,
    ("ApprovalCard", "恢复原文@@approval"): CTRL, ("ApprovalCard", "正在处理…@@approval"): BUSY, ("ApprovalCard", "这一步不做了，卡片收起"): "按钮悬停说明，不是按钮字",
    ("DangerApprovalCard", "正在处理…@@approval"): BUSY, ("DangerApprovalCard", "收起@@approval"): CTRL, ("DangerApprovalCard", "展开完整命令"): CTRL,
    ("WorkflowCards", "查看"): CTRL, ("WorkflowCards", "停止"): CTRL, ("WorkflowCards", "重跑"): CTRL, ("WorkflowCards", "续跑"): CTRL,
    ("ModuleSwitchCards", "正在处理…@@approval"): BUSY, ("ModuleSwitchCards", "撤销"): "已执行结果行上的撤销链接（结构化动作），不是审批决定",
    ("ProactiveCard", "去旁聊看看"): CTRL, ("ProactiveCard", "不再提醒"): USER_FIXED,
    ("ProactiveCard", "收起"): CTRL, ("ProactiveCard", "查看全文"): CTRL, ("ProactiveCard", "详情"): CTRL,  # 长文卡：展开 / 收起正文与进详情页，都不对卡里那件事做决定
    ("ProactiveCard", "查看最新内容"): "历史卡「查看最新内容」：取 Core 建的最新一版卡重新渲染、不对卡里那件事做决定（确认仍由 Core 下发的按钮字），界面操作控件",
    ("PhoneCard", "放大看手机画面"): CTRL, ("PhoneCard", "手机后台屏画面"): CTRL, ("PhoneCard", "前面还有 {0} 步"): CTRL, ("PhoneCard", "没送出去，稍后再试"): "错误提示，不是按钮字",
    ("PhoneCard", "收起"): CTRL, ("PhoneCard", "查看过程"): CTRL, ("PhoneCard", "停止"): CTRL,
    ("PhoneCard", "展开"): CTRL, ("PhoneCard", "关闭"): CTRL + "：放大层的关闭钮",
    ("ForgetCard", "{0} · 收起"): CTRL, ("ForgetCard", "{0} · 展开"): CTRL, ("ForgetCard", "不忘了"): PEND, ("ForgetCard", "忘掉"): PEND,
    ("ForgetCard", "正在忘掉…"): BUSY, ("ForgetCard", "重试"): PEND,
}
ANDROID_FIXED: dict[tuple[str, str], str] = {
    ("ProactiveDiscovery", "open"): CTRL,  # 打开详情页，不是决定
    ("ApprovalCards", "apr_delete_body"): "删除确认框正文", ("ApprovalCards", "apr_done"): CTRL, ("ApprovalCards", "apr_edit"): CTRL, ("ApprovalCards", "apr_less"): CTRL,
    ("ApprovalCards", "apr_more"): CTRL, ("ApprovalCards", "apr_more_text"): CTRL, ("ApprovalCards", "apr_pending_fmt"): "批量行的待批数量（状态）", ("ApprovalCards", "apr_revert"): CTRL,
    ("ApprovalCards", "apr_shot"): CTRL, ("ApprovalCards", "apr_shot_open"): CTRL, ("ApprovalCards", "apr_working"): BUSY,
    ("ApprovalCards", "cancel"): SYS + "：删除确认框的「取消」", ("ApprovalCards", "delete"): SYS + "：删除确认框的「删除」",
    ("DangerCard", "apr_working"): BUSY, ("DangerCard", "dg_collapse"): CTRL, ("DangerCard", "dg_expand"): CTRL,
    ("ForgetCard", "fg_collapse_fmt"): CTRL, ("ForgetCard", "fg_expand_fmt"): CTRL, ("ForgetCard", "fg_forget"): PEND, ("ForgetCard", "fg_forgetting"): BUSY,
    ("ForgetCard", "fg_keep"): PEND, ("ForgetCard", "fg_retry"): PEND,
    ("ProactiveDiscovery", "pd_review"): "历史卡「查看最新内容」：取 Core 建的最新一版卡重新渲染、不对卡里那件事做决定（确认仍由 Core 下发的按钮字），界面操作控件",
    ("PhoneCard", "phc_collapse"): CTRL, ("PhoneCard", "phc_expand"): CTRL, ("PhoneCard", "phc_more"): CTRL, ("PhoneCard", "phc_no_screen"): CTRL, ("PhoneCard", "phc_stop"): CTRL,
    ("PhoneCard", "phc_take_over"): "手机任务前台时「去接管」：打开手机界面的操作入口，不是决定", ("PhoneCard", "phc_view"): CTRL, ("PhoneCard", "phc_zoom"): CTRL,
    ("Workflows", "back"): CTRL, ("Workflows", "more"): CTRL, ("Workflows", "wf_apr_cancel"): "工作流确认弹窗的取消", ("Workflows", "wf_args_hint"): CTRL,
    ("Workflows", "wf_next"): CTRL, ("Workflows", "wf_rerun"): CTRL, ("Workflows", "wf_resume"): CTRL, ("Workflows", "wf_run"): CTRL, ("Workflows", "wf_run_args"): CTRL,
    ("Workflows", "wf_stop"): CTRL, ("Workflows", "wf_took_fmt"): "运行耗时（状态）", ("Workflows", "wf_view"): CTRL,
}
MAC_FIXED: dict[str, str] = {
    ("PageState", "返回首页"): SYS,  # 无团队版说明页的「返回首页」，系统级说明框
    "允许这个文件夹": SYS + "：这台 Mac 本机文件夹授权框（NSAlert，Core 不参与）", "允许一次": SYS + "：同上", "拒绝这个文件夹": SYS + "：同上", "拒绝": SYS + "：同上",
    "始终允许": SYS + "：同上", "始终拒绝": SYS + "：同上",
    "知道了": "单按钮告知框", "移除": "移除确认框", "取消": "各确认框的取消", "打开系统设置": "系统权限引导", "以后再说": "系统权限引导", "立即更新": "更新提示",
    "稍后": "更新提示", "重置": "重置确认框",
    "返回首页": SYS + "：无团队版说明页的「返回首页」（nogroup 包的系统级说明框，不经过 Core 出卡）",
    "好": SYS + "：本机 Agent Worker 项目目录映射弹窗的确认按钮（NSAlert，Core 不参与）",
    "完成": SYS + "：本机 Agent Worker 项目目录映射管理弹窗的关闭按钮（NSAlert，Core 不参与）",
    "移除映射…": SYS + "：本机 Agent Worker 项目目录映射管理弹窗的移除入口（NSAlert，Core 不参与）",
    "选择项目目录…": SYS + "：本机 Agent Worker 项目目录映射管理弹窗的选目录入口（NSAlert，Core 不参与）",
}

# 决定类字眼：已删，永不许回来（端上不写死）
DECISION_WORDS = ("全部允许", "全部拒绝", "不用了", "允许一次", "Allow all", "Deny all")
GONE_ANDROID_RES = ("apr_allow_all", "apr_deny_all", "apr_dismiss")


# ---------- 扫描器 ----------
def scan_web(src: str, name: str) -> set[tuple[str, str]]:
    out: set[tuple[str, str]] = set()
    for m in re.finditer(r"<button\b.*?</button>", src, re.S):
        for lit in re.findall(r"\b(?:tr|t)\('([^']+)'", m.group(0)):
            out.add((name, lit))
    return out


def scan_android(src: str, name: str) -> set[tuple[str, str]]:
    out: set[tuple[str, str]] = set()
    pat = re.compile(r"\b(Pill|PillButton|TextButton|Button|OutlinedButton|IconButton|SegmentedButton)\(|clickable")
    lines = src.split("\n")
    for i, ln in enumerate(lines):
        if pat.search(ln):
            for l2 in lines[max(0, i - 1): i + 1]:
                out |= {(name, x) for x in re.findall(r"R\.string\.(\w+)", l2)}
    return out


def scan_mac(src: str) -> set[str]:
    return {x for ln in MAC_ALERT.findall(src) for x in re.findall(r'L\("([^"]+)"\)', ln)}


def _web() -> set[tuple[str, str]]:
    out: set[tuple[str, str]] = set()
    for f in WEB_FILES:
        out |= scan_web((ROOT / f"web/src/components/{f}.tsx").read_text(), f)
    return out


def _android() -> set[tuple[str, str]]:
    out: set[tuple[str, str]] = set()
    for f in ANDROID_FILES:
        out |= scan_android((ROOT / f"android/app/src/main/java/dev/yoli/pam/ui/{f}.kt").read_text(), f)
    return out


def _mac() -> set[str]:
    out: set[str] = set()
    for p in (ROOT / "macos/Sources").rglob("*.swift"):
        out |= scan_mac(p.read_text())
    return out


# ---------- 用例 ----------
def test_web_card_buttons_have_no_new_hardcoded_text():
    new = sorted(x for x in _web() if x not in WEB_FIXED)
    assert not new, f"web 卡片按钮上出现没登记的写死文案（按钮字只来自 Core options[].label；确是固定词先登记并写理由）：{new}"


def test_android_card_buttons_have_no_new_hardcoded_text():
    new = sorted(x for x in _android() if x not in ANDROID_FIXED)
    assert not new, f"Android 卡片按钮上出现没登记的写死文案（按钮字只来自 Core options[].label；确是固定词先登记并写理由）：{new}"


def test_mac_alert_buttons_have_no_new_hardcoded_text():
    new = sorted(x for x in _mac() if x not in MAC_FIXED)
    assert not new, f"macOS 弹框按钮出现没登记的写死文案：{new}"


def test_decision_words_are_gone_from_all_ends():
    """「全部允许 / 全部拒绝 / 不用了」这类决定字已改由 Core 下发（sentinel.slots 的 dismiss；批量行取各卡自己的 label），端上任何位置不许写回。"""
    hits = []
    for f in WEB_FILES + ["Chat"]:
        for base in ("web/src/components", "web/src/pages"):
            p = ROOT / base / f"{f}.tsx"
            if p.exists():
                hits += [(p.name, w) for w in DECISION_WORDS if re.search(rf"\b(?:tr|t)\('{re.escape(w)}'", p.read_text())]
    en = (ROOT / "web/src/i18n/en.ts").read_text()
    hits += [("en.ts", w) for w in ("全部允许", "全部拒绝") if f"'{w}'" in en]
    for res in ("android/app/src/main/res/values/strings.xml", "android/app/src/global/res/values/strings.xml"):
        txt = (ROOT / res).read_text()
        hits += [(res, n) for n in GONE_ANDROID_RES if f'name="{n}"' in txt]
    for f in ANDROID_FILES:
        txt = (ROOT / f"android/app/src/main/java/dev/yoli/pam/ui/{f}.kt").read_text()
        hits += [(f, n) for n in GONE_ANDROID_RES if f"R.string.{n}" in txt]
    assert not hits, hits


def test_batch_and_dismiss_labels_come_from_options():
    """web / Android 的批量行和「不用了」都读各卡 options 里的 label；Core 把 dismiss 也当一个由模型写字的选项。"""
    web = (ROOT / "web/src/components/ApprovalCard.tsx").read_text()
    assert "batchLabel(items, 'deny')" in web and "optionOf(a, 'dismiss')" in web
    kt = (ROOT / "android/app/src/main/java/dev/yoli/pam/ui/ApprovalCards.kt").read_text()
    assert 'batchLabel(items, "allow_once")' in kt and 'a.opt("dismiss")' in kt


def test_scanners_catch_a_new_hardcoded_button():
    """棘轮自检：往源码里塞一个写死按钮字，扫描器必须能抓到（否则上面的守卫形同虚设）。"""
    web = "<div><button className=\"btn\" onClick={go}>{tr('立即批准')}</button></div>"
    assert ("ApprovalCard", "立即批准") in scan_web(web, "ApprovalCard") and ("ApprovalCard", "立即批准") not in WEB_FIXED
    kt = 'Pill(tr(R.string.apr_approve_now), { go("allow_once") })\nText(tr(R.string.apr_pay_now), modifier = Modifier.clickable { x() })'
    got = scan_android(kt, "ApprovalCards")
    assert {("ApprovalCards", "apr_approve_now"), ("ApprovalCards", "apr_pay_now")} <= got and not (got & set(ANDROID_FIXED))
    assert "立即付款" in scan_mac('a.addButton(withTitle: L("立即付款"))') and "立即付款" not in MAC_FIXED


def test_ios_has_no_decision_buttons():
    """iOS（本期 pending，只读）：审批 / 付款推送无按钮类别，Swift 源码里没有「允许 / 拒绝 / 批准」按钮文案。"""
    bad = []
    for p in (ROOT / "ios").rglob("*.swift"):
        if "Tests" in p.parts:
            continue
        for i, ln in enumerate(p.read_text().split("\n"), 1):
            if re.search(r'(Button|UNNotificationAction)\(\s*("|title:\s*")(允许|拒绝|批准|同意|付款|支付)', ln):
                bad.append(f"{p.relative_to(ROOT)}:{i}")
    assert not bad, bad
