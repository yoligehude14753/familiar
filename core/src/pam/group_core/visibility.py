# 可见性裁决器（Review §2.1；WP-02 / REV-03 之后**没有 Private 平面**）。
#
# WP-02 下线了什么：共享项目内 100% 全共享 —— 单会话 `Private`、敏感自动降级状态机、`tombstone` 墓碑、
#   会话可见性 RPC 全部移除。所以这里只剩两件事：
#   1) `redacted`：正文在写入时已经替换成 `[已脱敏]` 占位（这是脱敏，不是可见性平面），渲染层据此换占位文案；
#   2) **旧数据的迁移读取**：老库里写着 `visibility == "private"` 的记录，读到时按「全共享」处理，
#      并记一次迁移日志（每个来源一条，不刷屏、不抛异常）——历史数据不许把整条读路径卡死。
#
# 为什么迁移读取不能抛：`.familiar/sessions/index.json` 与 `sessions.context` 里的旧值分布在用户机器的历史
#   项目里，升级后第一次打开项目就会读到。抛异常等于「升级即打不开旧项目」；按私有处理又等于把已下线的
#   语义偷偷保留（端上再也没有开关能改回来）。所以口径是：**当共享读，记日志**，数据本身不动。
#
# 用法：
#   from pam.group_core.visibility import VisibilityResolver, note_legacy_private
#   if VisibilityResolver.masks_body(ctx, entry):   # redacted：正文换成占位
#       ...
#   vis = VisibilityResolver.effective(ctx, entry)  # "shared" | "redacted"
#   note_legacy_private("session_store.context", sid)   # 迁移读取记一条（幂等）
# 只依赖标准库；不含状态、不写盘、不读库（来源由调用方读好传进来）。
from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

log = logging.getLogger("pam.group_core.visibility")

SHARED = "team"
"""全共享（沿用冻结值 `team`：账本 / index.json 里已经写着它，改字面量就是破坏 schema 1 的兼容读）。

语义变了：以前 `team` 是「团队可见 / private 是例外」，现在共享项目内 100% 全共享，`team` = 全共享。"""
REDACTED = "redacted"
LEGACY_PRIVATE = "private"
"""已下线的旧值：只在迁移读取里被识别，不再是合法声明。"""

LEGAL_VISIBILITIES: tuple[str, ...] = (SHARED, REDACTED)
"""合法可见性声明（单会话 Private 已下线，`private` 只剩迁移读取语义）。"""

VISIBILITY_KEY = "visibility"
"""两个来源共用的键名（sessions.context / index.json 条目 / 账本行都用它）。"""

PRIVATE_DIR = ".familiar/private"
"""历史私有内容的落盘目录名（保留为「访客一律不给」的路径规则；新数据不会再往里写）。"""

ABSENT = "absent"
ILLEGAL = "illegal"

_LOGGED: set[str] = set()
"""已经记过迁移日志的来源集合（进程内一次；测试可以调 reset_legacy_log() 清）。"""


def reset_legacy_log() -> None:
    """清掉「记过迁移日志」的集合（测试用：断言「只记一次」时先清再跑）。"""
    _LOGGED.clear()


def note_legacy_private(where: str, detail: Any = None) -> None:
    """迁移读取日志：老数据里写着 `private` 按「全共享」处理。同一个来源只记一次，永不抛。"""
    key = f"{where}"
    if key in _LOGGED:
        return
    _LOGGED.add(key)
    try:
        log.info("迁移读取：%s 里的 visibility=private 按全共享处理（单会话 Private 已下线，REV-03）%s",
                 where, f" detail={detail}" if detail is not None else "")
    except Exception:  # noqa: BLE001  日志后端坏了也不许影响读路径
        pass


def _state_of_value(value: Any) -> str:
    """单个声明值归一：缺省 → ABSENT，旧 private → LEGACY_PRIVATE，非法 → ILLEGAL，其余给合法值本身。"""
    if value is None:
        return ABSENT
    if not isinstance(value, str):
        return ILLEGAL
    text = value.strip().lower()
    if not text:
        return ABSENT
    if text == LEGACY_PRIVATE:
        return LEGACY_PRIVATE
    return text if text in LEGAL_VISIBILITIES else ILLEGAL


def _state(source: Any) -> str:
    """一个来源（dict / None）的可见性状态。不是 Mapping 或没这个键 → ABSENT。"""
    if not isinstance(source, Mapping):
        return ABSENT
    return _state_of_value(source.get(VISIBILITY_KEY))


class VisibilityResolver:
    """可见性裁决器的唯一实现。全部是纯函数（staticmethod），没有实例状态，也不读库。

    WP-02 之后**没有 `is_private()`**：私有平面已经不存在。老调用点要么改用 `masks_body()`（redacted），
    要么直接不看可见性（共享项目全共享）。
    """

    LEGAL = LEGAL_VISIBILITIES
    SHARED = SHARED
    REDACTED = REDACTED
    LEGACY_PRIVATE = LEGACY_PRIVATE

    # ---------------------------------------------------------------- 主判定

    @staticmethod
    def is_redacted(session_context: dict | None, index_entry: dict | None) -> bool:
        """正文已脱敏（可见，但正文是 `[已脱敏]` 占位）：给渲染层决定要不要换成占位文案。"""
        return REDACTED in (_state(session_context), _state(index_entry))

    @staticmethod
    def masks_body(session_context: dict | None, index_entry: dict | None) -> bool:
        """这一行的正文能不能原文给出去：只有 redacted 不能（正文已换成占位）。"""
        return VisibilityResolver.is_redacted(session_context, index_entry)

    @staticmethod
    def effective(session_context: dict | None, index_entry: dict | None, *, where: str = "") -> str:
        """归一后的可见性：`redacted` | `shared`。读到旧的 private 会记一条迁移日志，然后当共享给。"""
        if VisibilityResolver.is_redacted(session_context, index_entry):
            return REDACTED
        if LEGACY_PRIVATE in (_state(session_context), _state(index_entry)):
            note_legacy_private(where or "visibility.effective")
        return SHARED

    # ---------------------------------------------------------------- 单值

    @staticmethod
    def is_legacy_private_marker(value: Any) -> bool:
        """单个已声明值是不是旧的 private（迁移读取判定用；新数据不该再有）。"""
        return _state_of_value(value) == LEGACY_PRIVATE


def effective_visibility(session_context: dict | None, index_entry: dict | None, *, where: str = "") -> str:
    """`VisibilityResolver.effective` 的函数版（老的调用点按函数用，不逼着改 import 形状）。"""
    return VisibilityResolver.effective(session_context, index_entry, where=where)


__all__ = [
    "ABSENT", "ILLEGAL", "LEGACY_PRIVATE", "LEGAL_VISIBILITIES", "PRIVATE_DIR", "REDACTED", "SHARED",
    "VISIBILITY_KEY", "VisibilityResolver", "effective_visibility", "note_legacy_private", "reset_legacy_log",
]
