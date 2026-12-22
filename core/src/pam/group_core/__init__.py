# Familiar Group 公共契约包（group_core）：只放跨模块共享的只读契约，不放业务逻辑。
# 归属：team / project / iteration / review / share_sync 五个模块共同 import 这里；
# 任何模块都不许把状态或副作用写进本包（纯定义 + 纯函数校验），保证「契约先行、实现后置」。
# 注意：CURRENT_SCHEMA 必须先定义再 import 子模块——schemas/__init__.py 会 `from .. import CURRENT_SCHEMA`，
# 反过来写就是循环 import（2026-12-10 踩过：schemas 落地后整个包 import 失败）。
from __future__ import annotations

CURRENT_SCHEMA = 1  # 项目目录 / 账本 / 报告 的 schema 版本；读到更高版本一律只读并回 schema_too_new

from . import errors, principal, schemas  # noqa: E402  （顺序有意：见文件头）

__all__ = ["CURRENT_SCHEMA", "errors", "principal", "schemas"]
