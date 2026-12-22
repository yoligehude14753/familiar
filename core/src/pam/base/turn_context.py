# 回合上下文变量：当前会话、是否替远端执行、这次模型调用的优先级。
# 放在底层，账本、事件、视觉路由等低层模块直接读，不必反过来 import agent / hybrid / model_gate。
# 依赖：只有标准库。不放帮助函数（进入某个优先级用 model_gate.level）。
from __future__ import annotations

import contextvars

CURRENT_SESSION: contextvars.ContextVar[str | None] = contextvars.ContextVar("pam_session", default=None)
# 远程工具的执行作用域：私有事件与审批不进入全局事件总线。ToolsService 执行时设置，普通本机调用保持默认值。
REMOTE: contextvars.ContextVar = contextvars.ContextVar("pam_remote_execution", default=None)
PRIORITY: contextvars.ContextVar[int | None] = contextvars.ContextVar("pam_model_priority", default=None)
SLASH = ("/status", "/compact", "/clear", "/usage", "/subagents", "/stop", "/latest", "/history", "/activity")  # 斜杠命令名；/history 是 /latest 的别名（Muse）
