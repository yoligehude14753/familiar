# 云端浏览器（逆向 muse-云电脑浏览器-逆向.md）：lease 状态机、Playwright 运行时（Xvfb + x11vnc + websockify）、浏览器 agent 与专家、
# 主 agent 工具 browser.browse / browser.windows、网关 RPC 与 HTTP（noVNC 1.7.0）。
# 用法：from pam.browser import get_manager; get_manager(app).sessions()
from .manager import BrowserManager, get_manager

__all__ = ["BrowserManager", "get_manager"]


def services() -> list:
    from ..base.lifecycle import Service

    def attach(app, ctx) -> None:
        mgr = get_manager(app)
        mgr.interactive = True  # 有端能看 / 接管：浏览器窗口在任务结束后保留
        mgr.restore_after_restart()  # 上个进程留下的窗口：列回来标「已关闭」，卡片不再停在「进行中 / 等你处理」

    def autoinstall_now(app, ctx) -> None:
        from .install import autoinstall

        ctx.jm.spawn(autoinstall(app.cfg.data_dir), name="once:browser_autoinstall")  # Mac / Windows 本机核缺 Chromium 时后台装

    return [Service("browser.attach", "U18-browser", "listen", attach, after=("gateway.build",), needs_gateway=True, required=False),
            Service("browser.autoinstall", "U18-browser", "background", autoinstall_now, needs_gateway=True, required=False, module="browser"),
            Service("browser.shutdown", "U18-browser", "background", stop=lambda app, ctx: get_manager(app).shutdown(), stop_timeout_s=8.0, needs_gateway=True)]
