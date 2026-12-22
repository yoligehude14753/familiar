# 评测沙箱闸：只在 `PAM_TEST_MODE=1` **且** 显式给了 `PAM_TEST_NO_WEB=1` 时生效。
#
# 为什么要有这一层：`pam serve` 会把 `web/dist` 当静态站点挂在网关最后一个路由上（gateway_edge.h_static），
# 任何「打开 Familiar 网页」的路径在评测沙箱里都是**死的** —— 页面背后是一个一次性的 temp 数据目录：
# 没有登录态、没有常驻节点、没人点得动，模型打开一次看不到任何结果，只会在同一页上反复打开、runner 等 turn 预算烧完。
# 评测要的是可复现（不出网、不挂 UI），所以这里把「打开」变成**立刻说清不可用**，而不是「看起来能开、其实没反应」：
#   1. 静态站点不挂：`GET /` 回 503 + 一句原因（不回 index.html、不回「还没构建」的占位页冒充正常页面），不重试；
#   2. UI / 出网类工具（browser.*、web_search、web_fetch*、computer_use、mobile_use…）回结构化
#      `unsupported_in_sandbox`（retryable=False、user_action=tell_user），模型换名字重试也不会变好。
#
# 非测试模式（生产 / 桌面 / 单测）**零行为变化**：两个环境变量缺一个，本模块每个入口都直接回 False / None，
# 产品路径一行分支都不进。开关只在评测核上由 `eval/v2/*.sh` 显式给。
from __future__ import annotations

import os

TEST_MODE_ENV = "PAM_TEST_MODE"
NO_WEB_ENV = "PAM_TEST_NO_WEB"
SANDBOX_CODE = "unsupported_in_sandbox"
_OFF = ("", "0", "false", "no", "off")

# UI / 出网类工具：按显示名（「工具.动作」）判，前缀命中即算。旧别名（browser.search / browser.open）一起算。
UI_TOOL_PREFIXES = ("browser", "web_fetch", "web_search", "computer_use", "mobile_use")
UI_TOOL_NAMES = frozenset({"browser", "web_fetch", "web_search", "computer_use", "mobile_use",
                           "first_screen", "home.first_screen"})


def _on(var: str) -> bool:
    return str(os.environ.get(var) or "").strip().lower() not in _OFF


def sandbox_on() -> bool:
    """评测沙箱闸是不是开着：`PAM_TEST_MODE=1` 与 `PAM_TEST_NO_WEB=1` 同时给才算（少一个 = 产品原语义）。"""
    return _on(TEST_MODE_ENV) and _on(NO_WEB_ENV)


def no_web() -> bool:
    """评测沙箱不挂 web/dist 静态站点。非沙箱恒为 False。"""
    return sandbox_on()


def is_ui_tool(name: str) -> bool:
    n = str(name or "").strip()
    if not n:
        return False
    if n in UI_TOOL_NAMES:
        return True
    head = n.split(".", 1)[0]
    return head in UI_TOOL_PREFIXES


def tool_reason(name: str) -> str:
    return (f"{name} 在评测沙箱里不可用（{NO_WEB_ENV}=1：评测核不挂 UI、不出网；"
            "页面背后是一次性数据目录，打开了也是死页）")


def unsupported_tool_result(app=None, name: str = "", args=None) -> dict | None:
    """沙箱里调 UI / 出网类工具 → 结构化的 unsupported_in_sandbox；不是沙箱 / 不是这类工具 → None（产品原路径）。

    走的是 `toolfail` 那**唯一一处**失败归因：kind=module_hidden（模型和用户都打不开、换工具也不会变好）+
    retryable=False + user_action=tell_user；额外带 `code=unsupported_in_sandbox` 让评测侧能按结构认，不靠读文案。
    """
    if not sandbox_on() or not is_ui_tool(name):
        return None
    from ..base import toolfail

    detail = tool_reason(str(name))
    fail = toolfail.make(toolfail.Kind.MODULE_HIDDEN, tool=str(name), subject="浏览器 / 网页", detail=detail)
    return toolfail.result(
        fail,
        hint=("这是评测沙箱的环境限制，不是用户少配了什么：不要重试、不要换个名字再调、也不要拿别的工具顶替；"
              "把「这一步在沙箱里没法做」写进结果交回。"),
        code=SANDBOX_CODE,
        retryable=False,
        unsupported_in_sandbox=True,
        reason=detail,
    )


WEB_UNAVAILABLE_STATUS = 503
WEB_UNAVAILABLE_BODY = (
    "Familiar web UI 在评测沙箱里没有挂载（PAM_TEST_NO_WEB=1）。\n"
    "评测核不挂 web/dist 静态站点、也不出网：页面背后是一次性数据目录，打开了也点不动。\n"
    "这不是构建缺失，也不会自己好；网关本身正常：WebSocket /v1/ws，健康检查 /v1/health。\n"
)


def web_unavailable_body() -> str:
    return WEB_UNAVAILABLE_BODY
