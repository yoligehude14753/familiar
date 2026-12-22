# 只在显式诊断的测试核传递本轮参考值，普通聊天和标准评测均关闭。
# 运行时同时设置 PAM_TEST_MODE=1、PAM_EVIDENCE_TARGETS=1、PAM_DIAGNOSTIC_ASSIST=1，
# 并由 chat.stream 单轮传入；只开前两个（标准评测沙箱）不得消费用例判据值。
# 依赖标准库和 Core 的测试模式变量名，不读取用例或判据文件。
from __future__ import annotations

import os

from ..base.clock import MODE_ENV as TEST_MODE_ENV

KEY = "fact_targets"
TARGETS_ENV = "PAM_EVIDENCE_TARGETS"
DIAGNOSTIC_ENV = "PAM_DIAGNOSTIC_ASSIST"
MAX_ITEMS = 12
MAX_CHARS = 40


def enabled() -> bool:
    """三个开关都必须显式为 1，缺失或格式错误均关闭。"""
    # 诊断协助闸单独列出：PAM_TEST_MODE 还会冻结时钟、改能力表，不能把测试沙箱等同于可以注入判据。
    return (os.environ.get(TEST_MODE_ENV) == "1"
            and os.environ.get(TARGETS_ENV) == "1"
            and os.environ.get(DIAGNOSTIC_ENV) == "1")


def clean(raw: object) -> list[str]:
    """只保留短字符串，去重且不截断，避免把过长的值截成另一个事实。"""
    if not isinstance(raw, (list, tuple)):
        return []
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            continue
        val = item.strip()
        if not val or len(val) > MAX_CHARS or val in out:
            continue
        out.append(val)
        if len(out) >= MAX_ITEMS:
            break
    return out


def accept(raw: object) -> list[str]:
    return clean(raw) if raw and enabled() else []


def into(turn: dict, raw: object) -> None:
    """开轮时复核，排队期间若已退出诊断模式，旧值也不能进入新回合。"""
    turn.pop(KEY, None)
    if values := accept(raw):
        turn[KEY] = values
