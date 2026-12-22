# 浏览器用例的「这台机器能不能真起浏览器」判据：按 pam.browser.runtime 自己的判据问，不按平台名写死。
#
# 为什么需要它：Linux 上 resolve_mode() 走 xvfb（装了 Xvfb 就是这条），BrowserRuntime.start 在 xvfb 模式下先过
# vnc_capable()：Xvfb / x11vnc / websockify 缺一个就 RuntimeError("缺少 x11vnc")，一个浏览器都起不来。
# macOS / Windows 走 cast 模式（CDP 画面流），根本不过这道门。所以「Linux 缺这三个组件」是这台机器的环境，
# 不是产品缺陷；装全（core/scripts/install_browser_linux.sh）实例用例如照跑——判据跟着代码走，不是永久跳过。
from __future__ import annotations

import pytest


def skip_unless_live_display() -> None:
    """起不了浏览器就跳过这条用例，并说清缺什么、怎么补。
    只在「代码自己认可的画面模式」下判：resolve_mode() == "xvfb" 且 vnc_capable() 说不全。"""
    from pam.browser import runtime

    if runtime.resolve_mode() != "xvfb":
        return
    ok, why = runtime.vnc_capable()
    if not ok:
        pytest.skip(f"这台机器的虚拟显示栈不全（{why}）：xvfb 模式下 BrowserRuntime.start 要求 Xvfb + x11vnc + websockify，"
                    f"装全就照跑（core/scripts/install_browser_linux.sh）")
