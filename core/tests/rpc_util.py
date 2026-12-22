# 测试用：域模块的 routes(app) 返回 Route 列表，这里转成「方法名 -> 处理函数」方便直接调。
from __future__ import annotations


def fns(routes) -> dict:
    return {r.name: r.fn for r in routes}
