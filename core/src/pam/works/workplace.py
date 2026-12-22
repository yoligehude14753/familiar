# 活实际在哪台机器上做、做出来的网页从手机怎么打开（MVP T7-1 / T7-3，B3 / B7）。
# Core 跑在服务器上时，工作区、exec、托管网页和云浏览器都在这台服务器上，对用户就是「云电脑」；
# 跑在用户自己的 Mac / Windows 上（本机核、桌面混合的本地 loop）就是「这台电脑」。工具结果和活动行用同一个说法，模型和端上不各自猜。
# 用法：label(app) / site_place(app, rel)。依赖：app.cfg、app.access、app.auth。
from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from ..base import locale as i18n

if TYPE_CHECKING:
    from ..app import App


def on_user_machine(app: "App") -> bool:
    return app.cfg.desktop_runtime == "local" or sys.platform in ("darwin", "win32")


def label(app: "App", lang: str | None = None) -> str:
    zh = (lang or i18n.effective(app)) == "zh"
    if on_user_machine(app):
        return "这台电脑" if zh else "this computer"
    return "云电脑" if zh else "cloud computer"


def open_base(app: "App", allow_lan: bool = True) -> str:
    """给本机手机直接打开的地址前缀：按 access.open_base 选，允许公网时先用公网入口（离开家里网络也能开），遵守「只局域网」。
    allow_lan 默认 True：这里的调用点（项目与网页列表、产物版本的 open_url）都是「用户在自己手机上点开自己这台机器上的东西」，
    同 Wi-Fi 时局域网地址最快。**分享 / 托管页给外人的链接不要走这里**：那些调用点直接调 app.access.open_base()（默认不含局域网）。"""
    try:
        return app.access.open_base(prefer_public=True, allow_lan=allow_lan)
    except AttributeError:  # 测试替身没有 access
        return ""


def site_place(app: "App", rel: str, site_url: str | None) -> dict:
    """托管网页产物的位置说明：where（云电脑 / 这台电脑）、project_dir（工作区里的项目目录）、open_url（手机能直接打开的完整地址）。"""
    from .builders import SITES_DIR, site_token

    tok = site_token(rel)
    out = {"where": label(app)}
    if tok:
        out["project_dir"] = f"{SITES_DIR}/{tok}/"
    base = open_base(app)
    if site_url and base:
        out["open_url"] = base + site_url
    return out
