# 工具装配表（tool_assembly.py，U25 入口外壳层：装配表要点名各层的注册函数，放在 tools 包里会多出向上 / 同层依赖）：Core 起来时给 app.tools 登记哪些工具，只看这一张表（X35）。加一组工具 = 在 entries() 里加一行，不用去 app.py 点名。
# 一行 = 一个注册函数 + 要不要传 app。顺序就是登记顺序（工具下发顺序、旧名覆盖都认它，tests/test_tool_snapshot.py 逐字核对）；
# 业务包（tools/<名>/）的函数都叫 register；还没搬进 tools/ 的模块（浏览器、会话、工作流）照旧用它们自己的注册函数。
# import 写在 entries() 里（和原来 App 装配里的函数内 import 一样，避开循环依赖）。
from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING, Callable, NamedTuple

from ..base.tool_api import ALL

if TYPE_CHECKING:
    from ..app import App
    from ..tools import ToolRegistry


class Entry(NamedTuple):
    register: Callable
    with_app: bool = False  # True：register(reg, app)；False：register(reg)


def entries(file_reads=None) -> list[Entry]:
    from ..browser.tools import register_browser
    from .layer_wiring import register_all
    from ..misc_tools import register_misc_tools
    from ..tools.annual_report import register as annual_report_register
    from ..tools.artifact import register as artifact_register
    from ..tools.avatar import register as avatar_register
    from ..tools.catalog import register as catalog_register
    from ..tools.chat import register as chat_register
    from ..tools.computer import register as computer_register
    from ..tools.context import register as context_register
    from ..tools.cron import register as cron_register
    from ..tools.date import register as date_register
    from ..tools.device import register as device_register
    from ..tools.exec import register as exec_register
    from ..tools.feed import register as feed_register
    from ..tools.feedback import register as feedback_register
    from ..tools.feishu import register as feishu_register
    from ..tools.file import register as file_register
    from ..tools.forget import register as forget_register
    from ..tools.goal import register as goal_register
    from ..tools.hooks import register as hooks_register
    from ..tools.idea import register as idea_register
    from ..tools.memory import register as memory_register
    from ..tools.outward import register as outward_register
    from ..tools.permissions import register as permissions_register
    from ..tools.phone import register as phone_register
    from ..tools.proactivity import register as proactivity_register
    from ..tools.reply import register as reply_register
    from ..tools.setup import register as setup_register
    from ..tools.subagent import register as subagent_register
    from ..tools.tool_search import register as tool_search_register
    from ..tools.trash import register as trash_register
    from ..tools.web import register as web_register
    from ..tools.widget import register as widget_register
    from ..workflows.tools import register as workflow_register

    return [
        Entry(partial(file_register, reads=file_reads)),  # file（工作区 / Mac 节点）
        Entry(exec_register),  # exec
        Entry(tool_search_register),  # tool_search
        Entry(reply_register),  # todo、brief、nothing_to_do
        Entry(context_register),  # context
        Entry(memory_register),  # memory
        Entry(catalog_register),  # skill_search、skill_install、connector_search
        Entry(device_register),  # device
        Entry(web_register),  # web_search / web_fetch
        Entry(outward_register),  # message / mail / calendar / contacts
        Entry(register_browser),  # 云端浏览器 browser.browse / browser.windows
        Entry(computer_register),  # 电脑操作（Mac 节点）、剪贴板
        Entry(date_register),  # 日期换算
        Entry(feishu_register),  # 飞书（内置连接器：搜消息 / 读文档 / 发消息）
        Entry(artifact_register),  # artifact
        Entry(widget_register, with_app=True),  # widget（给了 app，result 的说明才按产出偏好和设置里的开关列）
        Entry(cron_register),  # cron
        Entry(hooks_register),  # hooks（默认关模块）
        Entry(goal_register),  # goal、tracking
        Entry(feed_register),  # feed
        Entry(idea_register),  # idea
        Entry(chat_register),  # chat
        Entry(register_misc_tools),  # comm（会话协作，暂缓，原地不动）
        Entry(avatar_register),  # avatar
        Entry(proactivity_register),  # proactivity、task、approval
        Entry(trash_register),  # trash
        Entry(permissions_register),  # permissions
        Entry(feedback_register),  # feedback
        Entry(forget_register),  # forget
        Entry(subagent_register),  # subagent
        Entry(setup_register),  # setup：让模型帮用户把这台机器配好
        Entry(phone_register),  # phone（默认关模块）
        Entry(register_all, with_app=True),  # phone.use 手机操作器；并让手机代操、浏览器向低层登记自己（要在任何启动对账之前）
        Entry(annual_report_register),  # annual_report 年度报告（generate / restyle / latest，见 pam/annual_report/rpc.py）
        Entry(workflow_register),  # 工作流 workflow.*（可选模块 workflows，关着不下发）
    ]


def install(reg: "ToolRegistry", app: "App", file_reads) -> None:
    """按表登记全部工具。"""
    for e in entries(file_reads):
        e.register(reg, app) if e.with_app else e.register(reg)
    assert all(t.audiences <= ALL for t in reg.all())
