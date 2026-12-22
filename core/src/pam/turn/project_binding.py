# 项目旁聊的工具绑定（turn 侧唯一的入口）：会话 context 带 project_chat 时，把这一轮的工具集 / 权限按项目重绑。
#
# 为什么单独一个模块：绑定的**前置判定**只有一处（这个构建里有没有项目），绑定与 import 也都在这里，
# 调用方（turn/agent.py 起一轮、turn/turn_tools.py 恢复一次工具执行）只管调一次、不各写一份 if。
#
# PAM_GROUP=0 的构建（conf/group_variant.py）里根本没有项目：一律当普通会话，既不 import pam.project.chat，
# 也不改 ctx 的工具集 —— 老数据目录里遗留的 project_chat 会话在那个构建里就是一条普通会话。
from __future__ import annotations

from typing import TYPE_CHECKING

from ..conf import group_variant

if TYPE_CHECKING:
    from ..app import App


def bind_if_project(app: "App", ctx, context: dict | None, sender: dict) -> bool:
    """context 带 project_chat、且这一份构建带 Group 时把工具集按项目重绑，返回是否真的绑了。
    sender 是发话设备 / 成员（{"from_node": …, "project_member": …}），原样交给 project.chat.bind_turn。"""
    if group_variant.closed("project"):
        return False
    if not (context or {}).get("project_chat"):
        return False
    from ..project.chat import bind_turn  # 局部 import：无 Group 版里 pam.project.chat 一次都不该被拉进来

    bind_turn(app, ctx, context, sender)
    return True


__all__ = ["bind_if_project"]
