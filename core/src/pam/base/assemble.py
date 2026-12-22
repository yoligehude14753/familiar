# 装配帮助函数 _mk（App 的混入）：按被构造类 __init__ 要的名字传参，只认 app / db / cfg / ws / bus 五个，extra 优先。
# 各服务改签名后 app.py 不用再动；不做自动发现、不缓存、不引入容器库。
from __future__ import annotations

import inspect

INJECT = ("app", "db", "cfg", "ws", "bus")


class Assembler:
    def _mk(self, cls, **extra):
        kwargs = {}
        for name, p in inspect.signature(cls.__init__).parameters.items():
            if name == "self" or p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD):
                continue
            if name in extra:
                kwargs[name] = extra[name]
            elif name in INJECT:
                kwargs[name] = self if name == "app" else getattr(self, name)  # 用到哪个取哪个：Ledger 构造时 self.ws 还不存在
            elif p.default is p.empty:
                raise TypeError(f"{cls.__name__}.__init__ 的参数 {name!r} 不在 {INJECT} 里、extra 没给，且没有默认值")
        return cls(**kwargs)
