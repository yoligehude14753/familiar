# 输入来源的判定（底座层，只依赖标准库）：消息 meta.input 里的来源字段说这一下是不是用户本人。
# 来源字段的格式与盖章在 user_input.py；这里只放被工具基础类型（tool_api.user_driven）读取的那一处判断。
from __future__ import annotations

USER = "user"


def is_user(src: dict | None) -> bool:
    """用户本人发起、且模型看到的东西里没有外部来源的文字（打字、点按钮、语音、命令行都算）。tool_api.user_driven 的唯一依据。"""
    return bool(src) and src.get("origin") == USER and not src.get("tainted")
